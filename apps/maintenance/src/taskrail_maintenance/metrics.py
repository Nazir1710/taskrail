"""What the maintenance process counts about its own work, and whether its loops are alive.

The counters add up over replicas, because each piece of work is done by one of them. An
increment follows the commit it stands for, so a crash in between loses it.
"""

import time

from prometheus_client import Counter, Gauge

from taskrail_core.telemetry.server import new_registry
from taskrail_core.telemetry.workflows import run_duration_histogram

REGISTRY = new_registry()
LOOPS = ("reaper", "scheduler", "reconciler", "snapshot")

# A loop that has not come around for this long hangs. Every database operation ends earlier.
STALLED_SECONDS = 120.0

LEASES_RECOVERED = Counter(
    "taskrail_leases_recovered_total",
    "Expired leases, by the state that the job went to.",
    ("job_state",),
    registry=REGISTRY,
)
SCHEDULED_JOBS = Counter(
    "taskrail_scheduled_jobs_created_total", "Jobs created by schedules.", registry=REGISTRY
)
SCHEDULES_BEHIND = Counter(
    "taskrail_schedule_gaps_total",
    "Times that a schedule was so late that it skipped occurrences.",
    registry=REGISTRY,
)
SCHEDULES_ENDED = Counter(
    "taskrail_schedules_ended_total",
    "Schedules disabled because no further occurrence exists.",
    registry=REGISTRY,
)
WORKFLOW_NODES = Counter(
    "taskrail_workflow_nodes_total",
    "Workflow nodes that were released, failed to resolve their input or were skipped.",
    ("result",),
    registry=REGISTRY,
)
RUN_DURATION = run_duration_histogram(REGISTRY)
RECONCILE_FAILURES = Counter(
    "taskrail_workflow_reconcile_failures_total",
    "Visits to a run that failed for a reason other than an unavailable database.",
    registry=REGISTRY,
)
LOOP_FAILURES = Counter(
    "taskrail_maintenance_failures_total",
    "Passes of a loop that failed because the database was unavailable.",
    ("loop",),
    registry=REGISTRY,
)
LOOP_LAST_SUCCESS = Gauge(
    "taskrail_maintenance_last_success_timestamp_seconds",
    "When a loop last completed a pass. Missing until the first one.",
    ("loop",),
    registry=REGISTRY,
)

for _state in ("READY", "DEAD", "CANCELLED"):
    LEASES_RECOVERED.labels(_state)
for _result in ("released", "failed", "skipped"):
    WORKFLOW_NODES.labels(_result)
for _loop in LOOPS:
    LOOP_FAILURES.labels(_loop)

_last_progress: dict[str, float] = {}


def note_progress(loop: str) -> None:
    """Record that a loop started or got ahead within a long pass."""
    _last_progress[loop] = time.monotonic()


def note_pass(loop: str, *, failed: bool = False) -> None:
    """Record the end of a pass. Failing is healthy, hanging is not."""
    note_progress(loop)
    if failed:
        LOOP_FAILURES.labels(loop).inc()
    else:
        LOOP_LAST_SUCCESS.labels(loop).set_to_current_time()


def is_healthy(longest_interval: float) -> bool:
    limit = time.monotonic() - longest_interval - STALLED_SECONDS
    return all(at > limit for at in _last_progress.values())
