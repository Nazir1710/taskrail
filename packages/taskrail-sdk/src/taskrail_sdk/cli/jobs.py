"""``taskrail jobs``"""

from datetime import datetime
from functools import partial
from typing import Annotated
from uuid import UUID

import typer

from taskrail_sdk import Attempt, DeadLetter, Event, Job, JobState, JobSummary, paginate
from taskrail_sdk.cli import common

app = typer.Typer(no_args_is_help=True, help="Submit, inspect and control jobs.")

JobId = Annotated[UUID, typer.Argument(help="Job id.")]

_JOB_COLUMNS: common.Columns[JobSummary] = {
    "ID": lambda job: job.id,
    "TASK": lambda job: f"{job.task_name}@{job.task_version}",
    "STATE": lambda job: job.state,
    "ATTEMPTS": lambda job: f"{job.attempt_count}/{job.max_attempts}",
    "QUEUE": lambda job: job.queue,
    "CREATED": lambda job: job.created_at,
}
_DEAD_COLUMNS: common.Columns[DeadLetter] = {
    "ID": lambda job: job.id,
    "TASK": lambda job: f"{job.task_name}@{job.task_version}",
    "ERROR": lambda job: job.error_code,
    "ATTEMPTS": lambda job: job.attempt_count,
    "NODE": lambda job: job.node_id,
    "FINISHED": lambda job: job.finished_at,
}
_ATTEMPT_COLUMNS: common.Columns[Attempt] = {
    "ATTEMPT": lambda attempt: attempt.attempt_no,
    "OUTCOME": lambda attempt: attempt.outcome,
    "ERROR": lambda attempt: attempt.error_code,
    "WORKER": lambda attempt: attempt.worker_id,
    "CLAIMED": lambda attempt: attempt.claimed_at,
    "FINISHED": lambda attempt: attempt.finished_at,
}
_EVENT_COLUMNS: common.Columns[Event] = {
    "SEQ": lambda event: event.sequence,
    "EVENT": lambda event: event.event_type,
    "AT": lambda event: event.occurred_at,
    "DETAILS": lambda event: event.metadata,
}


def _show(ctx: typer.Context, job: Job) -> None:
    attempt = job.latest_attempt
    fields = {
        "id": job.id,
        "task": f"{job.task_name}@{job.task_version}",
        "state": job.state,
        "queue": job.queue,
        "priority": job.priority,
        "attempts": f"{job.attempt_count}/{job.max_attempts}",
        "error": job.error_code,
        "error detail": attempt.error_detail if attempt else None,
        "result": job.result,
        "available at": job.available_at,
        "cancel requested": job.cancel_requested_at,
        "redrive of": job.original_job_id,
        "workflow run": job.workflow_run_id,
        "node": job.node_id,
        "created": job.created_at,
        "finished": job.finished_at,
    }
    common.emit(ctx, job, lambda: common.record(fields))


def _end_of_wait(job: Job) -> None:
    if job.state is not JobState.SUCCEEDED:
        raise typer.Exit(common.ExitCode.UNSUCCESSFUL)


@app.command()
def submit(
    ctx: typer.Context,
    task: Annotated[str, typer.Argument(help="Registered task name, such as demo.sum.")],
    task_version: Annotated[int, typer.Option(help="Exact version of the task.")],
    input_json: common.InputJson = None,
    input_file: common.InputFile = None,
    queue: common.Queue = None,
    priority: common.Priority = None,
    max_attempts: common.MaxAttempts = None,
    execution_timeout: common.ExecutionTimeout = None,
    retry_initial_delay: common.RetryInitialDelay = None,
    retry_max_delay: common.RetryMaxDelay = None,
    run_at: Annotated[
        str | None,
        typer.Option(help="Do not start before this time, such as 2030-01-01T09:00:00Z."),
    ] = None,
    idempotency_key: common.IdempotencyKey = None,
    wait: common.Wait = False,
    wait_timeout: common.WaitTimeout = 60.0,
) -> None:
    """Submit a job for a registered task."""
    task_input = common.read_input(input_json, input_file)
    options = common.execution_options(
        queue=queue,
        priority=priority,
        max_attempts=max_attempts,
        execution_timeout=execution_timeout,
        retry_initial_delay=retry_initial_delay,
        retry_max_delay=retry_max_delay,
    )
    start = _moment(run_at) if run_at is not None else None
    with common.connect(ctx, if_unknown=common.USE_A_KEY) as client:
        job = client.jobs.submit(
            task,
            task_version,
            task_input,
            run_at=start,
            idempotency_key=idempotency_key,
            **options,
        )
        if wait:
            common.waiting_after_submit(ctx, "job", job.id)
            job = client.jobs.wait(job.id, timeout=wait_timeout)
        _show(ctx, job)
    if wait:
        _end_of_wait(job)


