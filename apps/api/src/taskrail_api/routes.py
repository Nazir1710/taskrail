"""Health, job and worker routes: validate, run one short transaction, map the result."""

import asyncio
import logging
import math
import time
from http import HTTPStatus
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Query, Request, Response
from sqlalchemy.ext.asyncio import AsyncSession

from taskrail_api.access import CurrentPrincipal, requires
from taskrail_api.errors import ApiError, ErrorResponse
from taskrail_api.limits import Admission
from taskrail_api.metrics import ApiMetrics
from taskrail_api.pagination import decode_cursor, encode_cursor
from taskrail_api.schemas import (
    AttemptPage,
    AttemptResponse,
    DeadLetterPage,
    DeadLetterResponse,
    EventPage,
    EventResponse,
    HealthResponse,
    JobPage,
    JobResponse,
    JobSummary,
    QueueName,
    SubmitJobRequest,
    TaskName,
    WorkerPage,
    WorkerResponse,
)
from taskrail_api.settings import ApiSettings
from taskrail_core.domain.auth import Permission
from taskrail_core.domain.jobs import JobState
from taskrail_core.domain.submission import prepare_submission
from taskrail_core.domain.tasks import TaskManifest, TaskRef
from taskrail_core.persistence import queries
from taskrail_core.persistence.cancellations import cancel_job
from taskrail_core.persistence.engine import (
    SCHEMA_REVISION,
    STORAGE_UNAVAILABLE_ERRORS,
    SessionFactory,
    read_schema_revision,
)
from taskrail_core.persistence.models import Job, JobAttempt
from taskrail_core.persistence.submissions import IdempotencyScope, redrive_job, submit_job
from taskrail_core.persistence.workers import list_workers

logger = logging.getLogger(__name__)


def api_router(path: str, tag: str) -> APIRouter:
    """A router whose routes need the permission to read. Those that change something add more."""
    return APIRouter(
        prefix=f"/api/v1{path}",
        tags=[tag],
        dependencies=[Depends(requires(Permission.READ))],
        responses={code: {"model": ErrorResponse} for code in (401, 403)},
    )


health_router = APIRouter(prefix="/health", tags=["health"])
jobs_router = api_router("/jobs", "jobs")
dead_letters_router = api_router("/dead-letters", "dead letters")
workers_router = api_router("/workers", "workers")


def get_sessions(request: Request) -> SessionFactory:
    sessions: SessionFactory = request.app.state.sessions
    return sessions


def get_settings(request: Request) -> ApiSettings:
    settings: ApiSettings = request.app.state.settings
    return settings


def get_manifest(request: Request) -> TaskManifest:
    manifest: TaskManifest = request.app.state.manifest
    return manifest


def get_admission(request: Request) -> Admission:
    admission: Admission = request.app.state.admission
    return admission


def get_metrics(request: Request) -> ApiMetrics:
    metrics: ApiMetrics = request.app.state.metrics
    return metrics


def get_idempotency_scope(
    principal: CurrentPrincipal,
    idempotency_key: Annotated[
        str | None, Header(min_length=1, max_length=255, pattern=r"^[\x21-\x7e]+$")
    ] = None,
) -> IdempotencyScope | None:
    # The identity rather than the key, so that keys survive a rotation of the credential.
    if idempotency_key is None:
        return None
    return IdempotencyScope(str(principal.credential_id), idempotency_key)


Sessions = Annotated[SessionFactory, Depends(get_sessions)]
Settings = Annotated[ApiSettings, Depends(get_settings)]
Manifest = Annotated[TaskManifest, Depends(get_manifest)]
Admitted = Annotated[Admission, Depends(get_admission)]
Metrics = Annotated[ApiMetrics, Depends(get_metrics)]
Idempotency = Annotated[IdempotencyScope | None, Depends(get_idempotency_scope)]
PageSize = Annotated[int, Query(ge=1, le=100)]
Cursor = Annotated[str | None, Query(max_length=200)]
After = Annotated[int, Query(ge=0, le=2**31 - 1)]

NOT_FOUND: dict[int | str, dict[str, object]] = {404: {"model": ErrorResponse}}


@health_router.get("/live")
async def live() -> HealthResponse:
    """The process is running. Does not touch the database."""
    return HealthResponse(status="alive")


