"""Workflows run by real worker and maintenance processes, which are killed along the way."""

import asyncio
import signal
from pathlib import Path

import pytest
from pydantic import SecretStr
from sqlalchemy import text

from support import (
    Gate,
    assert_database_invariants,
    claim,
    fetch_all,
    process_is_running,
    service,
    wait_until,
)
from taskrail_core.domain.policy import ExecutionPolicy
from taskrail_core.manifest import FAIL_V2
from taskrail_core.persistence.engine import SessionFactory
from taskrail_maintenance.reconciler import reconcile_batch
from taskrail_maintenance.settings import MaintenanceSettings
from workflow_support import (
    DIAMOND,
    assert_workflow_invariants,
    claim_nodes,
    graph,
    node,
    node_states,
    output,
    run_input,
    run_states,
    start,
    stop,
    succeed,
    total,
)

SHORT_LEASE = {"TASKRAIL_LEASE_SECONDS": "1", "TASKRAIL_HEARTBEAT_SECONDS": "0.3"}
FAST_MAINTENANCE = {
    "TASKRAIL_REAPER_INTERVAL_SECONDS": "0.05",
    "TASKRAIL_SCHEDULER_INTERVAL_SECONDS": "0.05",
    "TASKRAIL_RECONCILER_INTERVAL_SECONDS": "0.05",
}
FAST_RETRY = ExecutionPolicy(retry_initial_delay_seconds=0.1, retry_max_delay_seconds=0.1)


async def wait_for_runs(sessions: SessionFactory, *expected: str) -> None:
    async with asyncio.timeout(20):
        while await run_states(sessions) != list(expected):
            await asyncio.sleep(0.02)


async def test_processes_run_a_workflow_with_retries_and_data(
    sessions: SessionFactory, database_url: str
) -> None:
    """The handlers of the product, two workers and two maintenance processes."""
    fast_worker = {
        "TASKRAIL_WORKER_POLL_SECONDS": "0.02",
        "TASKRAIL_WORKER_MAX_IDLE_SECONDS": "0.1",
    }
    async with (
        service("taskrail_worker", database_url, **fast_worker),
        service("taskrail_worker", database_url, **fast_worker),
        service("taskrail_maintenance", database_url, **FAST_MAINTENANCE),
        service("taskrail_maintenance", database_url, **FAST_MAINTENANCE),
    ):
        await start(
            sessions,
            [
                total("a", values=run_input("values")),
                total("b", ["a"], [output("a", "total"), 10]),
                node("c", ["a"], {"succeed_on_attempt": 2}, task=FAIL_V2, policy=FAST_RETRY),
                total("d", ["b", "c"], [output("b", "total"), output("c", "attempt_no")]),
            ],
            {"values": [1, 2]},
        )
        await wait_for_runs(sessions, "SUCCEEDED")
    assert await fetch_all(
        sessions, "SELECT node_id, attempt_count, result FROM jobs ORDER BY node_id"
    ) == [
        ("a", 1, {"total": 3, "count": 2}),
        ("b", 1, {"total": 13, "count": 2}),
        ("c", 2, {"attempt_no": 2}),
        ("d", 1, {"total": 15, "count": 2}),
    ]
    await assert_database_invariants(sessions)
    await assert_workflow_invariants(sessions)


@pytest.mark.parametrize("phase", ["before", "after"])
async def test_reconciler_crash_at_commit_boundary(
    sessions: SessionFactory, database_url: str, tmp_path: Path, phase: str
) -> None:
    await start(sessions, graph({"a": [], "b": ["a"]}))
    await succeed(sessions, (await claim_nodes(sessions)).values())
    marker, observed = tmp_path / "paused", tmp_path / "replacement-visited"
    async with service(
        "maintenance_process", database_url, "reconciler", str(marker), phase, **FAST_MAINTENANCE
    ) as first:
        await wait_until(marker.exists)
        expected = "BLOCKED" if phase == "before" else "READY"
        assert (await node_states(sessions))["b"] == expected
        await first.kill()
    async with service(
        "maintenance_process",
        database_url,
        "reconciler",
        str(observed),
        "observe",
        **FAST_MAINTENANCE,
    ) as replacement:
        await wait_until(observed.exists)
        async with asyncio.timeout(10):
            while (await node_states(sessions))["b"] != "READY":
                await asyncio.sleep(0.02)
        replacement.send_signal(signal.SIGTERM)
        code, log = await replacement.finish()
    assert code == 0, log
    assert log.count("workflow run advanced") == (1 if phase == "before" else 0)
    await assert_database_invariants(sessions)
    await assert_workflow_invariants(sessions)


async def test_run_survives_the_death_of_every_process(
    sessions: SessionFactory, database_url: str, tmp_path: Path
) -> None:
    """Both branches are running when the worker and the maintenance process are killed."""
    gates = {name: Gate(tmp_path / name) for name in DIAMOND}
    for name in gates:
        (tmp_path / name).mkdir()
    await start(
        sessions, [node(name, parents, gates[name].job_input) for name, parents in DIAMOND.items()]
    )
    async with (
        service("taskrail_maintenance", database_url, **FAST_MAINTENANCE) as maintenance,
        service("worker_process", database_url, **SHORT_LEASE) as worker,
    ):
        gates["a"].release()
        await wait_until(lambda: bool(gates["b"].started and gates["c"].started))
        await worker.kill()
        await maintenance.kill()
    assert await node_states(sessions) == {
        "a": "SUCCEEDED",
        "b": "RUNNING",
        "c": "RUNNING",
        "d": "BLOCKED",
    }
    for gate in gates.values():
        gate.release()
    async with (
        service("taskrail_maintenance", database_url, **FAST_MAINTENANCE),
        service("worker_process", database_url, **SHORT_LEASE),
    ):
        await wait_for_runs(sessions, "SUCCEEDED")
    assert await fetch_all(
        sessions, "SELECT node_id, attempt_count FROM jobs ORDER BY node_id"
    ) == [("a", 1), ("b", 2), ("c", 2), ("d", 1)]
    await assert_database_invariants(sessions)
    await assert_workflow_invariants(sessions)


