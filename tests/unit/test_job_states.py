import pytest

from taskrail_core.domain.errors import IllegalTransitionError
from taskrail_core.domain.jobs import (
    ALLOWED_TRANSITIONS,
    MAX_ERROR_DETAIL_CHARS,
    TERMINAL_STATES,
    Failure,
    JobState,
    ensure_transition,
)

DOCUMENTED_TRANSITIONS = {
    (JobState.BLOCKED, JobState.READY),
    (JobState.BLOCKED, JobState.DEAD),
    (JobState.BLOCKED, JobState.SKIPPED),
    (JobState.BLOCKED, JobState.CANCELLED),
    (JobState.READY, JobState.RUNNING),
    (JobState.READY, JobState.CANCELLED),
    (JobState.RUNNING, JobState.READY),
    (JobState.RUNNING, JobState.SUCCEEDED),
    (JobState.RUNNING, JobState.DEAD),
    (JobState.RUNNING, JobState.CANCELLED),
}


@pytest.mark.parametrize("current", JobState)
@pytest.mark.parametrize("target", JobState)
def test_exactly_the_documented_transitions_are_allowed(
    current: JobState, target: JobState
) -> None:
    if (current, target) in DOCUMENTED_TRANSITIONS:
        ensure_transition(current, target)
    else:
        with pytest.raises(IllegalTransitionError):
            ensure_transition(current, target)


def test_every_state_has_a_rule_and_terminal_states_are_final() -> None:
    assert set(ALLOWED_TRANSITIONS) == set(JobState)
    assert {
        JobState.SUCCEEDED,
        JobState.DEAD,
        JobState.SKIPPED,
        JobState.CANCELLED,
    } == TERMINAL_STATES


def test_failure_detail_is_always_storable() -> None:
    failure = Failure("handler_error", "a\x00b\ud800" + "x" * 5000)
    assert "\x00" not in failure.detail
    failure.detail.encode("utf-8")
    assert len(failure.detail) == MAX_ERROR_DETAIL_CHARS


def test_payloads_do_not_appear_in_reprs() -> None:
    from taskrail_core.domain.jobs import Success

    assert "hunter2" not in repr(Success({"password": "hunter2"}))
