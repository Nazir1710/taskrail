"""Recovery of jobs whose lease expired."""

import random
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from uuid import UUID

from pydantic import JsonValue
from sqlalchemy import func, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from taskrail_core.domain.jobs import (
    AttemptOutcome,
    JobEventType,
    JobState,
    ensure_transition,
    state_after_failed_attempt,
)
from taskrail_core.domain.policy import retry_delay_seconds
from taskrail_core.persistence.events import JobEvent, append_job_events
from taskrail_core.persistence.models import JobAttempt

ATTEMPTS_EXHAUSTED = "attempts_exhausted"

# As in claims, PostgreSQL rechecks the WHERE clause on the newest row version after locking,
# so a lease renewed or completed in the meantime is dropped.
_LOCK_EXPIRED = text("""
    SELECT id, attempt_count, max_attempts, lease_epoch, lease_owner, trace_parent,
           retry_initial_delay_seconds, retry_max_delay_seconds,
           cancel_requested_at IS NOT NULL AS cancel_requested
    FROM jobs
    WHERE state = 'RUNNING' AND lease_expires_at <= statement_timestamp()
    ORDER BY lease_expires_at, id
    LIMIT :limit
    FOR UPDATE SKIP LOCKED
""")

_RELEASE = text("""
    UPDATE jobs AS j
    SET state = r.state,
        lease_owner = NULL,
        lease_expires_at = NULL,
        available_at = CASE WHEN r.state = 'READY'
            THEN clock_timestamp() + make_interval(secs => r.delay) ELSE j.available_at END,
        error_code = CASE WHEN r.state = 'DEAD' THEN :error_code END,
        finished_at = CASE WHEN r.state <> 'READY' THEN clock_timestamp() END,
        updated_at = clock_timestamp()
    FROM unnest(
        CAST(:job_ids AS uuid[]), CAST(:states AS text[]), CAST(:delays AS double precision[])
    ) AS r(job_id, state, delay)
    WHERE j.id = r.job_id
""")


@dataclass(frozen=True, slots=True)
class RecoveredJob:
    job_id: UUID
    state: JobState
    attempt_no: int
    lease_epoch: int
    worker_id: UUID
    retry_delay_seconds: float | None
    trace_parent: str | None


async def recover_expired_jobs(
    session: AsyncSession, *, limit: int, draw: Callable[[], float] = random.random
) -> Sequence[RecoveredJob]:
    """Close up to ``limit`` expired attempts and requeue, bury or cancel their jobs.

    Any number of reapers can run this at the same time. A lost lease is retried under the same
    policy as any other failure, so a job that keeps crashing its worker is slowed down.
    """
    recovered = []
    for row in await session.execute(_LOCK_EXPIRED, {"limit": limit}):
        state = state_after_failed_attempt(
            attempt_count=row.attempt_count,
            max_attempts=row.max_attempts,
            retryable=True,
            cancel_requested=row.cancel_requested,
        )
        ensure_transition(JobState.RUNNING, state)
        delay = None
        if state is JobState.READY:
            delay = retry_delay_seconds(
                attempt_no=row.attempt_count,
                initial_seconds=row.retry_initial_delay_seconds,
                max_seconds=row.retry_max_delay_seconds,
                draw=draw,
            )
        recovered.append(
            RecoveredJob(
                job_id=row.id,
                state=state,
                attempt_no=row.attempt_count,
                lease_epoch=row.lease_epoch,
                worker_id=row.lease_owner,
                retry_delay_seconds=delay,
                trace_parent=row.trace_parent,
            )
        )
    if not recovered:
        return []

    job_ids = [job.job_id for job in recovered]
    await session.execute(
        update(JobAttempt)
        .where(JobAttempt.job_id.in_(job_ids), JobAttempt.finished_at.is_(None))
        .values(outcome=AttemptOutcome.EXPIRED.value, finished_at=func.clock_timestamp())
    )
    await session.execute(
        _RELEASE,
        {
            "job_ids": job_ids,
            "states": [job.state.value for job in recovered],
            "delays": [job.retry_delay_seconds for job in recovered],
            "error_code": ATTEMPTS_EXHAUSTED,
        },
    )
    await append_job_events(session, [_event(job) for job in recovered])
    return recovered


def _event(job: RecoveredJob) -> JobEvent:
    metadata: dict[str, JsonValue] = {
        "reason": "lease_expired",
        "attempt_no": job.attempt_no,
        "lease_epoch": job.lease_epoch,
        "worker_id": str(job.worker_id),
    }
    if job.retry_delay_seconds is not None:
        metadata["retry_delay_seconds"] = round(job.retry_delay_seconds, 3)
        return JobEvent(job.job_id, JobEventType.REQUEUED, metadata)
    if job.state is JobState.CANCELLED:
        metadata["attempt_outcome"] = AttemptOutcome.EXPIRED.value
        return JobEvent(job.job_id, JobEventType.CANCELLED, metadata)
    return JobEvent(job.job_id, JobEventType.DEAD, metadata | {"error_code": ATTEMPTS_EXHAUSTED})
