"""What the command groups share: the connection, errors, output and input."""

import json
import sys
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from enum import IntEnum
from pathlib import Path
from typing import Annotated, NoReturn
from uuid import UUID

import typer
from pydantic import BaseModel, JsonValue

from taskrail_sdk import (
    APIConnectionError,
    APIError,
    AuthenticationError,
    ConflictError,
    ExecutionOptions,
    NotFoundError,
    Page,
    TaskRailClient,
    TaskRailError,
    WaitTimeoutError,
    paginate,
)
from taskrail_sdk._polling import validate_wait_timeout
from taskrail_sdk.models import _InputDefault


class ExitCode(IntEnum):
    """Stable, so that scripts can act on them. 0 is success."""

    ERROR = 1  # server error, unexpected response, or confirmation declined
    USAGE = 2
    REJECTED = 3
    NOT_FOUND = 4
    CONFLICT = 5
    UNREACHABLE = 6  # no response, and the failed request changed nothing
    OUTCOME_UNKNOWN = 7  # a change may or may not have been applied
    WAIT_TIMEOUT = 8
    UNSUCCESSFUL = 9  # the job or run that was waited for did not succeed


@dataclass(frozen=True, slots=True)
class Settings:
    base_url: str
    request_timeout: float
    json: bool
    allow_insecure_http: bool = False


# What to do after a request whose outcome is unknown, by how repeatable the command is.
CHECK_FIRST = "Check the current state before you repeat the command."
SAFE_TO_REPEAT = "Repeating the command is safe."
USE_A_KEY = (
    "Without --idempotency-key a repeat can create a duplicate: check what exists first, and"
    " pass a key next time."
)


@contextmanager
def connect(ctx: typer.Context, *, if_unknown: str = CHECK_FIRST) -> Iterator[TaskRailClient]:
    """A client for one command. Turns errors into a message on stderr and an exit code."""
    settings: Settings = ctx.obj
    try:
        with TaskRailClient(
            settings.base_url,
            timeout=settings.request_timeout,
            allow_insecure_http=settings.allow_insecure_http,
        ) as client:
            yield client
    except TaskRailError as error:
        _report(error, settings, if_unknown, submitted_id=ctx.meta.get("submitted_id"))
        raise typer.Exit(_exit_code(error)) from None
    except ValueError as error:  # the SDK refused a value before sending it
        usage_error(str(error))


def usage_error(message: str) -> NoReturn:
    typer.echo(f"error: {printable(message)}", err=True)
    raise typer.Exit(ExitCode.USAGE)


def note(message: str) -> None:
    """A diagnostic, kept out of stdout."""
    typer.echo(printable(message), err=True)


def waiting_after_submit(ctx: typer.Context, kind: str, resource_id: UUID) -> None:
    settings: Settings = ctx.obj
    ctx.meta["submitted_id"] = str(resource_id)
    if not settings.json:
        note(f"submitted {kind} {resource_id}, waiting")


def _exit_code(error: TaskRailError) -> ExitCode:
    if error.outcome_unknown:
        return ExitCode.OUTCOME_UNKNOWN
    match error:
        case WaitTimeoutError():
            return ExitCode.WAIT_TIMEOUT
        case APIConnectionError():
            return ExitCode.UNREACHABLE
        case NotFoundError():
            return ExitCode.NOT_FOUND
        case ConflictError():
            return ExitCode.CONFLICT
        case APIError() if error.status_code < 500:
            return ExitCode.REJECTED
        case _:
            return ExitCode.ERROR


