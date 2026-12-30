"""Workflow runs in PostgreSQL, driven step by step."""

from datetime import timedelta
from uuid import UUID, uuid4

import pytest
from pydantic import JsonValue
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from support import (
    assert_database_invariants,
    cancel,
    complete,
    expire_leases,
    fetch_all,
    recover,
    submit,
)
from taskrail_core.domain.errors import (
    IdempotencyConflictError,
    InvalidWorkflowError,
    JobStateConflictError,
    UnknownWorkflowError,
    WorkflowStateConflictError,
    WorkflowVersionConflictError,
)
from taskrail_core.domain.jobs import Cancelled, Failure, Success
from taskrail_core.domain.policy import ExecutionPolicy
from taskrail_core.domain.tasks import TaskManifest
from taskrail_core.domain.workflows import WorkflowDefinition
from taskrail_core.manifest import FAIL_V2, MANIFEST
from taskrail_core.persistence.engine import SessionFactory
from taskrail_core.persistence.reconciliation import advance_run, lock_next_run
from taskrail_core.persistence.submissions import redrive_job
from taskrail_core.persistence.workflows import publish_definition
from workflow_support import (
    DIAMOND,
    MAX_INPUT,
    assert_workflow_invariants,
    claim_nodes,
    graph,
    node,
    node_states,
    output,
    publish,
    reconcile,
    repeat,
    run_input,
    run_states,
    start,
    stop,
    succeed,
    total,
)

PERMANENT = Failure("task_error", "no", retryable=False)


@pytest.fixture(autouse=True)
async def invariants(sessions: SessionFactory) -> object:
    yield
    await assert_database_invariants(sessions)
    await assert_workflow_invariants(sessions)


async def test_published_version_never_changes(sessions: SessionFactory) -> None:
    await publish(sessions, graph(DIAMOND))
    # The same content in another order is a repeated request, anything else a conflict.
    await publish(sessions, list(reversed(graph(DIAMOND))))
    with pytest.raises(WorkflowVersionConflictError):
        await publish(sessions, graph(DIAMOND | {"e": ["d"]}))
    await publish(sessions, graph(DIAMOND | {"e": ["d"]}), version=2)
    assert await fetch_all(
        sessions, "SELECT version, jsonb_array_length(nodes) FROM workflow_definitions ORDER BY 1"
    ) == [(1, 4), (2, 5)]


async def test_submission_materializes_every_node(sessions: SessionFactory) -> None:
    nodes = [
        total("a", values=run_input("values")),
        total("b", ["a"]),
        total("c", ["a"]),
        total("d", ["b", "c"]),
        node("alone", policy=ExecutionPolicy(priority=7, max_attempts=2, timeout_seconds=9)),
    ]
    run = await start(sessions, nodes, {"values": [1, 2]})
    assert await fetch_all(
        sessions,
        "SELECT node_id, state, input, priority, max_attempts, timeout_seconds FROM jobs"
        " WHERE workflow_run_id = :id ORDER BY node_id",
        id=run.run_id,
    ) == [
        ("a", "READY", {"values": [1, 2]}, 0, 5, 60),
        ("alone", "READY", {"message": "alone"}, 7, 2, 9),
        ("b", "BLOCKED", None, 0, 5, 60),
        ("c", "BLOCKED", None, 0, 5, 60),
        ("d", "BLOCKED", None, 0, 5, 60),
    ]
    assert await fetch_all(
        sessions, "SELECT child_node_id, parent_node_id FROM workflow_edges ORDER BY 1, 2"
    ) == [("b", "a"), ("c", "a"), ("d", "b"), ("d", "c")]
    assert await fetch_all(
        sessions,
        "SELECT event_type, metadata FROM execution_events WHERE entity_id = :id",
        id=run.run_id,
    ) == [("workflow.submitted", {"workflow": "test.workflow", "version": 1, "nodes": 5})]
    # Blocked nodes are out of reach for workers.
    assert set(await claim_nodes(sessions)) == {"a", "alone"}


