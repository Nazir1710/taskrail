"""Schedule routes."""

from http import HTTPStatus
from uuid import UUID

from fastapi import Depends, Response
from fastapi.exceptions import RequestValidationError
from pydantic import ValidationError

from taskrail_api.access import requires
from taskrail_api.errors import ApiError, ErrorResponse
from taskrail_api.pagination import decode_cursor, encode_cursor
from taskrail_api.routes import (
    Cursor,
    Idempotency,
    Manifest,
    PageSize,
    Sessions,
    Settings,
    api_router,
)
from taskrail_api.schemas import (
    CreateScheduleRequest,
    OccurrencePage,
    OccurrenceResponse,
    SchedulePage,
    ScheduleResponse,
    UpdateScheduleRequest,
)
from taskrail_api.settings import ApiSettings
from taskrail_core.domain.auth import Permission
from taskrail_core.domain.cron import CronExpression
from taskrail_core.domain.submission import prepare_submission
from taskrail_core.domain.tasks import TaskManifest
from taskrail_core.persistence import schedules

schedules_router = api_router("/schedules", "schedules")


@schedules_router.post(
    "",
    status_code=HTTPStatus.CREATED,
    dependencies=[Depends(requires(Permission.MANAGE_SCHEDULES))],
    responses={code: {"model": ErrorResponse} for code in (400, 409, 413, 422, 503)},
)
async def create(
    body: CreateScheduleRequest,
    response: Response,
    sessions: Sessions,
    settings: Settings,
    manifest: Manifest,
    idempotency: Idempotency,
) -> ScheduleResponse:
    """Submit a job at every occurrence of a cron expression, which is evaluated in UTC."""
    definition = _define(body, manifest, settings)
    async with sessions.begin() as session:
        created = await schedules.create_schedule(
            session, definition, enabled=body.enabled, idempotency=idempotency
        )
    response.headers["Location"] = f"/api/v1/schedules/{created.schedule.id}"
    if created.replayed:
        response.headers["Idempotency-Replayed"] = "true"
    return ScheduleResponse.from_model(created.schedule)


@schedules_router.get("", responses={400: {"model": ErrorResponse}})
async def list_schedules(
    sessions: Sessions, enabled: bool | None = None, limit: PageSize = 50, cursor: Cursor = None
) -> SchedulePage:
    """List schedules, newest first."""
    before = decode_cursor(cursor) if cursor is not None else None
    async with sessions() as session:
        found = await schedules.list_schedules(
            session, limit=limit + 1, enabled=enabled, before=before
        )
    items = [ScheduleResponse.from_model(schedule) for schedule in found[:limit]]
    return SchedulePage(
        items=items,
        next_cursor=encode_cursor(items[-1].created_at, items[-1].id)
        if len(found) > limit
        else None,
    )


@schedules_router.get("/{schedule_id}", responses={404: {"model": ErrorResponse}})
async def get_schedule(schedule_id: UUID, sessions: Sessions) -> ScheduleResponse:
    async with sessions() as session:
        schedule = await schedules.get_schedule(session, schedule_id)
    if schedule is None:
        raise _schedule_not_found()
    return ScheduleResponse.from_model(schedule)


@schedules_router.patch(
    "/{schedule_id}",
    dependencies=[Depends(requires(Permission.MANAGE_SCHEDULES))],
    responses={code: {"model": ErrorResponse} for code in (400, 404, 413, 422, 503)},
)
async def update(
    schedule_id: UUID,
    body: UpdateScheduleRequest,
    sessions: Sessions,
    settings: Settings,
    manifest: Manifest,
) -> ScheduleResponse:
    """Change, enable or disable a schedule. Jobs that it already created are not affected.

    The task and its version are fixed. To run another version, create a new schedule.
    """
    async with sessions.begin() as session:
        schedule = await schedules.lock_schedule(session, schedule_id)
        if schedule is None:
            raise _schedule_not_found()
        if body.enabled is False and body.model_fields_set == {"enabled"}:
            await schedules.disable_schedule(session, schedule)
            return ScheduleResponse.from_model(schedule)
        stored = {name: getattr(schedule, name) for name in CreateScheduleRequest.model_fields}
        try:
            merged = CreateScheduleRequest.model_validate(
                stored | body.model_dump(exclude_unset=True)
            )
        except ValidationError as exc:
            raise RequestValidationError(exc.errors(include_input=False)) from exc
        await schedules.update_schedule(
            session, schedule, _define(merged, manifest, settings), enabled=merged.enabled
        )
    return ScheduleResponse.from_model(schedule)


@schedules_router.get(
    "/{schedule_id}/occurrences",
    responses={code: {"model": ErrorResponse} for code in (400, 404)},
)
async def list_occurrences(
    schedule_id: UUID, sessions: Sessions, limit: PageSize = 50, cursor: Cursor = None
) -> OccurrencePage:
    """List the jobs that a schedule created, latest scheduled time first."""
    before = decode_cursor(cursor)[0] if cursor is not None else None
    async with sessions() as session:
        if await schedules.get_schedule(session, schedule_id) is None:
            raise _schedule_not_found()
        found = await schedules.list_occurrences(
            session, schedule_id, limit=limit + 1, before=before
        )
    items = [OccurrenceResponse.from_model(occurrence) for occurrence in found[:limit]]
    return OccurrencePage(
        items=items,
        next_cursor=encode_cursor(items[-1].scheduled_for, items[-1].job_id)
        if len(found) > limit
        else None,
    )


def _define(
    body: CreateScheduleRequest, manifest: TaskManifest, settings: ApiSettings
) -> schedules.ScheduleDefinition:
    submission = prepare_submission(
        manifest,
        task_name=body.task_name,
        task_version=body.task_version,
        queue=body.queue,
        task_input=body.input,
        max_input_bytes=settings.max_input_bytes,
        policy=body.policy(),
    )
    return schedules.ScheduleDefinition(
        submission, CronExpression(body.cron_expression), body.misfire_grace_seconds
    )


def _schedule_not_found() -> ApiError:
    return ApiError(HTTPStatus.NOT_FOUND, "schedule_not_found", "schedule does not exist")
