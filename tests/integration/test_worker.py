"""The worker against real PostgreSQL, in process and as a separate OS process."""

import asyncio
import signal
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncEngine

import taskrail_worker.worker as worker_module
from process_handlers import registry as gated_registry
from support import (
    Gate,
    assert_database_invariants,
    fetch_all,
    service,
    submit,
    wait_for_states,
    wait_until,
    worker_settings,
)
from taskrail_core.manifest import ECHO_V1, FAIL_V2, SLEEP_V1, SUM_V2
from taskrail_core.persistence.engine import SessionFactory
from taskrail_worker.handlers import registry as demo_registry
from taskrail_worker.worker import Worker


@pytest.fixture
def gate(tmp_path: Path) -> Gate:
    return Gate(tmp_path)


@asynccontextmanager
async def running(worker: Worker) -> AsyncIterator[asyncio.Event]:
    stop = asyncio.Event()
    task = asyncio.create_task(worker.run(stop))
    try:
        yield stop
    finally:
        stop.set()
        await asyncio.wait_for(task, 20)


async def test_worker_runs_jobs_to_their_outcome(
    sessions: SessionFactory, database_url: str
) -> None:
    ok = await submit(sessions, SUM_V2, {"values": [1, 2, 3]})
    bad = await submit(sessions, FAIL_V2, {"permanent": True})
    async with running(Worker(sessions, demo_registry, worker_settings(database_url))):
        await wait_for_states(sessions, {"SUCCEEDED": 1, "DEAD": 1})
    rows = await fetch_all(
        sessions,
        "SELECT j.id, j.attempt_count, j.result, a.error_code, a.error_detail"
        " FROM jobs j JOIN job_attempts a ON a.job_id = j.id",
    )
    assert {row[0]: row[1:] for row in rows} == {
        ok: (1, {"total": 6.0, "count": 3}, None, None),
        bad: (1, None, "task_error", "handler reported a permanent task failure"),
    }
    await assert_database_invariants(sessions)


async def test_no_transaction_or_connection_is_held_while_a_handler_runs(
    engine: AsyncEngine, sessions: SessionFactory, database_url: str, gate: Gate
) -> None:
    from sqlalchemy import QueuePool

    from taskrail_core.persistence.engine import create_engine, create_session_factory

    settings = worker_settings(database_url, worker_concurrency=1)
    worker_engine = create_engine(settings, application_name="taskrail-observed-worker")
    pool = worker_engine.pool
    assert isinstance(pool, QueuePool)
    job_id = await submit(sessions, ECHO_V1, gate.job_input)
    try:
        worker = Worker(create_session_factory(worker_engine), gated_registry, settings)
        async with running(worker):
            await wait_until(lambda: len(gate.started) == 1)
            # The handler is blocked right now. The claim must already be visible to other
            # sessions, and the worker's connections must be idle with nothing open.
            assert await fetch_all(sessions, "SELECT id, state FROM jobs") == [(job_id, "RUNNING")]
            assert pool.checkedout() == 0
            backends = await fetch_all(
                sessions,
                "SELECT state, xact_start FROM pg_stat_activity"
                " WHERE application_name = 'taskrail-observed-worker'",
            )
            assert backends
            assert set(backends) == {("idle", None)}
            # Nor is the row locked: another session can take the lock without waiting.
            async with sessions.begin() as session:
                await session.execute(text("SELECT 1 FROM jobs FOR UPDATE NOWAIT"))
            gate.release()
    finally:
        gate.release()
        await worker_engine.dispose()
    assert await fetch_all(sessions, "SELECT state FROM jobs") == [("SUCCEEDED",)]


async def test_worker_never_claims_more_than_its_free_slots(
    sessions: SessionFactory, database_url: str, gate: Gate
) -> None:
    for _ in range(5):
        await submit(sessions, ECHO_V1, gate.job_input)
    worker = Worker(sessions, gated_registry, worker_settings(database_url, worker_concurrency=2))
    try:
        async with running(worker):
            await wait_until(lambda: len(gate.started) == 2)
            await asyncio.sleep(0.2)  # many poll intervals: an over-claim would show up
            await wait_for_states(sessions, {"RUNNING": 2, "READY": 3})
            gate.release()
            await wait_for_states(sessions, {"SUCCEEDED": 5})
    finally:
        gate.release()
    assert len(gate.started) == 5


async def test_shutdown_drains_running_jobs_and_claims_no_more(
    sessions: SessionFactory, database_url: str, gate: Gate
) -> None:
    await submit(sessions, ECHO_V1, gate.job_input)
    worker = Worker(sessions, gated_registry, worker_settings(database_url, worker_concurrency=2))
    stop = asyncio.Event()
    task = asyncio.create_task(worker.run(stop))
    await wait_until(lambda: len(gate.started) == 1)
    stop.set()
    await asyncio.sleep(0.1)
    await submit(sessions, ECHO_V1, gate.job_input)
    gate.release()
    assert await asyncio.wait_for(task, 10) == []
    await wait_for_states(sessions, {"SUCCEEDED": 1, "READY": 1})


