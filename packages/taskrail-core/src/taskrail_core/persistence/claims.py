"""Atomic job claiming with FOR UPDATE SKIP LOCKED.

Run ``claim_jobs`` in a short READ COMMITTED transaction and commit it before touching the
returned claims. Nothing here may run while a task handler is executing.
"""

from collections.abc import Collection, Sequence
from datetime import timedelta
from functools import cache
from uuid import UUID

from sqlalchemy import TextClause, text
from sqlalchemy.ext.asyncio import AsyncSession

from taskrail_core.domain.jobs import ClaimedJob, JobEventType, JobState, ensure_transition
from taskrail_core.domain.tasks import TaskRef
from taskrail_core.persistence.events import JobEvent, append_job_events
from taskrail_core.persistence.models import JobAttempt

_DUE_IN_QUEUE = """
    SELECT id, priority, available_at FROM (
        SELECT id, priority, available_at
        FROM jobs
        WHERE state = 'READY'
          AND available_at <= statement_timestamp()
          AND queue = :queue_{number}
          AND (task_name, task_version) IN (
              SELECT t.name, t.version
              FROM unnest(CAST(:task_names AS text[]), CAST(:task_versions AS integer[]))
                  AS t(name, version)
          )
        ORDER BY priority DESC, available_at, id
        LIMIT :limit
        FOR UPDATE SKIP LOCKED
    ) AS locked
"""


@cache
def lock_candidates(queues: int) -> TextClause:
    """Merge ordered index scans, counting candidates only after locked rows are skipped.

    A queue can contribute at most one batch. Rows locked but left out of the merged batch
    keep their state and become available to other claimers when this transaction ends.
    """
    due = "UNION ALL".join(_DUE_IN_QUEUE.format(number=number) for number in range(queues))
    return text(f"""
        SELECT id FROM ({due}) AS due
        ORDER BY priority DESC, available_at, id
        LIMIT :limit
    """)  # noqa: S608 - only the number of bound queue parameters varies


_MARK_RUNNING = text("""
    UPDATE jobs
    SET state = 'RUNNING',
        attempt_count = attempt_count + 1,
        lease_epoch = lease_epoch + 1,
        lease_owner = :worker_id,
        lease_expires_at = clock_timestamp() + :lease_duration,
        updated_at = clock_timestamp()
    WHERE id = ANY(:job_ids) AND state = 'READY'
    RETURNING id, task_name, task_version, queue, input, attempt_count, lease_epoch,
              timeout_seconds, updated_at, trace_parent,
              greatest(0, extract(epoch FROM updated_at - available_at)) AS waited_seconds
""")


async def claim_jobs(
    session: AsyncSession,
    *,
    worker_id: UUID,
    queues: Collection[str],
    tasks: Collection[TaskRef],
    limit: int,
    lease_duration: timedelta,
) -> Sequence[ClaimedJob]:
    """Claim up to ``limit`` due jobs, highest priority and then oldest first.

    Only exact task versions in ``tasks`` are considered. The claims become valid when the
    caller's transaction commits; on rollback the jobs are simply READY again.
    """
    if limit < 1:
        raise ValueError("limit must be at least 1")
    queues = sorted(set(queues))
    if not queues or not tasks:
        return []

    job_ids = list(
        await session.scalars(
            lock_candidates(len(queues)),
            {
                **{f"queue_{number}": queue for number, queue in enumerate(queues)},
                "task_names": [task.name for task in tasks],
                "task_versions": [task.version for task in tasks],
                "limit": limit,
            },
        )
    )
    if not job_ids:
        return []

    ensure_transition(JobState.READY, JobState.RUNNING)
    rows = (
        await session.execute(
            _MARK_RUNNING,
            {"worker_id": worker_id, "lease_duration": lease_duration, "job_ids": job_ids},
        )
    ).all()
    claims = {
        row.id: ClaimedJob(
            job_id=row.id,
            task=TaskRef(row.task_name, row.task_version),
            queue=row.queue,
            input=row.input,
            attempt_no=row.attempt_count,
            lease_epoch=row.lease_epoch,
            worker_id=worker_id,
            timeout_seconds=row.timeout_seconds,
            waited_seconds=float(row.waited_seconds),
            trace_parent=row.trace_parent,
        )
        for row in rows
    }
    session.add_all(
        JobAttempt(
            job_id=row.id,
            attempt_no=row.attempt_count,
            lease_epoch=row.lease_epoch,
            worker_id=worker_id,
            claimed_at=row.updated_at,
        )
        for row in rows
    )
    await session.flush()
    await append_job_events(
        session,
        [
            JobEvent(
                claim.job_id,
                JobEventType.CLAIMED,
                {
                    "attempt_no": claim.attempt_no,
                    "lease_epoch": claim.lease_epoch,
                    "worker_id": str(worker_id),
                },
            )
            for claim in claims.values()
        ],
    )
    # RETURNING does not promise an order; restore the claim order.
    return [claims[job_id] for job_id in job_ids]