def _report(
    error: TaskRailError, settings: Settings, if_unknown: str, *, submitted_id: str | None
) -> None:
    api = error if isinstance(error, APIError) else None
    if settings.json:
        fields = {
            "type": type(error).__name__,
            "message": str(error),
            "status": api.status_code if api else None,
            "code": api.code if api else None,
            "request_id": api.request_id if api else None,
            "details": (api.details or None) if api else None,
            "outcome_unknown": error.outcome_unknown,
            "idempotency_key": error.idempotency_key,
            "submitted_id": submitted_id,
        }
        present = {name: value for name, value in fields.items() if value is not None}
        typer.echo(json.dumps({"error": present}), err=True)
        return
    note(f"error: {error}")
    for detail in api.details if api else []:
        location = detail.get("loc")
        where = ".".join(map(str, location)) if isinstance(location, list) else ""
        note(f"  {where}: {detail.get('message')}")
    if error.outcome_unknown:
        note("The server may or may not have applied this change.")
        if error.idempotency_key:
            note("Repeat with the same --idempotency-key to avoid a duplicate.")
        else:
            note(if_unknown)
    elif isinstance(error, AuthenticationError):
        note("Set TASKRAIL_API_KEY or TASKRAIL_API_KEY_FILE to a valid key.")
    elif isinstance(error, WaitTimeoutError):
        note("Waiting has stopped, but it has not: wait again or look it up later.")
    elif isinstance(error, APIConnectionError):
        note("Is the API running there? Set --base-url or TASKRAIL_BASE_URL.")


def printable(text: str) -> str:
    """Escape control characters: stored values must not drive the terminal."""
    return "".join(
        char if char.isprintable() else char.encode("unicode_escape").decode("ascii")
        for char in text
    )


def _text(value: object) -> str:
    if value is None:
        return "-"
    if isinstance(value, datetime):
        return value.isoformat(timespec="seconds")
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, (dict, list)):
        return printable(json.dumps(value, ensure_ascii=False))
    return printable(str(value))


def record(fields: Mapping[str, object]) -> str:
    """One resource as aligned ``name  value`` lines, without the empty ones."""
    present = {name: value for name, value in fields.items() if value is not None}
    width = max(map(len, present), default=0)
    return "\n".join(f"{name:<{width}}  {_text(value)}" for name, value in present.items())


type Columns[T] = Mapping[str, Callable[[T], object]]


def table[T](items: Sequence[T], columns: Columns[T]) -> str:
    if not items:
        return "no results"
    rows = [list(columns), *([_text(cell(item)) for cell in columns.values()] for item in items)]
    widths = [max(len(row[index]) for row in rows) for index in range(len(columns))]
    return "\n".join(
        "  ".join(cell.ljust(width) for cell, width in zip(row, widths, strict=True)).rstrip()
        for row in rows
    )


def emit(ctx: typer.Context, value: BaseModel, text: Callable[[], str]) -> None:
    settings: Settings = ctx.obj
    typer.echo(json.dumps(value.model_dump(mode="json"), indent=2) if settings.json else text())


def emit_items[T: BaseModel](
    ctx: typer.Context,
    items: Sequence[T],
    columns: Columns[T],
    *,
    next_cursor: str | None = None,
) -> None:
    settings: Settings = ctx.obj
    if settings.json:
        page = {"items": [item.model_dump(mode="json") for item in items]}
        typer.echo(json.dumps({**page, "next_cursor": next_cursor}, indent=2))
        return
    typer.echo(table(items, columns))
    if next_cursor:
        note(f"more results: --cursor {next_cursor} or --all")


def emit_pages[T: BaseModel](
    ctx: typer.Context,
    fetch: Callable[..., Page[T]],
    columns: Columns[T],
    *,
    cursor: str | None,
    every_page: bool,
) -> None:
    """Show one page of a list, or all pages from ``cursor`` on."""
    if every_page:
        emit_items(ctx, list(paginate(fetch, cursor=cursor)), columns)
    else:
        page = fetch(cursor=cursor)
        emit_items(ctx, page.items, columns, next_cursor=page.next_cursor)


def is_interactive() -> bool:
    return sys.stdin.isatty()