async def test_cancellation_stops_the_handlers_of_a_workflow(
    sessions: SessionFactory, database_url: str, tmp_path: Path
) -> None:
    gate = Gate(tmp_path)
    run = await start(
        sessions, [node("a", (), gate.job_input), node("b", (), gate.job_input), node("c", ["a"])]
    )
    async with (
        service("taskrail_maintenance", database_url, **FAST_MAINTENANCE),
        service("worker_process", database_url, **SHORT_LEASE),
    ):
        await wait_until(lambda: len(gate.started) == 2)
        await stop(sessions, run.run_id)
        # The handlers wait for a release that never comes, so only the cancellation ends them.
        await wait_for_runs(sessions, "CANCELLED")
        assert not any(process_is_running(pid) for pid in gate.started.values())
    assert set((await node_states(sessions)).values()) == {"CANCELLED"}
    await assert_database_invariants(sessions)
    await assert_workflow_invariants(sessions)


async def test_run_that_cannot_be_processed_does_not_block_others(
    sessions: SessionFactory, database_url: str, caplog: pytest.LogCaptureFixture
) -> None:
    broken = await start(sessions, graph({"a": [], "b": ["a"]}))
    await start(sessions)
    await succeed(sessions, await claim(sessions, limit=9))
    async with sessions.begin() as session:
        # Bypass the guard, as damage by an operator or a faulty migration would.
        await session.execute(text("SET LOCAL session_replication_role = replica"))
        await session.execute(
            text(
                "UPDATE workflow_definitions SET nodes = '[1]'"
                " WHERE id = (SELECT definition_id FROM workflow_runs WHERE id = :id)"
            ),
            {"id": broken.run_id},
        )
    healthy = await start(sessions, graph({"a": [], "b": ["a"]}), version=2)
    await succeed(sessions, await claim(sessions, limit=9))
    settings = MaintenanceSettings(
        database_url=SecretStr(database_url), reconciler_interval_seconds=60
    )
    # New runs are first due after an interval.
    assert await reconcile_batch(sessions, settings) == 0
    async with sessions.begin() as session:
        await session.execute(
            text("UPDATE workflow_runs SET last_reconciled_at = now() - interval '2 minutes'")
        )
    assert await reconcile_batch(sessions, settings) == 3
    assert (await node_states(sessions, healthy.run_id))["b"] == "READY"
    assert (await node_states(sessions, broken.run_id))["b"] == "BLOCKED"
    assert caplog.text.count("workflow run cannot be reconciled") == 2
    # All of them were visited just now.
    assert await reconcile_batch(sessions, settings) == 0


async def test_locked_workflow_does_not_starve_the_next_run(
    sessions: SessionFactory, database_url: str
) -> None:
    locked = await start(sessions, graph({"a": [], "b": ["a"]}))
    healthy = await start(sessions)
    await succeed(sessions, await claim(sessions, limit=2))
    settings = MaintenanceSettings(
        database_url=SecretStr(database_url), reconciler_interval_seconds=60
    )

    async with sessions.begin() as session:
        await session.execute(
            text("UPDATE workflow_runs SET last_reconciled_at = now() - interval '2 minutes'")
        )
        await session.execute(
            text("UPDATE workflow_runs SET last_reconciled_at = '-infinity' WHERE id = :id"),
            {"id": locked.run_id},
        )
    async with sessions.begin() as session:
        await session.execute(
            text("SELECT id FROM jobs WHERE workflow_run_id = :id AND node_id = 'b' FOR UPDATE"),
            {"id": locked.run_id},
        )
        async with asyncio.timeout(5):
            assert await reconcile_batch(sessions, settings) == 2
        assert (await node_states(sessions, healthy.run_id))["b"] == "READY"
        assert (await node_states(sessions, locked.run_id))["b"] == "BLOCKED"
    async with sessions.begin() as session:
        await session.execute(
            text("UPDATE workflow_runs SET last_reconciled_at = '-infinity' WHERE id = :id"),
            {"id": locked.run_id},
        )
    assert await reconcile_batch(sessions, settings) == 1
    assert (await node_states(sessions, locked.run_id))["b"] == "READY"


async def test_reconciler_visits_across_a_full_batch_of_blocked_runs(
    sessions: SessionFactory, database_url: str
) -> None:
    eligible = await start(sessions, graph({"a": [], "b": ["a"]}))
    await succeed(sessions, (await claim_nodes(sessions)).values())
    settings = MaintenanceSettings(
        database_url=SecretStr(database_url), reconciler_interval_seconds=60
    )
    for _ in range(settings.reconciler_batch_size):
        await start(sessions)
    async with sessions.begin() as session:
        await session.execute(
            text(
                "UPDATE workflow_runs SET last_reconciled_at = CASE WHEN id = :id"
                " THEN now() - interval '2 minutes' ELSE '-infinity' END"
            ),
            {"id": eligible.run_id},
        )
    assert await reconcile_batch(sessions, settings) == settings.reconciler_batch_size
    assert (await node_states(sessions, eligible.run_id))["b"] == "BLOCKED"
    assert await reconcile_batch(sessions, settings) == 1
    assert (await node_states(sessions, eligible.run_id))["b"] == "READY"
    assert await reconcile_batch(sessions, settings) == 0
