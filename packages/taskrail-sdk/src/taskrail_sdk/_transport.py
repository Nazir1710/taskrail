"""One HTTP request, and the translation of what can go wrong with it."""

import math
import re
import time
from collections.abc import Generator, Mapping
from contextlib import closing
from importlib.metadata import version
from uuid import UUID

import httpx
from pydantic import BaseModel, ValidationError

from taskrail_sdk._auth import key_auth
from taskrail_sdk.errors import (
    APIConnectionError,
    APIError,
    APITimeoutError,
    AuthenticationError,
    ConflictError,
    InvalidRequestError,
    NotFoundError,
    PermissionDeniedError,
    RateLimitError,
    ServerError,
    UnexpectedResponseError,
)

USER_AGENT = f"taskrail-sdk/{version('taskrail-sdk')}"

# The same rule as the API's. Checked here so that a bad key fails before anything is sent.
_IDEMPOTENCY_KEY = re.compile(r"[\x21-\x7e]{1,255}")
# Failures that happen before a single byte of the request has left.
_NOT_SENT = (
    httpx.ConnectError,
    httpx.ConnectTimeout,
    httpx.PoolTimeout,
)

_STATUS_ERRORS: Mapping[int, type[APIError]] = {
    400: InvalidRequestError,
    401: AuthenticationError,
    403: PermissionDeniedError,
    404: NotFoundError,
    409: ConflictError,
    413: InvalidRequestError,
    422: InvalidRequestError,
    429: RateLimitError,
}


class _ErrorBody(BaseModel):
    code: str
    message: str
    request_id: str
    details: list[dict[str, object]] | None = None


class _SingleRequestAuth(httpx.Auth):
    def __init__(self, auth: httpx.Auth) -> None:
        self._auth = auth

    def sync_auth_flow(self, request: httpx.Request) -> Generator[httpx.Request, httpx.Response]:
        # A challenge can make HTTPX send another request. A write gets only the first one.
        with closing(self._auth.sync_auth_flow(request)) as flow:
            yield next(flow)


