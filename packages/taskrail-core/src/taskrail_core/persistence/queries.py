"""Read-only job queries with keyset pagination."""

from collections.abc import Sequence
from datetime import datetime
from uuid import UUID

from sqlalchemy import and_, select, tuple_
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import defer

from taskrail_core.domain.jobs import JobState
from taskrail_core.persistence.models import ExecutionEvent, Job, JobAttempt


async def job_exists(session: AsyncSession, job_id: UUID) -> bool:
    return await session.scalar(select(Job.id).where(Job.id == job_id)) is not None


async def get_job_detail(
    session: AsyncSession, job_id: UUID
) -> tuple[Job, JobAttempt | None] | None:
    # One statement keeps the job and attempt in the same READ COMMITTED snapshot.
    # A replay may already have loaded the job into the session's identity map.
    query = (
        select(Job, JobAttempt)
        .outerjoin(
            JobAttempt,
            and_(JobAttempt.job_id == Job.id, JobAttempt.attempt_no == Job.attempt_count),
        )
        .where(Job.id == job_id)
        .options(defer(Job.input, raiseload=True))
        .execution_options(populate_existing=True)
    )
    row = (await session.execute(query)).one_or_none()
    return (row[0], row[1]) if row is not None else None


async def list_jobs(
    session: AsyncSession,
    *,
    limit: int,
    state: JobState | None = None,
    queue: str | None = None,
    task_name: str | None = None,
    original_job_id: UUID | None = None,
    before: tuple[datetime, UUID] | None = None,
) -> Sequence[Job]:
    """Return jobs newest first, starting strictly after the ``before`` position."""
    query = (
        select(Job)
        .options(defer(Job.input, raiseload=True), defer(Job.result, raiseload=True))
        .order_by(Job.created_at.desc(), Job.id.desc())
        .limit(limit)
    )
    if state is not None:
        query = query.where(Job.state == state.value)
    if queue is not None:
        query = query.where(Job.queue == queue)
    if task_name is not None:
        query = query.where(Job.task_name == task_name)
    if original_job_id is not None:
        query = query.where(Job.original_job_id == original_job_id)
    if before is not None:
        query = query.where(tuple_(Job.created_at, Job.id) < before)
    return (await session.scalars(query)).all()


async def list_dead_letters(
    session: AsyncSession,
    *,
    limit: int,
    queue: str | None = None,
    task_name: str | None = None,
    error_code: str | None = None,
    before: tuple[datetime, UUID] | None = None,
) -> Sequence[tuple[Job, JobAttempt | None]]:
    """Return DEAD jobs with their last attempt, newest job first.

    A workflow node whose input could not be resolved is DEAD without an attempt.
    """
    query = (
        select(Job, JobAttempt)
        .outerjoin(
            JobAttempt,
            and_(JobAttempt.job_id == Job.id, JobAttempt.attempt_no == Job.attempt_count),
        )
        .where(Job.state == JobState.DEAD.value)
        .options(defer(Job.input, raiseload=True), defer(Job.result, raiseload=True))
        .order_by(Job.created_at.desc(), Job.id.desc())
        .limit(limit)
    )
    if queue is not None:
        query = query.where(Job.queue == queue)
    if task_name is not None:
        query = query.where(Job.task_name == task_name)
    if error_code is not None:
        query = query.where(Job.error_code == error_code)
    if before is not None:
        query = query.where(tuple_(Job.created_at, Job.id) < before)
    return [(job, attempt) for job, attempt in await session.execute(query)]


async def list_attempts(
    session: AsyncSession, job_id: UUID, *, limit: int, after: int = 0
) -> Sequence[JobAttempt]:
    query = (
        select(JobAttempt)
        .where(JobAttempt.job_id == job_id, JobAttempt.attempt_no > after)
        .order_by(JobAttempt.attempt_no)
        .limit(limit)
    )
    return (await session.scalars(query)).all()


async def list_events(
    session: AsyncSession, job_id: UUID, *, limit: int, after: int = 0
) -> Sequence[ExecutionEvent]:
    query = (
        select(ExecutionEvent)
        .where(
            ExecutionEvent.entity_type == "job",
            ExecutionEvent.entity_id == job_id,
            ExecutionEvent.entity_sequence > after,
        )
        .order_by(ExecutionEvent.entity_sequence)
        .limit(limit)
    )
    return (await session.scalars(query)).all()
