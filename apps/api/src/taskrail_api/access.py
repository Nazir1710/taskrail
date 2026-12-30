"""Who may do what: authentication of every request and the permissions of the routes.

``AuthenticationMiddleware`` refuses everything that is not listed as public, before a body is
read, so a route that forgets to ask for a permission is still closed to strangers. The routes
state the permission they need with ``requires``.
"""

import logging
from collections.abc import Awaitable, Callable
from datetime import timedelta
from http import HTTPStatus
from typing import Annotated
from urllib.parse import urlsplit

from fastapi import Depends, Request, Response
from starlette.datastructures import Headers
from starlette.requests import cookie_parser
from starlette.types import ASGIApp, Receive, Scope, Send

from taskrail_api.errors import ApiError, error_response, storage_unavailable
from taskrail_api.limits import RateLimiter, UnprovenCredentials
from taskrail_api.metrics import ApiMetrics
from taskrail_api.settings import ApiSettings
from taskrail_core.domain.auth import (
    Permission,
    Principal,
    hash_secret,
    is_api_key,
    is_session_token,
)
from taskrail_core.persistence.credentials import (
    authenticate_key,
    authenticate_session,
    close_session,
    open_session,
)
from taskrail_core.persistence.engine import STORAGE_UNAVAILABLE_ERRORS, SessionFactory

logger = logging.getLogger(__name__)

SESSION_PATH = "/api/v1/session"
_PUBLIC = frozenset(
    {
        ("GET", "/health/live"),
        ("GET", "/health/ready"),
        ("POST", SESSION_PATH),  # signs in
        ("DELETE", SESSION_PATH),  # signs out, which must also work when the session is over
    }
)
_DOCUMENTATION = frozenset({("GET", "/docs"), ("GET", "/openapi.json")})
_LOOPBACK = frozenset({"127.0.0.1", "localhost", "::1"})


