"""Signing in and out, and managing credentials."""

import logging
from datetime import UTC, datetime, timedelta
from http import HTTPStatus
from uuid import UUID

from fastapi import APIRouter, Depends, Request, Response

from taskrail_api.access import (
    SESSION_PATH,
    Authenticator,
    CurrentPrincipal,
    TooManyFailuresError,
    clear_session_cookie,
    is_private_transport,
    is_same_origin,
    requires,
    session_token,
    set_session_cookie,
)
from taskrail_api.credential_schemas import (
    CreateCredentialRequest,
    CredentialPage,
    CredentialResponse,
    IssuedCredentialResponse,
    PrincipalResponse,
    RotateCredentialRequest,
    SignInRequest,
)
from taskrail_api.errors import ApiError, ErrorResponse
from taskrail_api.limits import client_network
from taskrail_api.metrics import ApiMetrics
from taskrail_api.pagination import decode_cursor, encode_cursor
from taskrail_api.routes import Cursor, PageSize, Sessions
from taskrail_core.domain.auth import Permission, Principal
from taskrail_core.persistence import credentials

logger = logging.getLogger(__name__)

session_router = APIRouter(prefix=SESSION_PATH, tags=["session"])
credentials_router = APIRouter(
    prefix="/api/v1/credentials",
    tags=["credentials"],
    dependencies=[Depends(requires(Permission.MANAGE_CREDENTIALS))],
)


@session_router.post(
    "", responses={code: {"model": ErrorResponse} for code in (400, 401, 403, 422, 429, 503)}
)
async def sign_in(body: SignInRequest, request: Request, response: Response) -> PrincipalResponse:
    """Exchange an API key for a session cookie. For browsers; other clients send the key."""
    _require_own_page(request)
    if not is_private_transport(request.scope):
        raise ApiError(
            HTTPStatus.FORBIDDEN,
            "https_required",
            "signing in needs HTTPS, except on the computer that runs the server",
        )
    metrics: ApiMetrics = request.app.state.metrics
    address = request.client.host if request.client else None
    retry_after = request.app.state.sign_in_limiter.acquire(client_network(address))
    if retry_after is not None:
        raise _too_many_attempts(metrics, retry_after)
    authenticator: Authenticator = request.app.state.authenticator
    try:
        signed_in = await authenticator.sign_in(
            request.scope, body.api_key.get_secret_value(), replaces=session_token(request.scope)
        )
    except TooManyFailuresError as exc:
        raise _too_many_attempts(metrics, exc.retry_after) from None
    if signed_in is None:
        metrics.authentication_failures.labels("sign_in").inc()
        logger.warning(
            "sign-in refused", extra={"request_id": request.state.request_id, "client": address}
        )
        raise ApiError(
            HTTPStatus.UNAUTHORIZED,
            "invalid_credentials",
            "the API key is not valid; it may have expired or been revoked or replaced",
        )
    principal, token = signed_in
    set_session_cookie(response, request.scope, token)
    _audit("signed in", request, principal)
    return PrincipalResponse.from_principal(principal)


@session_router.get("", responses={401: {"model": ErrorResponse}})
async def get_session(principal: CurrentPrincipal) -> PrincipalResponse:
    """Return the caller's identity and permissions, however the caller is authenticated."""
    return PrincipalResponse.from_principal(principal)


@session_router.delete(
    "",
    status_code=HTTPStatus.NO_CONTENT,
    responses={code: {"model": ErrorResponse} for code in (403, 429, 503)},
)
async def sign_out(request: Request, response: Response) -> None:
    """End the session of this browser. Succeeds if there is none."""
    _require_own_page(request)
    token = session_token(request.scope)
    if token is not None:
        try:
            await request.app.state.authenticator.sign_out(request.scope, token)
        except TooManyFailuresError as exc:
            raise _too_many_attempts(request.app.state.metrics, exc.retry_after) from None
    clear_session_cookie(response, request.scope)


@credentials_router.get("", responses={code: {"model": ErrorResponse} for code in (400, 401, 403)})
async def list_credentials(
    sessions: Sessions, limit: PageSize = 50, cursor: Cursor = None
) -> CredentialPage:
    """List credentials, newest first, including revoked ones. Never shows a key."""
    before = decode_cursor(cursor) if cursor is not None else None
    async with sessions() as session:
        found = await credentials.list_credentials(session, limit=limit + 1, before=before)
    items = [CredentialResponse.from_model(credential) for credential in found[:limit]]
    return CredentialPage(
        items=items,
        next_cursor=encode_cursor(items[-1].created_at, items[-1].id)
        if len(found) > limit
        else None,
    )


