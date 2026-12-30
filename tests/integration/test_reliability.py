"""Retries, delays, cancellation and dead letters against real PostgreSQL."""

from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from sqlalchemy import text

from support import (
    LEASE,
    assert_database_invariants,
    cancel,
    claim,
    complete,
    expire_leases,
    fetch_all,
    recover,
    submit,
)
from taskrail_core.domain.errors import (
    IdempotencyConflictError,
    JobStateConflictError,
    StaleAttemptError,
)
from taskrail_core.domain.jobs import Cancelled, Failure, JobState, Success
from taskrail_core.domain.policy import DEFAULT_POLICY, ExecutionPolicy
from taskrail_core.domain.submission import JobSubmission
from taskrail_core.manifest import ECHO_V1, MANIFEST, SUM_V1
from taskrail_core.persistence import queries
from taskrail_core.persistence.completions import RecordedCompletion
from taskrail_core.persistence.engine import SessionFactory
from taskrail_core.persistence.leases import renew_leases
from taskrail_core.persistence.submissions import (
    IdempotencyScope,
    SubmittedJob,
    redrive_job,
    submit_job,
)

FAILURE = Failure("handler_error", "RuntimeError")
PERMANENT = Failure("task_error", "no", retryable=False)
SLOW_RETRY = ExecutionPolicy(retry_initial_delay_seconds=100, retry_max_delay_seconds=150)
LAST_EVENT = (
    "SELECT event_type, metadata FROM execution_events ORDER BY entity_sequence DESC LIMIT 1"
)
DELAY = "SELECT extract(epoch FROM available_at - updated_at)::float FROM jobs"


async def redrive(
    sessions: SessionFactory, job_id: UUID, *, key: str | None = None
) -> SubmittedJob | None:
    scope = IdempotencyScope("local", key) if key else None
    async with sessions.begin() as session:
        return await redrive_job(session, MANIFEST, job_id, idempotency=scope)


async def dead_job(sessions: SessionFactory, policy: ExecutionPolicy = DEFAULT_POLICY) -> UUID:
    job_id = await submit(sessions, policy=policy)
    [claimed] = await claim(sessions)
    await complete(sessions, claimed, PERMANENT)
    return job_id


# --- retries ------------------------------------------------------------------------------


async def test_retryable_failure_waits_for_its_backoff(sessions: SessionFactory) -> None:
    await submit(sessions, policy=SLOW_RETRY)
    delays = []
    for attempt_no in (1, 2):
        [claimed] = await claim(sessions)
        recorded = await complete(sessions, claimed, FAILURE, draw=lambda: 0.5)
        assert recorded.state is JobState.READY
        [(delay,)] = await fetch_all(sessions, DELAY)
        delays.append(delay)
        # The database, not the worker that failed, decides when the retry is due.
        assert await claim(sessions) == []
        assert await fetch_all(sessions, LAST_EVENT) == [
            (
                "job.requeued",
                {
                    "attempt_no": attempt_no,
                    "error_code": "handler_error",
                    "reason": "attempt_failed",
                    "retry_delay_seconds": recorded.retry_delay_seconds,
                },
            )
        ]
        await fetch_all(sessions, "UPDATE jobs SET available_at = now() RETURNING id")
    # Half of 100 s, then half of the cap, because 200 s exceeds it.
    assert delays == [pytest.approx(50, abs=0.1), pytest.approx(75, abs=0.1)]
    assert await fetch_all(
        sessions, "SELECT attempt_no, outcome, error_code FROM job_attempts ORDER BY attempt_no"
    ) == [(1, "FAILED", "handler_error"), (2, "FAILED", "handler_error")]
    await assert_database_invariants(sessions)


async def test_lost_lease_uses_the_same_backoff(sessions: SessionFactory) -> None:
    await submit(sessions, policy=SLOW_RETRY)
    await claim(sessions)
    await expire_leases(sessions)
    [recovered] = await recover(sessions, draw=lambda: 1.0)
    assert recovered.retry_delay_seconds == 100
    assert await fetch_all(sessions, DELAY) == [(pytest.approx(100, abs=0.1),)]
    assert await claim(sessions) == []


