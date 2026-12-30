"""Faults injected into real worker and maintenance processes."""

import asyncio
import signal
from pathlib import Path

import pytest
from sqlalchemy import QueuePool, text

from process_handlers import registry
from support import (
    DatabaseProxy,
    Gate,
    assert_database_invariants,
    claim,
    expire_leases,
    fetch_all,
    process_is_running,
    service,
    submit,
    wait_for_states,
    wait_until,
    worker_settings,
)
from taskrail_core.manifest import ECHO_V1
from taskrail_core.persistence.engine import (
    SessionFactory,
    bounded_transaction,
    create_engine,
    create_session_factory,
)
from taskrail_worker.worker import Worker

SHORT_LEASE = {"TASKRAIL_LEASE_SECONDS": "1", "TASKRAIL_HEARTBEAT_SECONDS": "0.3"}
FAST_REAPER = {"TASKRAIL_REAPER_INTERVAL_SECONDS": "0.05"}
ATTEMPTS = "SELECT attempt_no, lease_epoch, outcome FROM job_attempts ORDER BY attempt_no"


@pytest.fixture
def gate(tmp_path: Path) -> Gate:
    return Gate(tmp_path)


async def assert_second_attempt_succeeded(sessions: SessionFactory) -> None:
    assert await fetch_all(sessions, ATTEMPTS) == [(1, 1, "EXPIRED"), (2, 2, "SUCCEEDED")]
    assert await fetch_all(sessions, "SELECT result FROM jobs") == [({"attempt_no": 2},)]
    # Each process registered its own incarnation, and each attempt names a different one.
    assert await fetch_all(
        sessions,
        "SELECT count(DISTINCT worker_id) FROM job_attempts"
        " JOIN workers ON incarnation_id = worker_id",
    ) == [(2,)]
    await assert_database_invariants(sessions)


async def test_job_survives_a_worker_killed_right_after_claiming(
    sessions: SessionFactory, database_url: str, gate: Gate
) -> None:
    job_id = await submit(sessions, ECHO_V1, gate.job_input)
    async with service("worker_process", database_url, "--die-after-claim") as doomed:
        code, output = await doomed.finish()
    assert code == -signal.SIGKILL, output
    assert await fetch_all(sessions, "SELECT state FROM jobs") == [("RUNNING",)]

    # The dead worker cannot renew. Advance only its lease so a slow handler startup
    # in the replacement does not consume another short lease.
    await expire_leases(sessions)
    gate.release()
    async with (
        service("taskrail_maintenance", database_url, **FAST_REAPER),
        service("worker_process", database_url),
    ):
        await wait_for_states(sessions, {"SUCCEEDED": 1})
    assert set(gate.started) == {(job_id, 2)}, "the first attempt never reached its handler"
    await assert_second_attempt_succeeded(sessions)


