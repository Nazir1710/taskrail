"""Waiting for a job or a run to finish."""

import math
import time
from collections.abc import Callable

from taskrail_sdk.errors import (
    APIConnectionError,
    RateLimitError,
    ServerError,
    TaskRailError,
    WaitTimeoutError,
)
from taskrail_sdk.models import Job, WorkflowRun

DEFAULT_WAIT_SECONDS = 60.0
DEFAULT_POLL_SECONDS = 0.2
_MAX_POLL_SECONDS = 2.0
_SNAPSHOT_TIMEOUT_SECONDS = 1.0


def wait_for[R: (Job, WorkflowRun)](
    fetch: Callable[[float], R],
    *,
    kind: str,
    timeout: float,
    poll_interval: float,
) -> R:
    """Poll until the state is terminal. ``fetch`` takes a cap for the request timeout.

    The interval grows by half each time, up to 2 s or ``poll_interval`` if that is longer. If
    the first request fails, its error is raised. Later ones that fail for a passing reason are
    repeated until the deadline, which is safe because they only read.
    """
    validate_wait_timeout(timeout)
    if not (math.isfinite(poll_interval) and poll_interval > 0):
        raise ValueError("poll_interval must be a positive number of seconds")
    deadline = time.monotonic() + timeout
    interval = poll_interval
    seen: R | None = None
    failure: TaskRailError | None = None
    cap = timeout or _SNAPSHOT_TIMEOUT_SECONDS
    while True:
        if seen is not None and cap <= 0:
            raise WaitTimeoutError(kind, seen.id, seen.state, timeout) from failure
        try:
            seen = fetch(cap)
        except TaskRailError as error:
            if seen is None or not _is_passing(error):
                raise
            failure = error
        else:
            failure = None
            if seen.state.is_terminal:
                return seen
        remaining = deadline - time.monotonic()
        if remaining > 0:
            time.sleep(min(interval, remaining))
        cap = deadline - time.monotonic()
        interval = min(interval * 1.5, max(poll_interval, _MAX_POLL_SECONDS))


def validate_wait_timeout(timeout: float) -> None:
    if not (math.isfinite(timeout) and timeout >= 0):
        raise ValueError("timeout must be zero or a positive number of seconds")


def _is_passing(error: TaskRailError) -> bool:
    if isinstance(error, ServerError):
        return error.status_code in (502, 503, 504)
    return isinstance(error, APIConnectionError | RateLimitError)
