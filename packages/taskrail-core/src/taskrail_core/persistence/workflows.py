"""Publishing workflow definitions, and submitting and repeating runs."""

from dataclasses import asdict, dataclass
from uuid import UUID, uuid4

from pydantic import JsonValue
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as insert_or_ignore
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql import insert

from taskrail_core.domain.errors import (
    UnknownWorkflowError,
    WorkflowStateConflictError,
    WorkflowVersionConflictError,
)
from taskrail_core.domain.jobs import JobEventType, JobState
from taskrail_core.domain.json_values import canonical_hash
from taskrail_core.domain.tasks import TaskManifest
from taskrail_core.domain.workflows import (
    WorkflowDefinition,
    WorkflowEventType,
    WorkflowRunState,
    initial_inputs,
)
from taskrail_core.persistence import models
from taskrail_core.persistence.events import JobEvent, append_job_events, append_run_event
from taskrail_core.persistence.models import Job, WorkflowEdge, WorkflowRun
from taskrail_core.persistence.submissions import IdempotencyScope, reserve_idempotency_key
from taskrail_core.telemetry.tracing import current_trace_parent

SUBMIT_RUN_ACTION = "workflow-runs.submit"
RERUN_ACTION = "workflow-runs.rerun"


@dataclass(frozen=True, slots=True)
class PublishedDefinition:
    definition_id: UUID
    replayed: bool


@dataclass(frozen=True, slots=True)
class SubmittedRun:
    run_id: UUID
    replayed: bool


async def publish_definition(
    session: AsyncSession, definition: WorkflowDefinition
) -> PublishedDefinition:
    """Store a definition. Publishing the same content again returns the existing one.

    Raises ``WorkflowVersionConflictError`` if the version exists with other content.
    """
    table = models.WorkflowDefinition
    # The unique constraint decides a race between two publishers, as for idempotency keys.
    inserted = await session.scalar(
        insert_or_ignore(table)
        .values(
            id=uuid4(),
            name=definition.name,
            version=definition.version,
            nodes=definition.content(),
            content_hash=definition.content_hash(),
        )
        .on_conflict_do_nothing(index_elements=[table.name, table.version])
        .returning(table.id)
    )
    if inserted is not None:
        return PublishedDefinition(inserted, replayed=False)
    existing = (
        await session.execute(
            select(table.id, table.content_hash).where(
                table.name == definition.name, table.version == definition.version
            )
        )
    ).one()
    if existing.content_hash != definition.content_hash():
        raise WorkflowVersionConflictError(
            "this workflow version is already published with a different definition;"
            " publish the change as a new version"
        )
    return PublishedDefinition(existing.id, replayed=True)


async def submit_run(
    session: AsyncSession,
    manifest: TaskManifest,
    *,
    name: str,
    version: int,
    run_input: JsonValue,
    max_input_bytes: int,
    idempotency: IdempotencyScope | None = None,
) -> SubmittedRun:
    """Create a run of an exact definition version and one job for each of its nodes.

    ``run_input`` must come from ``prepare_run_input``. All rows are inserted in the
    caller's transaction, so a run is never visible with only a part of its nodes.
    """
    run_id = uuid4()
    if idempotency is not None:
        # Before anything that can change over time, such as the manifest: a repeated request
        # must keep returning the run that the first one created.
        existing = await reserve_idempotency_key(
            session,
            idempotency,
            action=SUBMIT_RUN_ACTION,
            request_hash=canonical_hash({"name": name, "version": version, "input": run_input}),
            resource_id=run_id,
        )
        if existing is not None:
            return SubmittedRun(existing, replayed=True)
    table = models.WorkflowDefinition
    row = await session.scalar(select(table).where(table.name == name, table.version == version))
    if row is None:
        raise UnknownWorkflowError("no workflow is published with this name and version")
    await _insert_run(
        session,
        manifest,
        row,
        run_id=run_id,
        run_input=run_input,
        max_input_bytes=max_input_bytes,
    )
    return SubmittedRun(run_id, replayed=False)