class AuthenticationError(Exception):
    """``reason`` is a label for metrics and logs. It is not sent to the caller."""

    def __init__(self, code: str, message: str, reason: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.reason = reason


class TooManyFailuresError(Exception):
    """The credential was not looked up. It may be valid."""

    def __init__(self, retry_after: int) -> None:
        super().__init__(retry_after)
        self.retry_after = retry_after


class Authenticator:
    """Finds out who makes a request. Asks the database every time and caches no decision."""

    def __init__(self, sessions: SessionFactory, settings: ApiSettings) -> None:
        self._sessions = sessions
        self._idle = timedelta(seconds=settings.session_idle_seconds)
        self._lifetime = timedelta(seconds=settings.session_lifetime_seconds)
        self._unproven = UnprovenCredentials(
            failures_per_minute=settings.failed_authentications_per_minute,
            lookups_per_second=settings.unproven_lookups_per_second,
        )

    async def _look_up[Found](
        self, scope: Scope, secret: str, query: Callable[[], Awaitable[Found | None]]
    ) -> Found | None:
        """Run ``query`` for a presented secret unless too many others were wrong."""
        address, digest = _client(scope), hash_secret(secret)
        retry_after = self._unproven.admit(digest, address)
        if retry_after is not None:
            raise TooManyFailuresError(retry_after)
        found = await query()
        if found is None:
            self._unproven.failed(digest, address)
        else:
            self._unproven.succeeded(digest)
        return found

    async def identify(self, scope: Scope) -> Principal:
        """Return the principal, or raise ``AuthenticationError`` or ``TooManyFailuresError``.

        A key in the Authorization header takes precedence over a session cookie, also when it
        is wrong: a caller that states an identity must not end up with another one.
        """
        headers = Headers(scope=scope)
        if stated := headers.getlist("authorization"):
            scheme, _, key = stated[0].partition(" ")
            key = key.strip()
            principal = None
            if len(stated) == 1 and scheme.lower() == "bearer" and is_api_key(key):
                principal = await self._look_up(scope, key, lambda: self._by_key(key))
            if principal is None:
                raise AuthenticationError(
                    "invalid_credentials",
                    "the API key is not valid; it may have expired or been revoked or replaced",
                    "api_key",
                )
            return principal
        token = session_token(scope)
        if token is None:
            raise AuthenticationError(
                "authentication_required",
                "send an API key in the Authorization header: Bearer trk_...",
                "missing",
            )
        principal = None
        if is_session_token(token):
            principal = await self._look_up(scope, token, lambda: self._by_session(token))
        if principal is None:
            raise AuthenticationError(
                "session_expired", "the session is over, sign in again", "session"
            )
        return principal

    async def _by_key(self, key: str) -> Principal | None:
        async with self._sessions.begin() as session:
            return await authenticate_key(session, key)

    async def _by_session(self, token: str) -> Principal | None:
        async with self._sessions.begin() as session:
            return await authenticate_session(session, token, idle=self._idle)

    async def still_valid(self, scope: Scope) -> bool:
        """Check a request that is still running. Does not count as activity of a session."""
        token = session_token(scope)
        key = Headers(scope=scope).get("authorization")
        async with self._sessions.begin() as session:
            if key is not None:
                principal = await authenticate_key(session, key.partition(" ")[2].strip())
            elif token is not None:
                principal = await authenticate_session(session, token, idle=self._idle, touch=False)
            else:
                return False
        return principal is not None and Permission.READ in principal.permissions

    async def sign_in(
        self, scope: Scope, key: str, *, replaces: str | None
    ) -> tuple[Principal, str] | None:
        """Exchange a key for a new session. The session that the browser had before ends.

        Raises ``TooManyFailuresError`` like ``identify``.
        """
        if not is_api_key(key):
            return None
        opened = await self._look_up(scope, key, lambda: self._open(key, replaces))
        if opened is not None:
            self._unproven.succeeded(hash_secret(opened[1]))
        return opened

    async def _open(self, key: str, replaces: str | None) -> tuple[Principal, str] | None:
        async with self._sessions.begin() as session:
            # Otherwise a rotation at the same time could miss the session of the old key.
            principal = await authenticate_key(session, key, hold=True)
            if principal is None:
                return None
            if replaces is not None and is_session_token(replaces):
                await close_session(session, replaces)
            return await open_session(session, principal, lifetime=self._lifetime)

    async def sign_out(self, scope: Scope, token: str) -> None:
        """Raises ``TooManyFailuresError`` like ``identify``."""
        if is_session_token(token):
            retry_after = self._unproven.admit(hash_secret(token), _client(scope))
            if retry_after is not None:
                raise TooManyFailuresError(retry_after)
            async with self._sessions.begin() as session:
                await close_session(session, token)


class AuthenticationMiddleware:
    def __init__(self, app: ASGIApp, *, limiter: RateLimiter, metrics: ApiMetrics) -> None:
        self._app = app
        self._limiter = limiter
        self._metrics = metrics

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or self._is_public(scope):
            await self._app(scope, receive, send)
            return
        request_id = scope["state"]["request_id"]
        authenticator: Authenticator = scope["app"].state.authenticator
        try:
            principal = await authenticator.identify(scope)
        except AuthenticationError as exc:
            self._metrics.authentication_failures.labels(exc.reason).inc()
            response = error_response(request_id, HTTPStatus.UNAUTHORIZED, exc.code, exc.message)
            response.headers["WWW-Authenticate"] = "Bearer"
            await response(scope, receive, send)
            return
        except TooManyFailuresError as exc:
            self._metrics.rejected.labels("authentication").inc()
            response = error_response(
                request_id,
                HTTPStatus.TOO_MANY_REQUESTS,
                "rate_limited",
                "too many requests with invalid credentials, wait a moment",
            )
            response.headers["Retry-After"] = str(exc.retry_after)
            await response(scope, receive, send)
            return
        except STORAGE_UNAVAILABLE_ERRORS as exc:
            await storage_unavailable(scope["app"], request_id, exc)(scope, receive, send)
            return
        scope["state"]["principal"] = principal
        # The browser adds the cookie by itself, so its page must prove that it asked.
        if (
            principal.session_id is not None
            and scope["method"] not in ("GET", "HEAD", "OPTIONS")
            and not is_same_origin(scope)
        ):
            response = error_response(
                request_id,
                HTTPStatus.FORBIDDEN,
                "cross_site_request",
                "a signed-in browser must send its Origin to change anything",
            )
            await response(scope, receive, send)
            return
        retry_after = self._limiter.acquire(principal.credential_id)
        if retry_after is not None:
            self._metrics.rejected.labels("requests").inc()
            response = error_response(
                request_id,
                HTTPStatus.TOO_MANY_REQUESTS,
                "rate_limited",
                "this credential sends too many requests",
            )
            response.headers["Retry-After"] = str(retry_after)
            await response(scope, receive, send)
            return
        await self._app(scope, receive, send)

    @staticmethod
    def _is_public(scope: Scope) -> bool:
        operation = (scope["method"].replace("HEAD", "GET"), scope["path"])
        settings: ApiSettings = scope["app"].state.settings
        return operation in _PUBLIC or (settings.api_docs and operation in _DOCUMENTATION)


def get_principal(request: Request) -> Principal:
    principal: Principal = request.state.principal
    return principal


CurrentPrincipal = Annotated[Principal, Depends(get_principal)]


def requires(permission: Permission) -> Callable[[Request], None]:
    """Dependency that refuses callers whose role does not include ``permission``."""

    def check(request: Request) -> None:
        principal = get_principal(request)
        if permission not in principal.permissions:
            logger.warning(
                "permission denied",
                extra={
                    "request_id": request.state.request_id,
                    "credential_id": principal.credential_id,
                    "role": principal.role,
                    "permission": permission,
                },
            )
            raise ApiError(
                HTTPStatus.FORBIDDEN,
                "permission_denied",
                f"the role {principal.role} does not include the permission {permission}",
            )

    # Read by the test that compares all routes with the permission matrix.
    check.permission = permission  # type: ignore[attr-defined]
    return check


def _client(scope: Scope) -> str | None:
    client = scope.get("client")
    return client[0] if client else None


def is_same_origin(scope: Scope) -> bool:
    """Does the request state the origin that it is sent to? Browsers do this for writes."""
    return Headers(scope=scope).getlist("origin") == [own_origin(scope)]


def own_origin(scope: Scope) -> str:
    scheme = scope["scheme"]
    default_port = ":443" if scheme == "https" else ":80"
    # TrustedHost has already checked the hostname. Keep the port to distinguish origins.
    authority = Headers(scope=scope).get("host", "").lower().removesuffix(default_port)
    return f"{scheme}://{authority}"


def is_private_transport(scope: Scope) -> bool:
    """Is the browser's connection encrypted, or does it stay on this computer?"""
    return scope["scheme"] == "https" or urlsplit(own_origin(scope)).hostname in _LOOPBACK


def _cookie_name(scope: Scope) -> str:
    # Browsers accept the __Host- prefix only over HTTPS. It ties the cookie to this very host.
    return "__Host-taskrail_session" if scope["scheme"] == "https" else "taskrail_session"


def session_token(scope: Scope) -> str | None:
    header = "; ".join(Headers(scope=scope).getlist("cookie"))
    return cookie_parser(header).get(_cookie_name(scope))


def set_session_cookie(response: Response, scope: Scope, token: str) -> None:
    # Without a lifetime, so that it ends with the browser; the server enforces the limits.
    response.set_cookie(
        _cookie_name(scope),
        token,
        path="/",
        secure=scope["scheme"] == "https",
        httponly=True,
        samesite="strict",
    )


def clear_session_cookie(response: Response, scope: Scope) -> None:
    response.delete_cookie(
        _cookie_name(scope),
        path="/",
        secure=scope["scheme"] == "https",
        httponly=True,
        samesite="strict",
    )
