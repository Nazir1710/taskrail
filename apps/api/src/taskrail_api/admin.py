"""``taskrail-admin``: manage credentials and database roles with access to the database.

This is how the first administrator gets a key, and the way back in if every key is lost. Who
can run it can already read and change the database, so it grants nothing new. A new key goes to
standard output, alone, and everything else to standard error.
"""

import argparse
import asyncio
import logging
import re
import sys
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from uuid import UUID

import sqlalchemy
from pydantic import Field, SecretStr, ValidationError
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.exc import ProgrammingError
from sqlalchemy.ext.asyncio import AsyncSession

from taskrail_api.credential_schemas import ROTATION_GRACE_SECONDS_MAX
from taskrail_core.domain.auth import CREDENTIAL_NAME_MAX_LENGTH, CREDENTIAL_NAME_PATTERN, Role
from taskrail_core.domain.errors import CredentialConflictError
from taskrail_core.logs import configure_logging
from taskrail_core.persistence.credentials import (
    IssuedKey,
    create_credential,
    find_credential,
    list_credentials,
    revoke_credential,
    rotate_credential,
)
from taskrail_core.persistence.engine import (
    SCHEMA_REVISION,
    STORAGE_UNAVAILABLE_ERRORS,
    bounded_transaction,
    create_engine,
    create_session_factory,
    read_schema_revision,
)
from taskrail_core.persistence.models import ApiCredential
from taskrail_core.persistence.roles import DEFAULT_PREFIX, DatabaseRole, set_up_roles
from taskrail_core.settings import DatabaseSettings

logger = logging.getLogger(__name__)

_TRANSACTION_SECONDS = 20.0
_LIST_LIMIT = 1000

# Long enough that a password cannot be guessed over the network.
_STRONG_PASSWORD_LENGTH = 24


class AdminError(Exception):
    """The message is shown to the user."""


class RolePasswords(BaseSettings):
    """Read from ``TASKRAIL_DB_*_PASSWORD``. The read-only role is created only on request."""

    model_config = SettingsConfigDict(
        env_prefix="TASKRAIL_DB_", env_ignore_empty=True, extra="ignore", hide_input_in_errors=True
    )

    owner_password: SecretStr = Field(min_length=1)
    api_password: SecretStr = Field(min_length=1)
    worker_password: SecretStr = Field(min_length=1)
    maintenance_password: SecretStr = Field(min_length=1)
    readonly_password: SecretStr | None = None

    def by_role(self) -> dict[DatabaseRole, str]:
        return {
            role: password.get_secret_value()
            for role in DatabaseRole
            if (password := getattr(self, f"{role.value}_password")) is not None
        }


def main() -> None:
    arguments = _parser().parse_args()
    configure_logging("taskrail-admin", level="WARNING")
    try:
        if arguments.command == "setup-database":
            output = _set_up_database(
                prefix=arguments.prefix, strict=arguments.require_strong_passwords
            )
        else:
            output = asyncio.run(_run(arguments))
    except ValidationError as exc:
        missing = ", ".join(
            f"TASKRAIL_{'DB_' if exc.title == 'RolePasswords' else ''}{error['loc'][0]}".upper()
            for error in exc.errors()
        )
        sys.exit(f"error: missing or invalid settings: {missing}")
    except (AdminError, CredentialConflictError) as exc:
        sys.exit(f"error: {exc}")
    except STORAGE_UNAVAILABLE_ERRORS as exc:
        sys.exit(f"error: the database is unavailable ({type(exc).__name__})")
    sys.stdout.write(f"{output}\n")


def _set_up_database(*, prefix: str, strict: bool) -> str:
    passwords = RolePasswords().by_role()
    database = sqlalchemy.make_url(DatabaseSettings().database_url.get_secret_value())
    if strict:
        every = [*passwords.values(), str(database.password)]
        if len(set(every)) < len(every) or min(map(len, every)) < _STRONG_PASSWORD_LENGTH:
            raise AdminError(
                "every database role, including the administrator, needs a password of its own"
                f" with at least {_STRONG_PASSWORD_LENGTH} characters"
            )
    engine = sqlalchemy.create_engine(
        database,
        poolclass=sqlalchemy.NullPool,
        hide_parameters=True,
        connect_args={
            "application_name": "taskrail-admin",
            "connect_timeout": 5,
            "options": "-c lock_timeout=10000",
        },
    )
    try:
        with engine.begin() as connection:
            if connection.scalar(sqlalchemy.text("SHOW is_superuser")) != "on":
                raise AdminError("setup-database needs the database administrator (a superuser)")
            setup = set_up_roles(connection, passwords, prefix=prefix)
    except ProgrammingError as exc:
        raise AdminError(f"PostgreSQL refused a statement ({type(exc.orig).__name__})") from None
    finally:
        engine.dispose()
    then = "" if setup.granted else "; now run the migrations, which grant their privileges"
    return f"roles ready: {', '.join(setup.roles)}{then}"


async def _run(arguments: argparse.Namespace) -> str:
    engine = create_engine(DatabaseSettings(), application_name="taskrail-admin")
    try:
        async with bounded_transaction(
            create_session_factory(engine), seconds=_TRANSACTION_SECONDS
        ) as session:
            revision = await read_schema_revision(session)
            if revision != SCHEMA_REVISION:
                raise AdminError(
                    f"the schema revision is {revision}, expected {SCHEMA_REVISION};"
                    " apply the migrations first"
                )
            output = await _execute(session, arguments)
    finally:
        await engine.dispose()
    # Only after the commit: a key that is shown must be one that works.
    if isinstance(output, IssuedKey):
        _explain(output.credential)
        return output.key
    return output


