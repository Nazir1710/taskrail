"""Timeouts, cancellation, retries and schedules with real worker and maintenance processes."""

import asyncio
import signal
from contextlib import suppress
from pathlib import Path

import pytest

from support import (
    DatabaseProxy,
    Gate,
    add_schedule,
    assert_database_invariants,
    cancel,
    fetch_all,
    process_is_running,
    service,
    submit,
    wait_for_states,
    wait_until,
)
from taskrail_core.domain.policy import ExecutionPolicy
from taskrail_core.manifest import ECHO_V1, FAIL_V1
from taskrail_core.persistence.engine import SessionFactory

SHORT_LEASE = {"TASKRAIL_LEASE_SECONDS": "1", "TASKRAIL_HEARTBEAT_SECONDS": "0.3"}
FAST_MAINTENANCE = {
    "TASKRAIL_REAPER_INTERVAL_SECONDS": "0.05",
    "TASKRAIL_SCHEDULER_INTERVAL_SECONDS": "0.05",
    "TASKRAIL_RECONCILER_INTERVAL_SECONDS": "0.05",
}
FAST_RETRY = ExecutionPolicy(
    max_attempts=3, retry_initial_delay_seconds=0.1, retry_max_delay_seconds=0.1
)
ATTEMPTS = "SELECT outcome, error_code FROM job_attempts ORDER BY attempt_no"


@pytest.fixture
def gate(tmp_path: Path) -> Gate:
    return Gate(tmp_path)


async def test_hanging_handler_is_renewed_until_its_timeout_and_then_retried(
    sessions: SessionFactory, database_url: str, gate: Gate
) -> None:
    policy = ExecutionPolicy(
        timeout_seconds=2, retry_initial_delay_seconds=0.1, retry_max_delay_seconds=0.1
    )
    await submit(sessions, ECHO_V1, gate.job_input, policy=policy)
    async with (
        service("taskrail_maintenance", database_url, **FAST_MAINTENANCE),
        service("worker_process", database_url, **SHORT_LEASE) as worker,
    ):
        await wait_until(lambda: len(gate.started) == 2)
        gate.release()
        await wait_for_states(sessions, {"SUCCEEDED": 1})
        worker.send_signal(signal.SIGTERM)
        code, output = await worker.finish()
    assert code == 0, output
    # The lease lasted for 1 s, so without renewal the first attempt would be EXPIRED.
    assert await fetch_all(sessions, ATTEMPTS) == [
        ("FAILED", "execution_timeout"),
        ("SUCCEEDED", None),
    ]
    assert await fetch_all(
        sessions,
        "SELECT finished_at - claimed_at >= interval '2 s' FROM job_attempts WHERE attempt_no = 1",
    ) == [(True,)]
    assert not any(process_is_running(pid) for pid in gate.started.values())
    await assert_database_invariants(sessions)


async def test_running_job_is_stopped_after_a_cancellation_request(
    sessions: SessionFactory, database_url: str, gate: Gate
) -> None:
    job_id = await submit(sessions, ECHO_V1, gate.job_input)
    async with service("worker_process", database_url, **SHORT_LEASE) as worker:
        await wait_until(lambda: len(gate.started) == 1)
        await cancel(sessions, job_id)
        await wait_for_states(sessions, {"CANCELLED": 1})
        [pid] = gate.started.values()
        assert not process_is_running(pid)
        # The worker lost nothing but the job: it goes on with the next one.
        gate.release()
        await submit(sessions, ECHO_V1, gate.job_input)
        await wait_for_states(sessions, {"CANCELLED": 1, "SUCCEEDED": 1})
        worker.send_signal(signal.SIGTERM)
        code, output = await worker.finish()
    assert code == 0, output
    assert await fetch_all(
        sessions, "SELECT outcome FROM job_attempts WHERE job_id = :id", id=job_id
    ) == [("CANCELLED",)]
    await assert_database_invariants(sessions)


async def test_attempt_budget_survives_worker_restarts(
    sessions: SessionFactory, database_url: str
) -> None:
    await submit(sessions, FAIL_V1, {"reason": "x"}, policy=FAST_RETRY)
    async with service("taskrail_maintenance", database_url, **FAST_MAINTENANCE):
        for _ in range(2):
            async with service(
                "worker_process", database_url, "--die-after-claim", **SHORT_LEASE
            ) as worker:
                await worker.finish()
        async with service("worker_process", database_url, **SHORT_LEASE):
            await wait_for_states(sessions, {"DEAD": 1})
    assert await fetch_all(sessions, ATTEMPTS) == [
        ("EXPIRED", None),
        ("EXPIRED", None),
        ("FAILED", "handler_crashed"),
    ]
    assert await fetch_all(
        sessions, "SELECT error_code, (SELECT count(*) FROM workers) FROM jobs"
    ) == [("handler_crashed", 3)]
    await assert_database_invariants(sessions)


@pytest.mark.parametrize("phase", ["before", "after"])
async def test_scheduler_crash_at_commit_boundary(
    sessions: SessionFactory, database_url: str, tmp_path: Path, phase: str
) -> None:
    await add_schedule(sessions, days_overdue=0)
    marker, observed = tmp_path / "paused", tmp_path / "replacement-scanned"
    jobs = "SELECT count(*) FROM jobs"
    async with service(
        "maintenance_process", database_url, "scheduler", str(marker), phase, **FAST_MAINTENANCE
    ) as first:
        await wait_until(marker.exists)
        assert await fetch_all(sessions, jobs) == [(0 if phase == "before" else 1,)]
        await first.kill()
    async with service(
        "maintenance_process",
        database_url,
        "scheduler",
        str(observed),
        "observe",
        **FAST_MAINTENANCE,
    ) as replacement:
        await wait_until(observed.exists)
        await wait_for_states(sessions, {"READY": 1})
        replacement.send_signal(signal.SIGTERM)
        code, output = await replacement.finish()
    assert code == 0, output
    assert output.count("scheduled job created") == (1 if phase == "before" else 0)
    assert await fetch_all(
        sessions, "SELECT (SELECT count(*) FROM jobs), count(*) FROM schedule_occurrences"
    ) == [(1, 1)]


async def test_maintenance_resumes_after_a_database_outage(
    sessions: SessionFactory, database_url: str
) -> None:
    async with (
        DatabaseProxy(database_url).serving() as proxy,
        service("taskrail_maintenance", proxy.url, **FAST_MAINTENANCE) as first,
        service("taskrail_maintenance", proxy.url, **FAST_MAINTENANCE) as second,
    ):
        await asyncio.gather(
            first.wait_for_log("scheduler started"), second.wait_for_log("scheduler started")
        )
        await add_schedule(sessions, days_overdue=0)
        await wait_for_states(sessions, {"READY": 1})
        proxy.cut()
        await add_schedule(sessions, days_overdue=1)
        for process in (first, second):
            await process.wait_for_log("scheduling failed, will retry")
            await process.wait_for_log("reconciliation failed, will retry")
        await wait_for_states(sessions, {"READY": 1})
        proxy.restore()
        await wait_for_states(sessions, {"READY": 3})
        outputs = []
        for process in (first, second):
            with suppress(ProcessLookupError):
                process.send_signal(signal.SIGTERM)
            code, output = await process.finish()
            assert code == 0, output
            outputs.append(output)
    assert "".join(outputs).count("scheduled job created") == 3
    assert await fetch_all(
        sessions, "SELECT count(DISTINCT (schedule_id, scheduled_for)) FROM schedule_occurrences"
    ) == [(3,)]
