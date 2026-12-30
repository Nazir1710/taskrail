"""How a job is prioritized, bounded and retried."""

import math
import random
from collections.abc import Callable
from dataclasses import dataclass, fields

from taskrail_core.domain.errors import InvalidPolicyError

PRIORITY_MIN = -100
PRIORITY_MAX = 100
MAX_ATTEMPTS_LIMIT = 100
TIMEOUT_SECONDS_MIN = 1.0
TIMEOUT_SECONDS_MAX = 86_400.0
RETRY_DELAY_SECONDS_MAX = 86_400.0


@dataclass(frozen=True, slots=True)
class ExecutionPolicy:
    """Field names match the columns of ``jobs`` and ``schedules``."""

    priority: int = 0
    max_attempts: int = 5
    timeout_seconds: float = 60.0
    retry_initial_delay_seconds: float = 1.0
    retry_max_delay_seconds: float = 300.0

    def __post_init__(self) -> None:
        if not PRIORITY_MIN <= self.priority <= PRIORITY_MAX:
            raise InvalidPolicyError(f"priority must be from {PRIORITY_MIN} to {PRIORITY_MAX}")
        if not 1 <= self.max_attempts <= MAX_ATTEMPTS_LIMIT:
            raise InvalidPolicyError(f"max_attempts must be from 1 to {MAX_ATTEMPTS_LIMIT}")
        if not TIMEOUT_SECONDS_MIN <= self.timeout_seconds <= TIMEOUT_SECONDS_MAX:
            raise InvalidPolicyError(
                f"timeout_seconds must be from {TIMEOUT_SECONDS_MIN:g} to {TIMEOUT_SECONDS_MAX:g}"
            )
        if not (
            0
            <= self.retry_initial_delay_seconds
            <= self.retry_max_delay_seconds
            <= RETRY_DELAY_SECONDS_MAX
        ):
            raise InvalidPolicyError(
                "retry_initial_delay_seconds must not exceed retry_max_delay_seconds,"
                f" and both must be from 0 to {RETRY_DELAY_SECONDS_MAX:g}"
            )

    def changed_fields(self) -> dict[str, int | float]:
        """The fields that differ from the defaults."""
        return {
            field.name: getattr(self, field.name)
            for field in fields(self)
            if getattr(self, field.name) != field.default
        }


DEFAULT_POLICY = ExecutionPolicy()


def retry_delay_seconds(
    *,
    attempt_no: int,
    initial_seconds: float,
    max_seconds: float,
    draw: Callable[[], float] = random.random,
) -> float:
    """Exponential backoff with full jitter.

    The delay is uniform between zero and a ceiling that doubles with every attempt. Jitter
    over the whole range spreads out jobs that failed together, for example in an outage.
    ``draw`` returns a number from 0 to 1.
    """
    try:
        ceiling = min(max_seconds, math.ldexp(initial_seconds, attempt_no - 1))
    except OverflowError:
        ceiling = max_seconds
    return draw() * ceiling
