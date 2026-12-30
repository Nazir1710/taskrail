"""Waiting: deadlines, terminal states and failures while polling."""

import json
from collections.abc import Iterator

import httpx
import pytest

import sdk_support as fake
from sdk_support import JOB_ID, RUN_ID, FakeApi
from taskrail_sdk import (
    APIConnectionError,
    APITimeoutError,
    JobState,
    NotFoundError,
    ServerError,
    TaskRailClient,
    WaitTimeoutError,
    WorkflowRunState,
)


class Clock:
    """Stands in for the ``time`` module. Sleeping is the only thing that takes time."""

    def __init__(self) -> None:
        self.now = 1000.0
        self.sleeps: list[float] = []

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> Clock:
    clock = Clock()
    monkeypatch.setattr("taskrail_sdk._polling.time", clock)
    return clock


def reply(state: str) -> httpx.Response:
    return httpx.Response(200, json=fake.job(state=state))


def connect(api: FakeApi) -> TaskRailClient:
    return TaskRailClient(fake.BASE_URL, transport=api.transport)


@pytest.mark.parametrize("state", ["SUCCEEDED", "DEAD", "SKIPPED", "CANCELLED"])
def test_wait_ends_in_every_terminal_job_state(clock: Clock, state: str) -> None:
    api = FakeApi(reply("BLOCKED"), reply("READY"), reply("RUNNING"), reply(state))
    with connect(api) as client:
        assert client.jobs.wait(JOB_ID).state == state
    assert len(api.requests) == 4


@pytest.mark.parametrize("state", ["SUCCEEDED", "FAILED", "CANCELLED"])
def test_wait_ends_in_every_terminal_run_state(clock: Clock, state: str) -> None:
    api = FakeApi(
        httpx.Response(200, json=fake.run(state="RUNNING")),
        httpx.Response(200, json=fake.run(state=state)),
    )
    with connect(api) as client:
        assert client.workflows.wait(RUN_ID).state is WorkflowRunState(state)
    assert len(api.requests) == 2


def test_the_interval_grows_and_the_last_sleep_ends_at_the_deadline(clock: Clock) -> None:
    api = FakeApi(*[reply("RUNNING") for _ in range(20)])
    with connect(api) as client, pytest.raises(WaitTimeoutError) as caught:
        client.jobs.wait(JOB_ID, timeout=10, poll_interval=1)
    assert clock.sleeps == [1, 1.5, 2, 2, 2, 1.5]
    assert clock.now == 1010
    error = caught.value
    assert (error.resource_id, error.state, error.timeout) == (JOB_ID, JobState.RUNNING, 10)
    assert str(error) == f"stopped waiting for job {JOB_ID} after 10 s; it was RUNNING"
    assert not error.outcome_unknown


def test_a_request_never_gets_longer_than_the_time_left(clock: Clock) -> None:
    api = FakeApi(*[reply("RUNNING") for _ in range(20)])
    with connect(api) as client, pytest.raises(WaitTimeoutError):
        client.jobs.wait(JOB_ID, timeout=12, poll_interval=3)
    limits = [request.extensions["timeout"]["read"] for request in api.requests]
    assert limits == [10, 9, 6, 3]


def test_no_waiting_time_still_looks_once(clock: Clock) -> None:
    api = FakeApi(reply("SUCCEEDED"))
    with connect(api) as client:
        assert client.jobs.wait(JOB_ID, timeout=0).state is JobState.SUCCEEDED
    api = FakeApi(reply("READY"))
    with connect(api) as client, pytest.raises(WaitTimeoutError):
        client.jobs.wait(JOB_ID, timeout=0)
    assert (len(api.requests), clock.sleeps) == (1, [])


def test_a_positive_wait_does_not_send_a_poll_after_its_deadline(clock: Clock) -> None:
    api = FakeApi(reply("READY"), reply("SUCCEEDED"))
    with connect(api) as client, pytest.raises(WaitTimeoutError):
        client.jobs.wait(JOB_ID, timeout=0.1, poll_interval=1)
    assert len(api.requests) == 1
    assert api.sent.extensions["timeout"]["read"] == 0.1


def test_poll_stops_reading_a_trickling_body(clock: Clock, monkeypatch: pytest.MonkeyPatch) -> None:
    class SlowBody(httpx.SyncByteStream):
        closed = False
        consumed = False

        def __iter__(self) -> Iterator[bytes]:
            clock.sleep(0.06)
            yield b" "
            clock.sleep(0.06)
            yield b" "
            self.consumed = True
            yield json.dumps(fake.job()).encode()

        def close(self) -> None:
            self.closed = True

    monkeypatch.setattr("taskrail_sdk._transport.time", clock)
    body = SlowBody()
    api = FakeApi(httpx.Response(200, stream=body))
    with connect(api) as client, pytest.raises(APITimeoutError):
        client.jobs.wait(JOB_ID, timeout=0.1)
    assert body.closed
    assert not body.consumed


def test_passing_failures_are_tolerated_after_the_first_answer(clock: Clock) -> None:
    api = FakeApi(
        reply("RUNNING"),
        httpx.ConnectError("restarting"),
        httpx.Response(503, json=fake.error("storage_unavailable")),
        httpx.ReadTimeout("slow"),
        httpx.Response(429),
        reply("SUCCEEDED"),
    )
    with connect(api) as client:
        assert client.jobs.wait(JOB_ID).state is JobState.SUCCEEDED
    assert len(api.requests) == 6


def test_a_failure_that_lasts_until_the_deadline_is_the_cause(clock: Clock) -> None:
    api = FakeApi(reply("RUNNING"), *[httpx.ConnectError("gone") for _ in range(20)])
    with connect(api) as client, pytest.raises(WaitTimeoutError) as caught:
        client.jobs.wait(JOB_ID, timeout=5, poll_interval=1)
    assert caught.value.state == "RUNNING"
    assert isinstance(caught.value.__cause__, APIConnectionError)


@pytest.mark.parametrize(
    ("failures", "error_type"),
    [
        ([httpx.ConnectError("refused")], APIConnectionError),
        ([reply("RUNNING"), httpx.Response(404, json=fake.error("job_not_found"))], NotFoundError),
        ([reply("RUNNING"), httpx.Response(500)], ServerError),
    ],
)
def test_other_failures_end_the_wait(
    clock: Clock, failures: list[httpx.Response | Exception], error_type: type[Exception]
) -> None:
    api = FakeApi(*failures)
    with connect(api) as client, pytest.raises(error_type):
        client.jobs.wait(JOB_ID)
    assert len(api.requests) == len(failures)
