"""Reconcilers, workers and cancellations of the same workflow run in separate sessions."""

import asyncio
import random
from collections.abc import Sequence
from contextlib import suppress

import pytest
from sqlalchemy import text

from support import (
    assert_database_invariants,
    cancel,
    claim,
    claim_in,
    complete,
    fetch_all,
    recover,
    wait_until_blocked,
)
from taskrail_core.domain.errors import (
    JobStateConflictError,
    StaleAttemptError,
    WorkflowStateConflictError,
    WorkflowVersionConflictError,
)
from taskrail_core.domain.jobs import ClaimedJob, Failure, Success
from taskrail_core.domain.policy import ExecutionPolicy
from taskrail_core.persistence.cancellations import cancel_job
from taskrail_core.persistence.completions import complete_attempt
from taskrail_core.persistence.engine import SessionFactory
from taskrail_core.persistence.reconciliation import AdvancedRun, cancel_run
from workflow_support import (
    DIAMOND,
    assert_workflow_invariants,
    claim_nodes,
    graph,
    node,
    node_states,
    publish,
    reconcile,
    reconcile_in,
    run_states,
    start,
    stop,
    succeed,
)

CHAIN = {"a": [], "b": ["a"]}


@pytest.fixture(autouse=True)
async def invariants(sessions: SessionFactory) -> object:
    yield
    await assert_database_invariants(sessions)
    await assert_workflow_invariants(sessions)


async def compete(sessions: SessionFactory, reconcilers: int) -> list[AdvancedRun | None]:
    """Let every reconciler visit a run before the first of them commits."""
    ready, visited = asyncio.Barrier(reconcilers), asyncio.Barrier(reconcilers)

    async def visit() -> AdvancedRun | None:
        async with sessions.begin() as session:
            await session.execute(text("SELECT 1"))
            await ready.wait()
            advanced = await reconcile_in(session)
            await visited.wait()
            return advanced

    async with asyncio.timeout(15):
        return await asyncio.gather(*(visit() for _ in range(reconcilers)))


async def test_one_of_many_reconcilers_releases_a_node(sessions: SessionFactory) -> None:
    await start(sessions, graph(CHAIN))
    await succeed(sessions, (await claim_nodes(sessions)).values())
    results = [advanced for advanced in await compete(sessions, 8) if advanced is not None]
    assert [advanced.released for advanced in results] == [["b"]]


async def test_reconcilers_divide_the_runs(sessions: SessionFactory) -> None:
    first = await start(sessions, graph(CHAIN))
    runs = {first.run_id} | {(await start(sessions)).run_id for _ in range(5)}
    visited = [advanced.run_id for advanced in await compete(sessions, 6) if advanced is not None]
    assert sorted(visited) == sorted(runs)


async def test_cancellation_waits_for_a_release_and_undoes_it(sessions: SessionFactory) -> None:
    run = await start(sessions, graph(CHAIN))
    await succeed(sessions, (await claim_nodes(sessions)).values())
    async with sessions.begin() as reconciling:
        advanced = await reconcile_in(reconciling)
        assert advanced is not None
        assert advanced.released == ["b"]
        stopping = asyncio.create_task(stop(sessions, run.run_id))
        await wait_until_blocked(sessions)
    await stopping
    assert await node_states(sessions) == {"a": "SUCCEEDED", "b": "CANCELLED"}
    assert await run_states(sessions) == ["CANCELLED"]


async def test_nothing_is_released_after_a_cancellation(sessions: SessionFactory) -> None:
    run = await start(sessions, graph(CHAIN | {"x": []}))
    claims = await claim_nodes(sessions)
    await succeed(sessions, [claims["a"]])
    async with sessions.begin() as stopping:
        await cancel_run(stopping, run.run_id)
        assert await reconcile(sessions) is None
    await reconcile(sessions)
    assert await node_states(sessions) == {"a": "SUCCEEDED", "b": "CANCELLED", "x": "RUNNING"}
    await complete(sessions, claims["x"], Success(1))
    await reconcile(sessions)
    assert await run_states(sessions) == ["CANCELLED"]


