"""What happened in a recent time window, computed from the stored history.

Every figure comes from finished attempts, jobs and runs in PostgreSQL. They cover all
processes and survive restarts, unlike process-local counters, and end where history was
deleted. A figure without data is ``None`` or an empty bucket, never an invented zero latency.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import Row, text
from sqlalchemy.ext.asyncio import AsyncSession

from taskrail_core.domain.jobs import AttemptOutcome
from taskrail_core.domain.workflows import WorkflowRunState

_BOUNDS = text("""
    SELECT date_bin(:width, now(), 'epoch') + :width - :width * :buckets AS since, now() AS until
""")

# The buckets are generated, so that a quiet period shows as empty rather than missing.
_BUCKETS = text("""
    SELECT b.start,
           count(j.id) FILTER (WHERE j.state = 'SUCCEEDED') AS succeeded,
           count(j.id) FILTER (WHERE j.state = 'DEAD') AS dead,
           count(j.id) FILTER (WHERE j.state = 'CANCELLED') AS cancelled
    FROM generate_series(CAST(:since AS timestamptz), :until, :width) AS b(start)
    LEFT JOIN jobs j ON j.finished_at >= b.start AND j.finished_at < b.start + :width
        AND j.finished_at >= :since
    GROUP BY b.start
    ORDER BY b.start
""")

_ATTEMPTS = text("""
    SELECT outcome, count(*) AS attempts
    FROM job_attempts
    WHERE finished_at >= :since
    GROUP BY outcome
""")

# This includes timeouts and the time to persist the outcome. An expired or cancelled
# attempt does not provide a comparable duration.
_DURATIONS = text("""
    SELECT count(*) AS samples,
           percentile_cont(ARRAY[0.5, 0.95]) WITHIN GROUP (
               ORDER BY extract(epoch FROM finished_at - claimed_at)) AS percentiles
    FROM job_attempts
    WHERE finished_at >= :since AND outcome IN ('SUCCEEDED', 'FAILED')
""")

# available_at keeps the time at which the last attempt was due, so this is the wait before
# that attempt. The waits before earlier ones are not stored.
_WAITS = text("""
    SELECT count(*) AS samples,
           percentile_cont(ARRAY[0.5, 0.95]) WITHIN GROUP (
               ORDER BY greatest(0, extract(epoch FROM a.claimed_at - j.available_at))
           ) AS percentiles
    FROM jobs j
    JOIN job_attempts a ON a.job_id = j.id AND a.attempt_no = j.attempt_count
    WHERE j.finished_at >= :since
""")

_RUNS = text("""
    SELECT state, count(*) AS runs,
           percentile_cont(ARRAY[0.5, 0.95]) WITHIN GROUP (
               ORDER BY extract(epoch FROM finished_at - created_at)) AS percentiles
    FROM workflow_runs
    WHERE finished_at >= :since
    GROUP BY GROUPING SETS ((state), ())
""")


@dataclass(frozen=True, slots=True)
class Bucket:
    start: datetime
    succeeded: int
    dead: int
    cancelled: int


@dataclass(frozen=True, slots=True)
class Latency:
    """Seconds. The percentiles are ``None`` if there are no samples."""

    samples: int
    p50: float | None
    p95: float | None


@dataclass(frozen=True, slots=True)
class Statistics:
    since: datetime
    until: datetime
    bucket_width: timedelta
    buckets: Sequence[Bucket]
    attempts: dict[AttemptOutcome, int]
    execution: Latency
    waiting: Latency
    workflow_runs: dict[WorkflowRunState, int]
    workflow_duration: Latency


async def read_statistics(
    session: AsyncSession, *, bucket_width: timedelta, buckets: int
) -> Statistics:
    """Summarize the last ``buckets`` periods; the newest one is still filling.

    Use a REPEATABLE READ transaction so that the parts agree. The cost grows with the number
    of attempts in the window, not with the whole history.
    """
    bounds = (await session.execute(_BOUNDS, {"width": bucket_width, "buckets": buckets})).one()
    window = {"since": bounds.since}
    rows = await session.execute(
        _BUCKETS, {"since": bounds.since, "until": bounds.until, "width": bucket_width}
    )
    counted = [Bucket(row.start, row.succeeded, row.dead, row.cancelled) for row in rows]
    attempts = dict.fromkeys(AttemptOutcome, 0)
    for row in await session.execute(_ATTEMPTS, window):
        attempts[AttemptOutcome(row.outcome)] = row.attempts
    runs = dict.fromkeys(WorkflowRunState, 0)
    del runs[WorkflowRunState.RUNNING]
    duration = Latency(0, None, None)
    for row in await session.execute(_RUNS, window):
        if row.state is None:
            duration = _latency(row.runs, row.percentiles)
        else:
            runs[WorkflowRunState(row.state)] = row.runs
    return Statistics(
        since=bounds.since,
        until=bounds.until,
        bucket_width=bucket_width,
        buckets=counted,
        attempts=attempts,
        execution=_summary((await session.execute(_DURATIONS, window)).one()),
        waiting=_summary((await session.execute(_WAITS, window)).one()),
        workflow_runs=runs,
        workflow_duration=duration,
    )


def _summary(row: Row[Any]) -> Latency:
    return _latency(row.samples, row.percentiles)


def _latency(samples: int, percentiles: list[float] | None) -> Latency:
    if not samples or percentiles is None:
        return Latency(0, None, None)
    return Latency(samples, float(percentiles[0]), float(percentiles[1]))


_WAITING_JOBS = text("""
    SELECT count(*) FROM (SELECT 1 FROM jobs WHERE state = 'READY' LIMIT :limit) AS waiting
""")


async def count_waiting_jobs(session: AsyncSession, *, limit: int) -> int:
    """Count READY jobs in all queues, but not further than ``limit``."""
    count: int = (await session.execute(_WAITING_JOBS, {"limit": limit})).scalar_one()
    return count