async def rerun(
    session: AsyncSession,
    manifest: TaskManifest,
    run_id: UUID,
    *,
    max_input_bytes: int,
    idempotency: IdempotencyScope | None = None,
) -> SubmittedRun | None:
    """Start a finished run again as a new run, with the same definition version and input.

    Returns ``None`` if the run does not exist. The original is only read. No lock is needed,
    because a finished run never changes.
    """
    original = await session.get(WorkflowRun, run_id)
    if original is None:
        return None
    if original.state == WorkflowRunState.RUNNING:
        raise WorkflowStateConflictError("only a finished workflow run can be rerun")
    new_id = uuid4()
    if idempotency is not None:
        existing = await reserve_idempotency_key(
            session,
            idempotency,
            action=RERUN_ACTION,
            request_hash=canonical_hash({"run_id": str(run_id)}),
            resource_id=new_id,
        )
        if existing is not None:
            return SubmittedRun(existing, replayed=True)
    await _insert_run(
        session,
        manifest,
        await session.get_one(models.WorkflowDefinition, original.definition_id),
        run_id=new_id,
        run_input=original.input,
        max_input_bytes=max_input_bytes,
        original_run_id=run_id,
    )
    return SubmittedRun(new_id, replayed=False)


async def _insert_run(
    session: AsyncSession,
    manifest: TaskManifest,
    row: models.WorkflowDefinition,
    *,
    run_id: UUID,
    run_input: JsonValue,
    max_input_bytes: int,
    original_run_id: UUID | None = None,
) -> None:
    definition = WorkflowDefinition.from_content(row.name, row.version, row.nodes)
    inputs = initial_inputs(manifest, definition, run_input, max_input_bytes=max_input_bytes)
    trace_parent = current_trace_parent()
    run = WorkflowRun(
        id=run_id,
        definition_id=row.id,
        input=run_input,
        original_run_id=original_run_id,
        trace_parent=trace_parent,
    )
    session.add(run)
    await session.flush()
    metadata: dict[str, JsonValue] = {
        "workflow": row.name,
        "version": row.version,
        "nodes": len(definition.nodes),
    }
    if original_run_id is not None:
        metadata["original_run_id"] = str(original_run_id)
    await append_run_event(session, run_id, WorkflowEventType.SUBMITTED, metadata)

    job_ids = {node.node_id: uuid4() for node in definition.nodes}
    roots: list[dict[str, object]] = []
    dependents: list[dict[str, object]] = []
    events = []
    for node in definition.nodes:
        values = {
            "id": job_ids[node.node_id],
            "workflow_run_id": run_id,
            "node_id": node.node_id,
            "task_name": node.task.name,
            "task_version": node.task.version,
            "queue": node.queue,
            "trace_parent": trace_parent,
            **asdict(node.policy),
        }
        state = JobState.BLOCKED if node.depends_on else JobState.READY
        if state is JobState.READY:
            roots.append(values | {"state": state.value, "input": inputs[node.node_id]})
        else:
            # Without an input: it is resolved when the node is released.
            dependents.append(values | {"state": state.value})
        metadata = {
            "task": str(node.task),
            "queue": node.queue,
            "workflow_run_id": str(run_id),
            "node_id": node.node_id,
            "state": state.value,
        }
        events.append(JobEvent(job_ids[node.node_id], JobEventType.SUBMITTED, metadata))
    for rows in (roots, dependents):
        if rows:
            # As for single jobs, the due time is the database time of the statement.
            await session.execute(insert(Job).values(available_at=func.statement_timestamp()), rows)
    edges = [
        {"workflow_run_id": run_id, "child_node_id": node.node_id, "parent_node_id": parent}
        for node in definition.nodes
        for parent in node.depends_on
    ]
    if edges:
        await session.execute(insert(WorkflowEdge), edges)
    await append_job_events(session, events)
    run.graph_materialized = True
    await session.flush()
