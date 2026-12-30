"""Request context, cross-site protection and request body size limits."""

import logging
import time
from http import HTTPStatus
from uuid import uuid4

from fastapi import HTTPException
from starlette.datastructures import Headers, MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from taskrail_api.access import SESSION_PATH, own_origin
from taskrail_api.errors import error_response
from taskrail_api.metrics import UNMATCHED, ApiMetrics, normalized_method
from taskrail_core.telemetry.tracing import SpanKind, describe, mark_failed, traced

logger = logging.getLogger(__name__)


STREAM_PATH = "/api/v1/events/stream"


class RequestContextMiddleware:
    """Gives every request a server-generated id, returned in ``X-Request-ID``.

    Client-supplied ids and trace contexts are ignored so that callers cannot inject text into
    logs or join traces that are not theirs. Every request is logged, counted and traced here.
    Logs use route templates. Request paths, queries and headers are omitted.
    """

    def __init__(self, app: ASGIApp, *, metrics: ApiMetrics) -> None:
        self._app = app
        self._metrics = metrics

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return
        request_id = str(uuid4())
        scope.setdefault("state", {})["request_id"] = request_id
        method, path = normalized_method(scope["method"]), scope["path"]
        started = time.monotonic()
        status = HTTPStatus.INTERNAL_SERVER_ERROR.value

        async def send_and_note(message: Message) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
            await send(message)

        # A stream lasts for minutes, and health checks would drown everything else.
        if path == STREAM_PATH or not path.startswith("/api/"):
            await self._respond(request_id, scope, receive, send_and_note)
        else:
            with traced(
                "http.request", {"taskrail.request_id": request_id}, kind=SpanKind.SERVER
            ) as span:
                try:
                    await self._respond(request_id, scope, receive, send_and_note)
                finally:
                    route = _route(scope)
                    span.update_name(f"{method} {route}")
                    describe(
                        span,
                        {
                            "http.request.method": method,
                            "http.route": route,
                            "http.response.status_code": status,
                        },
                    )
                    if status >= 500:
                        mark_failed(span, str(status))
                    self._log(scope, status, started)
                    seconds = time.monotonic() - started
                    self._metrics.observe_request(method, route, status, seconds)
            return
        self._log(scope, status, started)

    @staticmethod
    def _log(scope: Scope, status: int, started: float) -> None:
        principal = scope["state"].get("principal")
        quiet = scope["path"].startswith("/health/") and status < 400
        logger.log(
            logging.DEBUG if quiet else logging.INFO,
            "request handled",
            extra={
                "request_id": scope["state"]["request_id"],
                "method": normalized_method(scope["method"]),
                "route": _route(scope),
                "status": status,
                "duration_ms": round((time.monotonic() - started) * 1000, 1),
                "client": scope["client"][0] if scope.get("client") else None,
                "credential_id": principal.credential_id if principal else None,
            },
        )

    async def _respond(self, request_id: str, scope: Scope, receive: Receive, send: Send) -> None:
        response_started = False

        async def send_with_id(message: Message) -> None:
            nonlocal response_started
            if message["type"] == "http.response.start":
                response_started = True
                headers = MutableHeaders(scope=message)
                headers["X-Request-ID"] = request_id
                headers["X-Content-Type-Options"] = "nosniff"
                # Responses hold operational data and, for new credentials, a key.
                headers["Cache-Control"] = "no-store"
            await send(message)

        try:
            await self._app(scope, receive, send_with_id)
        except Exception as exc:
            # Starlette re-raises unhandled errors to the server after responding.
            logger.error(
                "request failed",
                extra={"request_id": request_id, "error_type": type(exc).__name__},
            )
            if response_started:
                raise RuntimeError("response failed after its headers were sent") from None
            response = error_response(
                request_id,
                HTTPStatus.INTERNAL_SERVER_ERROR,
                "internal_error",
                "internal server error",
            )
            await response(scope, receive, send_with_id)


def _route(scope: Scope) -> str:
    """The path template of the route, which has few values, unlike the path itself."""
    template = getattr(scope.get("route"), "path", None)
    return template if isinstance(template, str) else UNMATCHED


class CrossSiteMiddleware:
    """Check browser provenance on writes. SDK and CLI requests can omit both headers."""

    _LOCAL_FETCH = frozenset({"same-origin", "none"})
    _SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})

    def __init__(self, app: ASGIApp) -> None:
        self._app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if (
            scope["type"] == "http"
            and scope["method"] not in self._SAFE_METHODS
            and not self._trusted_browser_source(scope)
        ):
            response = error_response(
                scope["state"]["request_id"],
                HTTPStatus.FORBIDDEN,
                "cross_site_request",
                "requests from other sites cannot change anything",
            )
            await response(scope, receive, send)
            return
        await self._app(scope, receive, send)

    def _trusted_browser_source(self, scope: Scope) -> bool:
        headers = Headers(scope=scope)
        fetch_sites = headers.getlist("sec-fetch-site")
        if fetch_sites and (len(fetch_sites) != 1 or fetch_sites[0] not in self._LOCAL_FETCH):
            return False
        origins = headers.getlist("origin")
        return not origins or origins == [own_origin(scope)]


class BodyLimitMiddleware:
    """Rejects oversized bodies before they are buffered, with or without Content-Length."""

    # The one body that is read from callers without credentials.
    _SIGN_IN_BYTES = 4096

    def __init__(self, app: ASGIApp, max_bytes: int) -> None:
        self._app = app
        self._max_bytes = max_bytes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return
        max_bytes = self._max_bytes
        if scope["path"] == SESSION_PATH:
            max_bytes = min(max_bytes, self._SIGN_IN_BYTES)
        too_large = f"request body exceeds the limit of {max_bytes} bytes"
        declared = Headers(scope=scope).get("content-length", "")
        if declared.isdecimal() and int(declared) > max_bytes:
            response = error_response(
                scope["state"]["request_id"],
                HTTPStatus.CONTENT_TOO_LARGE,
                "content_too_large",
                too_large,
            )
            await response(scope, receive, send)
            return

        received = 0

        async def limited_receive() -> Message:
            nonlocal received
            message = await receive()
            received += len(message.get("body", b""))
            if received > max_bytes:
                # FastAPI turns any other exception type raised while reading a body into 400.
                raise HTTPException(HTTPStatus.CONTENT_TOO_LARGE, too_large)
            return message

        await self._app(scope, limited_receive, send)
