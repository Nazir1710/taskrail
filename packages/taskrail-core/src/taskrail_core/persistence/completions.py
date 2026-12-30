"""Fenced, idempotent recording of attempt outcomes."""

import random
from collections.abc import Callable
from dataclasses import dataclass
from datetime import timedelta

from pydantic import JsonValue
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from taskrail_core.domain.errors import StaleAttemptError
from taskrail_core.domain.jobs import (
    AttemptOutcome,
    Cancelled,
    ClaimedJob,
    Completion,
    Failure,
    JobEventType,
    JobState,
    Success,
    ensure_transition,
    state_after_failed_attempt,
)
from taskrail_core.domain.policy import retry_delay_seconds
from taskrail_core.persistence.events import JobEvent, append_job_events
from taskrail_core.persistence.models import Job, JobAttempt


@dataclass(frozen=True, slots=True)
class RecordedCompletion:
    """``state`` is the job state that the report led to, or the current one on a repeat."""

    state: JobState
    replayed: bool = False
    retry_delay_seconds: float | None = None


async def complete_attempt(
    session: AsyncSession,
    claim: ClaimedJob,
    completion: Completion,
    *,
    draw: Callable[[], float] = random.random,
) -> RecordedCompletion:
    """Record the outcome of ``claim`` if that attempt still owns the job.

    A success ends the job. A failure schedules a retry or ends the job, as its retry policy
    says. If cancellation was requested before this transaction locked the job, the job ends as
    CANCELLED whatever is reported; the attempt still shows what the handler did.

    Safe to call again when a commit result was lost: a repeat of the same outcome by the
    same attempt is reported as ``replayed``. Any other report raises ``StaleAttemptError``
    and changes nothing.

    Ownership means the same worker, the same lease epoch and an unexpired lease. An expired
    lease is refused even if no reaper has noticed it yet.
    """
    locked = await session.scalar(select(Job.id).where(Job.id == claim.job_id).with_for_update())
    if locked is None:
        raise StaleAttemptError(claim.job_id, claim.lease_epoch)
    # A separate statement: in the locking SELECT, PostgreSQL would read the clock before
    # waiting for the lock and could accept a lease that expired during the wait.
    job = (
        await session.execute(
            select(
                Job.state,
                Job.lease_owner,
                Job.lease_epoch,
                Job.attempt_count,
                Job.max_attempts,
                Job.retry_initial_delay_seconds,
                Job.retry_max_delay_seconds,
                Job.cancel_requested_at.is_not(None).label("cancel_requested"),
                (Job.lease_expires_at > func.clock_timestamp()).label("lease_is_current"),
            ).where(Job.id == claim.job_id)
        )
    ).one()
    state = JobState(job.state)
    outcome = _outcome(completion)
    if (
        state is not JobState.RUNNING
        or job.lease_owner != claim.worker_id
        or job.lease_epoch != claim.lease_epoch
        or not job.lease_is_current
    ):
        if await _recorded_outcome(session, claim) == outcome:
            return RecordedCompletion(state, replayed=True)
        raise StaleAttemptError(claim.job_id, claim.lease_epoch)

    match completion:
        case Success():
            target = JobState.CANCELLED if job.cancel_requested else JobState.SUCCEEDED
        case Failure():
            target = state_after_failed_attempt(
                attempt_count=job.attempt_count,
                max_attempts=job.max_attempts,
                retryable=completion.retryable,
                cancel_requested=job.cancel_requested,
            )
        case Cancelled():
            # The database refuses this state if nobody requested the cancellation.
            target = JobState.CANCELLED
    ensure_transition(state, target)

    job_values: dict[str, object] = {
        "state": target.value,
        "lease_owner": None,
        "lease_expires_at": None,
        "updated_at": func.clock_timestamp(),
    }
    attempt_values: dict[str, object] = {
        "outcome": outcome.value,
        "finished_at": func.clock_timestamp(),
    }
    metadata: dict[str, JsonValue] = {"attempt_no": claim.attempt_no}
    if isinstance(completion, Failure):
        attempt_values |= {"error_code": completion.code, "error_detail": completion.detail}
        metadata["error_code"] = completion.code

    delay = None
    if target is JobState.READY:
        delay = retry_delay_seconds(
            attempt_no=job.attempt_count,
            initial_seconds=job.retry_initial_delay_seconds,
            max_seconds=job.retry_max_delay_seconds,
            draw=draw,
        )
        job_values["available_at"] = func.clock_timestamp() + timedelta(seconds=delay)
        metadata |= {"reason": "attempt_failed", "retry_delay_seconds": round(delay, 3)}
        event_type = JobEventType.REQUEUED
    else:
        job_values["finished_at"] = func.clock_timestamp()
        if target is JobState.CANCELLED:
            metadata["attempt_outcome"] = outcome.value
            event_type = JobEventType.CANCELLED
        elif isinstance(completion, Success):
            job_values["result"] = completion.result
            event_type = JobEventType.SUCCEEDED
        else:
            job_values["error_code"] = metadata["error_code"]
            metadata["reason"] = (
                "attempts_exhausted"
                if isinstance(completion, Failure) and completion.retryable
                else "permanent_failure"
            )
            event_type = JobEventType.DEAD

    closed = await session.execute(
        update(JobAttempt)
        .where(
            JobAttempt.job_id == claim.job_id,
            JobAttempt.lease_epoch == claim.lease_epoch,
            JobAttempt.attempt_no == claim.attempt_no,
            JobAttempt.worker_id == claim.worker_id,
            JobAttempt.finished_at.is_(None),
        )
        .values(attempt_values)
        .returning(JobAttempt.id)
    )
    if closed.scalar_one_or_none() is None:
        raise StaleAttemptError(claim.job_id, claim.lease_epoch)
    await session.execute(update(Job).where(Job.id == claim.job_id).values(job_values))
    await append_job_events(session, [JobEvent(claim.job_id, event_type, metadata)])
    return RecordedCompletion(target, retry_delay_seconds=delay)


def _outcome(completion: Completion) -> AttemptOutcome:
    match completion:
        case Success():
            return AttemptOutcome.SUCCEEDED
        case Failure():
            return AttemptOutcome.FAILED
        case Cancelled():
            return AttemptOutcome.CANCELLED


async def _recorded_outcome(session: AsyncSession, claim: ClaimedJob) -> str | None:
    outcome: str | None = await session.scalar(
        select(JobAttempt.outcome).where(
            JobAttempt.job_id == claim.job_id,
            JobAttempt.attempt_no == claim.attempt_no,
            JobAttempt.lease_epoch == claim.lease_epoch,
            JobAttempt.worker_id == claim.worker_id,
        )
    )
    return outcome