async def test_job_recovers_when_worker_never_reads_the_claim_commit(
    sessions: SessionFactory, database_url: str, gate: Gate
) -> None:
    job_id = await submit(sessions, ECHO_V1, gate.job_input)
    async with sessions.begin() as session:
        await session.execute(
            text("""
            CREATE FUNCTION test_hold_claim_commit() RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN
                PERFORM pg_advisory_xact_lock(872005);
                RETURN NULL;
            END
            $$
        """)
        )
        await session.execute(
            text("""
            CREATE CONSTRAINT TRIGGER test_hold_claim_commit
            AFTER UPDATE ON jobs DEFERRABLE INITIALLY DEFERRED FOR EACH ROW
            WHEN (OLD.state = 'READY' AND NEW.state = 'RUNNING')
            EXECUTE FUNCTION test_hold_claim_commit()
        """)
        )
    try:
        async with sessions.begin() as holder:
            await holder.execute(text("SELECT pg_advisory_xact_lock(872005)"))
            blocker = await holder.scalar(text("SELECT pg_backend_pid()"))
            async with service(
                "worker_process",
                database_url,
                TASKRAIL_LEASE_SECONDS="4",
                TASKRAIL_HEARTBEAT_SECONDS="0.3",
            ) as worker:
                waiting = """
                    SELECT 1 FROM pg_stat_activity WHERE application_name = 'taskrail-worker'
                    AND query = 'COMMIT' AND :blocker = ANY(pg_blocking_pids(pid))
                """
                async with asyncio.timeout(10):
                    while not await fetch_all(sessions, waiting, blocker=blocker):
                        await asyncio.sleep(0.01)
                worker.send_signal(signal.SIGSTOP)
                status = Path(f"/proc/{worker.pid}/stat")
                await wait_until(lambda: status.read_text().rpartition(")")[2].split()[0] == "T")
                await holder.commit()
                await wait_for_states(sessions, {"RUNNING": 1})
                assert gate.started == {}
                await worker.kill()
    finally:
        async with sessions.begin() as session:
            await session.execute(text("DROP TRIGGER test_hold_claim_commit ON jobs"))
            await session.execute(text("DROP FUNCTION test_hold_claim_commit()"))

    await expire_leases(sessions)
    gate.release()
    async with (
        service("taskrail_maintenance", database_url, **FAST_REAPER),
        service("worker_process", database_url, **SHORT_LEASE),
    ):
        await wait_for_states(sessions, {"SUCCEEDED": 1})
    assert set(gate.started) == {(job_id, 2)}
    await assert_second_attempt_succeeded(sessions)


async def test_job_survives_a_worker_killed_while_its_handler_runs(
    sessions: SessionFactory, database_url: str, gate: Gate, tmp_path: Path
) -> None:
    job_id = await submit(sessions, ECHO_V1, gate.job_input)
    async with service("worker_process", database_url) as doomed:
        await wait_until(lambda: (job_id, 1) in gate.started)
        assert (tmp_path / "effects").read_text().splitlines() == [str(job_id)]
        assert await fetch_all(sessions, "SELECT state, result FROM jobs") == [("RUNNING", None)]
        await doomed.kill()
    # The handler must not outlive its worker as an orphan.
    orphan = gate.started[job_id, 1]
    await wait_until(lambda: not process_is_running(orphan))

    await expire_leases(sessions)
    async with (
        service("taskrail_maintenance", database_url, **FAST_REAPER) as reaper,
        service("worker_process", database_url),
    ):
        await wait_until(lambda: (job_id, 2) in gate.started)
        gate.release()
        await wait_for_states(sessions, {"SUCCEEDED": 1})
        reaper.send_signal(signal.SIGTERM)
        code, output = await reaper.finish()
    assert code == 0
    assert "expired lease recovered" in output
    assert str(gate.job_input) not in output
    assert (tmp_path / "effects").read_text().splitlines() == [str(job_id), str(job_id)]
    await assert_second_attempt_succeeded(sessions)


async def test_heartbeats_protect_a_handler_that_outlives_its_first_lease(
    sessions: SessionFactory, database_url: str, gate: Gate
) -> None:
    await submit(sessions, ECHO_V1, gate.job_input)
    async with (
        service("taskrail_maintenance", database_url, **FAST_REAPER),
        service("worker_process", database_url, **SHORT_LEASE),
    ):
        await wait_until(lambda: len(gate.started) == 1)
        async with asyncio.timeout(20):
            outlived = (
                "SELECT 1 FROM job_attempts WHERE clock_timestamp() > claimed_at + interval '3 s'"
            )
            while not await fetch_all(sessions, outlived):
                await asyncio.sleep(0.05)
        gate.release()
        await wait_for_states(sessions, {"SUCCEEDED": 1})
    assert await fetch_all(sessions, ATTEMPTS) == [(1, 1, "SUCCEEDED")]