async def test_permanent_failure_is_not_retried(sessions: SessionFactory) -> None:
    await dead_job(sessions)
    assert await fetch_all(sessions, "SELECT state, attempt_count, max_attempts FROM jobs") == [
        ("DEAD", 1, 5)
    ]
    assert await fetch_all(sessions, LAST_EVENT) == [
        ("job.dead", {"attempt_no": 1, "error_code": "task_error", "reason": "permanent_failure"})
    ]


async def test_failures_and_lost_leases_share_one_attempt_budget(sessions: SessionFactory) -> None:
    await submit(sessions, policy=ExecutionPolicy(max_attempts=3))
    [first] = await claim(sessions)
    await complete(sessions, first, FAILURE)
    await claim(sessions)
    await expire_leases(sessions)
    await recover(sessions)
    [third] = await claim(sessions)
    timeout = Failure("execution_timeout", "too slow")
    assert await complete(sessions, third, timeout) == RecordedCompletion(JobState.DEAD)
    assert await claim(sessions) == []
    assert await fetch_all(sessions, "SELECT state, error_code, attempt_count FROM jobs") == [
        ("DEAD", "execution_timeout", 3)
    ]
    assert await fetch_all(sessions, LAST_EVENT) == [
        (
            "job.dead",
            {"attempt_no": 3, "error_code": "execution_timeout", "reason": "attempts_exhausted"},
        )
    ]
    await assert_database_invariants(sessions)


@pytest.mark.parametrize("late", [Success("late"), Cancelled()])
async def test_timed_out_attempt_cannot_report_again(
    sessions: SessionFactory, late: Success | Cancelled
) -> None:
    await submit(sessions)
    [claimed] = await claim(sessions)
    timeout = Failure("execution_timeout", "too slow")
    await complete(sessions, claimed, timeout)
    assert (await complete(sessions, claimed, timeout)).replayed
    with pytest.raises(StaleAttemptError):
        await complete(sessions, claimed, late)
    assert await fetch_all(sessions, "SELECT state, result FROM jobs") == [("READY", None)]
    await assert_database_invariants(sessions)


# --- delays -------------------------------------------------------------------------------


async def test_delayed_job_becomes_due_by_the_database_clock(sessions: SessionFactory) -> None:
    run_at = datetime.now(UTC) + timedelta(hours=1)
    job_id = await submit(sessions, run_at=run_at)
    now_id = await submit(sessions)
    assert await fetch_all(sessions, "SELECT available_at FROM jobs WHERE id = :id", id=job_id) == [
        (run_at,)
    ]
    assert [job.job_id for job in await claim(sessions, limit=5)] == [now_id]
    await fetch_all(
        sessions, "UPDATE jobs SET available_at = now() WHERE id = :id RETURNING id", id=job_id
    )
    assert [job.job_id for job in await claim(sessions, limit=5)] == [job_id]


async def test_past_run_at_does_not_jump_the_queue(sessions: SessionFactory) -> None:
    async with sessions.begin() as earlier_transaction:
        await earlier_transaction.execute(text("SELECT transaction_timestamp()"))
        waiting = await submit(sessions)
        late_submission = JobSubmission(
            ECHO_V1, "default", {"message": "later"}, run_at=datetime(2000, 1, 1, tzinfo=UTC)
        )
        backdated = (await submit_job(earlier_transaction, late_submission)).job.id
    assert [job.job_id for job in await claim(sessions, limit=2)] == [waiting, backdated]


async def test_claim_carries_the_policy_of_the_job(sessions: SessionFactory) -> None:
    low = await submit(sessions, policy=ExecutionPolicy(priority=-5))
    high = await submit(sessions, policy=ExecutionPolicy(priority=5, timeout_seconds=7))
    claims = await claim(sessions, limit=2)
    assert [(job.job_id, job.timeout_seconds) for job in claims] == [(high, 7), (low, 60)]


