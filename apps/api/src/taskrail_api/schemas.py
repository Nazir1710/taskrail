"""Public request and response models."""

from dataclasses import asdict
from datetime import UTC, datetime
from typing import Annotated, Self
from uuid import UUID

from pydantic import (
    AfterValidator,
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    JsonValue,
    model_validator,
)

from taskrail_core.domain.cron import (
    CRON_MAX_LENGTH,
    MISFIRE_GRACE_SECONDS_DEFAULT,
    MISFIRE_GRACE_SECONDS_MAX,
    CronExpression,
)
from taskrail_core.domain.jobs import AttemptOutcome, JobState
from taskrail_core.domain.policy import (
    DEFAULT_POLICY,
    MAX_ATTEMPTS_LIMIT,
    PRIORITY_MAX,
    PRIORITY_MIN,
    RETRY_DELAY_SECONDS_MAX,
    TIMEOUT_SECONDS_MAX,
    TIMEOUT_SECONDS_MIN,
    ExecutionPolicy,
)
from taskrail_core.domain.tasks import (
    QUEUE_MAX_LENGTH,
    QUEUE_PATTERN,
    TASK_NAME_MAX_LENGTH,
    TASK_NAME_PATTERN,
    TASK_VERSION_MAX,
)
from taskrail_core.domain.workers import WorkerState
from taskrail_core.persistence.models import (
    ExecutionEvent,
    Job,
    JobAttempt,
    Schedule,
    ScheduleOccurrence,
)
from taskrail_core.persistence.workers import WorkerStatus

type QueueName = Annotated[
    str, Field(min_length=1, max_length=QUEUE_MAX_LENGTH, pattern=QUEUE_PATTERN)
]
type TaskName = Annotated[
    str, Field(min_length=1, max_length=TASK_NAME_MAX_LENGTH, pattern=TASK_NAME_PATTERN)
]


def _in_utc(value: datetime) -> datetime:
    try:
        return value.astimezone(UTC)
    except OverflowError as exc:
        raise ValueError("is out of range") from exc


def _check_cron(value: str) -> str:
    return CronExpression(value).text


type UtcDatetime = Annotated[AwareDatetime, AfterValidator(_in_utc)]
type CronText = Annotated[str, Field(max_length=CRON_MAX_LENGTH), AfterValidator(_check_cron)]
type Priority = Annotated[int, Field(ge=PRIORITY_MIN, le=PRIORITY_MAX, strict=True)]
type MaxAttempts = Annotated[int, Field(ge=1, le=MAX_ATTEMPTS_LIMIT, strict=True)]
type TimeoutSeconds = Annotated[
    float, Field(ge=TIMEOUT_SECONDS_MIN, le=TIMEOUT_SECONDS_MAX, allow_inf_nan=False)
]
type RetryDelaySeconds = Annotated[
    float, Field(ge=0, le=RETRY_DELAY_SECONDS_MAX, allow_inf_nan=False)
]
type GraceSeconds = Annotated[float, Field(ge=0, le=MISFIRE_GRACE_SECONDS_MAX, allow_inf_nan=False)]


class PolicyFields(BaseModel):
    """The fields of ``ExecutionPolicy`` in requests that create something."""

    model_config = ConfigDict(extra="forbid")

    priority: Priority = DEFAULT_POLICY.priority
    max_attempts: MaxAttempts = DEFAULT_POLICY.max_attempts
    timeout_seconds: TimeoutSeconds = DEFAULT_POLICY.timeout_seconds
    retry_initial_delay_seconds: RetryDelaySeconds = DEFAULT_POLICY.retry_initial_delay_seconds
    retry_max_delay_seconds: RetryDelaySeconds = DEFAULT_POLICY.retry_max_delay_seconds

    @model_validator(mode="after")
    def _check_policy(self) -> Self:
        self.policy()
        return self

    def policy(self) -> ExecutionPolicy:
        return ExecutionPolicy(**{name: getattr(self, name) for name in asdict(DEFAULT_POLICY)})


class SubmitJobRequest(PolicyFields):
    task_name: TaskName
    task_version: int = Field(ge=1, le=TASK_VERSION_MAX, strict=True)
    queue: QueueName = "default"
    input: JsonValue = Field(default_factory=dict)
    run_at: UtcDatetime | None = None


class CreateScheduleRequest(PolicyFields):
    task_name: TaskName
    task_version: int = Field(ge=1, le=TASK_VERSION_MAX, strict=True)
    queue: QueueName = "default"
    input: JsonValue = Field(default_factory=dict)
    cron_expression: CronText
    misfire_grace_seconds: GraceSeconds = MISFIRE_GRACE_SECONDS_DEFAULT
    enabled: bool = Field(default=True, strict=True)


