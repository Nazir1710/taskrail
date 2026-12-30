"""Recurring schedules and the atomic creation of their jobs."""

from collections.abc import Sequence
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from uuid import UUID, uuid4

from sqlalchemy import func, select, text, tuple_
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import defer

from taskrail_core.domain.cron import CronExpression
from taskrail_core.domain.errors import InvalidCronError
from taskrail_core.domain.json_values import canonical_hash
from taskrail_core.domain.submission import JobSubmission
from taskrail_core.domain.tasks import TaskRef
from taskrail_core.persistence.models import Schedule, ScheduleOccurrence
from taskrail_core.persistence.submissions import (
    IdempotencyScope,
    insert_job,
    reserve_idempotency_key,
)

CREATE_SCHEDULE_ACTION = "schedules.create"

# PostgreSQL rechecks the WHERE clause on the newest row version after locking, so a schedule
# that another scheduler advanced, or a user disabled, in the meantime is dropped.
_LOCK_DUE = text("""
    SELECT id
    FROM schedules
    WHERE enabled AND next_due_at <= statement_timestamp()
    ORDER BY next_due_at, id
    LIMIT :limit
    FOR UPDATE SKIP LOCKED
""")


@dataclass(frozen=True, slots=True)
class ScheduleDefinition:
    """What to submit and when. ``submission`` is the template for every occurrence."""

    submission: JobSubmission
    cron: CronExpression
    misfire_grace_seconds: float

    def request_hash(self) -> str:
        return canonical_hash(
            {
                "submission": self.submission.request_hash(),
                "cron_expression": self.cron.text,
                "misfire_grace_seconds": self.misfire_grace_seconds,
            }
        )


@dataclass(frozen=True, slots=True)
class CreatedSchedule:
    schedule: Schedule
    replayed: bool


@dataclass(frozen=True, slots=True)
class ProcessedSchedule:
    """What one pass did with a due schedule.

    ``job_id`` is empty if the occurrence was not dispatched. ``missed_since`` is the first of
    the occurrences that were skipped because they were older than the grace window.
    """

    schedule_id: UUID
    scheduled_for: datetime | None
    job_id: UUID | None
    missed_since: datetime | None
    next_due_at: datetime | None


async def create_schedule(
    session: AsyncSession,
    definition: ScheduleDefinition,
    *,
    enabled: bool = True,
    idempotency: IdempotencyScope | None = None,
) -> CreatedSchedule:
    schedule_id = uuid4()
    if idempotency is not None:
        existing = await reserve_idempotency_key(
            session,
            idempotency,
            action=CREATE_SCHEDULE_ACTION,
            request_hash=canonical_hash([definition.request_hash(), enabled]),
            resource_id=schedule_id,
        )
        if existing is not None:
            return CreatedSchedule(await session.get_one(Schedule, existing), replayed=True)
    submission = definition.submission
    schedule = Schedule(
        id=schedule_id,
        task_name=submission.task.name,
        task_version=submission.task.version,
        enabled=False,
    )
    await _apply(session, schedule, definition, enabled=enabled)
    session.add(schedule)
    await session.flush()
    return CreatedSchedule(schedule, replayed=False)


async def lock_schedule(session: AsyncSession, schedule_id: UUID) -> Schedule | None:
    """Lock a schedule for ``update_schedule`` in the same transaction."""
    return await session.scalar(
        select(Schedule).where(Schedule.id == schedule_id).with_for_update()
    )


async def update_schedule(
    session: AsyncSession, schedule: Schedule, definition: ScheduleDefinition, *, enabled: bool
) -> None:
    """Change a locked schedule. Jobs that it already created are not affected.

    Enabling the schedule or changing its expression starts from the current time: it neither
    makes up for the time before nor dispatches an occurrence of the old expression.
    """
    await _apply(session, schedule, definition, enabled=enabled)
    schedule.updated_at = await _database_time(session)
    await session.flush()


async def disable_schedule(session: AsyncSession, schedule: Schedule) -> None:
    """Disable a locked schedule without revalidating its stored job template."""
    if schedule.enabled:
        _disable(schedule, await _database_time(session))
        await session.flush()


def _disable(schedule: Schedule, now: datetime) -> None:
    schedule.enabled = False
    schedule.next_due_at = None
    schedule.updated_at = now


async def _apply(
    session: AsyncSession, schedule: Schedule, definition: ScheduleDefinition, *, enabled: bool
) -> None:
    if not enabled:
        schedule.next_due_at = None
    elif not schedule.enabled or schedule.cron_expression != definition.cron.text:
        schedule.next_due_at = definition.cron.next_after(await _database_time(session))
    schedule.enabled = enabled
    schedule.cron_expression = definition.cron.text
    schedule.misfire_grace_seconds = definition.misfire_grace_seconds
    schedule.queue = definition.submission.queue
    schedule.input = definition.submission.input
    for name, value in asdict(definition.submission.policy).items():
        setattr(schedule, name, value)