async def test_cancellation_and_claim_of_the_same_node(sessions: SessionFactory) -> None:
    first = await start(sessions, graph({"a": []}))
    async with sessions.begin() as stopping:
        await cancel_run(stopping, first.run_id)
        assert await claim(sessions) == []
    assert await claim(sessions) == []

    second = await start(sessions)
    async with sessions.begin() as claiming:
        [claimed] = await claim_in(claiming)
        waiting = asyncio.create_task(stop(sessions, second.run_id))
        await wait_until_blocked(sessions)
    await waiting
    # The claim won, so the node is running and only the request is stored.
    assert await node_states(sessions, second.run_id) == {"a": "RUNNING"}
    recorded = await complete(sessions, claimed, Success(1))
    assert recorded.state == "CANCELLED"
    await reconcile(sessions)
    assert await run_states(sessions) == ["CANCELLED", "CANCELLED"]


@pytest.mark.parametrize("winner", ["completion", "cancellation"])
@pytest.mark.parametrize("retryable", [False, True])
async def test_cancellation_and_completion_of_the_same_node(
    sessions: SessionFactory, winner: str, retryable: bool
) -> None:
    run = await start(sessions, graph(CHAIN))
    [claimed] = (await claim_nodes(sessions)).values()
    outcome = Failure("task_error", "safe detail", retryable=True) if retryable else Success(1)
    waiting: asyncio.Task[object]
    async with sessions.begin() as session:
        if winner == "completion":
            recorded = await complete_attempt(session, claimed, outcome)
            assert recorded.state == ("READY" if retryable else "SUCCEEDED")
            waiting = asyncio.create_task(stop(sessions, run.run_id))
        else:
            await cancel_run(session, run.run_id)
            waiting = asyncio.create_task(complete(sessions, claimed, outcome))
        await wait_until_blocked(sessions)
    await waiting
    await reconcile(sessions)
    assert await node_states(sessions) == {
        "a": "SUCCEEDED" if winner == "completion" and not retryable else "CANCELLED",
        "b": "CANCELLED",
    }
    assert await run_states(sessions) == ["CANCELLED"]
    assert await claim(sessions) == []


async def test_two_cancellations_persist_one_request(sessions: SessionFactory) -> None:
    run = await start(sessions, graph(CHAIN))
    async with sessions.begin() as session:
        assert await cancel_run(session, run.run_id)
        second = asyncio.create_task(stop(sessions, run.run_id))
        await wait_until_blocked(sessions)
    assert await second
    assert await run_states(sessions) == ["CANCELLED"]
    assert await node_states(sessions) == {"a": "CANCELLED", "b": "CANCELLED"}
    assert await fetch_all(
        sessions,
        "SELECT count(*) FROM execution_events WHERE event_type = 'workflow.cancel_requested'",
    ) == [(1,)]


async def test_finished_run_beats_a_waiting_cancellation(sessions: SessionFactory) -> None:
    run = await start(sessions, graph({"a": []}))
    await succeed(sessions, (await claim_nodes(sessions)).values())
    async with sessions.begin() as reconciling:
        await reconcile_in(reconciling)
        stopping = asyncio.create_task(stop(sessions, run.run_id))
        await wait_until_blocked(sessions)
    with pytest.raises(WorkflowStateConflictError):
        await stopping
    assert await run_states(sessions) == ["SUCCEEDED"]