def confirm(question: str, *, yes: bool) -> None:
    """Ask on a terminal. Without one, refuse unless ``--yes`` was passed."""
    if yes:
        return
    if not is_interactive():
        usage_error("this needs confirmation: pass --yes to do it without a terminal")
    # Not typer.confirm: it writes the last character of its prompt to stdout.
    typer.echo(f"{question} [y/N]: ", nl=False, err=True)
    if sys.stdin.readline().strip().lower() not in ("y", "yes"):
        note("aborted, nothing was changed")
        raise typer.Exit(ExitCode.ERROR)


def read_text(path: Path) -> str:
    """Read a UTF-8 file, or stdin for ``-``."""
    try:
        return sys.stdin.read() if str(path) == "-" else path.read_text(encoding="utf-8")
    except OSError as error:
        usage_error(f"cannot read {path}: {error.strerror}")
    except UnicodeDecodeError:
        usage_error(f"cannot read {path}: it is not UTF-8 text")


def read_input(inline: str | None, file: Path | None) -> JsonValue | _InputDefault:
    """Read JSON from an option or file, preserving explicit null."""
    if inline is not None and file is not None:
        usage_error("pass --input or --input-file, not both")
    if inline is None and file is None:
        return _InputDefault.OMITTED
    source = "--input" if file is None else str(file)
    text = inline if file is None else read_text(file)
    try:
        value: JsonValue = json.loads(text or "")
    except json.JSONDecodeError as error:
        # The position, not the content: an input can hold private values.
        usage_error(f"{source} is not valid JSON (line {error.lineno}, column {error.colno})")
    return value


def _wait_timeout(value: float) -> float:
    try:
        validate_wait_timeout(value)
    except ValueError as error:
        usage_error(str(error))
    return value


def execution_options(
    *,
    queue: str | None,
    priority: int | None,
    max_attempts: int | None,
    execution_timeout: float | None,
    retry_initial_delay: float | None,
    retry_max_delay: float | None,
) -> ExecutionOptions:
    """Only what was passed, so that the server's defaults apply to the rest."""
    options = ExecutionOptions()
    if queue is not None:
        options["queue"] = queue
    if priority is not None:
        options["priority"] = priority
    if max_attempts is not None:
        options["max_attempts"] = max_attempts
    if execution_timeout is not None:
        options["timeout_seconds"] = execution_timeout
    if retry_initial_delay is not None:
        options["retry_initial_delay_seconds"] = retry_initial_delay
    if retry_max_delay is not None:
        options["retry_max_delay_seconds"] = retry_max_delay
    return options


InputJson = Annotated[str | None, typer.Option("--input", help="Input as JSON.")]
InputFile = Annotated[
    Path | None, typer.Option(help="Read the input from a JSON file, or from stdin with -.")
]
Queue = Annotated[str | None, typer.Option(help="Queue. Server default: default.")]
Priority = Annotated[int | None, typer.Option(help="-100 to 100, higher first.")]
MaxAttempts = Annotated[int | None, typer.Option(help="1 to 100, including the first.")]
ExecutionTimeout = Annotated[
    float | None,
    typer.Option(help="Seconds an attempt may run before the server's worker stops it."),
]
RetryInitialDelay = Annotated[
    float | None, typer.Option(help="Upper limit in seconds of the first retry delay.")
]
RetryMaxDelay = Annotated[
    float | None, typer.Option(help="Upper limit in seconds of every retry delay.")
]
IdempotencyKey = Annotated[
    str | None,
    typer.Option(help="Repeating the command with the same key creates nothing new."),
]
Limit = Annotated[int | None, typer.Option(help="Page size, 1 to 100. Server default: 50.")]
Cursor = Annotated[str | None, typer.Option(help="Continue from a previous page.")]
AllPages = Annotated[bool, typer.Option("--all", help="Follow every page.")]
Wait = Annotated[bool, typer.Option("--wait", help="Wait until it has ended.")]
WaitTimeout = Annotated[
    float,
    typer.Option(
        callback=_wait_timeout,
        help="Seconds to wait. Giving up does not stop what is being waited for.",
    ),
]
Yes = Annotated[bool, typer.Option("--yes", "-y", help="Do not ask for confirmation.")]