async def process_due_schedules(
    session: AsyncSession, *, limit: int
) -> Sequence[ProcessedSchedule]:
    """Create the job of the next due occurrence of up to ``limit`` schedules.

    The job, its event, the occurrence and the new ``next_due_at`` commit together. Any number
    of schedulers can run this at the same time: each works on the rows it could lock, and the
    primary key of the occurrences is the final guard against a second job.

    Occurrences older than the schedule's grace window are skipped. A schedule can still be due
    afterwards, so call this again until it returns nothing.
    """
    schedule_ids = list(await session.scalars(_LOCK_DUE, {"limit": limit}))
    if not schedule_ids:
        return []
    schedules = {
        schedule.id: schedule
        for schedule in await session.scalars(
            select(Schedule)
            .where(Schedule.id.in_(schedule_ids))
            .execution_options(populate_existing=True)
        )
    }
    now = await _database_time(session)
    return [await _process(session, schedules[item], now) for item in schedule_ids]


async def _process(session: AsyncSession, schedule: Schedule, now: datetime) -> ProcessedSchedule:
    due = schedule.next_due_at
    if due is None:
        raise ValueError("schedule is not due")
    missed_since = None
    job_id = None
    try:
        cron = CronExpression(schedule.cron_expression)
        oldest = now - timedelta(seconds=schedule.misfire_grace_seconds)
        if due < oldest:
            missed_since = due
            # Jump over the missed occurrences; there can be very many after a long outage.
            due = cron.next_after(oldest - timedelta(microseconds=1))
        if due <= now:
            job_id = await _dispatch(session, schedule, due)
            schedule.next_due_at = cron.next_after(due)
        else:
            schedule.next_due_at = due
    except InvalidCronError:
        # Left enabled, it would come up first in every pass.
        _disable(schedule, now)
    await session.flush()
    return ProcessedSchedule(
        schedule_id=schedule.id,
        scheduled_for=due if job_id is not None else None,
        job_id=job_id,
        missed_since=missed_since,
        next_due_at=schedule.next_due_at,
    )


async def _dispatch(
    session: AsyncSession, schedule: Schedule, scheduled_for: datetime
) -> UUID | None:
    # Possible only if the database clock was set back. The schedule's row lock makes this
    # check safe, and it keeps one such schedule from failing the whole batch.
    if await session.get(ScheduleOccurrence, (schedule.id, scheduled_for)) is not None:
        return None
    job = await insert_job(
        session,
        schedule_submission(schedule),
        job_id=uuid4(),
        metadata={"schedule_id": str(schedule.id), "scheduled_for": scheduled_for.isoformat()},
    )
    session.add(
        ScheduleOccurrence(schedule_id=schedule.id, scheduled_for=scheduled_for, job_id=job.id)
    )
    await session.flush()
    return job.id


def schedule_submission(schedule: Schedule) -> JobSubmission:
    return JobSubmission(
        task=TaskRef(schedule.task_name, schedule.task_version),
        queue=schedule.queue,
        input=schedule.input,
        policy=schedule.policy,
    )


async def get_schedule(session: AsyncSession, schedule_id: UUID) -> Schedule | None:
    return await session.scalar(
        select(Schedule)
        .where(Schedule.id == schedule_id)
        .options(defer(Schedule.input, raiseload=True))
    )


async def list_schedules(
    session: AsyncSession,
    *,
    limit: int,
    enabled: bool | None = None,
    before: tuple[datetime, UUID] | None = None,
) -> Sequence[Schedule]:
    """Return schedules newest first, starting strictly after the ``before`` position."""
    query = (
        select(Schedule)
        .options(defer(Schedule.input, raiseload=True))
        .order_by(Schedule.created_at.desc(), Schedule.id.desc())
        .limit(limit)
    )
    if enabled is not None:
        query = query.where(Schedule.enabled.is_(enabled))
    if before is not None:
        query = query.where(tuple_(Schedule.created_at, Schedule.id) < before)
    return (await session.scalars(query)).all()


async def list_occurrences(
    session: AsyncSession,
    schedule_id: UUID,
    *,
    limit: int,
    before: datetime | None = None,
) -> Sequence[ScheduleOccurrence]:
    """Return the dispatched occurrences of a schedule, latest first."""
    query = (
        select(ScheduleOccurrence)
        .where(ScheduleOccurrence.schedule_id == schedule_id)
        .order_by(ScheduleOccurrence.scheduled_for.desc())
        .limit(limit)
    )
    if before is not None:
        query = query.where(ScheduleOccurrence.scheduled_for < before)
    return (await session.scalars(query)).all()


async def _database_time(session: AsyncSession) -> datetime:
    moment: datetime = (await session.execute(select(func.clock_timestamp()))).scalar_one()
    return moment