class Readiness:
    """Answers with one database query a second at most, because everybody may ask."""

    _FRESH_SECONDS = 1.0

    def __init__(self, sessions: SessionFactory) -> None:
        self._sessions = sessions
        self._lock = asyncio.Lock()
        self._error: ApiError | None = None
        self._checked_at = -math.inf

    async def check(self) -> None:
        async with self._lock:
            if time.monotonic() - self._checked_at >= self._FRESH_SECONDS:
                self._error = await self._find_error()
                self._checked_at = time.monotonic()
            error = self._error
        if error is not None:
            raise ApiError(error.status, error.code, error.message)

    async def _find_error(self) -> ApiError | None:
        unavailable = HTTPStatus.SERVICE_UNAVAILABLE
        try:
            async with self._sessions() as session:
                revision = await read_schema_revision(session)
        except STORAGE_UNAVAILABLE_ERRORS:
            return ApiError(unavailable, "storage_unavailable", "database is unreachable")
        if revision != SCHEMA_REVISION:
            logger.error("schema revision is %s, expected %s", revision, SCHEMA_REVISION)
            return ApiError(
                unavailable,
                "schema_incompatible",
                "the database schema does not fit this version; see the log",
            )
        return None


@health_router.get("/ready", responses={503: {"model": ErrorResponse}})
async def ready(request: Request) -> HealthResponse:
    """The database is reachable and has the schema this build expects."""
    readiness: Readiness = request.app.state.readiness
    await readiness.check()
    return HealthResponse(status="ready")


@jobs_router.post(
    "",
    status_code=HTTPStatus.ACCEPTED,
    dependencies=[Depends(requires(Permission.SUBMIT_JOBS))],
    responses={code: {"model": ErrorResponse} for code in (400, 409, 413, 422, 429, 503)},
)
async def submit(
    body: SubmitJobRequest,
    response: Response,
    sessions: Sessions,
    settings: Settings,
    manifest: Manifest,
    idempotency: Idempotency,
    admission: Admitted,
    metrics: Metrics,
) -> JobResponse:
    """Durably accept a job for a registered task version, to run now or at ``run_at``."""
    submission = prepare_submission(
        manifest,
        task_name=body.task_name,
        task_version=body.task_version,
        queue=body.queue,
        task_input=body.input,
        max_input_bytes=settings.max_input_bytes,
        policy=body.policy(),
        run_at=body.run_at,
    )
    # Leaving this block commits. If the commit fails, no 202 is sent.
    async with sessions.begin() as session:
        submitted = await submit_job(session, submission, idempotency=idempotency)
        if submitted.replayed:
            job, attempt = await _get_job_detail(session, submitted.job.id)
        else:
            # After the insert, because a repeated request must get its job in any case. A
            # refusal rolls the insert back.
            await admission.check(session)
            job, attempt = submitted.job, None
    if not submitted.replayed:
        _note_submission(metrics, job, "submit")
    response.headers["Location"] = f"/api/v1/jobs/{submitted.job.id}"
    if submitted.replayed:
        response.headers["Idempotency-Replayed"] = "true"
    return JobResponse.from_job(job, attempt)


@jobs_router.get("", responses={400: {"model": ErrorResponse}})
async def list_jobs(
    sessions: Sessions,
    state: JobState | None = None,
    queue: QueueName | None = None,
    task_name: TaskName | None = None,
    original_job_id: UUID | None = None,
    limit: PageSize = 50,
    cursor: Cursor = None,
) -> JobPage:
    """List jobs, newest first."""
    before = decode_cursor(cursor) if cursor is not None else None
    async with sessions() as session:
        # One extra row tells us whether another page exists.
        jobs = await queries.list_jobs(
            session,
            limit=limit + 1,
            state=state,
            queue=queue,
            task_name=task_name,
            original_job_id=original_job_id,
            before=before,
        )
    page = jobs[:limit]
    has_more = len(jobs) > limit
    return JobPage(
        items=[JobSummary.from_model(job) for job in page],
        next_cursor=encode_cursor(page[-1].created_at, page[-1].id) if has_more else None,
    )


@jobs_router.get("/{job_id}", responses=NOT_FOUND)
async def get_job(job_id: UUID, sessions: Sessions) -> JobResponse:
    async with sessions() as session:
        job, attempt = await _get_job_detail(session, job_id)
    return JobResponse.from_job(job, attempt)


@jobs_router.post(
    "/{job_id}/cancel",
    status_code=HTTPStatus.ACCEPTED,
    dependencies=[Depends(requires(Permission.CANCEL_JOBS))],
    responses={code: {"model": ErrorResponse} for code in (404, 409, 503)},
)
async def cancel(job_id: UUID, sessions: Sessions) -> JobResponse:
    """Cancel a job. A running one stops later, when its worker notices the request.

    Effects that the handler already had are not undone.
    """
    async with sessions.begin() as session:
        if await cancel_job(session, job_id) is None:
            raise _job_not_found()
        job, attempt = await _get_job_detail(session, job_id)
    return JobResponse.from_job(job, attempt)


