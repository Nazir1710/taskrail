"""``taskrail credentials``"""

import json
from datetime import UTC, datetime, timedelta
from functools import partial
from typing import Annotated
from uuid import UUID

import typer

from taskrail_sdk import Credential, IssuedCredential, Role
from taskrail_sdk.cli import common

app = typer.Typer(no_args_is_help=True, help="Manage API keys. Needs the administrator role.")

CredentialId = Annotated[UUID, typer.Argument(help="Credential id.")]

_KEY_IS_LOST = (
    "If it was applied, the new key is lost: list the credentials, then rotate or revoke this one."
)
_COLUMNS: common.Columns[Credential] = {
    "ID": lambda item: item.id,
    "NAME": lambda item: item.name,
    "ROLE": lambda item: item.role,
    "KEY": lambda item: f"{item.key_hint}...",
    "REVOKED": lambda item: item.revoked_at,
    "EXPIRES": lambda item: item.expires_at,
    "LAST USED": lambda item: item.last_used_at,
}


def _show_key(ctx: typer.Context, issued: IssuedCredential) -> None:
    """The key goes to stdout, alone, so that it can be piped into a secret store."""
    key = issued.api_key.get_secret_value()
    settings: common.Settings = ctx.obj
    if settings.json:
        typer.echo(json.dumps(issued.model_dump(mode="json") | {"api_key": key}, indent=2))
        return
    common.note(f"credential {issued.name} ({issued.id}), role {issued.role}")
    common.note("The key follows. It cannot be shown again.")
    typer.echo(key)


@app.command()
def create(
    ctx: typer.Context,
    name: Annotated[str, typer.Argument(help="Who or what will use the key.")],
    role: Annotated[Role, typer.Option(help="What the key allows.")],
    expires_in_days: Annotated[
        int | None, typer.Option(min=1, max=3650, help="Default: no expiry.")
    ] = None,
) -> None:
    """Create a credential and print its key."""
    expires_at = None
    if expires_in_days is not None:
        expires_at = datetime.now(UTC) + timedelta(days=expires_in_days)
    with common.connect(ctx, if_unknown=_KEY_IS_LOST) as client:
        _show_key(ctx, client.credentials.create(name, role, expires_at=expires_at))


@app.command("list")
def list_credentials(
    ctx: typer.Context,
    limit: common.Limit = None,
    cursor: common.Cursor = None,
    every_page: common.AllPages = False,
) -> None:
    """List credentials, newest first. Never shows a key."""
    with common.connect(ctx) as client:
        fetch = partial(client.credentials.list, limit=limit)
        common.emit_pages(ctx, fetch, _COLUMNS, cursor=cursor, every_page=every_page)


@app.command()
def rotate(
    ctx: typer.Context,
    credential_id: CredentialId,
    grace_seconds: Annotated[
        int, typer.Option(help="How long the old key keeps working, up to 7 days.")
    ] = 0,
    yes: common.Yes = False,
) -> None:
    """Replace a key and print the new one."""
    common.confirm(f"Replace the key of credential {credential_id}?", yes=yes)
    with common.connect(ctx, if_unknown=_KEY_IS_LOST) as client:
        _show_key(ctx, client.credentials.rotate(credential_id, grace_seconds=grace_seconds))


@app.command()
def revoke(ctx: typer.Context, credential_id: CredentialId, yes: common.Yes = False) -> None:
    """End a credential and its browser sessions for good."""
    common.confirm(f"Revoke credential {credential_id}? This cannot be undone.", yes=yes)
    with common.connect(ctx, if_unknown=common.SAFE_TO_REPEAT) as client:
        revoked = client.credentials.revoke(credential_id)
    fields = {"id": revoked.id, "name": revoked.name, "revoked": revoked.revoked_at}
    common.emit(ctx, revoked, lambda: common.record(fields))
