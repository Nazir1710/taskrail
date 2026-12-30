"""Stable error envelope: {code, message, request_id, details?}."""

import logging
from collections.abc import Mapping
from http import HTTPStatus

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from starlette.exceptions import HTTPException as StarletteHTTPException

from taskrail_api.metrics import ApiMetrics
from taskrail_core.domain.errors import (
    CredentialConflictError,
    IdempotencyConflictError,
    InvalidTaskInputError,
    InvalidWorkflowError,
    JobStateConflictError,
    QueueFullError,
    UnknownTaskError,
    UnknownWorkflowError,
    WorkflowStateConflictError,
    WorkflowVersionConflictError,
)
from taskrail_core.persistence.engine import STORAGE_UNAVAILABLE_ERRORS

logger = logging.getLogger(__name__)


class ErrorResponse(BaseModel):
    code: str
    message: str
    request_id: str
    details: list[dict[str, object]] | None = None


class ApiError(Exception):
    def __init__(
        self,
        status: HTTPStatus,
        code: str,
        message: str,
        *,
        headers: Mapping[str, str] | None = None,
    ) -> None:
        super().__init__(message)
        self.headers = headers or {}
        self.status = status
        self.code = code
        self.message = message


def error_response(
    request_id: str,
    status: int,
    code: str,
    message: str,
    details: list[dict[str, object]] | None = None,
) -> JSONResponse:
    body = ErrorResponse(code=code, message=message, request_id=request_id, details=details)
    return JSONResponse(
        body.model_dump(exclude_none=True),
        status_code=status,
        headers={"X-Request-ID": request_id},
    )


def storage_unavailable(app: FastAPI, request_id: str, exc: Exception) -> JSONResponse:
    logger.error(
        "storage unavailable",
        extra={"request_id": request_id, "error_type": type(exc).__name__},
    )
    metrics: ApiMetrics = app.state.metrics
    metrics.storage_errors.labels(type(exc).__name__).inc()
    return error_response(
        request_id,
        HTTPStatus.SERVICE_UNAVAILABLE,
        "storage_unavailable",
        "storage is unavailable; retry with the same Idempotency-Key",
    )


def install_error_handlers(app: FastAPI) -> None:
    def respond(
        request: Request,
        status: int,
        code: str,
        message: str,
        details: list[dict[str, object]] | None = None,
    ) -> JSONResponse:
        return error_response(request.state.request_id, status, code, message, details)

    @app.exception_handler(ApiError)
    async def handle_api_error(request: Request, exc: ApiError) -> JSONResponse:
        response = respond(request, exc.status, exc.code, exc.message)
        response.headers.update(exc.headers)
        return response

    @app.exception_handler(CredentialConflictError)
    async def handle_credential(request: Request, exc: CredentialConflictError) -> JSONResponse:
        return respond(request, HTTPStatus.CONFLICT, "credential_conflict", str(exc))

    @app.exception_handler(QueueFullError)
    async def handle_queue_full(request: Request, exc: QueueFullError) -> JSONResponse:
        metrics: ApiMetrics = app.state.metrics
        metrics.rejected.labels("waiting_jobs").inc()
        response = respond(request, HTTPStatus.TOO_MANY_REQUESTS, "queue_full", str(exc))
        response.headers["Retry-After"] = "5"
        return response

    @app.exception_handler(UnknownTaskError)
    async def handle_unknown_task(request: Request, exc: UnknownTaskError) -> JSONResponse:
        return respond(request, HTTPStatus.UNPROCESSABLE_ENTITY, "unknown_task", str(exc))

    @app.exception_handler(InvalidTaskInputError)
    async def handle_invalid_input(request: Request, exc: InvalidTaskInputError) -> JSONResponse:
        return respond(
            request,
            HTTPStatus.UNPROCESSABLE_ENTITY,
            "invalid_task_input",
            str(exc),
            exc.details or None,
        )

    @app.exception_handler(JobStateConflictError)
    async def handle_state_conflict(request: Request, exc: JobStateConflictError) -> JSONResponse:
        return respond(request, HTTPStatus.CONFLICT, "job_state_conflict", str(exc))

    @app.exception_handler(InvalidWorkflowError)
    async def handle_invalid_workflow(request: Request, exc: InvalidWorkflowError) -> JSONResponse:
        return respond(
            request,
            HTTPStatus.UNPROCESSABLE_ENTITY,
            "invalid_workflow",
            str(exc),
            exc.details or None,
        )

    @app.exception_handler(UnknownWorkflowError)
    async def handle_unknown_workflow(request: Request, exc: UnknownWorkflowError) -> JSONResponse:
        return respond(request, HTTPStatus.UNPROCESSABLE_ENTITY, "unknown_workflow", str(exc))

    @app.exception_handler(WorkflowVersionConflictError)
    async def handle_version_conflict(
        request: Request, exc: WorkflowVersionConflictError
    ) -> JSONResponse:
        return respond(request, HTTPStatus.CONFLICT, "workflow_version_conflict", str(exc))

    @app.exception_handler(WorkflowStateConflictError)
    async def handle_run_state_conflict(
        request: Request, exc: WorkflowStateConflictError
    ) -> JSONResponse:
        return respond(request, HTTPStatus.CONFLICT, "workflow_state_conflict", str(exc))

    @app.exception_handler(IdempotencyConflictError)
    async def handle_conflict(request: Request, exc: IdempotencyConflictError) -> JSONResponse:
        return respond(request, HTTPStatus.CONFLICT, "idempotency_conflict", str(exc))

    @app.exception_handler(RequestValidationError)
    async def handle_validation(request: Request, exc: RequestValidationError) -> JSONResponse:
        errors = exc.errors()
        if any(error["type"] == "json_invalid" for error in errors):
            return respond(
                request, HTTPStatus.BAD_REQUEST, "malformed_json", "request body is not valid JSON"
            )
        # Leave out pydantic's "input" and "ctx": they echo caller data back.
        details: list[dict[str, object]] = [
            {
                "loc": list(
                    error["loc"][:-1] if error["type"] == "extra_forbidden" else error["loc"]
                ),
                "message": error["msg"],
                "type": error["type"],
            }
            for error in errors
        ]
        return respond(
            request,
            HTTPStatus.UNPROCESSABLE_ENTITY,
            "validation_error",
            "request validation failed",
            details,
        )

    @app.exception_handler(StarletteHTTPException)
    async def handle_http(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        phrase = HTTPStatus(exc.status_code).phrase
        response = respond(
            request, exc.status_code, phrase.lower().replace(" ", "_"), str(exc.detail)
        )
        response.headers.update(exc.headers or {})
        return response

    async def handle_storage(request: Request, exc: Exception) -> JSONResponse:
        return storage_unavailable(app, request.state.request_id, exc)

    for error_type in STORAGE_UNAVAILABLE_ERRORS:
        app.add_exception_handler(error_type, handle_storage)
