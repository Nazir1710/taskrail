"""``taskrail workflows``"""

from functools import partial
from pathlib import Path
from typing import Annotated
from uuid import UUID

import typer
from pydantic import ValidationError

from taskrail_sdk import (
    PublishedNode,
    PublishedWorkflow,
    PublishedWorkflowSummary,
    RunEvent,
    RunNode,
    WorkflowDefinition,
    WorkflowRun,
    WorkflowRunState,
    WorkflowRunSummary,
    paginate,
)
from taskrail_sdk.cli import common

app = typer.Typer(no_args_is_help=True, help="Publish workflows and control their runs.")

RunId = Annotated[UUID, typer.Argument(help="Workflow run id.")]

_DEFINITION_COLUMNS: common.Columns[PublishedWorkflowSummary] = {
    "ID": lambda item: item.id,
    "NAME": lambda item: item.name,
    "VERSION": lambda item: item.version,
    "NODES": lambda item: item.node_count,
    "PUBLISHED": lambda item: item.created_at,
}
_PUBLISHED_NODE_COLUMNS: common.Columns[PublishedNode] = {
    "NODE": lambda node: node.id,
    "TASK": lambda node: f"{node.task_name}@{node.task_version}",
    "DEPENDS ON": lambda node: ", ".join(node.depends_on) or None,
    "QUEUE": lambda node: node.queue,
}
_RUN_COLUMNS: common.Columns[WorkflowRunSummary] = {
    "ID": lambda run: run.id,
    "WORKFLOW": lambda run: f"{run.workflow_name}@{run.workflow_version}",
    "STATE": lambda run: run.state,
    "NODES": lambda run: ", ".join(f"{n} {state}" for state, n in run.node_counts.items()),
    "CREATED": lambda run: run.created_at,
}
_RUN_NODE_COLUMNS: common.Columns[RunNode] = {
    "NODE": lambda node: node.node_id,
    "STATE": lambda node: node.state,
    "ATTEMPTS": lambda node: node.attempt_count,
    "ERROR": lambda node: node.error_code,
    "DEPENDS ON": lambda node: ", ".join(node.depends_on) or None,
    "JOB ID": lambda node: node.id,
}
_EVENT_COLUMNS: common.Columns[RunEvent] = {
    "AT": lambda event: event.occurred_at,
    "NODE": lambda event: event.node_id,
    "EVENT": lambda event: event.event_type,
    "DETAILS": lambda event: event.metadata,
}


def _show_definition(ctx: typer.Context, definition: PublishedWorkflow) -> None:
    head = {
        "id": definition.id,
        "workflow": f"{definition.name}@{definition.version}",
        "published": definition.created_at,
    }
    common.emit(
        ctx,
        definition,
        lambda: (
            f"{common.record(head)}\n\n{common.table(definition.nodes, _PUBLISHED_NODE_COLUMNS)}"
        ),
    )


def _show_run(ctx: typer.Context, run: WorkflowRun) -> None:
    head = {
        "id": run.id,
        "workflow": f"{run.workflow_name}@{run.workflow_version}",
        "state": run.state,
        "cancel requested": run.cancel_requested_at,
        "rerun of": run.original_run_id,
        "created": run.created_at,
        "finished": run.finished_at,
    }
    common.emit(
        ctx,
        run,
        lambda: f"{common.record(head)}\n\n{common.table(run.nodes, _RUN_NODE_COLUMNS)}",
    )


def _end_of_wait(run: WorkflowRun) -> None:
    if run.state is not WorkflowRunState.SUCCEEDED:
        raise typer.Exit(common.ExitCode.UNSUCCESSFUL)


@app.command()
def publish(
    ctx: typer.Context,
    file: Annotated[Path, typer.Argument(help="Definition as JSON, or - for stdin.")],
) -> None:
    """Publish a workflow version. A published version can never change."""
    try:
        definition = WorkflowDefinition.model_validate_json(common.read_text(file))
    except ValidationError as error:
        problems = [
            f"{'.'.join(map(str, problem['loc'])) or 'file'}: {problem['msg']}"
            for problem in error.errors(include_url=False, include_input=False)
        ]
        common.usage_error(f"{file} is not a workflow definition: {'; '.join(problems[:5])}")
    with common.connect(ctx, if_unknown=common.SAFE_TO_REPEAT) as client:
        _show_definition(ctx, client.workflows.publish(definition))


