"""The ``taskrail`` command line: global options and the command groups."""

from importlib.metadata import version
from typing import Annotated

import typer
from pydantic import BaseModel

from taskrail_sdk.cli import common, credentials, jobs, schedules, workers, workflows
from taskrail_sdk.client import DEFAULT_TIMEOUT_SECONDS

# Plain tracebacks: the rich ones print local variables, which can hold inputs and credentials.
app = typer.Typer(
    no_args_is_help=True,
    add_completion=False,
    rich_markup_mode=None,
    pretty_exceptions_enable=False,
    help="Control a TaskRail server. The API key comes from TASKRAIL_API_KEY or from the file"
    " named by TASKRAIL_API_KEY_FILE. Exit codes: 0 success, 1 server error, 2 usage,"
    " 3 rejected, 4 not found, 5 conflict, 6 unreachable, 7 outcome unknown,"
    " 8 stopped waiting, 9 waited for something that did not succeed.",
)
for name, group in (
    ("jobs", jobs.app),
    ("workflows", workflows.app),
    ("schedules", schedules.app),
    ("workers", workers.app),
    ("credentials", credentials.app),
):
    app.add_typer(group, name=name)


def _print_version(show: bool) -> None:
    if show:
        typer.echo(f"taskrail-sdk {version('taskrail-sdk')}")
        raise typer.Exit


@app.callback()
def configure(
    ctx: typer.Context,
    base_url: Annotated[
        str, typer.Option(envvar="TASKRAIL_BASE_URL", help="Address of the TaskRail API.")
    ] = "http://127.0.0.1:8000",
    request_timeout: Annotated[
        float,
        typer.Option(envvar="TASKRAIL_REQUEST_TIMEOUT", help="Seconds to wait for a response."),
    ] = DEFAULT_TIMEOUT_SECONDS,
    json_output: Annotated[
        bool, typer.Option("--json", envvar="TASKRAIL_JSON", help="Print JSON.")
    ] = False,
    allow_insecure_http: Annotated[
        bool,
        typer.Option(
            "--allow-insecure-http",
            envvar="TASKRAIL_ALLOW_INSECURE_HTTP",
            help="Send the API key without encryption to another computer.",
        ),
    ] = False,
    show_version: Annotated[
        bool,
        typer.Option(
            "--version", callback=_print_version, is_eager=True, help="Print the version."
        ),
    ] = False,
) -> None:
    ctx.obj = common.Settings(base_url, request_timeout, json_output, allow_insecure_http)


class _Status(BaseModel):
    live: str
    ready: str


@app.command()
def health(ctx: typer.Context) -> None:
    """Check that the API runs and can use its database."""
    with common.connect(ctx) as client:
        live = client.live()
        ready = client.ready()
    status = {"live": live.status, "ready": ready.status}
    common.emit(ctx, _Status(**status), lambda: common.record(status))


@app.command()
def whoami(ctx: typer.Context) -> None:
    """Show the identity, role and permissions of the API key in use."""
    with common.connect(ctx) as client:
        principal = client.whoami()
    fields = {
        "name": principal.name,
        "credential id": principal.credential_id,
        "role": principal.role,
        "expires": principal.expires_at,
        "permissions": ", ".join(principal.permissions),
    }
    common.emit(ctx, principal, lambda: common.record(fields))
