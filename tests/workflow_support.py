"""Build, submit and drive workflows without worker or maintenance processes."""

from collections.abc import Collection, Mapping, Sequence
from datetime import timedelta
from uuid import UUID

from pydantic import JsonValue
from sqlalchemy.ext.asyncio import AsyncSession

from support import claim, complete, fetch_all
from taskrail_core.domain.jobs import ClaimedJob, Success
from taskrail_core.domain.policy import DEFAULT_POLICY, ExecutionPolicy
from taskrail_core.domain.tasks import TaskManifest, TaskRef
from taskrail_core.domain.workflows import (
    GraphLimits,
    WorkflowDefinition,
    WorkflowNode,
    prepare_definition,
)
from taskrail_core.manifest import ECHO_V1, MANIFEST, SUM_V2
from taskrail_core.persistence.engine import SessionFactory
from taskrail_core.persistence.reconciliation import (
    AdvancedRun,
    advance_run,
    cancel_run,
    lock_next_run,
)
from taskrail_core.persistence.submissions import IdempotencyScope
from taskrail_core.persistence.workflows import SubmittedRun, publish_definition, rerun, submit_run

MAX_INPUT = 256 * 1024
DIAMOND = {"a": [], "b": ["a"], "c": ["a"], "d": ["b", "c"]}


def output(node: str, *path: str | int) -> JsonValue:
    return {"$ref": {"source": "node_output", "node": node, "path": [*path]}}


def run_input(*path: str | int) -> JsonValue:
    return {"$ref": {"source": "run_input", "path": [*path]}}


def node(
    node_id: str,
    depends_on: Sequence[str] = (),
    task_input: JsonValue = None,
    *,
    task: TaskRef = ECHO_V1,
    policy: ExecutionPolicy = DEFAULT_POLICY,
) -> WorkflowNode:
    default: JsonValue = {"message": node_id}
    return WorkflowNode(
        node_id,
        task,
        default if task_input is None else task_input,
        tuple(depends_on),
        policy=policy,
    )


def total(node_id: str, depends_on: Sequence[str] = (), values: JsonValue = None) -> WorkflowNode:
    """A node that adds numbers, by default the totals of its dependencies."""
    default: JsonValue = [output(parent, "total") for parent in depends_on] or [1]
    return node(node_id, depends_on, {"values": default if values is None else values}, task=SUM_V2)


def graph(edges: Mapping[str, Sequence[str]]) -> list[WorkflowNode]:
    return [node(node_id, parents) for node_id, parents in edges.items()]


def define(
    nodes: Sequence[WorkflowNode],
    *,
    name: str = "test.workflow",
    version: int = 1,
    limits: GraphLimits | None = None,
    manifest: TaskManifest = MANIFEST,
) -> WorkflowDefinition:
    return prepare_definition(
        manifest,
        name=name,
        version=version,
        nodes=nodes,
        limits=limits or GraphLimits(),
        max_input_bytes=MAX_INPUT,
    )


async def publish(
    sessions: SessionFactory, nodes: Sequence[WorkflowNode], *, version: int = 1
) -> None:
    async with sessions.begin() as session:
        await publish_definition(session, define(nodes, version=version))


async def start(
    sessions: SessionFactory,
    nodes: Sequence[WorkflowNode] | None = None,
    task_input: JsonValue = None,
    *,
    key: str | None = None,
    version: int = 1,
) -> SubmittedRun:
    """Submit a run, after publishing ``nodes`` if they are given."""
    if nodes is not None:
        await publish(sessions, nodes, version=version)
    async with sessions.begin() as session:
        return await submit_run(
            session,
            MANIFEST,
            name="test.workflow",
            version=version,
            run_input={} if task_input is None else task_input,
            max_input_bytes=MAX_INPUT,
            idempotency=IdempotencyScope("local", key) if key else None,
        )


