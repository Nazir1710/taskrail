"""Workflow definition and workflow run routes."""

import logging
from http import HTTPStatus
from typing import Annotated
from uuid import UUID

from fastapi import Depends, Query, Response
from sqlalchemy.ext.asyncio import AsyncSession

from taskrail_api.access import requires
from taskrail_api.errors import ApiError, ErrorResponse
from taskrail_api.metrics import ApiMetrics
from taskrail_api.pagination import decode_cursor, encode_cursor
from taskrail_api.routes import (
    Admitted,
    Cursor,
    Idempotency,
    Manifest,
    Metrics,
    PageSize,
    Sessions,
    Settings,
    api_router,
)
from taskrail_api.schemas import TaskName
from taskrail_api.workflow_schemas import (
    DefinitionPage,
    DefinitionResponse,
    DefinitionSummary,
    PublishWorkflowRequest,
    RunEventPage,
    RunEventResponse,
    RunPage,
    RunResponse,
    RunSummaryResponse,
    SubmitWorkflowRunRequest,
)
from taskrail_core.domain.auth import Permission
from taskrail_core.domain.tasks import TASK_VERSION_MAX
from taskrail_core.domain.workflows import (
    WorkflowRunState,
    prepare_definition,
    prepare_run_input,
)
from taskrail_core.persistence import workflow_queries, workflows
from taskrail_core.persistence.reconciliation import cancel_run

logger = logging.getLogger(__name__)

workflow_definitions_router = api_router("/workflow-definitions", "workflows")
workflow_runs_router = api_router("/workflow-runs", "workflows")

VersionFilter = Annotated[int | None, Query(ge=1, le=TASK_VERSION_MAX)]


@workflow_definitions_router.post(
    "",
    status_code=HTTPStatus.CREATED,
    dependencies=[Depends(requires(Permission.PUBLISH_WORKFLOWS))],
    responses={code: {"model": ErrorResponse} for code in (400, 409, 413, 422, 503)},
)
async def publish(
    body: PublishWorkflowRequest,
    response: Response,
    sessions: Sessions,
    settings: Settings,
    manifest: Manifest,
) -> DefinitionResponse:
    """Publish a workflow version, which can never change. To change it, publish a new version.

    Name and version identify the request, so it is safe to repeat without an idempotency key.
    """
    definition = prepare_definition(
        manifest,
        name=body.name,
        version=body.version,
        nodes=[node.node() for node in body.nodes],
        limits=settings.graph_limits,
        max_input_bytes=settings.max_input_bytes,
    )
    async with sessions.begin() as session:
        published = await workflows.publish_definition(session, definition)
        row = await workflow_queries.get_definition(session, published.definition_id)
        if row is None:
            raise _definition_not_found()
    response.headers["Location"] = f"/api/v1/workflow-definitions/{row.id}"
    if published.replayed:
        response.headers["Idempotency-Replayed"] = "true"
    return DefinitionResponse.from_model(row)


@workflow_definitions_router.get("", responses={400: {"model": ErrorResponse}})
async def list_definitions(
    sessions: Sessions,
    name: TaskName | None = None,
    version: VersionFilter = None,
    limit: PageSize = 50,
    cursor: Cursor = None,
) -> DefinitionPage:
    """List all versions of all workflows, most recently published first."""
    before = decode_cursor(cursor) if cursor is not None else None
    async with sessions() as session:
        found = await workflow_queries.list_definitions(
            session, limit=limit + 1, name=name, version=version, before=before
        )
    items = [DefinitionSummary.from_row(row, nodes) for row, nodes in found[:limit]]
    return DefinitionPage(
        items=items,
        next_cursor=encode_cursor(items[-1].created_at, items[-1].id)
        if len(found) > limit
        else None,
    )


@workflow_definitions_router.get("/{definition_id}", responses={404: {"model": ErrorResponse}})
async def get_definition(definition_id: UUID, sessions: Sessions) -> DefinitionResponse:
    async with sessions() as session:
        row = await workflow_queries.get_definition(session, definition_id)
    if row is None:
        raise _definition_not_found()
    return DefinitionResponse.from_model(row)


@workflow_runs_router.post(
    "",
    status_code=HTTPStatus.ACCEPTED,
    dependencies=[Depends(requires(Permission.START_WORKFLOWS))],
    responses={code: {"model": ErrorResponse} for code in (400, 409, 413, 422, 429, 503)},
)
async def submit(
    body: SubmitWorkflowRunRequest,
    response: Response,
    sessions: Sessions,
    settings: Settings,
    manifest: Manifest,
    idempotency: Idempotency,
    admission: Admitted,
    metrics: Metrics,
) -> RunResponse:
    """Durably accept a run of an exact workflow version, with one job for each node."""
    run_input = prepare_run_input(body.input, max_input_bytes=settings.max_input_bytes)
    async with sessions.begin() as session:
        submitted = await workflows.submit_run(
            session,
            manifest,
            name=body.workflow_name,
            version=body.workflow_version,
            run_input=run_input,
            max_input_bytes=settings.max_input_bytes,
            idempotency=idempotency,
        )
        if not submitted.replayed:
            await admission.check(session)
        run = await _get_run(session, submitted.run_id)
    _note_submission(metrics, submitted, "submit")
    _describe(response, submitted)
    return run


