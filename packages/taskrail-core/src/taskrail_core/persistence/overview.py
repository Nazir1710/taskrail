"""Totals for the operations overview, and a cheap way to notice that something changed."""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from taskrail_core.domain.jobs import JobState
from taskrail_core.domain.workers import WorkerState
from taskrail_core.domain.workflows import WorkflowRunState

# How many task versions without a live worker are named.
UNSERVED_LIMIT = 20

_ALIVE = "w.shutdown_at IS NULL AND w.last_heartbeat_at + w.liveness_timeout > now()"

# READY covers jobs that are due now and jobs that wait for a start time or a retry.
# Queues with only finished jobs are left out.
_JOBS = text("""
    SELECT queue, state, count(*) AS jobs,
           count(*) FILTER (WHERE state = 'READY' AND available_at <= now()) AS due,
           min(available_at) FILTER (WHERE state = 'READY' AND available_at <= now())
               AS oldest_due_at
    FROM jobs
    GROUP BY queue, state
""")

_QUEUE_WORKERS = text(f"""
    SELECT queue, count(*) AS workers
    FROM workers w, jsonb_array_elements_text(w.queues) AS queue
    WHERE {_ALIVE}
    GROUP BY queue
""")  # noqa: S608 - the only interpolation is a constant

# Due jobs that no live worker can claim: none subscribes to the queue with a handler for
# exactly this task version.
_UNSERVED = text(f"""
    SELECT j.queue, j.task_name, j.task_version, count(*) AS due_jobs,
           sum(count(*)) OVER () AS total_due_jobs
    FROM jobs j
    WHERE j.state = 'READY' AND j.available_at <= now()
      AND NOT EXISTS (
          SELECT 1 FROM workers w
          WHERE {_ALIVE}
            AND jsonb_exists(w.queues, j.queue)
            AND w.tasks @> jsonb_build_array(
                jsonb_build_object('name', j.task_name, 'version', j.task_version))
      )
    GROUP BY j.queue, j.task_name, j.task_version
    ORDER BY due_jobs DESC, j.queue, j.task_name, j.task_version
    LIMIT :limit
""")  # noqa: S608 - the only interpolation is a constant

_WORKERS = text(f"""
    SELECT CASE WHEN w.shutdown_at IS NOT NULL THEN 'STOPPED'
                WHEN {_ALIVE} THEN 'ALIVE' ELSE 'LOST' END AS state,
           count(*) AS workers, coalesce(sum(w.slots), 0) AS slots,
           coalesce(sum(r.running), 0) AS active_jobs
    FROM workers w
    LEFT JOIN (
        SELECT lease_owner, count(*) AS running FROM jobs
        WHERE state = 'RUNNING' GROUP BY lease_owner
    ) r ON r.lease_owner = w.incarnation_id
    GROUP BY 1
""")  # noqa: S608 - the only interpolation is a constant

_RUNS = text("SELECT state, count(*) AS runs FROM workflow_runs GROUP BY state")

_SCHEDULES = text("""
    SELECT count(*) FILTER (WHERE enabled) AS enabled,
           count(*) FILTER (WHERE NOT enabled) AS disabled,
           min(next_due_at) AS next_due_at,
           now() AS generated_at
    FROM schedules
""")

# Statistics counters cost nothing to maintain or read and need no schema change. A backend
# reports them when it goes idle, so a change can show up a few seconds late, which is why
# clients also refresh on a timer.
_CHANGES = text("""
    SELECT relname, n_tup_ins + n_tup_upd + n_tup_del AS changes
    FROM pg_stat_user_tables
    WHERE schemaname = current_schema()
""")

_TOPICS = {
    "jobs": ("jobs", "job_attempts"),
    "workflows": ("workflow_definitions", "workflow_runs"),
    "schedules": ("schedules", "schedule_occurrences"),
    "workers": ("workers",),
}


