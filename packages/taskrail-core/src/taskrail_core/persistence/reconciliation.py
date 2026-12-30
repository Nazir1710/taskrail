"""Moves workflow runs forward: releases, skips and stops nodes, and finishes runs.

Lock order: the run first, then its jobs in the order of their ids. Workers and the reaper
lock only jobs. Batch claims, heartbeats and recovery skip jobs already locked by another
transaction.
"""

from collections import Counter, defaultdict
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from datetime import timedelta
from uuid import UUID

from pydantic import JsonValue
from sqlalchemy import func, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from taskrail_core.domain.errors import (
    InvalidTaskInputError,
    UnknownTaskError,
    WorkflowStateConflictError,
)
from taskrail_core.domain.jobs import JobEventType, JobState, ensure_transition
from taskrail_core.domain.json_values import canonical_json
from taskrail_core.domain.references import ReferenceNotFoundError, find_references
from taskrail_core.domain.tasks import TaskManifest
from taskrail_core.domain.workflows import (
    WorkflowDefinition,
    WorkflowEventType,
    WorkflowNode,
    WorkflowRunState,
    ensure_run_transition,
    releasable_nodes,
    resolve_input,
    run_state,
    unreachable_nodes,
)
from taskrail_core.persistence import models
from taskrail_core.persistence.cancellations import cancel_locked_jobs
from taskrail_core.persistence.events import JobEvent, append_job_events, append_run_event
from taskrail_core.persistence.models import Job, WorkflowEdge, WorkflowRun

REFERENCE_NOT_FOUND = "reference_not_found"
INVALID_INPUT = "invalid_input"

# SKIP LOCKED divides the runs between replicas. The run that was visited longest ago comes
# first, so a large number of active runs cannot hide one of them.
_LOCK_NEXT_RUN = text("""
    SELECT id
    FROM workflow_runs
    WHERE state = 'RUNNING' AND last_reconciled_at <= statement_timestamp() - :not_within
    ORDER BY last_reconciled_at, id
    LIMIT 1
    FOR UPDATE SKIP LOCKED
""")

_RELEASE = text("""
    UPDATE jobs AS j
    SET state = 'READY',
        input = CAST(r.input AS jsonb),
        available_at = clock_timestamp(),
        updated_at = clock_timestamp()
    FROM unnest(CAST(:job_ids AS uuid[]), CAST(:inputs AS text[])) AS r(job_id, input)
    WHERE j.id = r.job_id
""")

_FAIL = text("""
    UPDATE jobs AS j
    SET state = 'DEAD',
        error_code = r.error_code,
        finished_at = clock_timestamp(),
        updated_at = clock_timestamp()
    FROM unnest(CAST(:job_ids AS uuid[]), CAST(:error_codes AS text[])) AS r(job_id, error_code)
    WHERE j.id = r.job_id
""")


@dataclass(frozen=True, slots=True)
class AdvancedRun:
    """What one visit did to a run. ``failed`` nodes had an input that could not be resolved."""

    run_id: UUID
    state: WorkflowRunState
    released: Sequence[str] = ()
    failed: Sequence[str] = ()
    skipped: Sequence[str] = ()
    # Set by the visit that finished the run, and only by that one.
    duration_seconds: float | None = None
    trace_parent: str | None = None

    @property
    def changed(self) -> bool:
        return self.state is not WorkflowRunState.RUNNING or any(
            (self.released, self.failed, self.skipped)
        )


@dataclass(slots=True)
class _Nodes:
    """The nodes of a locked run. ``states`` is kept up to date with the changes made here."""

    run_id: UUID
    job_ids: dict[str, UUID]
    states: dict[str, JobState]

    def ids(self, node_ids: Collection[str]) -> list[UUID]:
        return [self.job_ids[node_id] for node_id in node_ids]

    def move(self, node_ids: Collection[str], state: JobState) -> None:
        for node_id in node_ids:
            ensure_transition(self.states[node_id], state)
            self.states[node_id] = state


async def lock_next_run(session: AsyncSession, *, not_within: timedelta) -> UUID | None:
    """Lock the active run that was visited longest ago, for ``advance_run``.

    Records the visit. Runs visited ``not_within`` that time are left alone, which bounds how
    often a run without news is written to, whatever the number of replicas.
    """
    run_id: UUID | None = await session.scalar(_LOCK_NEXT_RUN, {"not_within": not_within})
    if run_id is not None:
        await session.execute(
            update(WorkflowRun)
            .where(WorkflowRun.id == run_id)
            .values(last_reconciled_at=func.clock_timestamp())
        )
    return run_id