async def repeat(
    sessions: SessionFactory, run_id: UUID, *, key: str | None = None
) -> SubmittedRun | None:
    async with sessions.begin() as session:
        return await rerun(
            session,
            MANIFEST,
            run_id,
            max_input_bytes=MAX_INPUT,
            idempotency=IdempotencyScope("local", key) if key else None,
        )


async def stop(sessions: SessionFactory, run_id: UUID) -> bool:
    async with sessions.begin() as session:
        return await cancel_run(session, run_id) is not None


async def reconcile_in(session: AsyncSession) -> AdvancedRun | None:
    run_id = await lock_next_run(session, not_within=timedelta(0))
    if run_id is None:
        return None
    return await advance_run(session, MANIFEST, run_id, max_input_bytes=MAX_INPUT)


async def reconcile(sessions: SessionFactory) -> AdvancedRun | None:
    """Visit the active run that was visited longest ago."""
    async with sessions.begin() as session:
        return await reconcile_in(session)


async def claim_nodes(sessions: SessionFactory, *, limit: int = 100) -> dict[str, ClaimedJob]:
    """Claim everything that is ready, by node id. For databases with a single run."""
    claims = {job.job_id: job for job in await claim(sessions, limit=limit)}
    names = await fetch_all(
        sessions, "SELECT node_id, id FROM jobs WHERE id = ANY(:ids)", ids=list(claims)
    )
    return {str(name): claims[UUID(str(job_id))] for name, job_id in names}


async def succeed(
    sessions: SessionFactory, claims: Collection[ClaimedJob], result: JsonValue = None
) -> None:
    for claimed in claims:
        await complete(sessions, claimed, Success({"total": 1} if result is None else result))


async def node_states(sessions: SessionFactory, run_id: UUID | None = None) -> dict[str, str]:
    rows = await fetch_all(
        sessions,
        "SELECT node_id, state FROM jobs"
        " WHERE workflow_run_id = coalesce(CAST(:run_id AS uuid), workflow_run_id) ORDER BY 1",
        run_id=run_id,
    )
    return {str(name): str(state) for name, state in rows}


async def run_states(sessions: SessionFactory) -> list[object]:
    rows = await fetch_all(sessions, "SELECT state FROM workflow_runs ORDER BY created_at, id")
    return [row[0] for row in rows]


async def assert_workflow_invariants(sessions: SessionFactory) -> None:
    """What must hold for every run at any time, whatever happened before."""
    started_too_early = await fetch_all(
        sessions,
        """
        SELECT child.id FROM workflow_edges e
        JOIN jobs child ON child.workflow_run_id = e.workflow_run_id
            AND child.node_id = e.child_node_id
        JOIN jobs parent ON parent.workflow_run_id = e.workflow_run_id
            AND parent.node_id = e.parent_node_id
        LEFT JOIN execution_events released ON released.entity_id = child.id
            AND released.event_type = 'job.released'
        WHERE (released.id IS NOT NULL OR child.attempt_count > 0)
          AND (parent.state <> 'SUCCEEDED' OR released.occurred_at < parent.finished_at)
        """,
    )
    assert started_too_early == []
    wrong_state = await fetch_all(
        sessions,
        """
        SELECT r.id, r.state FROM workflow_runs r JOIN jobs j ON j.workflow_run_id = r.id
        GROUP BY r.id
        HAVING (r.state <> 'RUNNING' AND count(j.finished_at) < count(*))
            OR (r.state = 'SUCCEEDED') <> (r.finished_at IS NOT NULL
                AND r.cancel_requested_at IS NULL AND bool_and(j.state = 'SUCCEEDED'))
        """,
    )
    assert wrong_state == []
    repeated = await fetch_all(
        sessions,
        """
        SELECT entity_id, event_type FROM execution_events
        WHERE event_type IN ('job.submitted', 'job.released', 'job.skipped')
           OR event_type LIKE 'workflow.%'
        GROUP BY entity_id, event_type HAVING count(*) > 1
        """,
    )
    assert repeated == []