async def test_reconciler_waits_for_the_cancellation_of_a_blocked_node(
    sessions: SessionFactory,
) -> None:
    await start(sessions, graph(CHAIN))
    await succeed(sessions, (await claim_nodes(sessions)).values())
    [(job_id,)] = await fetch_all(sessions, "SELECT id FROM jobs WHERE node_id = 'b'")
    async with sessions.begin() as cancelling:
        await cancel_job(cancelling, job_id)  # type: ignore[arg-type]
        reconciling = asyncio.create_task(reconcile(sessions))
        await wait_until_blocked(sessions)
    advanced = await reconciling
    assert advanced is not None
    assert (advanced.released, advanced.state) == ([], "FAILED")
    assert (await node_states(sessions))["b"] == "CANCELLED"


async def test_concurrent_submissions_with_one_key_create_one_run(
    sessions: SessionFactory,
) -> None:
    await publish(sessions, graph(DIAMOND))
    async with asyncio.timeout(15):
        runs = await asyncio.gather(*(start(sessions, key="k") for _ in range(10)))
    assert len({run.run_id for run in runs}) == 1
    assert sorted(run.replayed for run in runs) == [False] + [True] * 9
    assert await fetch_all(sessions, "SELECT count(*) FROM jobs") == [(4,)]


async def test_concurrent_publishers_agree_on_one_definition(sessions: SessionFactory) -> None:
    async with asyncio.timeout(15):
        results = await asyncio.gather(
            *(publish(sessions, [node(f"n{index % 2}")]) for index in range(8)),
            return_exceptions=True,
        )
    # Half of them published the same content as the winner.
    assert [type(result) for result in results if result is not None] == [
        WorkflowVersionConflictError
    ] * 4


async def test_random_workflows_under_load(sessions: SessionFactory) -> None:
    """Workers, reaper, reconcilers and cancellations at once. Every run still ends correctly."""
    chance = random.Random(4)  # noqa: S311 - test data
    policy = ExecutionPolicy(max_attempts=2, retry_initial_delay_seconds=0)
    runs = []
    for version in range(1, 16):
        names = [f"n{index}" for index in range(chance.randint(4, 12))]
        nodes = [
            node(
                name, chance.sample(names[:index], min(index, chance.randint(0, 3))), policy=policy
            )
            for index, name in enumerate(names)
        ]
        await publish(sessions, nodes, version=version)
        runs.append((await start(sessions, version=version)).run_id)

    async def finished() -> bool:
        return not await fetch_all(sessions, "SELECT 1 FROM workflow_runs WHERE state = 'RUNNING'")

    async def report(claims: Sequence[ClaimedJob]) -> None:
        for claimed in claims:
            roll = chance.random()
            if roll < 0.08:
                # The worker disappears: its lease runs out.
                await fetch_all(
                    sessions,
                    "UPDATE jobs SET lease_expires_at = now() WHERE id = :id"
                    " AND state = 'RUNNING' RETURNING id",
                    id=claimed.job_id,
                )
                continue
            with suppress(StaleAttemptError):
                await complete(sessions, claimed, Failure("x", "x") if roll < 0.25 else Success(1))

    async def work() -> None:
        while not await finished():
            await report(await claim(sessions, limit=3))

    async def maintain() -> None:
        while not await finished():
            await reconcile(sessions)
            await recover(sessions, limit=2)

    async def cancel_some() -> None:
        for run_id in runs[::5]:
            await asyncio.sleep(chance.uniform(0, 0.2))
            with suppress(WorkflowStateConflictError):
                await stop(sessions, run_id)
        [(job_id,)] = await fetch_all(
            sessions, "SELECT id FROM jobs WHERE workflow_run_id = :id LIMIT 1", id=runs[1]
        )
        with suppress(JobStateConflictError):
            await cancel(sessions, job_id)  # type: ignore[arg-type]

    async with asyncio.timeout(45):
        await asyncio.gather(
            *(work() for _ in range(4)), *(maintain() for _ in range(4)), cancel_some()
        )
    states = await run_states(sessions)
    assert len(states) == 15
    # The seed produces all three outcomes, otherwise this test would prove little.
    assert set(states) == {"SUCCEEDED", "FAILED", "CANCELLED"}