class UpdateScheduleRequest(BaseModel):
    """Only the fields that are present change. The combined result is then validated like a
    ``CreateScheduleRequest``."""

    model_config = ConfigDict(extra="forbid")

    queue: QueueName | None = None
    input: JsonValue = None
    priority: Priority | None = None
    max_attempts: MaxAttempts | None = None
    timeout_seconds: TimeoutSeconds | None = None
    retry_initial_delay_seconds: RetryDelaySeconds | None = None
    retry_max_delay_seconds: RetryDelaySeconds | None = None
    cron_expression: CronText | None = None
    misfire_grace_seconds: GraceSeconds | None = None
    enabled: Annotated[bool, Field(strict=True)] | None = None

    @model_validator(mode="after")
    def _check_presence(self) -> Self:
        if not self.model_fields_set:
            raise ValueError("at least one field is required")
        if any(getattr(self, name) is None for name in self.model_fields_set):
            raise ValueError("leave a field out instead of setting it to null")
        return self


class AttemptResponse(BaseModel):
    attempt_no: int
    worker_id: UUID
    claimed_at: datetime
    finished_at: datetime | None
    outcome: AttemptOutcome | None
    error_code: str | None
    error_detail: str | None

    @classmethod
    def from_model(cls, attempt: JobAttempt) -> Self:
        response = cls.model_validate(attempt, from_attributes=True)
        if response.error_code == "task_error":
            # Earlier workers stored the original handler message.
            response.error_detail = None
        return response


class JobSummary(BaseModel):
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

    @classmethod
    def from_model(cls, job: Job) -> Self:
        return cls.model_validate(job, from_attributes=True)


class JobResponse(JobSummary):
    result: JsonValue
    latest_attempt: AttemptResponse | None = None

    @classmethod
    def from_job(cls, job: Job, latest_attempt: JobAttempt | None) -> Self:
        response = cls.from_model(job)
        if latest_attempt is not None:
            response.latest_attempt = AttemptResponse.from_model(latest_attempt)
        return response


class JobPage(BaseModel):
    items: list[JobSummary]
    next_cursor: str | None


class DeadLetterResponse(JobSummary):
    """``latest_attempt`` is empty for a workflow node whose input could not be resolved."""

    latest_attempt: AttemptResponse | None

    @classmethod
    def from_row(cls, job: Job, attempt: JobAttempt | None) -> Self:
        # The job row has no attribute for the attempt, so it is validated without it first.
        summary = JobSummary.from_model(job).model_dump()
        latest = AttemptResponse.from_model(attempt) if attempt is not None else None
        return cls(**summary, latest_attempt=latest)


class DeadLetterPage(BaseModel):
    items: list[DeadLetterResponse]
    next_cursor: str | None


class ScheduleResponse(BaseModel):
    """Like a job's, the stored input is never returned."""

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

    @classmethod
    def from_model(cls, schedule: Schedule) -> Self:
        return cls.model_validate(schedule, from_attributes=True)


class SchedulePage(BaseModel):
    items: list[ScheduleResponse]
    next_cursor: str | None


class OccurrenceResponse(BaseModel):
    scheduled_for: datetime
    job_id: UUID
    created_at: datetime

    @classmethod
    def from_model(cls, occurrence: ScheduleOccurrence) -> Self:
        return cls.model_validate(occurrence, from_attributes=True)


class OccurrencePage(BaseModel):
    items: list[OccurrenceResponse]
    next_cursor: str | None


class AttemptPage(BaseModel):
    items: list[AttemptResponse]
    next_after: int | None


class EventResponse(BaseModel):
    sequence: int
    event_type: str
    metadata: dict[str, JsonValue]
    occurred_at: datetime

    @classmethod
    def from_model(cls, event: ExecutionEvent) -> Self:
        return cls(
            sequence=event.entity_sequence,
            event_type=event.event_type,
            metadata=event.event_metadata,
            occurred_at=event.occurred_at,
        )


class EventPage(BaseModel):
    items: list[EventResponse]
    next_after: int | None


class WorkerTask(BaseModel):
    name: str
    version: int


class WorkerResponse(BaseModel):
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

    @classmethod
    def from_status(cls, status: WorkerStatus) -> Self:
        worker = status.worker
        return cls(
            id=worker.incarnation_id,
            label=worker.label,
            state=status.state,
            queues=worker.queues,
            tasks=[WorkerTask.model_validate(task) for task in worker.tasks],
            slots=worker.slots,
            active_jobs=status.active_jobs,
            started_at=worker.started_at,
            last_heartbeat_at=worker.last_heartbeat_at,
            shutdown_at=worker.shutdown_at,
        )


class WorkerPage(BaseModel):
    items: list[WorkerResponse]
    next_cursor: str | None


class HealthResponse(BaseModel):
    status: str