def _moment(text: str) -> datetime:
    try:
        moment = datetime.fromisoformat(text)
    except ValueError:
        common.usage_error("--run-at is not an ISO 8601 time, such as 2030-01-01T09:00:00Z")
    if moment.tzinfo is None:
        common.usage_error("--run-at needs a time zone: add Z or an offset such as +02:00")
    return moment


@app.command()
def get(ctx: typer.Context, job_id: JobId) -> None:
    """Show a job, its result and its last error."""
    with common.connect(ctx) as client:
        _show(ctx, client.jobs.get(job_id))


@app.command("list")
def list_jobs(
    ctx: typer.Context,
    state: Annotated[JobState | None, typer.Option(help="Only this state.")] = None,
    queue: Annotated[str | None, typer.Option(help="Only this queue.")] = None,
    task: Annotated[str | None, typer.Option(help="Only this task.")] = None,
    original_job_id: Annotated[UUID | None, typer.Option(help="Only redrives of this job.")] = None,
    limit: common.Limit = None,
    cursor: common.Cursor = None,
    every_page: common.AllPages = False,
) -> None:
    """List jobs, newest first."""
    with common.connect(ctx) as client:
        fetch = partial(
            client.jobs.list,
            state=state,
            queue=queue,
            task_name=task,
            original_job_id=original_job_id,
            limit=limit,
        )
        common.emit_pages(ctx, fetch, _JOB_COLUMNS, cursor=cursor, every_page=every_page)


@app.command()
def attempts(ctx: typer.Context, job_id: JobId) -> None:
    """Show every attempt to run a job."""
    with common.connect(ctx) as client:
        found = list(paginate(client.jobs.list_attempts, job_id))
        common.emit_items(ctx, found, _ATTEMPT_COLUMNS)


@app.command()
def events(ctx: typer.Context, job_id: JobId) -> None:
    """Show the history of a job."""
    with common.connect(ctx) as client:
        found = list(paginate(client.jobs.list_events, job_id))
        common.emit_items(ctx, found, _EVENT_COLUMNS)


@app.command()
def wait(ctx: typer.Context, job_id: JobId, wait_timeout: common.WaitTimeout = 60.0) -> None:
    """Wait until a job has ended. Exits 9 unless it succeeded."""
    with common.connect(ctx) as client:
        job = client.jobs.wait(job_id, timeout=wait_timeout)
        _show(ctx, job)
    _end_of_wait(job)


@app.command()
def cancel(ctx: typer.Context, job_id: JobId, yes: common.Yes = False) -> None:
    """Cancel a job. Effects it already had are not undone."""
    common.confirm(f"Cancel job {job_id}?", yes=yes)
    with common.connect(ctx) as client:
        job = client.jobs.cancel(job_id)
        _show(ctx, job)
    if not job.state.is_terminal:
        common.note("It is still running and stops when its worker notices the request.")


@app.command("dead-letters")
def dead_letters(
    ctx: typer.Context,
    queue: Annotated[str | None, typer.Option(help="Only this queue.")] = None,
    task: Annotated[str | None, typer.Option(help="Only this task.")] = None,
    error_code: Annotated[str | None, typer.Option(help="Only this error code.")] = None,
    limit: common.Limit = None,
    cursor: common.Cursor = None,
    every_page: common.AllPages = False,
) -> None:
    """List jobs that failed for good."""
    with common.connect(ctx) as client:
        fetch = partial(
            client.jobs.list_dead_letters,
            queue=queue,
            task_name=task,
            error_code=error_code,
            limit=limit,
        )
        common.emit_pages(ctx, fetch, _DEAD_COLUMNS, cursor=cursor, every_page=every_page)


@app.command()
def redrive(
    ctx: typer.Context,
    job_id: JobId,
    idempotency_key: common.IdempotencyKey = None,
    yes: common.Yes = False,
) -> None:
    """Run a DEAD job again, as a new job. Its effects can happen again."""
    common.confirm(f"Run the task of job {job_id} again?", yes=yes)
    with common.connect(ctx, if_unknown=common.USE_A_KEY) as client:
        _show(ctx, client.jobs.redrive(job_id, idempotency_key=idempotency_key))
