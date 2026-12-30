"""Jobs, their history, and the ones that ended in DEAD."""

from datetime import datetime
from typing import Unpack
from uuid import UUID

from taskrail_sdk._polling import DEFAULT_POLL_SECONDS, DEFAULT_WAIT_SECONDS, wait_for
from taskrail_sdk._transport import Transport, resource_id
from taskrail_sdk.models import (
    Attempt,
    DeadLetter,
    Event,
    ExecutionOptions,
    Job,
    JobState,
    JobSummary,
    JsonInput,
    Page,
    SequencePage,
    _InputDefault,
)

_JOBS = "/api/v1/jobs"


class Jobs:
    def __init__(self, transport: Transport) -> None:
        self._transport = transport

    def submit(
        self,
        task_name: str,
        task_version: int,
        input: JsonInput | _InputDefault = _InputDefault.OMITTED,
        *,
        run_at: datetime | None = None,
        idempotency_key: str | None = None,
        **options: Unpack[ExecutionOptions],
    ) -> Job:
        """Submit a registered task, to run now or not before ``run_at``.

        ``run_at`` needs a time zone. With an ``idempotency_key``, the same call again returns
        the job of the first one instead of creating another.
        """
        body: dict[str, object] = {
            "task_name": task_name,
            "task_version": task_version,
            **options,
        }
        if input is not _InputDefault.OMITTED:
            body["input"] = input
        if run_at is not None:
            body["run_at"] = run_at.isoformat()
        return self._transport.post(_JOBS, Job, body=body, idempotency_key=idempotency_key)

    def get(self, job_id: UUID | str) -> Job:
        return self._get(job_id)

    def list(
        self,
        *,
        state: JobState | None = None,
        queue: str | None = None,
        task_name: str | None = None,
        original_job_id: UUID | str | None = None,
        limit: int | None = None,
        cursor: str | None = None,
    ) -> Page[JobSummary]:
        """List jobs, newest first."""
        params = {
            "state": state,
            "queue": queue,
            "task_name": task_name,
            "original_job_id": original_job_id,
            "limit": limit,
            "cursor": cursor,
        }
        return self._transport.get(_JOBS, Page[JobSummary], params=params)

    def list_attempts(
        self, job_id: UUID | str, *, limit: int | None = None, after: int | None = None
    ) -> SequencePage[Attempt]:
        """List the attempts to run a job, oldest first."""
        return self._transport.get(
            f"{_JOBS}/{resource_id(job_id)}/attempts",
            SequencePage[Attempt],
            params={"limit": limit, "after": after},
        )

    def list_events(
        self, job_id: UUID | str, *, limit: int | None = None, after: int | None = None
    ) -> SequencePage[Event]:
        """Return the history of a job in the order it happened."""
        return self._transport.get(
            f"{_JOBS}/{resource_id(job_id)}/events",
            SequencePage[Event],
            params={"limit": limit, "after": after},
        )

    def cancel(self, job_id: UUID | str) -> Job:
        """Cancel a job. A running one stays RUNNING until its worker notices the request.

        Effects that the handler already had are not undone.
        """
        return self._transport.post(f"{_JOBS}/{resource_id(job_id)}/cancel", Job)

    def redrive(self, job_id: UUID | str, *, idempotency_key: str | None = None) -> Job:
        """Submit a DEAD job again, as a new job with a full attempt budget."""
        return self._transport.post(
            f"{_JOBS}/{resource_id(job_id)}/redrive", Job, idempotency_key=idempotency_key
        )

    def list_dead_letters(
        self,
        *,
        queue: str | None = None,
        task_name: str | None = None,
        error_code: str | None = None,
        limit: int | None = None,
        cursor: str | None = None,
    ) -> Page[DeadLetter]:
        """List jobs that ended in DEAD, newest first."""
        params = {
            "queue": queue,
            "task_name": task_name,
            "error_code": error_code,
            "limit": limit,
            "cursor": cursor,
        }
        return self._transport.get("/api/v1/dead-letters", Page[DeadLetter], params=params)

    def wait(
        self,
        job_id: UUID | str,
        *,
        timeout: float = DEFAULT_WAIT_SECONDS,
        poll_interval: float = DEFAULT_POLL_SECONDS,
    ) -> Job:
        """Poll until the job has ended, successfully or not: check ``state``.

        Raises ``WaitTimeoutError`` after ``timeout`` seconds, which does not stop the job.
        """
        return wait_for(
            lambda cap: self._get(job_id, timeout_cap=cap),
            kind="job",
            timeout=timeout,
            poll_interval=poll_interval,
        )

    def _get(self, job_id: UUID | str, *, timeout_cap: float | None = None) -> Job:
        return self._transport.get(f"{_JOBS}/{resource_id(job_id)}", Job, timeout_cap=timeout_cap)
