"""Worker identity and liveness."""

from enum import StrEnum


class WorkerState(StrEnum):
    ALIVE = "ALIVE"
    LOST = "LOST"  # stopped sending heartbeats without announcing a shutdown
    STOPPED = "STOPPED"