async def test_failed_submission_leaves_nothing(sessions: SessionFactory) -> None:
    await publish(sessions, [node("a", (), {"message": run_input("text")}), node("b", ["a"])])
    mistakes: list[JsonValue] = [{}, {"text": 5}]
    for bad in mistakes:
        with pytest.raises(InvalidWorkflowError):
            await start(sessions, task_input=bad, key="k")
    with pytest.raises(UnknownWorkflowError):
        await start(sessions, version=2, key="k")
    # The last insert of the transaction fails: everything before it is rolled back.
    async with sessions.begin() as session:
        await session.execute(
            text(
                "CREATE FUNCTION test_refuse() RETURNS trigger LANGUAGE plpgsql AS"
                " $$ BEGIN RAISE EXCEPTION 'refused' USING ERRCODE = 'check_violation'; END $$"
            )
        )
        await session.execute(
            text(
                "CREATE TRIGGER test_refuse BEFORE INSERT ON workflow_edges"
                " FOR EACH ROW EXECUTE FUNCTION test_refuse()"
            )
        )
    try:
        with pytest.raises(IntegrityError, match="refused"):
            await start(sessions, task_input={"text": "hi"}, key="k")
    finally:
        async with sessions.begin() as session:
            await session.execute(text("DROP FUNCTION test_refuse() CASCADE"))
    for table in (
        "workflow_runs",
        "jobs",
        "workflow_edges",
        "execution_events",
        "idempotency_keys",
    ):
        assert await fetch_all(sessions, f"SELECT 1 FROM {table}") == []  # noqa: S608
    assert not (await start(sessions, task_input={"text": "hi"}, key="k")).replayed


async def test_submission_is_idempotent_per_key(sessions: SessionFactory) -> None:
    first = await start(sessions, graph(DIAMOND), {"x": 1}, key="k")
    again = await start(sessions, task_input={"x": 1}, key="k")
    assert (again.run_id, again.replayed) == (first.run_id, True)
    with pytest.raises(IdempotencyConflictError):
        await start(sessions, task_input={"x": 2}, key="k")
    assert (await start(sessions, task_input={"x": 1}, key="other")).run_id != first.run_id
    assert await fetch_all(sessions, "SELECT count(*) FROM jobs") == [(8,)]


async def test_chain_runs_in_order_and_passes_data(sessions: SessionFactory) -> None:
    run = await start(
        sessions,
        [
            total("a", values=run_input()),
            total("b", ["a"], [output("a", "total"), 10]),
            node("c", ["b"], {"message": output("b", "list", 1, "text")}),
        ],
        [1, 2],
    )
    steps: list[tuple[str, JsonValue, JsonValue]] = [
        ("a", {"values": [1, 2]}, {"total": 3}),
        ("b", {"values": [3, 10]}, {"list": [0, {"text": "deep"}]}),
        ("c", {"message": "deep"}, "end"),
    ]
    for name, expected, result in steps:
        claims = await claim_nodes(sessions)
        assert {key: job.input for key, job in claims.items()} == {name: expected}
        assert await reconcile(sessions) is not None
        assert await claim_nodes(sessions) == {}
        await succeed(sessions, claims.values(), result)
        await reconcile(sessions)
    assert await run_states(sessions) == ["SUCCEEDED"]
    assert await reconcile(sessions) is None
    assert await fetch_all(
        sessions,
        "SELECT event_type, metadata FROM execution_events WHERE entity_id = :id"
        " ORDER BY entity_sequence DESC LIMIT 1",
        id=run.run_id,
    ) == [("workflow.succeeded", {"nodes": {"SUCCEEDED": 3}})]


