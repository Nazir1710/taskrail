"""Request and response models of the workflow routes.

Like the inputs of jobs, those of nodes and runs are never returned. A definition shows which
values a node refers to, but not the constants next to them.
"""

from collections.abc import Sequence
from dataclasses import asdict
from datetime import datetime
from typing import Annotated, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, JsonValue

from taskrail_api.schemas import (
    AttemptResponse,
    EventResponse,
    JobSummary,
    PolicyFields,
    QueueName,
    TaskName,
)
from taskrail_core.domain.jobs import JobState
from taskrail_core.domain.references import find_references
from taskrail_core.domain.tasks import TASK_VERSION_MAX, TaskRef
from taskrail_core.domain.workflows import (
    NODE_ID_MAX_LENGTH,
    NODE_ID_PATTERN,
    WorkflowDefinition,
    WorkflowNode,
    WorkflowRunState,
)
from taskrail_core.persistence import models
from taskrail_core.persistence.workflow_queries import RunNode, RunSummary

type NodeId = Annotated[
    str, Field(min_length=1, max_length=NODE_ID_MAX_LENGTH, pattern=NODE_ID_PATTERN)
]
type Version = Annotated[int, Field(ge=1, le=TASK_VERSION_MAX, strict=True)]


class WorkflowNodeRequest(PolicyFields):
    id: NodeId
    task_name: TaskName
    task_version: Version
    depends_on: list[NodeId] = Field(default_factory=list)
    queue: QueueName = "default"
    input: JsonValue = Field(default_factory=dict)

    def node(self) -> WorkflowNode:
        return WorkflowNode(
            node_id=self.id,
            task=TaskRef(self.task_name, self.task_version),
            input=self.input,
            depends_on=tuple(self.depends_on),
            queue=self.queue,
            policy=self.policy(),
        )


class PublishWorkflowRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: TaskName
    version: Version
    nodes: list[WorkflowNodeRequest]


class SubmitWorkflowRunRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    workflow_name: TaskName
    workflow_version: Version
    input: JsonValue = Field(default_factory=dict)


class DefinitionSummary(BaseModel):
    id: UUID
    name: str
    version: int
    node_count: int
    created_at: datetime

    @classmethod
    def from_row(cls, row: models.WorkflowDefinition, node_count: int) -> Self:
        return cls(
            id=row.id,
            name=row.name,
            version=row.version,
            node_count=node_count,
            created_at=row.created_at,
        )


class DefinitionPage(BaseModel):
    items: list[DefinitionSummary]
    next_cursor: str | None


class DefinitionNodeResponse(BaseModel):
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

    @classmethod
    def from_node(cls, node: WorkflowNode) -> Self:
        return cls(
            id=node.node_id,
            task_name=node.task.name,
            task_version=node.task.version,
            depends_on=list(node.depends_on),
            references=[reference.describe() for _, reference in find_references(node.input)],
            queue=node.queue,
            **asdict(node.policy),
        )


class DefinitionResponse(DefinitionSummary):
    """``nodes`` are ordered so that each comes after its dependencies."""

    nodes: list[DefinitionNodeResponse]

    @classmethod
    def from_model(cls, row: models.WorkflowDefinition) -> Self:
        definition = WorkflowDefinition.from_content(row.name, row.version, row.nodes)
        return cls(
            **DefinitionSummary.from_row(row, len(definition.nodes)).model_dump(),
            nodes=[DefinitionNodeResponse.from_node(node) for node in definition.nodes],
        )


class RunSummaryResponse(BaseModel):
    """``node_counts`` has the number of nodes in each state that occurs."""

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

    @classmethod
    def from_summary(cls, summary: RunSummary) -> Self:
        run = summary.run
        return cls(
            id=run.id,
            definition_id=run.definition_id,
            workflow_name=summary.name,
            workflow_version=summary.version,
            state=WorkflowRunState(run.state),
            node_counts=summary.node_counts,
            cancel_requested_at=run.cancel_requested_at,
            original_run_id=run.original_run_id,
            created_at=run.created_at,
            updated_at=run.updated_at,
            finished_at=run.finished_at,
        )


class RunPage(BaseModel):
    items: list[RunSummaryResponse]
    next_cursor: str | None


class RunNodeResponse(JobSummary):
    """A node is a job: ``id`` works with the job endpoints, which also return its result."""

    depends_on: list[str]
    latest_attempt: AttemptResponse | None

    @classmethod
    def from_node(cls, node: RunNode) -> Self:
        attempt = AttemptResponse.from_model(node.attempt) if node.attempt is not None else None
        return cls(
            **JobSummary.from_model(node.job).model_dump(),
            depends_on=list(node.depends_on),
            latest_attempt=attempt,
        )


class RunResponse(RunSummaryResponse):
    nodes: list[RunNodeResponse]

    @classmethod
    def from_run(cls, summary: RunSummary, nodes: Sequence[RunNode]) -> Self:
        return cls(
            **RunSummaryResponse.from_summary(summary).model_dump(),
            nodes=[RunNodeResponse.from_node(node) for node in nodes],
        )


class RunEventResponse(EventResponse):
    """An event of the run, or of the node named by ``node_id``. ``sequence`` counts per entity."""

    node_id: str | None
    job_id: UUID | None

    @classmethod
    def from_row(cls, event: models.ExecutionEvent, node_id: str | None) -> Self:
        return cls(
            **EventResponse.from_model(event).model_dump(),
            node_id=node_id,
            job_id=event.entity_id if node_id is not None else None,
        )


class RunEventPage(BaseModel):
    items: list[RunEventResponse]
    next_cursor: str | None
