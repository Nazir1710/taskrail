"""Worker configuration, read from ``TASKRAIL_*`` environment variables."""

import re
import socket
from typing import Annotated

from pydantic import Field, field_validator, model_validator
from pydantic_settings import NoDecode

from taskrail_core.domain.tasks import QUEUE_MAX_LENGTH, QUEUE_PATTERN
from taskrail_core.settings import ServiceSettings


class WorkerSettings(ServiceSettings):
    # Comma-separated in the environment, e.g. TASKRAIL_WORKER_QUEUES=default,reports
    worker_queues: Annotated[tuple[str, ...], NoDecode] = ("default",)
    worker_label: str = Field(default_factory=socket.gethostname, min_length=1, max_length=100)
    worker_concurrency: int = Field(default=4, ge=1, le=64)
    worker_poll_seconds: float = Field(default=0.25, gt=0, le=60)
    worker_max_idle_seconds: float = Field(default=2.0, gt=0, le=60)
    worker_shutdown_grace_seconds: float = Field(default=30.0, ge=0, le=3600)
    worker_completion_retry_seconds: float = Field(default=60.0, ge=0, le=3600)
    lease_seconds: float = Field(default=30.0, gt=0, le=3600)
    heartbeat_seconds: float = Field(default=10.0, gt=0, le=1800)
    max_result_bytes: int = Field(default=256 * 1024, ge=1, le=16 * 1024 * 1024)

    @field_validator("worker_queues", mode="before")
    @classmethod
    def _split_queues(cls, value: object) -> object:
        if isinstance(value, str):
            return tuple(part.strip() for part in value.split(",") if part.strip())
        return value

    @field_validator("worker_queues")
    @classmethod
    def _check_queues(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        if not value:
            raise ValueError("at least one queue is required")
        for queue in value:
            if len(queue) > QUEUE_MAX_LENGTH or not re.fullmatch(QUEUE_PATTERN, queue):
                raise ValueError(f"invalid queue name: {queue!r}")
        return tuple(dict.fromkeys(value))

    @model_validator(mode="after")
    def _check_intervals(self) -> "WorkerSettings":
        # At least one heartbeat may fail or be late without costing a lease.
        if self.heartbeat_seconds > self.lease_seconds / 2:
            raise ValueError("heartbeat_seconds must be at most half of lease_seconds")
        if self.worker_max_idle_seconds < self.worker_poll_seconds:
            raise ValueError("worker_max_idle_seconds must be at least worker_poll_seconds")
        return self