@app.command("list")
def list_definitions(
    ctx: typer.Context,
    name: Annotated[str | None, typer.Option(help="Only this workflow.")] = None,
    workflow_version: Annotated[int | None, typer.Option(help="Only this version.")] = None,
    limit: common.Limit = None,
    cursor: common.Cursor = None,
    every_page: common.AllPages = False,
) -> None:
    """List published workflow versions."""
    with common.connect(ctx) as client:
        fetch = partial(
            client.workflows.list_definitions, name=name, version=workflow_version, limit=limit
        )
        common.emit_pages(ctx, fetch, _DEFINITION_COLUMNS, cursor=cursor, every_page=every_page)


@app.command()
def get(
    ctx: typer.Context,
    definition_id: Annotated[UUID, typer.Argument(help="Definition id.")],
) -> None:
    """Show a published version."""
    with common.connect(ctx) as client:
        _show_definition(ctx, client.workflows.get_definition(definition_id))


@app.command()
def submit(
    ctx: typer.Context,
    name: Annotated[str, typer.Argument(help="Workflow name.")],
    workflow_version: Annotated[int, typer.Option(help="Exact published version.")],
    input_json: common.InputJson = None,
    input_file: common.InputFile = None,
    idempotency_key: common.IdempotencyKey = None,
    wait: common.Wait = False,
    wait_timeout: common.WaitTimeout = 60.0,
) -> None:
    """Start a run of a published workflow."""
    run_input = common.read_input(input_json, input_file)
    with common.connect(ctx, if_unknown=common.USE_A_KEY) as client:
        run = client.workflows.submit(
            name, workflow_version, run_input, idempotency_key=idempotency_key
        )
        if wait:
            common.waiting_after_submit(ctx, "workflow run", run.id)
            run = client.workflows.wait(run.id, timeout=wait_timeout)
        _show_run(ctx, run)
    if wait:
        _end_of_wait(run)


@app.command("list-runs")
def list_runs(
    ctx: typer.Context,
    state: Annotated[WorkflowRunState | None, typer.Option(help="Only this state.")] = None,
    name: Annotated[str | None, typer.Option(help="Only this workflow.")] = None,
    workflow_version: Annotated[int | None, typer.Option(help="Only this version.")] = None,
    original_run_id: Annotated[UUID | None, typer.Option(help="Only reruns of this run.")] = None,
    limit: common.Limit = None,
    cursor: common.Cursor = None,
    every_page: common.AllPages = False,
) -> None:
    """List runs, newest first."""
    with common.connect(ctx) as client:
        fetch = partial(
            client.workflows.list_runs,
            state=state,
            workflow_name=name,
            workflow_version=workflow_version,
            original_run_id=original_run_id,
            limit=limit,
        )
        common.emit_pages(ctx, fetch, _RUN_COLUMNS, cursor=cursor, every_page=every_page)


@app.command("get-run")
def get_run(ctx: typer.Context, run_id: RunId) -> None:
    """Show a run and the state of every node."""
    with common.connect(ctx) as client:
        _show_run(ctx, client.workflows.get_run(run_id))


@app.command("run-events")
def run_events(ctx: typer.Context, run_id: RunId) -> None:
    """Show the history of a run and its nodes."""
    with common.connect(ctx) as client:
        found = list(paginate(client.workflows.list_run_events, run_id))
        common.emit_items(ctx, found, _EVENT_COLUMNS)


@app.command()
def wait(ctx: typer.Context, run_id: RunId, wait_timeout: common.WaitTimeout = 60.0) -> None:
    """Wait until a run has ended. Exits 9 unless it succeeded."""
    with common.connect(ctx) as client:
        run = client.workflows.wait(run_id, timeout=wait_timeout)
        _show_run(ctx, run)
    _end_of_wait(run)


@app.command("cancel-run")
def cancel_run(ctx: typer.Context, run_id: RunId, yes: common.Yes = False) -> None:
    """Cancel a run. Effects its nodes already had are not undone."""
    common.confirm(f"Cancel workflow run {run_id}?", yes=yes)
    with common.connect(ctx) as client:
        run = client.workflows.cancel_run(run_id)
        _show_run(ctx, run)
    if not run.state.is_terminal:
        common.note("Running nodes stop when their workers notice, and then the run ends.")


@app.command()
def rerun(
    ctx: typer.Context,
    run_id: RunId,
    idempotency_key: common.IdempotencyKey = None,
    yes: common.Yes = False,
) -> None:
    """Run a finished workflow again as a new run. Every node runs again."""
    common.confirm(f"Run every node of run {run_id} again, also successful ones?", yes=yes)
    with common.connect(ctx, if_unknown=common.USE_A_KEY) as client:
        _show_run(ctx, client.workflows.rerun(run_id, idempotency_key=idempotency_key))