async def test_diamond_waits_for_both_branches(sessions: SessionFactory) -> None:
    await start(sessions, [total(name, parents) for name, parents in DIAMOND.items()])
    await succeed(sessions, (await claim_nodes(sessions)).values(), {"total": 5})
    advanced = await reconcile(sessions)
    assert advanced is not None
    assert sorted(advanced.released) == ["b", "c"]
    branches = await claim_nodes(sessions)
    assert set(branches) == {"b", "c"}
    await succeed(sessions, [branches["b"]], {"total": 6})
    await reconcile(sessions)
    assert (await node_states(sessions))["d"] == "BLOCKED"
    await succeed(sessions, [branches["c"]], {"total": 7})
    await reconcile(sessions)
    joined = await claim_nodes(sessions)
    assert joined["d"].input == {"values": [6, 7]}
    await succeed(sessions, joined.values())
    await reconcile(sessions)
    assert await run_states(sessions) == ["SUCCEEDED"]


async def test_wide_fan_out_and_fan_in(sessions: SessionFactory) -> None:
    middle = [f"m{index}" for index in range(30)]
    await start(
        sessions, [total("a"), *(total(name, ["a"]) for name in middle), total("z", middle)]
    )
    for expected in ({"a"}, set(middle), {"z"}):
        claims = await claim_nodes(sessions)
        assert set(claims) == expected
        await succeed(sessions, claims.values())
        await reconcile(sessions)
    assert claims["z"].input == {"values": [1] * 30}
    assert await run_states(sessions) == ["SUCCEEDED"]


async def test_dependents_wait_while_a_node_is_retried(sessions: SessionFactory) -> None:
    await start(sessions, graph({"a": [], "b": ["a"]}))
    [claimed] = (await claim_nodes(sessions)).values()
    await complete(sessions, claimed, Failure("task_error", "x"))
    await reconcile(sessions)
    assert await node_states(sessions) == {"a": "READY", "b": "BLOCKED"}
    [claimed] = (await claim_nodes(sessions)).values()
    assert claimed.attempt_no == 2
    await expire_leases(sessions)
    await recover(sessions)
    await reconcile(sessions)
    assert await node_states(sessions) == {"a": "READY", "b": "BLOCKED"}
    await succeed(sessions, (await claim_nodes(sessions)).values())
    await reconcile(sessions)
    assert await node_states(sessions) == {"a": "SUCCEEDED", "b": "READY"}


async def test_failure_skips_descendants_but_not_other_branches(sessions: SessionFactory) -> None:
    run = await start(
        sessions,
        graph(
            {
                "bad": [],
                "good": [],
                "child": ["bad"],
                "join": ["child", "good"],
                "last": ["join"],
                "other": ["good"],
            }
        ),
    )
    claims = await claim_nodes(sessions)
    await complete(sessions, claims["bad"], PERMANENT)
    await reconcile(sessions)
    assert await node_states(sessions) == {
        "bad": "DEAD",
        "good": "RUNNING",
        "child": "SKIPPED",
        "join": "SKIPPED",
        "last": "SKIPPED",
        "other": "BLOCKED",
    }
    assert await run_states(sessions) == ["RUNNING"]
    await succeed(sessions, [claims["good"]])
    await reconcile(sessions)
    # Independent work is still active, so the run has not failed yet.
    assert await run_states(sessions) == ["RUNNING"]
    await succeed(sessions, (await claim_nodes(sessions)).values())
    await reconcile(sessions)
    assert (await node_states(sessions))["other"] == "SUCCEEDED"
    assert await run_states(sessions) == ["FAILED"]
    assert await fetch_all(
        sessions,
        "SELECT j.node_id, e.metadata->'dependencies' FROM execution_events e"
        " JOIN jobs j ON j.id = e.entity_id WHERE e.event_type = 'job.skipped' ORDER BY 1",
    ) == [("child", ["bad"]), ("join", ["child"]), ("last", ["join"])]
    assert await stop_is_refused(sessions, run.run_id)


async def stop_is_refused(sessions: SessionFactory, run_id: UUID) -> bool:
    before = await fetch_all(sessions, "SELECT * FROM workflow_runs")
    with pytest.raises(WorkflowStateConflictError):
        await stop(sessions, run_id)
    return await fetch_all(sessions, "SELECT * FROM workflow_runs") == before