async def advance_run(
    session: AsyncSession, manifest: TaskManifest, run_id: UUID, *, max_input_bytes: int
) -> AdvancedRun:
    """Do everything that the current states of a locked run's nodes allow.

    Nothing is remembered between visits. Repeating a visit changes nothing, and one that is
    rolled back is made up for by the next.
    """
    run = (
        await session.execute(
            select(
                WorkflowRun.cancel_requested_at.is_not(None).label("cancelling"),
                WorkflowRun.trace_parent,
            ).where(WorkflowRun.id == run_id)
        )
    ).one()
    if run.cancelling:
        state, duration = await _stop(session, run_id)
        return AdvancedRun(run_id, state, duration_seconds=duration, trace_parent=run.trace_parent)

    # Nobody but a cancellation of the single node competes for a blocked job.
    nodes = await _lock_nodes(session, run_id, [JobState.BLOCKED])
    dependencies = defaultdict(list)
    for child, parent in await session.execute(
        select(WorkflowEdge.child_node_id, WorkflowEdge.parent_node_id).where(
            WorkflowEdge.workflow_run_id == run_id
        )
    ):
        dependencies[child].append(parent)

    released: list[str] = []
    failed: list[str] = []
    if releasable := releasable_nodes(nodes.states, dependencies):
        released, failed = await _release(
            session, manifest, nodes, releasable, max_input_bytes=max_input_bytes
        )
    # After the release, because a node that failed there has dependents too.
    skipped = await _skip(session, nodes, unreachable_nodes(nodes.states, dependencies))
    state, duration = await _finish_if_done(session, nodes, cancel_requested=False)
    return AdvancedRun(run_id, state, released, failed, skipped, duration, run.trace_parent)


async def cancel_run(session: AsyncSession, run_id: UUID) -> AdvancedRun | None:
    """Request cancellation of a run and stop its nodes. Returns ``None`` if it does not exist.

    Blocked and ready nodes are cancelled at once. Running ones follow the protocol of single
    jobs, and the run ends when the last of them has. Repeating a request changes nothing. A
    finished run raises ``WorkflowStateConflictError``.
    """
    run = (
        await session.execute(
            select(WorkflowRun.state, WorkflowRun.cancel_requested_at)
            .where(WorkflowRun.id == run_id)
            .with_for_update()
        )
    ).one_or_none()
    if run is None:
        return None
    if run.cancel_requested_at is not None:
        return AdvancedRun(run_id, WorkflowRunState(run.state))
    if run.state != WorkflowRunState.RUNNING:
        raise WorkflowStateConflictError(f"workflow run is already {run.state}")
    await session.execute(
        update(WorkflowRun)
        .where(WorkflowRun.id == run_id)
        .values(cancel_requested_at=func.clock_timestamp(), updated_at=func.clock_timestamp())
    )
    await append_run_event(session, run_id, WorkflowEventType.CANCEL_REQUESTED, {})
    state, duration = await _stop(session, run_id)
    return AdvancedRun(run_id, state, duration_seconds=duration)


async def _stop(session: AsyncSession, run_id: UUID) -> tuple[WorkflowRunState, float | None]:
    nodes = await _lock_nodes(session, run_id, [JobState.BLOCKED, JobState.READY, JobState.RUNNING])
    cancelled = await cancel_locked_jobs(session, nodes.job_ids.values())
    nodes.states |= {
        node_id: cancelled[job_id]
        for node_id, job_id in nodes.job_ids.items()
        if job_id in cancelled
    }
    return await _finish_if_done(session, nodes, cancel_requested=True)


async def _lock_nodes(session: AsyncSession, run_id: UUID, states: Collection[JobState]) -> _Nodes:
    """Lock the run's jobs that are in ``states`` and return all of its nodes."""
    await session.execute(
        select(Job.id)
        .where(Job.workflow_run_id == run_id, Job.state.in_([state.value for state in states]))
        .order_by(Job.id)
        .with_for_update()
    )
    # A separate statement, so that it sees what the previous holders of the locks committed.
    rows = (
        await session.execute(
            select(Job.id, Job.node_id, Job.state)
            .where(Job.workflow_run_id == run_id)
            .order_by(Job.id)
        )
    ).all()
    return _Nodes(
        run_id,
        {str(row.node_id): row.id for row in rows},
        {str(row.node_id): JobState(row.state) for row in rows},
    )


