"""API configuration, read from ``TASKRAIL_*`` environment variables."""

import ipaddress

from pydantic import Field, field_validator

from taskrail_core.domain.workflows import GraphLimits
from taskrail_core.settings import InputSettings


class ApiSettings(InputSettings):
    # Reachable from other computers only by decision. Put a proxy with TLS in front then.
    api_host: str = "127.0.0.1"
    api_port: int = Field(default=8000, ge=1, le=65535)
    # Host header allow-list (JSON array). Stops a web page from reaching the API through DNS
    # rebinding.
    api_allowed_hosts: tuple[str, ...] = ("127.0.0.1", "localhost")
    # Addresses or networks (JSON array) of proxies whose X-Forwarded-For and X-Forwarded-Proto
    # are believed. Anybody else could use the headers to claim an address or HTTPS.
    trusted_proxies: tuple[str, ...] = ()
    # Requests in progress at once. More are answered with 503.
    api_max_concurrency: int = Field(default=200, ge=1, le=10_000)
    # Serves /docs and /openapi.json without authentication. /docs loads scripts from a CDN.
    api_docs: bool = False
    # Browser sessions end after this long, or earlier without any request.
    session_lifetime_seconds: int = Field(default=12 * 3600, ge=60, le=30 * 24 * 3600)
    session_idle_seconds: int = Field(default=3600, ge=60, le=30 * 24 * 3600)
    # Limits of one API process; 0 turns a limit off. Each credential can send twice its
    # rate in a burst.
    rate_limit_per_second: float = Field(default=200, ge=0, le=100_000, allow_inf_nan=False)
    sign_in_attempts_per_minute: int = Field(default=30, ge=0, le=10_000)
    # Unknown, expired and revoked credentials: failures of one client address, and database
    # lookups for all addresses together. Credentials that worked recently are not affected.
    failed_authentications_per_minute: int = Field(default=60, ge=0, le=10_000)
    unproven_lookups_per_second: float = Field(default=50, ge=0, le=10_000, allow_inf_nan=False)
    # New jobs and runs are refused while more jobs than this are READY.
    max_waiting_jobs: int = Field(default=100_000, ge=0, le=100_000_000)
    # Larger than the input limit because escapes and whitespace inflate a request body.
    max_request_bytes: int = Field(default=1024 * 1024, ge=1, le=64 * 1024 * 1024)
    # The dashboard's stream of change hints. One poller serves all streams of a process.
    sse_max_streams: int = Field(default=20, ge=0, le=1000)
    sse_poll_seconds: float = Field(default=1.0, ge=0.1, le=60, allow_inf_nan=False)
    # Limits for new workflow definitions. A run handles all of its nodes in one transaction,
    # so the upper bounds keep transactions short.
    workflow_max_nodes: int = Field(default=100, ge=1, le=1000)
    workflow_max_edges: int = Field(default=500, ge=0, le=10_000)
    workflow_max_depth: int = Field(default=50, ge=1, le=1000)

    @field_validator("trusted_proxies")
    @classmethod
    def _check_proxies(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        # Uvicorn would take anything else as a literal that never matches.
        for proxy in value:
            if ipaddress.ip_network(proxy).prefixlen == 0:
                raise ValueError("must not contain every address")
        return value

    @property
    def graph_limits(self) -> GraphLimits:
        return GraphLimits(
            self.workflow_max_nodes, self.workflow_max_edges, self.workflow_max_depth
        )
