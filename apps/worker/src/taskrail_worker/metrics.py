"""What this worker process counts about itself. A new process starts at zero.

The numbers describe what this worker observed. An increment follows the commit it stands for,
so a crash in between loses it, and a worker that dies never counts its last attempts at all;
the maintenance process counts those when it recovers their leases.
"""

from prometheus_client import Counter, Gauge, Histogram

from taskrail_core.telemetry.server import new_registry

REGISTRY = new_registry()

# From quick handlers to the longest that a task may run.
_EXECUTION_BUCKETS = (0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30, 60, 300, 900, 3600)
_WAIT_BUCKETS = (0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30, 60, 300, 900, 3600)

ATTEMPTS = Counter(
    "taskrail_attempts_finished_total",
    "Attempts whose outcome was recorded. job_state READY means that a retry follows.",
    ("task", "outcome", "job_state"),
    registry=REGISTRY,
)
EXECUTION_SECONDS = Histogram(
    "taskrail_attempt_execution_seconds",
    "Time that handlers ran, including the start of their process.",
    ("task",),
    buckets=_EXECUTION_BUCKETS,
    registry=REGISTRY,
)
WAIT_SECONDS = Histogram(
    "taskrail_job_wait_seconds",
    "Time between the moment a job was due and its claim.",
    ("queue",),
    buckets=_WAIT_BUCKETS,
    registry=REGISTRY,
)
ATTEMPTS_LOST = Counter(
    "taskrail_attempts_abandoned_total",
    "Attempts that this worker gave up without an outcome. Their leases expire.",
    ("reason",),
    registry=REGISTRY,
)
STORAGE_FAILURES = Counter(
    "taskrail_worker_storage_failures_total",
    "Database operations that failed and are tried again.",
    ("operation",),
    registry=REGISTRY,
)
SLOTS = Gauge("taskrail_worker_slots", "Execution slots of this worker.", registry=REGISTRY)
SLOTS_IN_USE = Gauge("taskrail_worker_slots_in_use", "Slots that execute a job.", registry=REGISTRY)

# So that a rate can be computed from the first failure on.
for _reason in ("lease_expired", "lease_lost", "shutdown", "stale", "storage", "late_claim"):
    ATTEMPTS_LOST.labels(_reason)
for _operation in ("claim", "heartbeat", "completion"):
    STORAGE_FAILURES.labels(_operation)