async def test_paused_worker_cannot_overwrite_its_successor(
    sessions: SessionFactory, database_url: str, gate: Gate
) -> None:
    job_id = await submit(sessions, ECHO_V1, gate.job_input)
    async with (
        service("taskrail_maintenance", database_url, **FAST_REAPER),
        service("worker_process", database_url, **SHORT_LEASE) as paused,
    ):
        await wait_until(lambda: (job_id, 1) in gate.started)
        paused.send_signal(signal.SIGSTOP)
        async with service("worker_process", database_url, **SHORT_LEASE):
            await wait_until(lambda: (job_id, 2) in gate.started)
            # Both attempts are executing now; this overlap is why effects are not exactly-once.
            assert process_is_running(gate.started[job_id, 1])
            gate.release()
            await wait_for_states(sessions, {"SUCCEEDED": 1})
            paused.send_signal(signal.SIGCONT)
            paused.send_signal(signal.SIGTERM)
            code, output = await paused.finish()
    assert code == 0, output
    assert '"outcome": "succeeded"' not in output
    await assert_second_attempt_succeeded(sessions)


async def test_jobs_wait_for_a_maintenance_process_that_is_down(
    sessions: SessionFactory, database_url: str, gate: Gate
) -> None:
    gate.release()
    await submit(sessions, ECHO_V1, gate.job_input)
    async with service("worker_process", database_url, "--die-after-claim", **SHORT_LEASE) as dead:
        await dead.finish()
    async with service("taskrail_maintenance", database_url, **FAST_REAPER) as first:
        await first.kill()
    async with service("worker_process", database_url, **SHORT_LEASE):
        async with asyncio.timeout(10):
            while not await fetch_all(
                sessions, "SELECT 1 FROM jobs WHERE lease_expires_at < now() - interval '0.3 s'"
            ):
                await asyncio.sleep(0.05)
        assert await fetch_all(sessions, "SELECT state FROM jobs") == [("RUNNING",)]
        async with service("taskrail_maintenance", database_url, **FAST_REAPER):
            await wait_for_states(sessions, {"SUCCEEDED": 1})
    await assert_second_attempt_succeeded(sessions)


@pytest.mark.parametrize("phase", ["before", "after"])
async def test_reaper_crash_at_commit_boundary(
    sessions: SessionFactory, database_url: str, tmp_path: Path, phase: str
) -> None:
    await submit(sessions)
    await claim(sessions)
    await expire_leases(sessions)
    marker = tmp_path / "reaper-paused"
    async with service(
        "maintenance_process", database_url, "reaper", str(marker), phase, **FAST_REAPER
    ) as first:
        await wait_until(marker.exists)
        if phase == "before":
            assert await fetch_all(sessions, "SELECT state FROM jobs") == [("RUNNING",)]
            assert await fetch_all(sessions, ATTEMPTS) == [(1, 1, None)]
        else:
            assert await fetch_all(sessions, "SELECT state FROM jobs") == [("READY",)]
            assert await fetch_all(sessions, ATTEMPTS) == [(1, 1, "EXPIRED")]
        await first.kill()
        code, _ = await first.finish()
        assert code == -signal.SIGKILL

    observed = tmp_path / "replacement-scanned"
    async with service(
        "maintenance_process", database_url, "reaper", str(observed), "observe", **FAST_REAPER
    ) as replacement:
        await wait_until(observed.exists)
        await wait_for_states(sessions, {"READY": 1})
        replacement.send_signal(signal.SIGTERM)
        code, output = await replacement.finish()
        assert code == 0, output
    assert await fetch_all(sessions, ATTEMPTS) == [(1, 1, "EXPIRED")]
    assert await fetch_all(
        sessions, "SELECT event_type FROM execution_events ORDER BY entity_sequence"
    ) == [("job.submitted",), ("job.claimed",), ("job.requeued",)]
    assert output.count("expired lease recovered") == (1 if phase == "before" else 0)
    await assert_database_invariants(sessions)


