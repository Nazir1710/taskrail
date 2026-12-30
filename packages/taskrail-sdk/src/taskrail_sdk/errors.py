"""What can go wrong with a request.

No message contains a request body, a credential or the body of an unexpected response.
"""

from uuid import UUID


class TaskRailError(Exception):
    """Base class of every error that a request can raise.

    ``outcome_unknown`` is true if a request that changes something failed in a way that does not
    show whether the server applied it. ``idempotency_key`` is the key that was sent, if any.
    Repeating the call with the same key cannot create a second job or run.
    """

    outcome_unknown: bool = False
    idempotency_key: str | None = None


class APIConnectionError(TaskRailError):
    """No response: the server could not be reached, or the connection broke."""


class APITimeoutError(APIConnectionError):
    """No response within the request timeout. This says nothing about any job or run."""


class APIError(TaskRailError):
    """The server, or something in front of it, answered with an error status.

    ``code`` is TaskRail's error code, such as ``idempotency_conflict``. It is ``None`` if the
    body was not TaskRail's error format, for example from a proxy.
    """

    def __init__(
        self,
        status_code: int,
        *,
        code: str | None = None,
        message: str | None = None,
        request_id: str | None = None,
        details: list[dict[str, object]] | None = None,
    ) -> None:
        text = f"HTTP {status_code}"
        if code:
            text += f" {code}"
        if message:
            text += f": {message}"
        if request_id:
            text += f" (request id {request_id})"
        super().__init__(text)
        self.status_code = status_code
        self.code = code
        self.message = message
        self.request_id = request_id
        self.details = details or []


class InvalidRequestError(APIError):
    """400, 413 or 422: the request is not acceptable. ``details`` locate the problems."""


class AuthenticationError(APIError):
    """401: no API key was sent, or it is not valid (any more).

    ``code`` is ``authentication_required`` or ``invalid_credentials``. The request was refused
    before it was read, so nothing has changed.
    """


class PermissionDeniedError(APIError):
    """403: the role of the API key does not include this operation. Nothing has changed."""


class NotFoundError(APIError):
    """404."""


class ConflictError(APIError):
    """409: the current state does not allow it, or a key or version is taken."""


class RateLimitError(APIError):
    """429: too many requests or too many waiting jobs. Nothing has changed.

    ``retry_after`` is the server's wish in seconds, if it stated one.
    """

    retry_after: float | None = None


class ServerError(APIError):
    """5xx. For a request that changes something, the outcome is unknown."""


class UnexpectedResponseError(TaskRailError):
    """The response is not what the TaskRail API sends. Is the base URL right?"""

    def __init__(self, message: str, *, status_code: int, request_id: str | None) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.request_id = request_id


class WaitTimeoutError(TaskRailError):
    """The client stopped waiting. The job or run is not affected and keeps going.

    This is not the execution timeout of a job, which the server enforces and reports as the
    error code ``execution_timeout``. ``state`` is the last state seen.
    """

    def __init__(self, kind: str, resource_id: UUID, state: str, timeout: float) -> None:
        super().__init__(
            f"stopped waiting for {kind} {resource_id} after {timeout:g} s; it was {state}"
        )
        self.resource_id = resource_id
        self.state = state
        self.timeout = timeout