class Transport:
    def __init__(
        self,
        base_url: str,
        *,
        api_key: str | None,
        timeout: float,
        auth: httpx.Auth | None,
        headers: Mapping[str, str] | None,
        transport: httpx.BaseTransport | None,
        allow_insecure_http: bool,
    ) -> None:
        try:
            url = httpx.URL(base_url)
        except httpx.InvalidURL:
            raise ValueError("base_url is not a valid URL") from None
        if url.scheme not in ("http", "https") or not url.host or url.query or url.fragment:
            raise ValueError("base_url must be an http or https URL without query or fragment")
        if not (math.isfinite(timeout) and timeout > 0):
            raise ValueError("timeout must be a positive number of seconds")
        if auth is None and (url.username or url.password):
            auth = httpx.BasicAuth(url.username, url.password)
        # A client that brings its own identity must not send another one along or instead.
        own_identity = auth is not None or "authorization" in httpx.Headers(headers)
        if own_identity and api_key is not None:
            raise ValueError(
                "pass either api_key or other credentials (auth, an Authorization header or"
                " credentials in base_url), not both"
            )
        if not own_identity:
            auth = key_auth(api_key, url, allow_insecure_http=allow_insecure_http)
        url = url.copy_with(userinfo=b"")  # HTTPX also logs the actual request URL.
        self.display_url = str(url)
        self._read_auth = auth
        self._write_auth = _SingleRequestAuth(auth) if auth is not None else None
        self._timeout = timeout
        self._client = httpx.Client(
            base_url=url,
            timeout=timeout,
            follow_redirects=False,
            headers={"User-Agent": USER_AGENT, "Accept": "application/json", **(headers or {})},
            transport=transport,
        )

    def close(self) -> None:
        self._client.close()

    def get[M: BaseModel](
        self,
        path: str,
        response_type: type[M],
        *,
        params: Mapping[str, object] | None = None,
        timeout_cap: float | None = None,
    ) -> M:
        return self._request("GET", path, response_type, params=params, timeout_cap=timeout_cap)

    def post[M: BaseModel](
        self,
        path: str,
        response_type: type[M],
        *,
        body: object = None,
        idempotency_key: str | None = None,
    ) -> M:
        return self._request(
            "POST", path, response_type, body=body, idempotency_key=idempotency_key
        )

    def patch[M: BaseModel](self, path: str, response_type: type[M], *, body: object) -> M:
        return self._request("PATCH", path, response_type, body=body)

    def _request[M: BaseModel](
        self,
        method: str,
        path: str,
        response_type: type[M],
        *,
        params: Mapping[str, object] | None = None,
        body: object = None,
        idempotency_key: str | None = None,
        timeout_cap: float | None = None,
    ) -> M:
        headers = {}
        if idempotency_key is not None:
            if not _IDEMPOTENCY_KEY.fullmatch(idempotency_key):
                raise ValueError(
                    "an idempotency key is 1 to 255 visible ASCII characters without spaces"
                )
            headers["Idempotency-Key"] = idempotency_key
        # Built outside the try below: a value that cannot be encoded is the caller's mistake,
        # raised before anything is sent.
        request = self._client.build_request(
            method,
            path,
            # Booleans and numbers have their own encoding; ids and states are sent as text.
            params={
                name: value if isinstance(value, int) else str(value)
                for name, value in (params or {}).items()
                if value is not None
            },
            json=body,
            headers=headers,
            timeout=self._timeout if timeout_cap is None else min(self._timeout, timeout_cap),
        )
        changes = method != "GET"
        sent_key = request.headers.get("Idempotency-Key") if changes else None
        auth = self._write_auth if changes else self._read_auth
        try:
            if timeout_cap is None:
                response = self._client.send(request, auth=auth)
                content = response.content
            else:
                deadline = time.monotonic() + timeout_cap
                response = self._client.send(request, auth=auth, stream=True)
                with closing(response):
                    chunks = []
                    for chunk in response.iter_bytes():
                        if time.monotonic() >= deadline:
                            raise httpx.ReadTimeout("poll deadline reached")
                        chunks.append(chunk)
                    content = b"".join(chunks)
        except httpx.RequestError as exc:
            failure = self._no_response(exc)
            failure.outcome_unknown = changes and not isinstance(exc, _NOT_SENT)
            failure.idempotency_key = sent_key
            raise failure from None
        if not response.is_success:
            error = _status_error(response, content)
            error.outcome_unknown = changes and not 400 <= response.status_code < 500
            error.idempotency_key = sent_key
            raise error
        try:
            return response_type.model_validate_json(content)
        except ValidationError as exc:
            # Report only schema field names. Nested locations can include keys from the body.
            fields = sorted(
                {
                    str(location[0])
                    if location and location[0] in response_type.model_fields
                    else "body"
                    for location in (
                        error["loc"]
                        for error in exc.errors(include_input=False, include_context=False)
                    )
                }
            )
            unexpected = UnexpectedResponseError(
                f"the response from {self.display_url} is not a {response_type.__name__}"
                f" (problem at: {', '.join(fields[:5])})",
                status_code=response.status_code,
                request_id=response.headers.get("X-Request-ID"),
            )
            unexpected.outcome_unknown = changes
            unexpected.idempotency_key = sent_key
            raise unexpected from None

    def _no_response(self, exc: httpx.RequestError) -> APIConnectionError:
        if isinstance(exc, httpx.TimeoutException):
            return APITimeoutError(f"no response from {self.display_url} in time")
        if isinstance(exc, httpx.ConnectError):
            return APIConnectionError(f"could not connect to {self.display_url}")
        return APIConnectionError(
            f"the connection to {self.display_url} failed ({type(exc).__name__})"
        )


def resource_id(value: UUID | str) -> str:
    """Return the id as it goes into a path. Anything but a UUID could change the path."""
    return str(value if isinstance(value, UUID) else UUID(value))


def _status_error(response: httpx.Response, content: bytes) -> APIError | UnexpectedResponseError:
    status = response.status_code
    request_id = response.headers.get("X-Request-ID")
    if status < 400:
        return UnexpectedResponseError(
            f"unexpected HTTP {status}; redirects are not followed",
            status_code=status,
            request_id=request_id,
        )
    error_type = _STATUS_ERRORS.get(status, ServerError if status >= 500 else APIError)
    try:
        body = _ErrorBody.model_validate_json(content)
    except ValidationError:
        error = error_type(status, request_id=request_id)
    else:
        error = error_type(
            status,
            code=body.code,
            message=body.message,
            request_id=body.request_id,
            details=body.details,
        )
    if isinstance(error, RateLimitError):
        retry_after = response.headers.get("Retry-After", "")
        error.retry_after = float(retry_after) if retry_after.isdecimal() else None
    return error