async def test_claim_can_take_longer_than_the_heartbeat_interval(
    sessions: SessionFactory, database_url: str, gate: Gate
) -> None:
    job_id = await submit(sessions, ECHO_V1, gate.job_input)
    async with sessions.begin() as holder:
        # SHARE lets the locking SELECT through but blocks the later UPDATE.
        await holder.execute(text("LOCK TABLE jobs IN SHARE MODE"))
        blocker = await holder.scalar(text("SELECT pg_backend_pid()"))
        async with service(
            "worker_process",
            database_url,
            TASKRAIL_LEASE_SECONDS="8",
            TASKRAIL_HEARTBEAT_SECONDS="0.2",
        ) as worker:
            waiting = """
                SELECT 1 FROM pg_stat_activity
                WHERE :blocker = ANY(pg_blocking_pids(pid))
                  AND application_name = 'taskrail-worker' AND query LIKE '%UPDATE jobs%'
                  AND clock_timestamp() - query_start > interval '0.5 seconds'
            """
            async with asyncio.timeout(6):
                while not await fetch_all(sessions, waiting, blocker=blocker):
                    await asyncio.sleep(0.01)
            assert gate.started == {}
            await holder.commit()
            await wait_until(lambda: (job_id, 1) in gate.started)
            gate.release()
            await wait_for_states(sessions, {"SUCCEEDED": 1})
            worker.send_signal(signal.SIGTERM)
            code, output = await worker.finish()
            assert code == 0, output
            assert "claim failed" not in output
    assert await fetch_all(sessions, ATTEMPTS) == [(1, 1, "SUCCEEDED")]
    await assert_database_invariants(sessions)