@credentials_router.post(
    "",
    status_code=HTTPStatus.CREATED,
    responses={code: {"model": ErrorResponse} for code in (400, 401, 403, 409, 422, 503)},
)
async def create_credential(
    body: CreateCredentialRequest,
    request: Request,
    sessions: Sessions,
    principal: CurrentPrincipal,
) -> IssuedCredentialResponse:
    """Create a credential and return its key, once.

    There is no idempotency key, because a repeat could not return the key again. After a lost
    response the name is taken: revoke that credential or rotate it.
    """
    if body.expires_at is not None and body.expires_at <= datetime.now(UTC):
        raise ApiError(
            HTTPStatus.UNPROCESSABLE_ENTITY, "invalid_expiry", "expires_at must be in the future"
        )
    async with sessions.begin() as session:
        issued = await credentials.create_credential(
            session, name=body.name, role=body.role, expires_at=body.expires_at
        )
    _audit("credential created", request, principal, issued.credential.id, role=body.role)
    return IssuedCredentialResponse.issue(issued.credential, issued.key)


@credentials_router.post(
    "/{credential_id}/rotate",
    responses={code: {"model": ErrorResponse} for code in (401, 403, 404, 409, 422, 503)},
)
async def rotate_credential(
    credential_id: UUID,
    body: RotateCredentialRequest,
    request: Request,
    sessions: Sessions,
    principal: CurrentPrincipal,
) -> IssuedCredentialResponse:
    """Replace the key and return the new one, once. Ends the other sessions of the credential."""
    async with sessions.begin() as session:
        issued = await credentials.rotate_credential(
            session,
            credential_id,
            grace=timedelta(seconds=body.grace_seconds),
            keep_session=principal.session_id,
        )
        if issued is None:
            raise _credential_not_found()
    _audit(
        "credential rotated", request, principal, credential_id, grace_seconds=body.grace_seconds
    )
    return IssuedCredentialResponse.issue(issued.credential, issued.key)


@credentials_router.post(
    "/{credential_id}/revoke",
    responses={code: {"model": ErrorResponse} for code in (401, 403, 404, 409, 503)},
)
async def revoke_credential(
    credential_id: UUID, request: Request, sessions: Sessions, principal: CurrentPrincipal
) -> CredentialResponse:
    """End a credential and its sessions for good. Repeating it changes nothing."""
    if credential_id == principal.credential_id:
        # Prevents the last administrator from locking everybody out by accident.
        raise ApiError(
            HTTPStatus.CONFLICT,
            "credential_in_use",
            "you are using this credential; rotate it, or revoke it with another one",
        )
    async with sessions.begin() as session:
        credential = await credentials.revoke_credential(session, credential_id)
        if credential is None:
            raise _credential_not_found()
    _audit("credential revoked", request, principal, credential_id)
    return CredentialResponse.from_model(credential)


def _require_own_page(request: Request) -> None:
    # Also stops another site from signing a browser in with the attacker's key.
    if not is_same_origin(request.scope):
        raise ApiError(
            HTTPStatus.FORBIDDEN,
            "cross_site_request",
            "sessions are for the dashboard; other clients send an API key",
        )


def _audit(
    message: str,
    request: Request,
    principal: Principal,
    target: UUID | None = None,
    **context: object,
) -> None:
    logger.info(
        message,
        extra={
            "request_id": request.state.request_id,
            "credential_id": principal.credential_id,
            "target_credential_id": target,
            **context,
        },
    )


def _too_many_attempts(metrics: ApiMetrics, retry_after: int) -> ApiError:
    metrics.rejected.labels("sign_in").inc()
    return ApiError(
        HTTPStatus.TOO_MANY_REQUESTS,
        "rate_limited",
        "too many attempts, wait a moment",
        headers={"Retry-After": str(retry_after)},
    )


def _credential_not_found() -> ApiError:
    return ApiError(HTTPStatus.NOT_FOUND, "credential_not_found", "credential does not exist")
