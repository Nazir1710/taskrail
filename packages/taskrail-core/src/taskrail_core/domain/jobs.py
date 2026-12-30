"""Job state machine and the value objects exchanged around job execution.

Delayed jobs and jobs that wait for a retry are READY with ``available_at`` in the future. Only
workflow nodes can be BLOCKED or SKIPPED.
"""

from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from types import MappingProxyType
from uuid import UUID

from pydantic import JsonValue

from taskrail_core.domain.errors import IllegalTransitionError
from taskrail_core.domain.tasks import TaskRef

MAX_ERROR_DETAIL_CHARS = 2000


class JobState(StrEnum):
    BLOCKED = "BLOCKED"
    READY = "READY"
    RUNNING = "RUNNING"
    SUCCEEDED = "SUCCEEDED"
    DEAD = "DEAD"
    SKIPPED = "SKIPPED"
    CANCELLED = "CANCELLED"


class AttemptOutcome(StrEnum):
    """What happened to one attempt, which can differ from the outcome of its job.

    CANCELLED means that the worker stopped the handler on request. EXPIRED means that the
    lease ran out, so nobody knows how far the handler got.
    """

    SUCCEEDED = "SUCCEEDED"
    FAILED = "FAILED"
    EXPIRED = "EXPIRED"
    CANCELLED = "CANCELLED"


class JobEventType(StrEnum):
    SUBMITTED = "job.submitted"
    RELEASED = "job.released"
    SKIPPED = "job.skipped"
    CLAIMED = "job.claimed"
    REQUEUED = "job.requeued"
    SUCCEEDED = "job.succeeded"
    DEAD = "job.dead"
    CANCEL_REQUESTED = "job.cancel_requested"
    CANCELLED = "job.cancelled"


ALLOWED_TRANSITIONS: Mapping[JobState, frozenset[JobState]] = MappingProxyType(
    {
        # To DEAD without an attempt if the input of the node cannot be resolved.
        JobState.BLOCKED: frozenset(
            {JobState.READY, JobState.DEAD, JobState.SKIPPED, JobState.CANCELLED}
        ),
        JobState.READY: frozenset({JobState.RUNNING, JobState.CANCELLED}),
        JobState.RUNNING: frozenset(
            {JobState.READY, JobState.SUCCEEDED, JobState.DEAD, JobState.CANCELLED}
        ),
        JobState.SUCCEEDED: frozenset(),
        JobState.DEAD: frozenset(),
        JobState.SKIPPED: frozenset(),
        JobState.CANCELLED: frozenset(),
    }
)

TERMINAL_STATES = frozenset(state for state, targets in ALLOWED_TRANSITIONS.items() if not targets)


def ensure_transition(current: JobState, target: JobState) -> None:
    """Raise ``IllegalTransitionError`` unless ``current -> target`` is allowed."""
    if target not in ALLOWED_TRANSITIONS[current]:
        raise IllegalTransitionError(f"job cannot move from {current} to {target}")


def state_after_failed_attempt(
    *, attempt_count: int, max_attempts: int, retryable: bool, cancel_requested: bool
) -> JobState:
    """Decide what follows a failure, a timeout or a lost lease. Each used up one attempt."""
    if cancel_requested:
        return JobState.CANCELLED
    return JobState.READY if retryable and attempt_count < max_attempts else JobState.DEAD


# Identifies one lease: a job can be leased again, but never with the same epoch.
type LeaseKey = tuple[UUID, int]


@dataclass(frozen=True, slots=True)
class ClaimedJob:
    """A claim token whose ownership becomes valid after commit."""

    job_id: UUID
    task: TaskRef
    queue: str
    input: JsonValue = field(repr=False)
    attempt_no: int
    lease_epoch: int
    worker_id: UUID
    timeout_seconds: float
    # For metrics and traces only. How long the job had been due when it was claimed.
    waited_seconds: float | None = field(default=None, compare=False)
    trace_parent: str | None = field(default=None, compare=False)

    @property
    def lease(self) -> LeaseKey:
        return self.job_id, self.lease_epoch


@dataclass(frozen=True, slots=True)
class Success:
    result: JsonValue = field(repr=False)


@dataclass(frozen=True, slots=True)
class Failure:
    """A failed attempt. ``detail`` must already be safe to store and show to operators.

    A failure that would only repeat itself is not ``retryable`` and ends the job at once.
    """

    code: str
    detail: str
    retryable: bool = True

    def __post_init__(self) -> None:
        # PostgreSQL text rejects NUL and lone surrogates; losing the failure record over
        # an odd error message would be worse than replacing a few characters.
        clean = self.detail.replace("\x00", "\ufffd").encode("utf-8", "replace").decode("utf-8")
        object.__setattr__(self, "detail", clean[:MAX_ERROR_DETAIL_CHARS])


@dataclass(frozen=True, slots=True)
class Cancelled:
    """The worker stopped the handler because cancellation of the job was requested."""


type Completion = Success | Failure | Cancelled