@pytest.mark.parametrize(
    ("result", "error_code"),
    [
        ({"other": 1}, "reference_not_found"),
        (None, "reference_not_found"),
        ({"total": "text"}, "invalid_input"),
        ({"total": None}, "invalid_input"),
        # Half of the input limit: together the two references exceed it.
        ({"total": "x" * (MAX_INPUT // 2)}, "invalid_input"),
    ],
)
async def test_unusable_output_fails_the_node_that_needs_it(
    sessions: SessionFactory, result: JsonValue, error_code: str
) -> None:
    await start(
        sessions,
        [
            total("a"),
            total("b", ["a"], [output("a", "total"), output("a", "total")]),
            node("c", ["b"]),
            node("d", ["a"]),
        ],
    )
    [claimed] = (await claim_nodes(sessions)).values()
    await complete(sessions, claimed, Success(result))
    advanced = await reconcile(sessions)
    assert advanced is not None
    assert (advanced.released, advanced.failed, advanced.skipped) == (["d"], ["b"], ["c"])
    [(state, code, attempts, metadata)] = await fetch_all(
        sessions,
        "SELECT j.state, j.error_code, j.attempt_count, e.metadata FROM jobs j"
        " JOIN execution_events e ON e.entity_id = j.id AND e.event_type = 'job.dead'",
    )
    assert (state, code, attempts) == ("DEAD", error_code, 0)
    assert isinstance(metadata, dict)
    assert metadata.pop("reference", None) == (
        {"source": "node_output", "node": "a", "path": ["total"]}
        if error_code == "reference_not_found"
        else None
    )
    assert metadata == {"reason": "input_not_resolved", "error_code": error_code}
    await succeed(sessions, (await claim_nodes(sessions)).values())
    await reconcile(sessions)
    assert await run_states(sessions) == ["FAILED"]


async def test_node_of_a_task_unknown_to_the_reconciler_waits_for_a_worker(
    sessions: SessionFactory,
) -> None:
    await start(sessions, graph({"a": [], "b": ["a"]}))
    await succeed(sessions, (await claim_nodes(sessions)).values())
    async with sessions.begin() as session:
        run_id = await lock_next_run(session, not_within=timedelta(0))
        assert run_id is not None
        await advance_run(session, TaskManifest([]), run_id, max_input_bytes=MAX_INPUT)
    assert (await node_states(sessions))["b"] == "READY"


async def test_single_node_cancellation_fails_the_run(sessions: SessionFactory) -> None:
    await start(sessions, graph(DIAMOND))
    [(job_id,)] = await fetch_all(sessions, "SELECT id FROM jobs WHERE node_id = 'b'")
    blocked = await cancel(sessions, UUID(str(job_id)))
    assert blocked is not None
    assert blocked.state == "CANCELLED"
    await reconcile(sessions)
    assert await node_states(sessions) == {
        "a": "READY",
        "b": "CANCELLED",
        "c": "BLOCKED",
        "d": "SKIPPED",
    }
    for _ in range(2):
        await succeed(sessions, (await claim_nodes(sessions)).values())
        await reconcile(sessions)
    assert await run_states(sessions) == ["FAILED"]


async def test_cancelled_run_ends_when_its_last_node_does(sessions: SessionFactory) -> None:
    run = await start(sessions, graph(DIAMOND | {"x": [], "y": ["x"]}))
    claims = await claim_nodes(sessions)
    await succeed(sessions, [claims["a"]])
    await reconcile(sessions)
    assert await stop(sessions, run.run_id)
    assert await node_states(sessions) == {
        "a": "SUCCEEDED",
        "b": "CANCELLED",
        "c": "CANCELLED",
        "d": "CANCELLED",
        "x": "RUNNING",
        "y": "CANCELLED",
    }
    advanced = await reconcile(sessions)
    assert advanced is not None
    assert not advanced.changed
    events = await fetch_all(sessions, "SELECT count(*) FROM execution_events")
    assert await stop(sessions, run.run_id)
    assert await fetch_all(sessions, "SELECT count(*) FROM execution_events") == events
    assert await run_states(sessions) == ["RUNNING"]
    await complete(sessions, claims["x"], Cancelled())
    await reconcile(sessions)
    assert await run_states(sessions) == ["CANCELLED"]
    assert not await stop(sessions, uuid4())


async def test_cancelled_run_without_running_nodes_ends_at_once(sessions: SessionFactory) -> None:
    run = await start(sessions, graph(DIAMOND))
    await stop(sessions, run.run_id)
    assert await run_states(sessions) == ["CANCELLED"]
    assert set((await node_states(sessions)).values()) == {"CANCELLED"}
    assert await claim_nodes(sessions) == {}


async def test_lost_worker_does_not_keep_a_cancelled_run_open(sessions: SessionFactory) -> None:
    run = await start(sessions, graph({"a": [], "b": ["a"]}))
    await claim_nodes(sessions)
    await stop(sessions, run.run_id)
    await expire_leases(sessions)
    await recover(sessions)
    await reconcile(sessions)
    assert await run_states(sessions) == ["CANCELLED"]


async def test_rerun_is_a_new_run_of_the_same_version(sessions: SessionFactory) -> None:
    policy = ExecutionPolicy(max_attempts=1)
    nodes = [node("a", (), {"message": run_input("m")}, policy=policy), node("b", ["a"])]
    first = await start(sessions, nodes, {"m": "one"})
    with pytest.raises(WorkflowStateConflictError):
        await repeat(sessions, first.run_id)
    await complete(sessions, (await claim_nodes(sessions))["a"], PERMANENT)
    await reconcile(sessions)
    await publish(sessions, [node("z")], version=2)

    history = "SELECT * FROM execution_events ORDER BY id"
    rows = "SELECT * FROM jobs ORDER BY id"
    before = [await fetch_all(sessions, history), await fetch_all(sessions, rows)]
    second = await repeat(sessions, first.run_id, key="k")
    assert second is not None
    replayed = await repeat(sessions, first.run_id, key="k")
    assert replayed is not None
    assert (replayed.run_id, replayed.replayed) == (second.run_id, True)
    assert await fetch_all(
        sessions,
        "SELECT original_run_id, input, state,"
        " (SELECT version FROM workflow_definitions d WHERE d.id = definition_id)"
        " FROM workflow_runs WHERE id = :id",
        id=second.run_id,
    ) == [(first.run_id, {"m": "one"}, "RUNNING", 1)]
    claims = await claim_nodes(sessions)
    assert claims["a"].attempt_no == 1
    for _ in range(2):
        await succeed(sessions, claims.values())
        await reconcile(sessions)
        claims = await claim_nodes(sessions)
    assert await run_states(sessions) == ["FAILED", "SUCCEEDED"]
    for query, expected in zip((history, rows), before, strict=True):
        assert set(map(repr, expected)) <= set(map(repr, await fetch_all(sessions, query)))
    assert await repeat(sessions, uuid4()) is None


async def test_nodes_cannot_be_redriven(sessions: SessionFactory) -> None:
    await start(sessions, [node("a", (), {"permanent": True}, task=FAIL_V2)])
    [claimed] = (await claim_nodes(sessions)).values()
    await complete(sessions, claimed, PERMANENT)
    with pytest.raises(JobStateConflictError, match="rerun"):
        async with sessions.begin() as session:
            await redrive_job(session, MANIFEST, claimed.job_id)


async def test_scan_is_fair_and_leaves_recent_runs_alone(sessions: SessionFactory) -> None:
    runs = [(await start(sessions, graph({"a": []}))).run_id]
    runs += [(await start(sessions)).run_id for _ in range(3)]
    visited = []
    for _ in range(8):
        advanced = await reconcile(sessions)
        assert advanced is not None
        visited.append(advanced.run_id)
    assert visited[:4] == visited[4:]
    assert set(visited) == set(runs)
    async with sessions.begin() as session:
        assert await lock_next_run(session, not_within=timedelta(minutes=1)) is None


async def test_single_jobs_are_not_affected_by_reconciliation(sessions: SessionFactory) -> None:
    job_id = await submit(sessions)
    before = await fetch_all(sessions, "SELECT * FROM jobs WHERE id = :id", id=job_id)
    await start(sessions, graph({"a": []}))
    await reconcile(sessions)
    assert await fetch_all(sessions, "SELECT * FROM jobs WHERE id = :id", id=job_id) == before


@pytest.mark.parametrize(
    ("statement", "message"),
    [
        ("UPDATE workflow_definitions SET nodes = '[1]'", "is immutable"),
        (
            "UPDATE workflow_edges SET parent_node_id = 'c' WHERE child_node_id = 'b'",
            "is immutable",
        ),
        ("DELETE FROM workflow_edges", "workflow graph is immutable"),
        (
            "INSERT INTO workflow_edges SELECT workflow_run_id, 'b', 'c' FROM jobs"
            " WHERE node_id = 'b'",
            "workflow graph is immutable",
        ),
        ("UPDATE workflow_runs SET input = '1'", "is immutable"),
        ("UPDATE workflow_runs SET original_run_id = id", "is immutable"),
        (
            "UPDATE jobs SET state = 'READY', input = '{}' WHERE node_id = 'b'",
            "cannot be released before its dependencies succeed",
        ),
        ("UPDATE jobs SET state = 'READY' WHERE node_id = 'b'", "ck_jobs_input_known"),
        (
            "UPDATE jobs SET state = 'SKIPPED', finished_at = now() WHERE node_id = 'b'",
            "without a failed dependency cannot be skipped",
        ),
        (
            "UPDATE jobs SET state = 'RUNNING', input = '{}', attempt_count = 1, lease_epoch = 1,"
            " lease_owner = id, lease_expires_at = now() WHERE node_id = 'b'",
            "only a claim can change the lease epoch",
        ),
        (
            "UPDATE workflow_runs SET state = 'SUCCEEDED', finished_at = now()",
            "does not match its nodes",
        ),
        ("UPDATE workflow_runs SET state = 'FAILED', finished_at = now()", "does not match"),
        ("UPDATE workflow_runs SET state = 'SUCCEEDED'", "finished_iff_terminal"),
        (
            "UPDATE workflow_runs SET state = 'CANCELLED', finished_at = now()",
            "cancellation_consistent",
        ),
        (
            "INSERT INTO workflow_edges SELECT workflow_run_id, 'a', 'b' FROM jobs"
            " WHERE node_id = 'a'",
            "only a blocked node can get a dependency",
        ),
        (
            "INSERT INTO workflow_edges SELECT workflow_run_id, 'b', 'nope' FROM jobs"
            " WHERE node_id = 'b'",
            "fk_workflow_edges_parent_jobs",
        ),
        (
            "INSERT INTO workflow_edges SELECT workflow_run_id, 'b', 'b' FROM jobs"
            " WHERE node_id = 'b'",
            "not_to_itself",
        ),
        (
            "INSERT INTO jobs (id, task_name, task_version, queue, input, workflow_run_id, node_id)"
            " SELECT gen_random_uuid(), 'x', 1, 'x', '{}', workflow_run_id, 'a' FROM jobs"
            " WHERE node_id = 'a'",
            "uq_jobs_workflow_run_id_node_id",
        ),
        ("DELETE FROM workflow_runs", "fk_jobs_workflow_run_id_workflow_runs"),
    ],
)
async def test_database_refuses_broken_workflows(
    sessions: SessionFactory, statement: str, message: str
) -> None:
    await start(sessions, graph(DIAMOND))
    with pytest.raises(IntegrityError, match=message):
        async with sessions.begin() as session:
            await session.execute(text(statement))


async def test_empty_workflow_cannot_commit(sessions: SessionFactory) -> None:
    await publish(sessions, graph({"a": []}))
    with pytest.raises(IntegrityError, match="workflow graph is incomplete"):
        async with sessions.begin() as session:
            await session.execute(
                text(
                    "INSERT INTO workflow_runs (id, definition_id, input)"
                    " SELECT gen_random_uuid(), id, '{}' FROM workflow_definitions"
                )
            )
    assert await run_states(sessions) == []


async def test_unused_workflow_version_cannot_be_deleted(sessions: SessionFactory) -> None:
    await publish(sessions, graph({"a": []}))
    with pytest.raises(IntegrityError, match="workflow graph is immutable"):
        async with sessions.begin() as session:
            await session.execute(text("DELETE FROM workflow_definitions"))
    assert await fetch_all(sessions, "SELECT version FROM workflow_definitions") == [(1,)]


async def test_stored_cycle_with_a_root_never_becomes_claimable(sessions: SessionFactory) -> None:
    invalid = WorkflowDefinition(
        "test.workflow", 1, tuple(graph({"a": [], "b": ["c"], "c": ["b"]}))
    )
    async with sessions.begin() as session:
        await publish_definition(session, invalid)
    with pytest.raises(IntegrityError, match="workflow graph is incomplete"):
        await start(sessions, key="cycle")
    assert await run_states(sessions) == []
    assert await fetch_all(sessions, "SELECT id FROM jobs") == []
    assert await fetch_all(sessions, "SELECT key FROM idempotency_keys") == []


@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE jobs SET node_id = 'renamed' WHERE node_id = 'a'",
        "DELETE FROM jobs WHERE node_id = 'a'",
        "INSERT INTO jobs (id, task_name, task_version, queue, input, workflow_run_id, node_id)"
        " SELECT gen_random_uuid(), task_name, task_version, queue, input, workflow_run_id, 'extra'"
        " FROM jobs WHERE node_id = 'a'",
        "UPDATE workflow_runs SET graph_materialized = false",
    ],
)
async def test_materialized_workflow_nodes_are_fixed(
    sessions: SessionFactory, statement: str
) -> None:
    await start(sessions, graph({"a": []}))
    with pytest.raises(IntegrityError, match="workflow graph is immutable"):
        async with sessions.begin() as session:
            await session.execute(text(statement))


async def test_finished_and_cancelled_runs_are_immutable(sessions: SessionFactory) -> None:
    finished = await start(sessions, graph({"a": []}))
    await succeed(sessions, (await claim_nodes(sessions)).values())
    await reconcile(sessions)
    cancelled = await start(sessions, graph({"a": [], "b": ["a"]}), version=2)
    await claim_nodes(sessions)
    await stop(sessions, cancelled.run_id)
    for run_id, change, message in (
        (finished.run_id, "state = 'RUNNING', finished_at = NULL", "is immutable"),
        (finished.run_id, "last_reconciled_at = now()", "is immutable"),
        (cancelled.run_id, "cancel_requested_at = NULL", "cancellation cannot be changed"),
    ):
        with pytest.raises(IntegrityError, match=message):
            async with sessions.begin() as session:
                await session.execute(
                    text(f"UPDATE workflow_runs SET {change} WHERE id = :id"),  # noqa: S608
                    {"id": run_id},
                )


@pytest.mark.parametrize(
    ("statements", "message"),
    [
        (
            [
                "UPDATE workflow_runs SET cancel_requested_at = now()",
                "UPDATE jobs SET state = 'READY', input = '{}' WHERE node_id = 'b'",
            ],
            "node of a cancelled workflow run cannot be released",
        ),
        (
            ["UPDATE workflow_runs SET state = 'FAILED', finished_at = now()"],
            "does not match its nodes",
        ),
    ],
)
async def test_database_refuses_wrong_outcomes(
    sessions: SessionFactory, statements: list[str], message: str
) -> None:
    await start(sessions, graph({"a": [], "b": ["a"]}))
    await succeed(sessions, (await claim_nodes(sessions)).values())
    with pytest.raises(IntegrityError, match=message):
        async with sessions.begin() as session:
            for statement in statements:
                await session.execute(text(statement))
