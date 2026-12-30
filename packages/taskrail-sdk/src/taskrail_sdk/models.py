"""Requests and responses of the TaskRail HTTP API.

The SDK does not import the server. A contract test in the TaskRail repository keeps these
models and the API's in step.
"""

from collections.abc import Mapping, Sequence
from datetime import datetime
from enum import Enum, StrEnum, auto
from typing import Annotated, TypedDict
from uuid import UUID

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    JsonValue,
    PlainValidator,
    SecretStr,
    TypeAdapter,
)


class JobState(StrEnum):
    """Delayed jobs and jobs that wait for a retry are READY with ``available_at`` ahead."""

    BLOCKED = "BLOCKED"
    READY = "READY"
    RUNNING = "RUNNING"
    SUCCEEDED = "SUCCEEDED"
    DEAD = "DEAD"
    SKIPPED = "SKIPPED"
    CANCELLED = "CANCELLED"

    @property
    def is_terminal(self) -> bool:
        return self not in (JobState.BLOCKED, JobState.READY, JobState.RUNNING)


class AttemptOutcome(StrEnum):
    SUCCEEDED = "SUCCEEDED"
    FAILED = "FAILED"
    EXPIRED = "EXPIRED"
    CANCELLED = "CANCELLED"


class WorkflowRunState(StrEnum):
    RUNNING = "RUNNING"
    SUCCEEDED = "SUCCEEDED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"

    @property
    def is_terminal(self) -> bool:
        return self is not WorkflowRunState.RUNNING


class WorkerState(StrEnum):
    ALIVE = "ALIVE"
    LOST = "LOST"
    STOPPED = "STOPPED"


class Role(StrEnum):
    """Each role can do what the one before it can, and more."""

    VIEWER = "viewer"
    SUBMITTER = "submitter"
    OPERATOR = "operator"
    ADMINISTRATOR = "administrator"


# What can be passed as input. Read-only container types, so that for example a dict[str, int]
# is accepted, which the invariant JsonValue would refuse.
type JsonInput = Mapping[str, object] | Sequence[object] | str | float | None


class _InputDefault(Enum):
    OMITTED = auto()


_JSON_VALUE = TypeAdapter(JsonValue)


class ExecutionOptions(TypedDict, total=False):
    """How a job is queued, prioritized, bounded and retried. The server has the defaults."""

    queue: str
    priority: int
    max_attempts: int
    timeout_seconds: float
    retry_initial_delay_seconds: float
    retry_max_delay_seconds: float


def run_input(*path: str | int) -> dict[str, JsonValue]:
    """A reference to a value in the input of a workflow run, for the input of a node."""
    return {"$ref": {"source": "run_input", "path": [*path]}}


def node_output(node: str, *path: str | int) -> dict[str, JsonValue]:
    """A reference to a value in the output of a node that the referring node depends on."""
    return {"$ref": {"source": "node_output", "node": node, "path": [*path]}}


class _Request(BaseModel):
    # A misspelled field in a definition file must not be dropped silently.
    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)


class WorkflowNode(_Request):
    """One task of a workflow. Only the fields that are set are sent."""

    id: str
    task_name: str
    task_version: int
    depends_on: list[str] = Field(default_factory=list)
    input: Annotated[
        JsonInput, PlainValidator(_JSON_VALUE.validate_python, json_schema_input_type=JsonValue)
    ] = Field(default_factory=dict)
    queue: str | None = None
    priority: int | None = None
    max_attempts: int | None = None
    timeout_seconds: float | None = None
    retry_initial_delay_seconds: float | None = None
    retry_max_delay_seconds: float | None = None


class WorkflowDefinition(_Request):
    """A version of a workflow to publish. The server validates the graph."""

    name: str
    version: int
    nodes: list[WorkflowNode]


class _Response(BaseModel):
    # Unknown fields are ignored, so that a newer server does not break an older client.
    model_config = ConfigDict(extra="ignore", frozen=True, hide_input_in_errors=True)


class Page[T](_Response):
    """``next_cursor`` is ``None`` on the last page. ``paginate`` follows it."""

    items: list[T]
    next_cursor: str | None


class SequencePage[T](_Response):
    """A page of a numbered history. ``next_after`` is ``None`` on the last page."""

    items: list[T]
    next_after: int | None


class Health(_Response):
    status: str


class Attempt(_Response):
    attempt_no: int
    worker_id: UUID
    claimed_at: datetime
    finished_at: datetime | None
    outcome: AttemptOutcome | None
    error_code: str | None
    error_detail: str | None


class Event(_Response):
    sequence: int
    event_type: str
    metadata: dict[str, JsonValue]
    occurred_at: datetime


class JobSummary(_Response):
    id: UUID
    task_name: str
    task_version: int
    queue: str
    state: JobState
    priority: int
    available_at: datetime
    attempt_count: int
    max_attempts: int
    timeout_seconds: float
    retry_initial_delay_seconds: float
    retry_max_delay_seconds: float
    error_code: str | None
    cancel_requested_at: datetime | None
    original_job_id: UUID | None
    workflow_run_id: UUID | None
    node_id: str | None
    created_at: datetime
    updated_at: datetime
    finished_at: datetime | None


class Job(JobSummary):
    """``result`` is set once the job has SUCCEEDED. The input of a job is never returned."""

    result: JsonValue
    latest_attempt: Attempt | None