async def _execute(session: AsyncSession, arguments: argparse.Namespace) -> IssuedKey | str:
    if arguments.command == "create-key":
        expires_at = None
        if arguments.expires_in_days is not None:
            expires_at = datetime.now(UTC) + timedelta(days=arguments.expires_in_days)
        return await create_credential(
            session, name=arguments.name, role=Role(arguments.role), expires_at=expires_at
        )
    if arguments.command == "list-keys":
        return _table(await list_credentials(session, limit=_LIST_LIMIT))

    credential = await _find(session, arguments.credential)
    if arguments.command == "rotate-key":
        issued = await rotate_credential(
            session, credential.id, grace=timedelta(seconds=arguments.grace_seconds)
        )
        if issued is None:
            raise AdminError("the credential does not exist")
        return issued
    await revoke_credential(session, credential.id)
    return f"revoked {credential.name} ({credential.id})"


async def _find(session: AsyncSession, name_or_id: str) -> ApiCredential:
    credential = await find_credential(session, name_or_id)
    if credential is None:
        raise AdminError(f"no credential in use has the name or id {name_or_id!r}")
    return credential


def _explain(credential: ApiCredential) -> None:
    expiry = credential.expires_at.isoformat() if credential.expires_at else "never"
    sys.stderr.write(
        f"credential {credential.name} ({credential.id}), role {credential.role},"
        f" expires {expiry}\nThe key follows. It is not stored and cannot be shown again.\n"
    )


def _table(credentials: Sequence[ApiCredential]) -> str:
    now = datetime.now(UTC)
    rows = [("ID", "NAME", "ROLE", "KEY", "STATUS", "EXPIRES", "LAST USED")]
    for item in credentials:
        if item.revoked_at is not None:
            status = "revoked"
        elif item.expires_at is not None and item.expires_at <= now:
            status = "expired"
        else:
            status = "active"
        rows.append(
            (
                str(item.id),
                item.name,
                item.role,
                f"{item.key_hint}...",
                status,
                _minute(item.expires_at),
                _minute(item.last_used_at),
            )
        )
    widths = [max(map(len, column)) for column in zip(*rows, strict=True)]
    return "\n".join(
        "  ".join(cell.ljust(width) for cell, width in zip(row, widths, strict=True)).rstrip()
        for row in rows
    )


def _minute(at: datetime | None) -> str:
    return at.astimezone(UTC).strftime("%Y-%m-%d %H:%MZ") if at is not None else "-"


def _name(value: str) -> str:
    if len(value) > CREDENTIAL_NAME_MAX_LENGTH or not re.fullmatch(CREDENTIAL_NAME_PATTERN, value):
        raise argparse.ArgumentTypeError("use letters, digits, spaces and _ . @ -")
    try:
        UUID(value)
    except ValueError:
        return value
    raise argparse.ArgumentTypeError("must not look like an id")


def _prefix(value: str) -> str:
    if not re.fullmatch(r"[a-z][a-z0-9_]{0,39}", value):
        raise argparse.ArgumentTypeError("use at most 40 lower-case letters, digits and _")
    return value


def _days(value: str) -> int:
    days = int(value)
    if not 1 <= days <= 3650:
        raise argparse.ArgumentTypeError("must be between 1 and 3650")
    return days


def _grace(value: str) -> int:
    seconds = int(value)
    if not 0 <= seconds <= ROTATION_GRACE_SECONDS_MAX:
        raise argparse.ArgumentTypeError(f"must be between 0 and {ROTATION_GRACE_SECONDS_MAX}")
    return seconds


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="taskrail-admin",
        description="Manage API credentials and roles in the database (TASKRAIL_DATABASE_URL).",
    )
    commands = parser.add_subparsers(dest="command", required=True)

    create = commands.add_parser("create-key", help="create a credential and print its key")
    create.add_argument("--name", type=_name, required=True)
    create.add_argument("--role", choices=[role.value for role in Role], required=True)
    create.add_argument("--expires-in-days", type=_days, metavar="DAYS")

    commands.add_parser("list-keys", help="list credentials, newest first")

    rotate = commands.add_parser("rotate-key", help="replace a key and print the new one")
    rotate.add_argument("credential", help="name or id")
    rotate.add_argument(
        "--grace-seconds", type=_grace, default=0, help="how long the old key keeps working"
    )

    revoke = commands.add_parser("revoke-key", help="end a credential and its sessions for good")
    revoke.add_argument("credential", help="name or id")

    roles = commands.add_parser(
        "setup-database",
        help="create the database roles of the services, as the database administrator",
        description="Creates the roles, or updates their passwords, from"
        " TASKRAIL_DB_OWNER_PASSWORD, TASKRAIL_DB_API_PASSWORD, TASKRAIL_DB_WORKER_PASSWORD,"
        " TASKRAIL_DB_MAINTENANCE_PASSWORD"
        " and optionally TASKRAIL_DB_READONLY_PASSWORD. Safe to repeat.",
    )
    roles.add_argument(
        "--prefix",
        type=_prefix,
        default=DEFAULT_PREFIX,
        help="start of the role names, for several deployments on one server (default: taskrail)",
    )
    roles.add_argument(
        "--require-strong-passwords",
        action="store_true",
        help="refuse short passwords and passwords that two roles share",
    )
    return parser


if __name__ == "__main__":
    main()