async def test_shutdown_reports_jobs_that_outlive_the_grace_period(
    sessions: SessionFactory, database_url: str, gate: Gate
) -> None:
    job_id = await submit(sessions, ECHO_V1, gate.job_input)
    settings = worker_settings(database_url, worker_shutdown_grace_seconds=0.1)
    stop = asyncio.Event()
    task = asyncio.create_task(Worker(sessions, gated_registry, settings).run(stop))
    try:
        await wait_until(lambda: len(gate.started) == 1)
        stop.set()
        assert await asyncio.wait_for(task, 10) == [job_id]
    finally:
        gate.release()
    # The lease is still valid, so the job is not available to others yet.
    assert await fetch_all(sessions, "SELECT state FROM jobs") == [("RUNNING",)]


async def test_worker_survives_losing_its_database_connections(
    sessions: SessionFactory, database_url: str, gate: Gate
) -> None:
    from taskrail_core.persistence.engine import create_engine, create_session_factory

    settings = worker_settings(database_url)
    worker_engine = create_engine(settings, application_name="taskrail-dropped-worker")
    await submit(sessions, ECHO_V1, gate.job_input)
    try:
        worker = Worker(create_session_factory(worker_engine), gated_registry, settings)
        async with running(worker):
            await wait_until(lambda: len(gate.started) == 1)
            killed = await fetch_all(
                sessions,
                "SELECT pg_terminate_backend(pid) FROM pg_stat_activity"
                " WHERE application_name = 'taskrail-dropped-worker'",
            )
            assert killed
            gate.release()
            await submit(sessions, ECHO_V1, gate.job_input)
            await wait_for_states(sessions, {"SUCCEEDED": 2})
    finally:
        gate.release()
        await worker_engine.dispose()
    assert len(gate.started) == 2, "a completed handler must not run again"
    await assert_database_invariants(sessions)


async def test_worker_claims_nothing_while_its_heartbeats_fail(
    sessions: SessionFactory,
    database_url: str,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    async def fail(*_arguments: object, **_options: object) -> None:
        raise OperationalError("UPDATE", {}, Exception("connection lost"))

    settings = worker_settings(database_url, heartbeat_seconds=0.3)
    async with running(Worker(sessions, demo_registry, settings)):
        with monkeypatch.context() as patch:
            patch.setattr(worker_module, "renew_leases", fail)
            # The second failure: a poll that was under way at the first one has ended by then.
            await wait_until(lambda: caplog.text.count("claiming is paused") >= 2)
            await submit(sessions)
            await asyncio.sleep(0.3)  # several maximum poll intervals
            assert await fetch_all(sessions, "SELECT state FROM jobs") == [("READY",)]
        await wait_for_states(sessions, {"SUCCEEDED": 1})


async def test_worker_process_runs_jobs_and_exits_cleanly_on_sigterm(
    sessions: SessionFactory, database_url: str
) -> None:
    await submit(sessions, task_input={"message": "hunter2"})
    async with service("taskrail_worker", database_url) as process:
        await wait_for_states(sessions, {"SUCCEEDED": 1})
        process.send_signal(signal.SIGTERM)
        code, output = await process.finish()
    assert code == 0, output
    assert "hunter2" not in output
    assert await fetch_all(sessions, "SELECT shutdown_at IS NOT NULL FROM workers") == [(True,)]


async def test_worker_process_exits_nonzero_when_it_abandons_a_job(
    sessions: SessionFactory, database_url: str
) -> None:
    await submit(sessions, SLEEP_V1, {"seconds": 60})
    grace = {"TASKRAIL_WORKER_SHUTDOWN_GRACE_SECONDS": "0.1"}
    async with service("taskrail_worker", database_url, **grace) as process:
        await wait_for_states(sessions, {"RUNNING": 1})
        process.send_signal(signal.SIGTERM)
        code, output = await process.finish()
    assert code == 1, output
    assert "job stays RUNNING" in output


@pytest.mark.parametrize("module", ["taskrail_worker", "taskrail_maintenance"])
async def test_service_refuses_an_unmigrated_database(empty_database_url: str, module: str) -> None:
    async with service(module, empty_database_url) as process:
        code, output = await process.finish()
    assert code == 1
    assert "schema revision is None" in output


async def test_worker_process_refuses_an_unreachable_database() -> None:
    url = "postgresql+psycopg://user:hunter2@127.0.0.1:1/none"
    async with service("taskrail_worker", url) as process:
        code, output = await process.finish()
    assert code == 1
    assert "cannot reach the database" in output
    assert "hunter2" not in output


def test_worker_process_requires_an_explicit_database(monkeypatch: pytest.MonkeyPatch) -> None:
    import subprocess

    monkeypatch.delenv("TASKRAIL_DATABASE_URL", raising=False)
    result = subprocess.run(
        [sys.executable, "-m", "taskrail_worker"], capture_output=True, text=True, timeout=30
    )
    assert result.returncode != 0
    assert "database_url" in result.stderr