@jobs_router.post(
    "/{job_id}/redrive",
    status_code=HTTPStatus.ACCEPTED,
    dependencies=[Depends(requires(Permission.REDRIVE_JOBS))],
    responses={code: {"model": ErrorResponse} for code in (404, 409, 422, 429, 503)},
)
async def redrive(
    job_id: UUID,
    response: Response,
    sessions: Sessions,
    manifest: Manifest,
    idempotency: Idempotency,
    admission: Admitted,
    metrics: Metrics,
) -> JobResponse:
    """Submit a DEAD job again as a new job. The original does not change."""
    async with sessions.begin() as session:
        redriven = await redrive_job(session, manifest, job_id, idempotency=idempotency)
        if redriven is None:
            raise _job_not_found()
        if not redriven.replayed:
            await admission.check(session)
        job, attempt = await _get_job_detail(session, redriven.job.id)
    if not redriven.replayed:
        _note_submission(metrics, job, "redrive")
    response.headers["Location"] = f"/api/v1/jobs/{job.id}"
    if redriven.replayed:
        response.headers["Idempotency-Replayed"] = "true"
    return JobResponse.from_job(job, attempt)


@dead_letters_router.get("", responses={400: {"model": ErrorResponse}})
async def list_dead_letters(
    sessions: Sessions,
    queue: QueueName | None = None,
    task_name: TaskName | None = None,
    error_code: Annotated[str | None, Query(pattern=r"^[a-z][a-z0-9_]{0,63}$")] = None,
    limit: PageSize = 50,
    cursor: Cursor = None,
) -> DeadLetterPage:
    """List jobs that ended in DEAD, newest first, with the failure of their last attempt."""
    before = decode_cursor(cursor) if cursor is not None else None
    async with sessions() as session:
        rows = await queries.list_dead_letters(
            session,
            limit=limit + 1,
            queue=queue,
            task_name=task_name,
            error_code=error_code,
            before=before,
        )
    items = [DeadLetterResponse.from_row(job, attempt) for job, attempt in rows[:limit]]
    return DeadLetterPage(
        items=items,
        next_cursor=encode_cursor(items[-1].created_at, items[-1].id)
        if len(rows) > limit
        else None,
    )


@jobs_router.get("/{job_id}/attempts", responses=NOT_FOUND)
async def list_attempts(
    job_id: UUID, sessions: Sessions, limit: PageSize = 50, after: After = 0
) -> AttemptPage:
    async with sessions() as session:
        await _require_job(session, job_id)
        attempts = await queries.list_attempts(session, job_id, limit=limit + 1, after=after)
    page = attempts[:limit]
    return AttemptPage(
        items=[AttemptResponse.from_model(attempt) for attempt in page],
        next_after=page[-1].attempt_no if len(attempts) > limit else None,
    )


@jobs_router.get("/{job_id}/events", responses=NOT_FOUND)
async def list_events(
    job_id: UUID, sessions: Sessions, limit: PageSize = 50, after: After = 0
) -> EventPage:
    """Return the job's history in the order it happened."""
    async with sessions() as session:
        await _require_job(session, job_id)
        events = await queries.list_events(session, job_id, limit=limit + 1, after=after)
    page = events[:limit]
    return EventPage(
        items=[EventResponse.from_model(event) for event in page],
        next_after=page[-1].entity_sequence if len(events) > limit else None,
    )


@workers_router.get("", responses={400: {"model": ErrorResponse}})
async def get_workers(
    sessions: Sessions, limit: PageSize = 50, cursor: Cursor = None
) -> WorkerPage:
    """List worker incarnations, most recently started first."""
    before = decode_cursor(cursor) if cursor is not None else None
    async with sessions() as session:
        statuses = await list_workers(session, limit=limit + 1, before=before)
    items = [WorkerResponse.from_status(status) for status in statuses[:limit]]
    return WorkerPage(
        items=items,
        next_cursor=encode_cursor(items[-1].started_at, items[-1].id)
        if len(statuses) > limit
        else None,
    )


def _note_submission(metrics: ApiMetrics, job: Job, source: str) -> None:
    metrics.jobs_submitted.labels(str(TaskRef(job.task_name, job.task_version)), source).inc()
    logger.info("job submitted", extra={"job_id": job.id, "source": source})


async def _require_job(session: AsyncSession, job_id: UUID) -> None:
    if not await queries.job_exists(session, job_id):
        raise _job_not_found()


async def _get_job_detail(session: AsyncSession, job_id: UUID) -> tuple[Job, JobAttempt | None]:
    detail = await queries.get_job_detail(session, job_id)
    if detail is None:
        raise _job_not_found()
    return detail


def _job_not_found() -> ApiError:
    return ApiError(HTTPStatus.NOT_FOUND, "job_not_found", "job does not exist")
