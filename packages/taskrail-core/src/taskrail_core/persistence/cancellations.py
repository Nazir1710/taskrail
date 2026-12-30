"""Cancellation of single jobs, in every state that is not terminal."""

from collections.abc import Collection
from uuid import UUID

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import defer

from taskrail_core.domain.errors import JobStateConflictError
from taskrail_core.domain.jobs import TERMINAL_STATES, JobEventType, JobState
from taskrail_core.persistence.events import JobEvent, append_job_events
from taskrail_core.persistence.models import Job

_CANCEL = text("""
    UPDATE jobs
    SET state = CASE WHEN state = 'RUNNING' THEN state ELSE 'CANCELLED' END,
        finished_at = CASE WHEN state <> 'RUNNING' THEN clock_timestamp() END,
        cancel_requested_at = clock_timestamp(),
        updated_at = clock_timestamp()
    WHERE id = ANY(:job_ids) AND cancel_requested_at IS NULL
      AND state IN ('BLOCKED', 'READY', 'RUNNING')
    RETURNING id, state, attempt_count
""")


async def cancel_job(session: AsyncSession, job_id: UUID) -> Job | None:
    """Cancel a job that is not running, or ask the worker of a running one to stop it.

    Returns ``None`` if the job does not exist. Repeating a request changes nothing. A job that
    already ended in another way raises ``JobStateConflictError``: whichever transaction locks
    the row first decides a race between completion and cancellation.

    A running job keeps its lease. Only its worker, or the reaper after the lease expired, moves
    it to CANCELLED, so the job is never reported as over while its handler may still run.
    """
    query = (
        select(Job)
        .where(Job.id == job_id)
        .options(defer(Job.input, raiseload=True), defer(Job.result, raiseload=True))
    )
    job = await session.scalar(query.with_for_update())
    if job is None or job.cancel_requested_at is not None:
        return job
    if JobState(job.state) in TERMINAL_STATES:
        raise JobStateConflictError(f"job is already {job.state}")
    await cancel_locked_jobs(session, [job_id])
    return await session.scalar(query.execution_options(populate_existing=True))


async def cancel_locked_jobs(
    session: AsyncSession, job_ids: Collection[UUID]
) -> dict[UUID, JobState]:
    """Cancel those of the locked jobs that are neither finished nor already being cancelled.

    Returns their new states. RUNNING means that the request was stored for the worker.
    """
    rows = (await session.execute(_CANCEL, {"job_ids": list(job_ids)})).all()
    await append_job_events(
        session,
        [
            JobEvent(row.id, JobEventType.CANCEL_REQUESTED, {"attempt_no": row.attempt_count})
            if row.state == JobState.RUNNING
            else JobEvent(row.id, JobEventType.CANCELLED)
            for row in rows
        ],
    )
    return {row.id: JobState(row.state) for row in rows}
