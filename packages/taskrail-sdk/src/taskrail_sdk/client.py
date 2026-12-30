"""The client of one TaskRail server."""

from collections.abc import Mapping
from types import TracebackType
from typing import Literal, Self

import httpx

from taskrail_sdk._transport import Transport
from taskrail_sdk.credentials import Credentials
from taskrail_sdk.jobs import Jobs
from taskrail_sdk.models import Health, Overview, Principal, Statistics, Task, TaskList
from taskrail_sdk.schedules import Schedules
from taskrail_sdk.workers import Workers
from taskrail_sdk.workflows import Workflows

DEFAULT_TIMEOUT_SECONDS = 10.0


class TaskRailClient:
    """A synchronous client. Close it, or use it as a context manager.

    ``timeout`` bounds each step of a request (connecting, sending, waiting for data), in
    seconds. It has no influence on how long jobs may run.

    ``api_key`` defaults to the environment variable ``TASKRAIL_API_KEY``, or to the content of
    the file that ``TASKRAIL_API_KEY_FILE`` names. A key is only sent over HTTPS or to this
    computer, unless ``allow_insecure_http`` is set.

    ``auth`` and ``headers`` are handed to HTTPX for a gateway in front of the server. With
    ``auth``, credentials in ``base_url`` or an ``Authorization`` header, no key is taken from
    the environment. ``transport`` replaces the HTTPX transport, for proxies, TLS settings or
    tests.
    """

    def __init__(
        self,
        base_url: str,
        *,
        api_key: str | None = None,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
        auth: httpx.Auth | None = None,
        headers: Mapping[str, str] | None = None,
        transport: httpx.BaseTransport | None = None,
        allow_insecure_http: bool = False,
    ) -> None:
        self._transport = Transport(
            base_url,
            api_key=api_key,
            timeout=timeout,
            auth=auth,
            headers=headers,
            transport=transport,
            allow_insecure_http=allow_insecure_http,
        )
        self.jobs = Jobs(self._transport)
        self.workflows = Workflows(self._transport)
        self.schedules = Schedules(self._transport)
        self.workers = Workers(self._transport)
        self.credentials = Credentials(self._transport)

    def live(self) -> Health:
        """Is the API process running? Does not involve the database."""
        return self._transport.get("/health/live", Health)

    def ready(self) -> Health:
        """Can the API serve requests? Raises ``ServerError`` if the database is not usable."""
        return self._transport.get("/health/ready", Health)

    def whoami(self) -> Principal:
        """Return the identity, role and permissions that the server sees."""
        return self._transport.get("/api/v1/session", Principal)

    def overview(self) -> Overview:
        """Count jobs, workflow runs, workers and schedules in their current states."""
        return self._transport.get("/api/v1/overview", Overview)

    def statistics(self, window: Literal["1h", "6h", "24h"] = "1h") -> Statistics:
        """Summarize throughput, outcomes and latencies of a recent period."""
        return self._transport.get("/api/v1/statistics", Statistics, params={"window": window})

    def tasks(self) -> tuple[Task, ...]:
        """List the task versions that the server accepts."""
        return self._transport.get("/api/v1/tasks", TaskList).items

    def close(self) -> None:
        self._transport.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.close()