@pytest.mark.parametrize("fault", ["cut", "freeze"])
async def test_worker_stops_a_handler_it_can_no_longer_prove_to_own(
    sessions: SessionFactory,
    database_url: str,
    gate: Gate,
    fault: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    job_id = await submit(sessions, ECHO_V1, gate.job_input)
    async with (
        DatabaseProxy(database_url).serving() as proxy,
        service("taskrail_maintenance", database_url, **FAST_REAPER),
    ):
        settings = worker_settings(proxy.url, lease_seconds=2, heartbeat_seconds=0.3)
        engine = create_engine(settings, application_name="taskrail-partitioned-worker")
        stop = asyncio.Event()
        run = asyncio.create_task(
            Worker(create_session_factory(engine), registry, settings).run(stop)
        )
        try:
            await wait_until(lambda: (job_id, 1) in gate.started)
            proxy.cut() if fault == "cut" else proxy.freeze()
            handler = gate.started[job_id, 1]
            await wait_until(lambda: not process_is_running(handler))
            assert "lease could not be renewed in time" in caplog.text
            assert "completion" not in caplog.text, "a killed handler has nothing to report"

            gate.release()
            await wait_for_states(sessions, {"READY": 1})
            proxy.restore()
            await wait_for_states(sessions, {"SUCCEEDED": 1})
        finally:
            proxy.restore()
            stop.set()
            await asyncio.wait_for(run, 20)
            await engine.dispose()
    # A claim that was frozen on its way can use up one more attempt: the worker counts the
    # lease from the moment it sent the claim, so it may have to give the job up at once.
    first, *_, last = await fetch_all(sessions, ATTEMPTS)
    assert first == (1, 1, "EXPIRED")
    assert last[2] == "SUCCEEDED"
    await assert_database_invariants(sessions)


async def test_short_outage_neither_repeats_nor_loses_a_job(
    sessions: SessionFactory, database_url: str, gate: Gate, caplog: pytest.LogCaptureFixture
) -> None:
    await submit(sessions, ECHO_V1, gate.job_input)
    async with DatabaseProxy(database_url).serving() as proxy:
        settings = worker_settings(proxy.url, heartbeat_seconds=0.2)
        engine = create_engine(settings, application_name="taskrail-partitioned-worker")
        stop = asyncio.Event()
        run = asyncio.create_task(
            Worker(create_session_factory(engine), registry, settings).run(stop)
        )
        try:
            await wait_until(lambda: len(gate.started) == 1)
            proxy.cut()
            await wait_until(lambda: "claiming is paused" in caplog.text)
            gate.release()
            await wait_until(lambda: "completion failed, will retry" in caplog.text)
            await submit(sessions, ECHO_V1, gate.job_input)
            proxy.restore()
            await wait_for_states(sessions, {"SUCCEEDED": 2})
        finally:
            proxy.restore()
            stop.set()
            await asyncio.wait_for(run, 20)
            await engine.dispose()
    assert await fetch_all(sessions, "SELECT count(*), max(attempt_no) FROM job_attempts") == [
        (2, 1)
    ]
    await assert_database_invariants(sessions)


async def test_shutdown_is_bounded_while_a_claim_hangs(
    sessions: SessionFactory, database_url: str, gate: Gate
) -> None:
    job_id = await submit(sessions, ECHO_V1, gate.job_input)
    async with DatabaseProxy(database_url).serving() as proxy:
        # Polls are far more frequent than heartbeats, so a claim is what hangs first.
        settings = worker_settings(
            proxy.url, lease_seconds=2, heartbeat_seconds=1, worker_shutdown_grace_seconds=0
        )
        engine = create_engine(settings, application_name="taskrail-partitioned-worker")
        stop = asyncio.Event()
        run = asyncio.create_task(
            Worker(create_session_factory(engine), registry, settings).run(stop)
        )
        try:
            await wait_until(lambda: (job_id, 1) in gate.started)
            proxy.freeze()
            await wait_until(lambda: proxy.holding_data)
            stop.set()
            done, _ = await asyncio.wait([run], timeout=30)
            assert done, "the worker is still waiting for the database"
            assert not process_is_running(gate.started[job_id, 1])
        finally:
            proxy.restore()
            await asyncio.wait_for(run, 20)
            await engine.dispose()


async def test_transaction_deadline_applies_to_a_frozen_commit(
    sessions: SessionFactory, database_url: str
) -> None:
    job_id = await submit(sessions)
    async with DatabaseProxy(database_url).serving() as proxy:
        engine = create_engine(
            worker_settings(proxy.url), application_name="taskrail-frozen-commit"
        )
        pooled = engine.pool
        assert isinstance(pooled, QueuePool)

        async def change() -> None:
            async with bounded_transaction(create_session_factory(engine), seconds=1) as session:
                await session.execute(
                    text("UPDATE jobs SET priority = 1 WHERE id = :id"), {"id": job_id}
                )
                proxy.freeze()

        transaction = asyncio.create_task(change())
        try:
            await wait_until(lambda: proxy.holding_data)
            done, _ = await asyncio.wait([transaction], timeout=13)
            assert done, (
                "an unresponsive COMMIT outlived the transaction deadline and driver cleanup"
            )
            with pytest.raises(TimeoutError):
                await transaction
            assert pooled.checkedout() == 0
        finally:
            proxy.cut()
            proxy.restore()
            await asyncio.gather(transaction, return_exceptions=True)
            await engine.dispose()
    assert await fetch_all(sessions, "SELECT priority FROM jobs") == [(0,)]


async def test_worker_exits_when_a_handler_launch_does_not_unblock(
    sessions: SessionFactory, database_url: str, gate: Gate, tmp_path: Path
) -> None:
    await submit(sessions, ECHO_V1, gate.job_input)
    marker = tmp_path / "launch-stalled"
    async with service(
        "worker_process",
        database_url,
        "--stall-launch",
        str(marker),
        TASKRAIL_WORKER_SHUTDOWN_GRACE_SECONDS="0",
    ) as worker:
        await wait_until(marker.exists)
        worker.send_signal(signal.SIGTERM)
        code, output = await worker.finish()
    assert code == 1, output
    assert "handler supervision did not stop" in output
    assert gate.started == {}
    assert await fetch_all(sessions, "SELECT state FROM jobs") == [("RUNNING",)]
    await assert_database_invariants(sessions)