class DeadLetter(JobSummary):
    """``latest_attempt`` is ``None`` for a workflow node that failed before its first attempt."""

    latest_attempt: Attempt | None


class Schedule(_Response):
    id: UUID
    task_name: str
    task_version: int
    queue: str
    cron_expression: str
    misfire_grace_seconds: float
    enabled: bool
    next_due_at: datetime | None
    priority: int
    max_attempts: int
    timeout_seconds: float
    retry_initial_delay_seconds: float
    retry_max_delay_seconds: float
    created_at: datetime
    updated_at: datetime


class Occurrence(_Response):
    scheduled_for: datetime
    job_id: UUID
    created_at: datetime


class WorkerTask(_Response):
    name: str
    version: int


class Worker(_Response):
    id: UUID
    label: str
    state: WorkerState
    queues: list[str]
    tasks: list[WorkerTask]
    slots: int
    active_jobs: int
    started_at: datetime
    last_heartbeat_at: datetime
    shutdown_at: datetime | None


class PublishedWorkflowSummary(_Response):
    id: UUID
    name: str
    version: int
    node_count: int
    created_at: datetime


class PublishedNode(_Response):
    """A node as stored. ``references`` shows where its input comes from, not its constants."""

    id: str
    task_name: str
    task_version: int
    depends_on: list[str]
    references: list[dict[str, JsonValue]]
    queue: str
    priority: int
    max_attempts: int
    timeout_seconds: float
    retry_initial_delay_seconds: float
    retry_max_delay_seconds: float


class PublishedWorkflow(PublishedWorkflowSummary):
    """An immutable version. ``nodes`` come after their dependencies."""

    nodes: list[PublishedNode]


class WorkflowRunSummary(_Response):
    id: UUID
    definition_id: UUID
    workflow_name: str
    workflow_version: int
    state: WorkflowRunState
    node_counts: dict[JobState, int]
    cancel_requested_at: datetime | None
    original_run_id: UUID | None
    created_at: datetime
    updated_at: datetime
    finished_at: datetime | None


class RunNode(JobSummary):
    """A node of a run is a job: ``client.jobs.get(node.id)`` also returns its result."""

    depends_on: list[str]
    latest_attempt: Attempt | None


class WorkflowRun(WorkflowRunSummary):
    nodes: list[RunNode]

    def node(self, node_id: str) -> RunNode:
        """Return the node with this id, or raise ``KeyError``."""
        for node in self.nodes:
            if node.node_id == node_id:
                return node
        raise KeyError(node_id)


class RunEvent(Event):
    """An event of the run, or of the node named by ``node_id``."""

    node_id: str | None
    job_id: UUID | None


class QueueSummary(_Response):
    """Unfinished jobs of one queue. ``waiting`` jobs have a later start or retry time."""

    queue: str
    running: int
    due: int
    waiting: int
    blocked: int
    oldest_due_at: datetime | None
    live_workers: int


class UnservedTask(_Response):
    """Due jobs that no live worker can claim."""

    queue: str
    task_name: str
    task_version: int
    due_jobs: int


class WorkerTotals(_Response):
    alive: int
    lost: int
    stopped: int
    slots: int
    active_jobs: int


class ScheduleTotals(_Response):
    enabled: int
    disabled: int
    next_due_at: datetime | None


class Overview(_Response):
    """Counts from one snapshot of the server's database."""

    generated_at: datetime
    jobs: dict[JobState, int]
    workflow_runs: dict[WorkflowRunState, int]
    queues: tuple[QueueSummary, ...]
    unserved: tuple[UnservedTask, ...]
    workers: WorkerTotals
    schedules: ScheduleTotals


class Task(_Response):
    """A task version that the server accepts, with the JSON Schema of its input."""

    name: str
    version: int
    description: str
    input_schema: dict[str, JsonValue]


class TaskList(_Response):
    items: tuple[Task, ...]


class Principal(_Response):
    """Who the server takes this client for. ``permissions`` can grow in later versions."""

    credential_id: UUID
    name: str
    role: Role
    permissions: tuple[str, ...]
    expires_at: datetime | None


class Credential(_Response):
    """A credential without its key. ``key_hint`` is how the key begins."""

    id: UUID
    name: str
    role: Role
    key_hint: str
    created_at: datetime
    expires_at: datetime | None
    rotated_at: datetime | None
    previous_key_valid_until: datetime | None
    last_used_at: datetime | None
    revoked_at: datetime | None


class IssuedCredential(Credential):
    """Read the key with ``api_key.get_secret_value()``. It is not shown when printed."""

    api_key: SecretStr


class StatisticsBucket(_Response):
    """Jobs that ended in one period, by their final state."""

    start: datetime
    succeeded: int
    dead: int
    cancelled: int


class LatencySummary(_Response):
    """Seconds. ``p50`` and ``p95`` are ``None`` if there are no samples."""

    samples: int
    p50: float | None
    p95: float | None


class Statistics(_Response):
    """What finished in a recent window, from the server's stored history."""

    since: datetime
    until: datetime
    bucket_seconds: float
    buckets: tuple[StatisticsBucket, ...]
    attempts: dict[AttemptOutcome, int]
    execution: LatencySummary
    waiting: LatencySummary
    workflow_runs: dict[WorkflowRunState, int]
    workflow_duration: LatencySummary
