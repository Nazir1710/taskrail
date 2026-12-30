"""``taskrail workers``"""

from functools import partial

import typer

from taskrail_sdk import Worker
from taskrail_sdk.cli import common

app = typer.Typer(no_args_is_help=True, help="Inspect worker processes.")

_WORKER_COLUMNS: common.Columns[Worker] = {
    "ID": lambda worker: worker.id,
    "LABEL": lambda worker: worker.label,
    "STATE": lambda worker: worker.state,
    "QUEUES": lambda worker: ", ".join(worker.queues),
    "BUSY": lambda worker: f"{worker.active_jobs}/{worker.slots}",
    "LAST HEARTBEAT": lambda worker: worker.last_heartbeat_at,
}


@app.command("list")
def list_workers(
    ctx: typer.Context,
    limit: common.Limit = None,
    cursor: common.Cursor = None,
    every_page: common.AllPages = False,
) -> None:
    """List worker processes and their state, most recently started first."""
    with common.connect(ctx) as client:
        fetch = partial(client.workers.list, limit=limit)
        common.emit_pages(ctx, fetch, _WORKER_COLUMNS, cursor=cursor, every_page=every_page)