# --- cancellation -------------------------------------------------------------------------


@pytest.mark.parametrize("situation", ["queued", "delayed", "waiting for a retry"])
async def test_job_that_is_not_running_is_cancelled_at_once(
    sessions: SessionFactory, situation: str
) -> None:
    delayed = situation == "delayed"
    job_id = await submit(sessions, run_at=datetime(2100, 1, 1, tzinfo=UTC) if delayed else None)
    if situation == "waiting for a retry":
        [claimed] = await claim(sessions)
        await complete(sessions, claimed, FAILURE, draw=lambda: 1.0)
    for _ in range(2):  # repeating the request changes nothing
        job = await cancel(sessions, job_id)
        assert job is not None
        assert job.state == JobState.CANCELLED
    assert await claim(sessions) == []
    assert await fetch_all(sessions, LAST_EVENT) == [("job.cancelled", {})]
    await assert_database_invariants(sessions)


async def test_running_job_keeps_its_lease_until_its_worker_confirms(
    sessions: SessionFactory,
) -> None:
    job_id = await submit(sessions)
    [claimed] = await claim(sessions)
    for _ in range(2):
        job = await cancel(sessions, job_id)
        assert job is not None
        assert (job.state, job.lease_owner) == (JobState.RUNNING, claimed.worker_id)
    async with sessions.begin() as session:
        renewal = await renew_leases(
            session, worker_id=claimed.worker_id, leases=[claimed.lease], lease_duration=LEASE
        )
    assert renewal.renewed == renewal.cancel_requested == {claimed.lease}

    assert await complete(sessions, claimed, Cancelled()) == RecordedCompletion(JobState.CANCELLED)
    assert (await complete(sessions, claimed, Cancelled())).replayed
    with pytest.raises(StaleAttemptError):
        await complete(sessions, claimed, Success("late"))
    assert await fetch_all(sessions, "SELECT event_type FROM execution_events ORDER BY 1") == [
        ("job.cancel_requested",),
        ("job.cancelled",),
        ("job.claimed",),
        ("job.submitted",),
    ]
    await assert_database_invariants(sessions)


@pytest.mark.parametrize(
    ("completion", "outcome"), [(Success("done"), "SUCCEEDED"), (FAILURE, "FAILED")]
)
async def test_requested_cancellation_overrides_the_report_but_not_the_attempt(
    sessions: SessionFactory, completion: Success | Failure, outcome: str
) -> None:
    job_id = await submit(sessions)
    [claimed] = await claim(sessions)
    await cancel(sessions, job_id)
    assert (await complete(sessions, claimed, completion)).state is JobState.CANCELLED
    assert await fetch_all(
        sessions,
        "SELECT j.state, j.result, j.error_code, a.outcome"
        " FROM jobs j JOIN job_attempts a ON a.job_id = j.id",
    ) == [("CANCELLED", None, None, outcome)]
    await assert_database_invariants(sessions)


async def test_reaper_finishes_the_cancellation_of_a_lost_worker(sessions: SessionFactory) -> None:
    job_id = await submit(sessions)
    [claimed] = await claim(sessions)
    await cancel(sessions, job_id)
    await expire_leases(sessions)
    with pytest.raises(StaleAttemptError):
        await complete(sessions, claimed, Cancelled())
    [recovered] = await recover(sessions)
    assert (recovered.job_id, recovered.state) == (job_id, JobState.CANCELLED)
    assert await fetch_all(
        sessions, "SELECT j.state, a.outcome FROM jobs j JOIN job_attempts a ON a.job_id = j.id"
    ) == [("CANCELLED", "EXPIRED")]
    with pytest.raises(StaleAttemptError):
        await complete(sessions, claimed, Success("late"))
    await assert_database_invariants(sessions)