@dataclass(frozen=True, slots=True)
class QueueTotals:
    queue: str
    running: int
    due: int
    waiting: int
    blocked: int
    oldest_due_at: datetime | None
    live_workers: int


@dataclass(frozen=True, slots=True)
class Unserved:
    queue: str
    task_name: str
    task_version: int
    due_jobs: int


@dataclass(frozen=True, slots=True)
class Overview:
    generated_at: datetime
    jobs: dict[JobState, int]
    workflow_runs: dict[WorkflowRunState, int]
    queues: Sequence[QueueTotals]
    # Live workers of every queue that has any, also if no job is in it.
    queue_workers: dict[str, int]
    unserved: Sequence[Unserved]
    unclaimable_jobs: int
    workers: dict[WorkerState, int]
    live_slots: int
    live_active_jobs: int
    enabled_schedules: int
    disabled_schedules: int
    next_due_at: datetime | None


async def read_overview(session: AsyncSession) -> Overview:
    """Count the current state. Use a REPEATABLE READ transaction so that the parts agree.

    The job counts read every job, so their cost grows with the history that is kept.
    """
    schedules = (await session.execute(_SCHEDULES)).one()
    subscribed = {row.queue: row.workers for row in await session.execute(_QUEUE_WORKERS)}

    jobs = dict.fromkeys(JobState, 0)
    queues: dict[str, dict[str, int]] = {}
    oldest: dict[str, datetime] = {}
    for row in await session.execute(_JOBS):
        state = JobState(row.state)
        jobs[state] += row.jobs
        if state not in (JobState.READY, JobState.RUNNING, JobState.BLOCKED):
            continue
        totals = queues.setdefault(row.queue, dict.fromkeys(("running", "due", "waiting"), 0))
        if state is JobState.RUNNING:
            totals["running"] += row.jobs
        elif state is JobState.BLOCKED:
            totals["blocked"] = row.jobs
        else:
            totals["due"] += row.due
            totals["waiting"] += row.jobs - row.due
            if row.oldest_due_at is not None:
                oldest[row.queue] = row.oldest_due_at

    runs = dict.fromkeys(WorkflowRunState, 0)
    for row in await session.execute(_RUNS):
        runs[WorkflowRunState(row.state)] = row.runs

    workers = dict.fromkeys(WorkerState, 0)
    slots = active = 0
    for row in await session.execute(_WORKERS):
        state_of_workers = WorkerState(row.state)
        workers[state_of_workers] = row.workers
        if state_of_workers is WorkerState.ALIVE:
            slots, active = int(row.slots), int(row.active_jobs)

    unserved = (await session.execute(_UNSERVED, {"limit": UNSERVED_LIMIT})).all()
    return Overview(
        generated_at=schedules.generated_at,
        jobs=jobs,
        workflow_runs=runs,
        queues=[
            QueueTotals(
                queue=name,
                running=totals["running"],
                due=totals["due"],
                waiting=totals["waiting"],
                blocked=totals.get("blocked", 0),
                oldest_due_at=oldest.get(name),
                live_workers=subscribed.get(name, 0),
            )
            for name, totals in sorted(queues.items())
        ],
        queue_workers=subscribed,
        unserved=[
            Unserved(row.queue, row.task_name, row.task_version, row.due_jobs) for row in unserved
        ],
        unclaimable_jobs=int(unserved[0].total_due_jobs) if unserved else 0,
        workers=workers,
        live_slots=slots,
        live_active_jobs=active,
        enabled_schedules=schedules.enabled,
        disabled_schedules=schedules.disabled,
        next_due_at=schedules.next_due_at,
    )


async def read_change_counters(session: AsyncSession) -> dict[str, int]:
    """Return a number for each topic that grows when its tables are written."""
    counters = {row.relname: int(row.changes) for row in await session.execute(_CHANGES)}
    return {
        topic: sum(counters.get(table, 0) for table in tables) for topic, tables in _TOPICS.items()
    }