@workflow_runs_router.get("", responses={400: {"model": ErrorResponse}})
async def list_runs(
    sessions: Sessions,
    state: WorkflowRunState | None = None,
    workflow_name: TaskName | None = None,
    workflow_version: VersionFilter = None,
    original_run_id: UUID | None = None,
    limit: PageSize = 50,
    cursor: Cursor = None,
) -> RunPage:
    """List runs, newest first."""
    before = decode_cursor(cursor) if cursor is not None else None
    async with sessions() as session:
        found = await workflow_queries.list_runs(
            session,
            limit=limit + 1,
            state=state,
            name=workflow_name,
            version=workflow_version,
            original_run_id=original_run_id,
            before=before,
        )
    items = [RunSummaryResponse.from_summary(summary) for summary in found[:limit]]
    return RunPage(
        items=items,
        next_cursor=encode_cursor(items[-1].created_at, items[-1].id)
        if len(found) > limit
        else None,
    )


@workflow_runs_router.get("/{run_id}", responses={404: {"model": ErrorResponse}})
async def get_run(run_id: UUID, sessions: Sessions) -> RunResponse:
    """Return a run with all of its nodes."""
    async with sessions() as session:
        return await _get_run(session, run_id)


@workflow_runs_router.post(
    "/{run_id}/cancel",
    status_code=HTTPStatus.ACCEPTED,
    dependencies=[Depends(requires(Permission.CANCEL_WORKFLOWS))],
    responses={code: {"model": ErrorResponse} for code in (404, 409, 503)},
)
async def cancel(run_id: UUID, sessions: Sessions, metrics: Metrics) -> RunResponse:
    """Cancel a run. Nodes that are already running stop later, and then the run ends.

    Effects that handlers already had are not undone.
    """
    async with sessions.begin() as session:
        cancelled = await cancel_run(session, run_id)
        if cancelled is None:
            raise _run_not_found()
        run = await _get_run(session, run_id)
    if cancelled.duration_seconds is not None:
        metrics.run_duration.labels(cancelled.state).observe(cancelled.duration_seconds)
    return run


@workflow_runs_router.post(
    "/{run_id}/rerun",
    status_code=HTTPStatus.ACCEPTED,
    dependencies=[Depends(requires(Permission.RERUN_WORKFLOWS))],
    responses={code: {"model": ErrorResponse} for code in (404, 409, 422, 429, 503)},
)
async def rerun(
    run_id: UUID,
    response: Response,
    sessions: Sessions,
    settings: Settings,
    manifest: Manifest,
    idempotency: Idempotency,
    admission: Admitted,
    metrics: Metrics,
) -> RunResponse:
    """Run a finished workflow again from the start, as a new run. The original does not change."""
    async with sessions.begin() as session:
        submitted = await workflows.rerun(
            session,
            manifest,
            run_id,
            max_input_bytes=settings.max_input_bytes,
            idempotency=idempotency,
        )
        if submitted is None:
            raise _run_not_found()
        if not submitted.replayed:
            await admission.check(session)
        run = await _get_run(session, submitted.run_id)
    _note_submission(metrics, submitted, "rerun")
    _describe(response, submitted)
    return run


@workflow_runs_router.get(
    "/{run_id}/events", responses={code: {"model": ErrorResponse} for code in (400, 404)}
)
async def list_events(
    run_id: UUID, sessions: Sessions, limit: PageSize = 50, cursor: Cursor = None
) -> RunEventPage:
    """Return the history of a run and of its nodes, oldest first."""
    after = decode_cursor(cursor) if cursor is not None else None
    async with sessions() as session:
        if not await workflow_queries.run_exists(session, run_id):
            raise _run_not_found()
        found = await workflow_queries.list_run_events(
            session, run_id, limit=limit + 1, after=after
        )
    page = found[:limit]
    return RunEventPage(
        items=[RunEventResponse.from_row(event, node_id) for event, node_id in page],
        next_cursor=encode_cursor(page[-1][0].occurred_at, page[-1][0].id)
        if len(found) > limit
        else None,
    )


async def _get_run(session: AsyncSession, run_id: UUID) -> RunResponse:
    found = await workflow_queries.get_run(session, run_id)
    if found is None:
        raise _run_not_found()
    return RunResponse.from_run(*found)


def _note_submission(metrics: ApiMetrics, submitted: workflows.SubmittedRun, source: str) -> None:
    if not submitted.replayed:
        metrics.runs_submitted.labels(source).inc()
        logger.info(
            "workflow run submitted", extra={"workflow_run_id": submitted.run_id, "source": source}
        )


def _describe(response: Response, submitted: workflows.SubmittedRun) -> None:
    response.headers["Location"] = f"/api/v1/workflow-runs/{submitted.run_id}"
    if submitted.replayed:
        response.headers["Idempotency-Replayed"] = "true"


def _definition_not_found() -> ApiError:
    return ApiError(
        HTTPStatus.NOT_FOUND, "workflow_definition_not_found", "workflow definition does not exist"
    )


def _run_not_found() -> ApiError:
    return ApiError(HTTPStatus.NOT_FOUND, "workflow_run_not_found", "workflow run does not exist")