async def test_finished_job_cannot_be_cancelled(sessions: SessionFactory) -> None:
    job_id = await dead_job(sessions)
    before = await fetch_all(sessions, "SELECT * FROM jobs")
    with pytest.raises(JobStateConflictError):
        await cancel(sessions, job_id)
    assert await fetch_all(sessions, "SELECT * FROM jobs") == before
    assert await cancel(sessions, uuid4()) is None


# --- dead letters and redrive -------------------------------------------------------------


async def test_redrive_creates_a_linked_job_and_leaves_the_original_alone(
    sessions: SessionFactory,
) -> None:
    policy = ExecutionPolicy(priority=7, max_attempts=2, timeout_seconds=9)
    original_id = await dead_job(sessions, policy=policy)
    tables = ("jobs", "job_attempts", "execution_events")
    before = [await fetch_all(sessions, f"SELECT * FROM {name}") for name in tables]  # noqa: S608

    redriven = await redrive(sessions, original_id)
    assert redriven is not None
    job = redriven.job
    assert job.id != original_id
    assert (job.original_job_id, job.state, job.attempt_count) == (original_id, "READY", 0)
    assert (job.input, job.policy) == ({"message": "hi"}, policy)
    after = [await fetch_all(sessions, f"SELECT * FROM {name}") for name in tables]  # noqa: S608
    for rows_before, rows_after in zip(before, after, strict=True):
        assert set(map(repr, rows_before)) <= set(map(repr, rows_after))

    # The budget is independent, and a redriven job can itself fail and be redriven.
    for expected in (JobState.READY, JobState.DEAD):
        [claimed] = await claim(sessions)
        assert (await complete(sessions, claimed, FAILURE)).state is expected
    again = await redrive(sessions, job.id)
    assert again is not None
    assert again.job.original_job_id == job.id
    await assert_database_invariants(sessions)


async def test_redrive_is_idempotent_per_key(sessions: SessionFactory) -> None:
    first_id, second_id = await dead_job(sessions), await dead_job(sessions)
    first, repeated = [await redrive(sessions, first_id, key="k") for _ in range(2)]
    assert first is not None
    assert repeated is not None
    assert (first.replayed, repeated.replayed) == (False, True)
    assert first.job.id == repeated.job.id
    with pytest.raises(IdempotencyConflictError):
        await redrive(sessions, second_id, key="k")
    assert await fetch_all(
        sessions, "SELECT count(*) FROM jobs WHERE original_job_id IS NOT NULL"
    ) == [(1,)]


async def test_only_dead_jobs_can_be_redriven(sessions: SessionFactory) -> None:
    cancelled = await submit(sessions)
    await cancel(sessions, cancelled)
    ready = await submit(sessions)
    for job_id in (cancelled, ready):
        with pytest.raises(JobStateConflictError):
            await redrive(sessions, job_id, key="k")
    assert await redrive(sessions, uuid4()) is None
    # The refused requests did not use up the key.
    assert await fetch_all(sessions, "SELECT 1 FROM idempotency_keys") == []


async def test_dead_letters_show_the_last_failure(sessions: SessionFactory) -> None:
    dead = await dead_job(sessions)
    await submit(sessions, SUM_V1, {"a": 1, "b": 2}, policy=ExecutionPolicy(max_attempts=1))
    [claimed] = await claim(sessions)
    await complete(sessions, claimed, FAILURE)
    await submit(sessions)

    async def listed(**filters: str) -> list[tuple[UUID, str | None]]:
        async with sessions() as session:
            rows = await queries.list_dead_letters(session, limit=10, **filters)  # type: ignore[arg-type]
        return [(job.id, attempt.error_detail if attempt else None) for job, attempt in rows]

    everything = [(claimed.job_id, "RuntimeError"), (dead, "no")]
    assert await listed() == everything
    assert await listed(error_code="task_error") == everything[1:]
    assert await listed(task_name="demo.sum") == everything[:1]
    assert await listed(queue="other") == []
