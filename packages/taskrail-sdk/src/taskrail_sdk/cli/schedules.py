"""``taskrail schedules``"""

from functools import partial
from typing import Annotated
from uuid import UUID

import typer

from taskrail_sdk import Occurrence, Schedule
from taskrail_sdk.cli import common
from taskrail_sdk.models import _InputDefault

app = typer.Typer(no_args_is_help=True, help="Manage recurring jobs. Times are UTC.")

ScheduleId = Annotated[UUID, typer.Argument(help="Schedule id.")]
MisfireGrace = Annotated[
    float | None,
    typer.Option(help="Seconds a missed occurrence stays due. Server default: 300."),
]

_SCHEDULE_COLUMNS: common.Columns[Schedule] = {
    "ID": lambda item: item.id,
    "CRON": lambda item: item.cron_expression,
    "TASK": lambda item: f"{item.task_name}@{item.task_version}",
    "ENABLED": lambda item: item.enabled,
    "NEXT DUE": lambda item: item.next_due_at,
}
_OCCURRENCE_COLUMNS: common.Columns[Occurrence] = {
    "SCHEDULED FOR": lambda item: item.scheduled_for,
    "JOB ID": lambda item: item.job_id,
    "CREATED": lambda item: item.created_at,
}


def _show(ctx: typer.Context, schedule: Schedule) -> None:
    fields = {
        "id": schedule.id,
        "cron": schedule.cron_expression,
        "task": f"{schedule.task_name}@{schedule.task_version}",
        "enabled": schedule.enabled,
        "next due": schedule.next_due_at,
        "queue": schedule.queue,
        "priority": schedule.priority,
        "max attempts": schedule.max_attempts,
        "execution timeout": schedule.timeout_seconds,
        "misfire grace": schedule.misfire_grace_seconds,
        "updated": schedule.updated_at,
    }
    common.emit(ctx, schedule, lambda: common.record(fields))


@app.command()
def create(
    ctx: typer.Context,
    task: Annotated[str, typer.Argument(help="Registered task name.")],
    task_version: Annotated[int, typer.Option(help="Exact version of the task.")],
    cron: Annotated[str, typer.Option(help="Five fields, such as '30 6 * * MON-FRI'.")],
    input_json: common.InputJson = None,
    input_file: common.InputFile = None,
    queue: common.Queue = None,
    priority: common.Priority = None,
    max_attempts: common.MaxAttempts = None,
    execution_timeout: common.ExecutionTimeout = None,
    retry_initial_delay: common.RetryInitialDelay = None,
    retry_max_delay: common.RetryMaxDelay = None,
    misfire_grace: MisfireGrace = None,
    disabled: Annotated[bool, typer.Option("--disabled", help="Create it paused.")] = False,
    idempotency_key: common.IdempotencyKey = None,
) -> None:
    """Create a recurring schedule."""
    task_input = common.read_input(input_json, input_file)
    options = common.execution_options(
        queue=queue,
        priority=priority,
        max_attempts=max_attempts,
        execution_timeout=execution_timeout,
        retry_initial_delay=retry_initial_delay,
        retry_max_delay=retry_max_delay,
    )
    with common.connect(ctx, if_unknown=common.USE_A_KEY) as client:
        schedule = client.schedules.create(
            task,
            task_version,
            task_input,
            cron_expression=cron,
            misfire_grace_seconds=misfire_grace,
            enabled=not disabled,
            idempotency_key=idempotency_key,
            **options,
        )
        _show(ctx, schedule)


@app.command()
def get(ctx: typer.Context, schedule_id: ScheduleId) -> None:
    """Show a schedule."""
    with common.connect(ctx) as client:
        _show(ctx, client.schedules.get(schedule_id))


@app.command("list")
def list_schedules(
    ctx: typer.Context,
    enabled: Annotated[
        bool | None, typer.Option("--enabled/--disabled", help="Only these.")
    ] = None,
    limit: common.Limit = None,
    cursor: common.Cursor = None,
    every_page: common.AllPages = False,
) -> None:
    """List schedules, newest first."""
    with common.connect(ctx) as client:
        fetch = partial(client.schedules.list, enabled=enabled, limit=limit)
        common.emit_pages(ctx, fetch, _SCHEDULE_COLUMNS, cursor=cursor, every_page=every_page)


@app.command()
def update(
    ctx: typer.Context,
    schedule_id: ScheduleId,
    cron: Annotated[str | None, typer.Option(help="New cron expression.")] = None,
    input_json: common.InputJson = None,
    input_file: common.InputFile = None,
    queue: common.Queue = None,
    priority: common.Priority = None,
    max_attempts: common.MaxAttempts = None,
    execution_timeout: common.ExecutionTimeout = None,
    retry_initial_delay: common.RetryInitialDelay = None,
    retry_max_delay: common.RetryMaxDelay = None,
    misfire_grace: MisfireGrace = None,
) -> None:
    """Change what is passed. The task and its version cannot change."""
    task_input = common.read_input(input_json, input_file)
    options = common.execution_options(
        queue=queue,
        priority=priority,
        max_attempts=max_attempts,
        execution_timeout=execution_timeout,
        retry_initial_delay=retry_initial_delay,
        retry_max_delay=retry_max_delay,
    )
    if task_input is None:
        common.usage_error("schedule input is null; omit it to keep the current input")
    updated_input = None if task_input is _InputDefault.OMITTED else task_input
    if not options and all(value is None for value in (cron, updated_input, misfire_grace)):
        common.usage_error("nothing to change: pass at least one option")
    with common.connect(ctx) as client:
        schedule = client.schedules.update(
            schedule_id,
            cron_expression=cron,
            input=updated_input,
            misfire_grace_seconds=misfire_grace,
            **options,
        )
        _show(ctx, schedule)


@app.command()
def enable(ctx: typer.Context, schedule_id: ScheduleId) -> None:
    """Resume a schedule."""
    with common.connect(ctx) as client:
        _show(ctx, client.schedules.enable(schedule_id))


@app.command()
def disable(ctx: typer.Context, schedule_id: ScheduleId) -> None:
    """Pause a schedule. Jobs it already created are not affected."""
    with common.connect(ctx) as client:
        _show(ctx, client.schedules.disable(schedule_id))


@app.command()
def occurrences(
    ctx: typer.Context,
    schedule_id: ScheduleId,
    limit: common.Limit = None,
    cursor: common.Cursor = None,
    every_page: common.AllPages = False,
) -> None:
    """List the jobs that a schedule created."""
    with common.connect(ctx) as client:
        fetch = partial(client.schedules.list_occurrences, schedule_id, limit=limit)
        common.emit_pages(ctx, fetch, _OCCURRENCE_COLUMNS, cursor=cursor, every_page=every_page)
