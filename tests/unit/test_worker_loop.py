"""Worker behaviour that does not need PostgreSQL: backoff, settings, completion retry."""

from uuid import uuid4

import pytest
from pydantic import ValidationError
from sqlalchemy.exc import DataError, OperationalError
from sqlalchemy.ext.asyncio import async_sessionmaker

import taskrail_worker.worker as worker_module
from support import worker_settings
from taskrail_core.domain.errors import StaleAttemptError
from taskrail_core.domain.jobs import ClaimedJob, Completion, Failure, JobState, Success
from taskrail_core.manifest import ECHO_V1
from taskrail_core.persistence.completions import RecordedCompletion
from taskrail_worker.handlers import registry
from taskrail_worker.settings import WorkerSettings
from taskrail_worker.worker import IdleBackoff, Worker

URL = "postgresql+psycopg://user:hunter2@127.0.0.1:1/none"
CLAIM = ClaimedJob(uuid4(), ECHO_V1, "default", {"message": "hi"}, 1, 1, uuid4(), 60)


def outage() -> OperationalError:
    return OperationalError("UPDATE", {}, Exception("connection lost"))


async def record(
    monkeypatch: pytest.MonkeyPatch,
    replies: list[Exception | None],
    completion: Completion,
    **settings: object,
) -> list[Completion]:
    """Run ``Worker._record`` against scripted database replies; return the reports sent."""
    sent: list[Completion] = []

    async def fake_complete(
        _session: object, _claim: ClaimedJob, report: Completion
    ) -> RecordedCompletion:
        sent.append(report)
        if (reply := replies[min(len(sent), len(replies)) - 1]) is not None:
            raise reply
        return RecordedCompletion(JobState.SUCCEEDED)

    monkeypatch.setattr(worker_module, "complete_attempt", fake_complete)
    worker = Worker(async_sessionmaker(), registry, worker_settings(URL, **settings))
    await worker._record(CLAIM, completion)
    return sent


async def test_completion_is_retried_through_an_outage(monkeypatch: pytest.MonkeyPatch) -> None:
    success = Success("done")
    assert await record(monkeypatch, [outage(), outage(), None], success) == [success] * 3


async def test_completion_retry_is_bounded(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    sent = await record(
        monkeypatch, [outage()], Success("done"), worker_completion_retry_seconds=0.25
    )
    assert 1 < len(sent) < 5
    assert "job stays RUNNING" in caplog.text


async def test_stale_completion_is_dropped(monkeypatch: pytest.MonkeyPatch) -> None:
    stale = StaleAttemptError(CLAIM.job_id, CLAIM.lease_epoch)
    assert len(await record(monkeypatch, [stale], Success("done"))) == 1


async def test_result_refused_by_the_database_becomes_a_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    refused = DataError("UPDATE", {}, Exception("unsupported"))
    first, second = await record(monkeypatch, [refused, None], Success("done"))
    assert isinstance(first, Success)
    assert isinstance(second, Failure)
    assert second.code == "invalid_result"


def test_idle_backoff_doubles_to_the_cap_and_resets() -> None:
    backoff = IdleBackoff(0.25, 2.0)
    for expected in (0.25, 0.5, 1.0, 2.0, 2.0):
        assert expected / 2 <= backoff.next_delay() <= expected
    backoff.reset()
    assert backoff.next_delay() <= 0.25


def test_settings_from_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TASKRAIL_DATABASE_URL", URL)
    monkeypatch.setenv("TASKRAIL_WORKER_QUEUES", "default, reports,default")
    settings = WorkerSettings()
    assert settings.worker_queues == ("default", "reports")
    assert settings.worker_concurrency == 4
    assert "hunter2" not in repr(settings)


@pytest.mark.parametrize(
    "overrides",
    [
        {"worker_queues": ""},
        {"worker_queues": "Bad Queue"},
        {"worker_concurrency": 0},
        {"worker_poll_seconds": 5, "worker_max_idle_seconds": 1},
        {"lease_seconds": 10, "heartbeat_seconds": 6},
    ],
)
def test_invalid_settings_are_rejected(overrides: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        worker_settings(URL, **overrides)


def test_rejected_database_url_does_not_leak_its_password() -> None:
    with pytest.raises(ValidationError) as caught:
        worker_settings("postgres://user:hunter2@db/app")
    assert "hunter2" not in str(caught.value)
