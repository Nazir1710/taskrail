"""Response models of the routes that exist for the dashboard."""

from dataclasses import asdict
from datetime import datetime
from typing import Self

from pydantic import BaseModel, JsonValue

from taskrail_core.domain.jobs import AttemptOutcome, JobState
from taskrail_core.domain.tasks import TaskSpec
from taskrail_core.domain.workers import WorkerState
from taskrail_core.domain.workflows import WorkflowRunState
from taskrail_core.persistence.overview import Overview
from taskrail_core.persistence.statistics import Statistics


class QueueSummary(BaseModel):
    """Unfinished jobs of one queue. ``waiting`` jobs have a later start or retry time."""

    queue: str
    running: int
    due: int
    waiting: int
    blocked: int
    oldest_due_at: datetime | None
    live_workers: int


class UnservedTask(BaseModel):
    """Due jobs that no live worker can claim."""

    queue: str
    task_name: str
    task_version: int
    due_jobs: int


class WorkerTotals(BaseModel):
    """``slots`` and ``active_jobs`` count live workers only."""

    alive: int
    lost: int
    stopped: int
    slots: int
    active_jobs: int


class ScheduleTotals(BaseModel):
    enabled: int
    disabled: int
    next_due_at: datetime | None


class OverviewResponse(BaseModel):
    """Counts from one snapshot of the database, taken at ``generated_at``."""

    generated_at: datetime
    jobs: dict[JobState, int]
    workflow_runs: dict[WorkflowRunState, int]
    queues: list[QueueSummary]
    unserved: list[UnservedTask]
    workers: WorkerTotals
    schedules: ScheduleTotals

    @classmethod
    def from_overview(cls, overview: Overview) -> Self:
        return cls(
            generated_at=overview.generated_at,
            jobs=overview.jobs,
            workflow_runs=overview.workflow_runs,
            queues=[QueueSummary(**asdict(queue)) for queue in overview.queues],
            unserved=[UnservedTask(**asdict(task)) for task in overview.unserved],
            workers=WorkerTotals(
                alive=overview.workers[WorkerState.ALIVE],
                lost=overview.workers[WorkerState.LOST],
                stopped=overview.workers[WorkerState.STOPPED],
                slots=overview.live_slots,
                active_jobs=overview.live_active_jobs,
            ),
            schedules=ScheduleTotals(
                enabled=overview.enabled_schedules,
                disabled=overview.disabled_schedules,
                next_due_at=overview.next_due_at,
            ),
        )


class TaskResponse(BaseModel):
    """A task version that the API accepts, with the JSON Schema of its input."""

    name: str
    version: int
    description: str
    input_schema: dict[str, JsonValue]

    @classmethod
    def from_spec(cls, spec: TaskSpec) -> Self:
        return cls(
            name=spec.ref.name,
            version=spec.ref.version,
            description=spec.description,
            input_schema=spec.input_model.model_json_schema(),
        )


class TaskList(BaseModel):
    items: list[TaskResponse]


class StatisticsBucket(BaseModel):
    """Jobs that ended in one period, by their final state."""

    start: datetime
    succeeded: int
    dead: int
    cancelled: int


class LatencySummary(BaseModel):
    """Seconds. The percentiles are null without samples, which is not the same as zero."""

    samples: int
    p50: float | None
    p95: float | None


class StatisticsResponse(BaseModel):
    """``execution`` covers attempts that succeeded or failed, ``waiting`` the time between the
    moment a job was due and its last claim, ``workflow_duration`` whole runs.
    """

    since: datetime
    until: datetime
    bucket_seconds: float
    buckets: list[StatisticsBucket]
    attempts: dict[AttemptOutcome, int]
    execution: LatencySummary
    waiting: LatencySummary
    workflow_runs: dict[WorkflowRunState, int]
    workflow_duration: LatencySummary

    @classmethod
    def from_statistics(cls, statistics: Statistics) -> Self:
        values = asdict(statistics)
        width = values.pop("bucket_width")
        return cls(**values, bucket_seconds=width.total_seconds())
