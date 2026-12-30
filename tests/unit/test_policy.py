"""Retry policy and what follows a failed attempt."""

import math

import pytest
from hypothesis import given
from hypothesis import strategies as st

from taskrail_core.domain.errors import InvalidPolicyError
from taskrail_core.domain.jobs import JobState, state_after_failed_attempt
from taskrail_core.domain.policy import ExecutionPolicy, retry_delay_seconds


def test_ceiling_doubles_with_every_attempt_up_to_the_maximum() -> None:
    ceilings = [
        retry_delay_seconds(attempt_no=n, initial_seconds=1, max_seconds=10, draw=lambda: 1.0)
        for n in range(1, 7)
    ]
    assert ceilings == [1, 2, 4, 8, 10, 10]


def test_small_valid_initial_delay_keeps_doubling_after_64_attempts() -> None:
    assert (
        retry_delay_seconds(
            attempt_no=70, initial_seconds=2.0**-65, max_seconds=300, draw=lambda: 1.0
        )
        == 16.0
    )


@given(
    attempt_no=st.integers(1, 32767),
    initial=st.floats(0, 86_400),
    extra=st.floats(0, 86_400),
    draw=st.floats(0, 1),
)
def test_delay_stays_within_its_bounds(
    attempt_no: int, initial: float, extra: float, draw: float
) -> None:
    maximum = initial + extra
    delay = retry_delay_seconds(
        attempt_no=attempt_no, initial_seconds=initial, max_seconds=maximum, draw=lambda: draw
    )
    assert math.isfinite(delay)
    assert 0 <= delay <= maximum


def test_jitter_covers_the_whole_range() -> None:
    delays = [
        retry_delay_seconds(attempt_no=3, initial_seconds=1, max_seconds=60) for _ in range(2000)
    ]
    # With 2000 uniform draws, missing the outer tenths has a probability below 1e-90.
    assert min(delays) < 0.4
    assert max(delays) > 3.6


@pytest.mark.parametrize(
    "fields",
    [
        {"priority": 101},
        {"priority": -101},
        {"max_attempts": 0},
        {"max_attempts": 101},
        {"timeout_seconds": 0},
        {"timeout_seconds": math.nan},
        {"timeout_seconds": 86_401},
        {"retry_initial_delay_seconds": -1},
        {"retry_initial_delay_seconds": 2, "retry_max_delay_seconds": 1},
        {"retry_max_delay_seconds": math.inf},
    ],
)
def test_policies_out_of_bounds_are_refused(fields: dict[str, float]) -> None:
    with pytest.raises(InvalidPolicyError):
        ExecutionPolicy(**fields)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("attempt_count", "retryable", "cancel_requested", "expected"),
    [
        (2, True, False, JobState.READY),
        (3, True, False, JobState.DEAD),
        (1, False, False, JobState.DEAD),
        (1, True, True, JobState.CANCELLED),
        (3, False, True, JobState.CANCELLED),
    ],
)
def test_state_after_a_failed_attempt(
    attempt_count: int, retryable: bool, cancel_requested: bool, expected: JobState
) -> None:
    assert (
        state_after_failed_attempt(
            attempt_count=attempt_count,
            max_attempts=3,
            retryable=retryable,
            cancel_requested=cancel_requested,
        )
        is expected
    )