async def _release(
    session: AsyncSession,
    manifest: TaskManifest,
    nodes: _Nodes,
    releasable: Collection[str],
    *,
    max_input_bytes: int,
) -> tuple[list[str], list[str]]:
    row = (
        await session.execute(
            select(models.WorkflowDefinition, WorkflowRun.input)
            .join(WorkflowRun, WorkflowRun.definition_id == models.WorkflowDefinition.id)
            .where(WorkflowRun.id == nodes.run_id)
        )
    ).one()
    stored: models.WorkflowDefinition = row[0]
    definition = WorkflowDefinition.from_content(stored.name, stored.version, stored.nodes)
    templates = [node for node in definition.nodes if node.node_id in releasable]
    # Read from the rows of the finished jobs, which can no longer change.
    outputs = {
        str(node_id): result
        for node_id, result in await session.execute(
            select(Job.node_id, Job.result).where(
                Job.workflow_run_id == nodes.run_id,
                Job.node_id.in_(_referenced_nodes(templates)),
            )
        )
    }
    inputs: dict[str, str] = {}
    failures: dict[str, dict[str, JsonValue]] = {}
    for node in templates:
        try:
            spec = manifest.resolve(node.task.name, node.task.version)
        except UnknownTaskError:
            spec = None  # As with single jobs, the node waits for a worker that knows the task.
        try:
            value = resolve_input(
                node,
                spec,
                run_input=row[1],
                outputs=outputs,
                max_input_bytes=max_input_bytes,
            )
            inputs[node.node_id] = canonical_json(value)
        except ReferenceNotFoundError as exc:
            failures[node.node_id] = {
                "error_code": REFERENCE_NOT_FOUND,
                "reference": exc.reference.describe(),
            }
        except InvalidTaskInputError:
            failures[node.node_id] = {"error_code": INVALID_INPUT}

    if inputs:
        nodes.move(inputs, JobState.READY)
        await session.execute(
            _RELEASE, {"job_ids": nodes.ids(inputs), "inputs": list(inputs.values())}
        )
    if failures:
        nodes.move(failures, JobState.DEAD)
        await session.execute(
            _FAIL,
            {
                "job_ids": nodes.ids(failures),
                "error_codes": [failure["error_code"] for failure in failures.values()],
            },
        )
    await append_job_events(
        session,
        [
            *(JobEvent(job_id, JobEventType.RELEASED) for job_id in nodes.ids(inputs)),
            *(
                JobEvent(
                    nodes.job_ids[node_id],
                    JobEventType.DEAD,
                    {"reason": "input_not_resolved", **failure},
                )
                for node_id, failure in failures.items()
            ),
        ],
    )
    return list(inputs), list(failures)


def _referenced_nodes(templates: Collection[WorkflowNode]) -> set[str]:
    return {
        reference.node
        for template in templates
        for _, reference in find_references(template.input)
        if reference.node is not None
    }


async def _skip(
    session: AsyncSession, nodes: _Nodes, unreachable: dict[str, list[str]]
) -> list[str]:
    if not unreachable:
        return []
    nodes.move(unreachable, JobState.SKIPPED)
    await session.execute(
        update(Job)
        .where(Job.id.in_(nodes.ids(unreachable)))
        .values(
            state=JobState.SKIPPED.value,
            finished_at=func.clock_timestamp(),
            updated_at=func.clock_timestamp(),
        )
        .execution_options(synchronize_session=False)
    )
    await append_job_events(
        session,
        [
            JobEvent(
                nodes.job_ids[node_id],
                JobEventType.SKIPPED,
                {"reason": "dependency_failed", "dependencies": [*parents]},
            )
            for node_id, parents in unreachable.items()
        ],
    )
    return list(unreachable)


async def _finish_if_done(
    session: AsyncSession, nodes: _Nodes, *, cancel_requested: bool
) -> tuple[WorkflowRunState, float | None]:
    """Return the state of the run and, if this finished it, how long the run took."""
    state = run_state(nodes.states.values(), cancel_requested=cancel_requested)
    if state is WorkflowRunState.RUNNING:
        return state, None
    ensure_run_transition(WorkflowRunState.RUNNING, state)
    finished = await session.execute(
        update(WorkflowRun)
        .where(WorkflowRun.id == nodes.run_id)
        .values(
            state=state.value,
            finished_at=func.clock_timestamp(),
            updated_at=func.clock_timestamp(),
        )
        .returning(func.extract("epoch", WorkflowRun.finished_at - WorkflowRun.created_at))
        .execution_options(synchronize_session=False)
    )
    counts = Counter(node_state.value for node_state in nodes.states.values())
    await append_run_event(
        session, nodes.run_id, WorkflowEventType(f"workflow.{state.lower()}"), {"nodes": {**counts}}
    )
    return state, float(finished.scalar_one())
