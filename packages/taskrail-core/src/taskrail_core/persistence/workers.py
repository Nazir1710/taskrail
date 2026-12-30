"""Worker registration and liveness.

Liveness is informational. Job ownership depends only on leases, so a worker that looks lost
can still hold valid leases and a live worker can have lost one.
"""

from collections.abc import Collection, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from uuid import UUID

from sqlalchemy import case, func, select, tuple_, update
from sqlalchemy.ext.asyncio import AsyncSession

from taskrail_core.domain.jobs import JobState
from taskrail_core.domain.tasks import TaskRef
from taskrail_core.domain.workers import WorkerState
from taskrail_core.persistence.models import Job, Worker


async def register_worker(
    session: AsyncSession,
    *,
    worker_id: UUID,
    label: str,
    queues: Sequence[str],
    tasks: Collection[TaskRef],
    slots: int,
    liveness_timeout: timedelta,
) -> None:
    session.add(
        Worker(
            incarnation_id=worker_id,
            label=label,
            queues=list(queues),
            tasks=[{"name": task.name, "version": task.version} for task in sorted(tasks)],
            slots=slots,
            liveness_timeout=liveness_timeout,
        )
    )
    await session.flush()


async def record_worker_heartbeat(session: AsyncSession, worker_id: UUID) -> None:
    await session.execute(
        update(Worker)
        .where(Worker.incarnation_id == worker_id, Worker.shutdown_at.is_(None))
        .values(last_heartbeat_at=func.clock_timestamp())
    )


async def record_worker_shutdown(session: AsyncSession, worker_id: UUID) -> None:
    await session.execute(
        update(Worker)
        .where(Worker.incarnation_id == worker_id, Worker.shutdown_at.is_(None))
        .values(shutdown_at=func.clock_timestamp())
    )


@dataclass(frozen=True, slots=True)
class WorkerStatus:
    worker: Worker
    state: WorkerState
    active_jobs: int


async def list_workers(
    session: AsyncSession, *, limit: int, before: tuple[datetime, UUID] | None = None
) -> Sequence[WorkerStatus]:
    """Return workers, most recently started first, judged by the database clock."""
    active_jobs = (
        select(Job.lease_owner, func.count().label("count"))
        .where(Job.state == JobState.RUNNING.value)
        .group_by(Job.lease_owner)
        .subquery()
    )
    state = case(
        (Worker.shutdown_at.is_not(None), WorkerState.STOPPED.value),
        (
            Worker.last_heartbeat_at + Worker.liveness_timeout > func.now(),
            WorkerState.ALIVE.value,
        ),
        else_=WorkerState.LOST.value,
    )
    query = (
        select(Worker, state, func.coalesce(active_jobs.c.count, 0))
        .outerjoin(active_jobs, active_jobs.c.lease_owner == Worker.incarnation_id)
        .order_by(Worker.started_at.desc(), Worker.incarnation_id.desc())
        .limit(limit)
    )
    if before is not None:
        query = query.where(tuple_(Worker.started_at, Worker.incarnation_id) < before)
    return [
        WorkerStatus(worker, WorkerState(worker_state), active)
        for worker, worker_state, active in await session.execute(query)
    ]
