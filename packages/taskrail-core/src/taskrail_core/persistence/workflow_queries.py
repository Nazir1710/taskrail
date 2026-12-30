"""Read-only workflow queries with keyset pagination."""

from collections import Counter, defaultdict
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from sqlalchemy import Select, and_, func, or_, select, tuple_
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import defer

from taskrail_core.domain.jobs import JobState
from taskrail_core.domain.workflows import WorkflowRunState
from taskrail_core.persistence.models import (
    ExecutionEvent,
    Job,
    JobAttempt,
    WorkflowDefinition,
    WorkflowEdge,
    WorkflowRun,
)


@dataclass(frozen=True, slots=True)
class RunSummary:
    run: WorkflowRun
    name: str
    version: int
    node_counts: dict[JobState, int]


@dataclass(frozen=True, slots=True)
class RunNode:
    job: Job
    attempt: JobAttempt | None
    depends_on: Sequence[str]


async def get_definition(session: AsyncSession, definition_id: UUID) -> WorkflowDefinition | None:
    return await session.get(WorkflowDefinition, definition_id)


async def list_definitions(
    session: AsyncSession,
    *,
    limit: int,
    name: str | None = None,
    version: int | None = None,
    before: tuple[datetime, UUID] | None = None,
) -> Sequence[tuple[WorkflowDefinition, int]]:
    """Return definitions with their number of nodes, most recently published first."""
    query = (
        select(WorkflowDefinition, func.jsonb_array_length(WorkflowDefinition.nodes))
        .options(defer(WorkflowDefinition.nodes, raiseload=True))
        .order_by(WorkflowDefinition.created_at.desc(), WorkflowDefinition.id.desc())
        .limit(limit)
    )
    if name is not None:
        query = query.where(WorkflowDefinition.name == name)
    if version is not None:
        query = query.where(WorkflowDefinition.version == version)
    if before is not None:
        query = query.where(tuple_(WorkflowDefinition.created_at, WorkflowDefinition.id) < before)
    return [(definition, nodes) for definition, nodes in await session.execute(query)]


def _runs() -> Select[WorkflowRun, str, int]:
    return (
        select(WorkflowRun, WorkflowDefinition.name, WorkflowDefinition.version)
        .join(WorkflowDefinition, WorkflowDefinition.id == WorkflowRun.definition_id)
        .options(defer(WorkflowRun.input, raiseload=True))
        .execution_options(populate_existing=True)
    )


async def run_exists(session: AsyncSession, run_id: UUID) -> bool:
    query = select(WorkflowRun.id).where(WorkflowRun.id == run_id)
    return await session.scalar(query) is not None


async def get_run(
    session: AsyncSession, run_id: UUID
) -> tuple[RunSummary, Sequence[RunNode]] | None:
    # The run first: its nodes are then at least as new, so a finished run never appears with
    # an unfinished node.
    row = (await session.execute(_runs().where(WorkflowRun.id == run_id))).one_or_none()
    if row is None:
        return None
    nodes = await _list_nodes(session, run_id)
    counts = Counter(JobState(node.job.state) for node in nodes)
    return RunSummary(row[0], row[1], row[2], dict(sorted(counts.items()))), nodes


async def list_runs(
    session: AsyncSession,
    *,
    limit: int,
    state: WorkflowRunState | None = None,
    name: str | None = None,
    version: int | None = None,
    original_run_id: UUID | None = None,
    before: tuple[datetime, UUID] | None = None,
) -> Sequence[RunSummary]:
    """Return runs newest first, starting strictly after the ``before`` position."""
    query = _runs().order_by(WorkflowRun.created_at.desc(), WorkflowRun.id.desc()).limit(limit)
    if state is not None:
        query = query.where(WorkflowRun.state == state.value)
    if name is not None:
        query = query.where(WorkflowDefinition.name == name)
    if version is not None:
        query = query.where(WorkflowDefinition.version == version)
    if original_run_id is not None:
        query = query.where(WorkflowRun.original_run_id == original_run_id)
    if before is not None:
        query = query.where(tuple_(WorkflowRun.created_at, WorkflowRun.id) < before)
    rows = (await session.execute(query)).all()
    counts = await _count_nodes(session, [row[0].id for row in rows])
    return [RunSummary(row[0], row[1], row[2], counts[row[0].id]) for row in rows]


async def _count_nodes(
    session: AsyncSession, run_ids: Collection[UUID]
) -> dict[UUID, dict[JobState, int]]:
    counts: dict[UUID, dict[JobState, int]] = {run_id: {} for run_id in run_ids}
    for run_id, state, count in await session.execute(
        select(Job.workflow_run_id, Job.state, func.count())
        .where(Job.workflow_run_id.in_(run_ids))
        .group_by(Job.workflow_run_id, Job.state)
        .order_by(Job.state)
    ):
        if run_id is not None:
            counts[run_id][JobState(state)] = count
    return counts


async def _list_nodes(session: AsyncSession, run_id: UUID) -> Sequence[RunNode]:
    dependencies = defaultdict(list)
    for child, parent in await session.execute(
        select(WorkflowEdge.child_node_id, WorkflowEdge.parent_node_id)
        .where(WorkflowEdge.workflow_run_id == run_id)
        .order_by(WorkflowEdge.child_node_id, WorkflowEdge.parent_node_id)
    ):
        dependencies[child].append(parent)
    rows = await session.execute(
        select(Job, JobAttempt)
        .outerjoin(
            JobAttempt,
            and_(JobAttempt.job_id == Job.id, JobAttempt.attempt_no == Job.attempt_count),
        )
        .where(Job.workflow_run_id == run_id)
        .options(defer(Job.input, raiseload=True), defer(Job.result, raiseload=True))
        .order_by(Job.node_id)
        .execution_options(populate_existing=True)
    )
    return [RunNode(job, attempt, dependencies[str(job.node_id)]) for job, attempt in rows]


async def list_run_events(
    session: AsyncSession,
    run_id: UUID,
    *,
    limit: int,
    after: tuple[datetime, UUID] | None = None,
) -> Sequence[tuple[ExecutionEvent, str | None]]:
    """Return the events of a run and of its nodes, oldest first, with the node's id.

    The order is that of the database clock. An event can turn up before one that was already
    returned if its transaction took longer to commit, so do not page through the history of an
    active run to follow it. That of a finished run no longer changes.
    """
    query = (
        select(ExecutionEvent, Job.node_id)
        .outerjoin(
            Job, and_(ExecutionEvent.entity_type == "job", Job.id == ExecutionEvent.entity_id)
        )
        .where(
            or_(
                and_(
                    ExecutionEvent.entity_type == "workflow_run",
                    ExecutionEvent.entity_id == run_id,
                ),
                and_(
                    ExecutionEvent.entity_type == "job",
                    ExecutionEvent.entity_id.in_(
                        select(Job.id).where(Job.workflow_run_id == run_id)
                    ),
                ),
            )
        )
        .order_by(ExecutionEvent.occurred_at, ExecutionEvent.id)
        .limit(limit)
    )
    if after is not None:
        query = query.where(tuple_(ExecutionEvent.occurred_at, ExecutionEvent.id) > after)
    return [(event, node_id) for event, node_id in await session.execute(query)]
