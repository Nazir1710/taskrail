"""The PostgreSQL roles of a deployment and what each may do.

An administrator of the server creates the roles once. After that, migrations run as the owner
of the schema and each service connects with a role of its own that can only read and write the
rows it works on. No service can change the schema, delete history or switch off a trigger.

Every privilege is listed in ``PRIVILEGES``. A table that is missing there is closed.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, cast

import psycopg
from psycopg import sql
from sqlalchemy import Connection, text

from taskrail_core.persistence.engine import SCHEMA_REVISION

DEFAULT_PREFIX = "taskrail"


class DatabaseRole(StrEnum):
    OWNER = "owner"
    API = "api"
    WORKER = "worker"
    MAINTENANCE = "maintenance"
    # For people and reporting tools. No service uses it.
    READONLY = "readonly"

    def named(self, prefix: str) -> str:
        return f"{prefix}_{self.value}"


_READ = "SELECT"
_ADD = "SELECT, INSERT"
_CHANGE = "SELECT, UPDATE"
_WRITE = "SELECT, INSERT, UPDATE"

# Triggers run with the privileges of the role that changed the row, so a role also needs to
# read what they check. Locking a row needs UPDATE.
PRIVILEGES: Mapping[DatabaseRole, Mapping[str, str]] = {
    DatabaseRole.API: {
        "alembic_version": _READ,
        "api_credentials": _WRITE,
        "browser_sessions": f"{_WRITE}, DELETE",
        "execution_events": _ADD,
        "idempotency_keys": _ADD,
        "job_attempts": _READ,
        "jobs": _WRITE,
        "schedule_occurrences": _READ,
        "schedules": _WRITE,
        "workers": _READ,
        "workflow_definitions": _ADD,
        "workflow_edges": _ADD,
        "workflow_runs": _WRITE,
    },
    # Handlers share the worker's environment, so this is also what a handler could do.
    DatabaseRole.WORKER: {
        "alembic_version": _READ,
        "execution_events": _ADD,
        "job_attempts": _WRITE,
        "jobs": _CHANGE,
        "workers": _WRITE,
    },
    DatabaseRole.MAINTENANCE: {
        "alembic_version": _READ,
        "execution_events": _ADD,
        "job_attempts": _CHANGE,
        "jobs": _WRITE,
        "schedule_occurrences": _ADD,
        "schedules": _CHANGE,
        "workers": _READ,
        "workflow_definitions": _READ,
        "workflow_edges": _READ,
        "workflow_runs": _CHANGE,
    },
    DatabaseRole.READONLY: {
        "alembic_version": _READ,
        # Without the hashes. Sessions are left out entirely.
        "api_credentials": "SELECT (id, name, role, key_hint, created_at, expires_at,"
        " rotated_at, last_used_at, revoked_at)",
        "execution_events": _READ,
        "idempotency_keys": _READ,
        "job_attempts": _READ,
        "jobs": _READ,
        "schedule_occurrences": _READ,
        "schedules": _READ,
        "workers": _READ,
        "workflow_definitions": _READ,
        "workflow_edges": _READ,
        "workflow_runs": _READ,
    },
}


@dataclass(frozen=True, slots=True)
class RoleSetup:
    """``granted`` is false if the schema still has to be migrated, which grants then."""

    roles: tuple[str, ...]
    granted: bool


def set_up_roles(
    connection: Connection,
    passwords: Mapping[DatabaseRole, str],
    *,
    prefix: str = DEFAULT_PREFIX,
) -> RoleSetup:
    """Create the roles or update their passwords, and give the schema to its owner.

    Needs a superuser. Repeating it changes nothing else, and it converts a database whose
    objects belong to the superuser. No other role can connect to the database afterwards.
    Deployments that share a server need different prefixes.
    """
    for role, password in passwords.items():
        _create_role(connection, role.named(prefix), password)
    owner = sql.Identifier(DatabaseRole.OWNER.named(prefix))
    database = sql.Identifier(str(connection.scalar(text("SELECT current_database()"))))
    names = [role.named(prefix) for role in passwords]
    members = sql.SQL(", ").join(sql.Identifier(name) for name in names)
    _execute(connection, sql.SQL("REVOKE ALL ON DATABASE {} FROM PUBLIC").format(database))
    _execute(connection, sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(database, members))
    _execute(connection, sql.SQL("ALTER SCHEMA public OWNER TO {}").format(owner))
    _execute(connection, sql.SQL("REVOKE ALL ON SCHEMA public FROM PUBLIC"))
    _execute(connection, sql.SQL("GRANT USAGE ON SCHEMA public TO {}").format(members))
    for kind, name in _objects_not_owned_by(connection, DatabaseRole.OWNER.named(prefix)):
        # ``name`` comes from the catalog as a quoted identifier or a function signature.
        _execute(connection, sql.SQL(f"ALTER {kind} {name} OWNER TO {{}}").format(owner))
    revision = None
    if connection.scalar(text("SELECT to_regclass('public.alembic_version')")) is not None:
        revision = connection.scalar(text("SELECT version_num FROM public.alembic_version"))
    granted = revision == SCHEMA_REVISION
    if granted:
        grant_privileges(connection)
    return RoleSetup(tuple(names), granted)


def grant_privileges(connection: Connection) -> None:
    """Give each existing role exactly its privileges on the current schema.

    Needs the owner of the schema, whose name tells which roles belong to it. Does nothing in a
    database without separate roles.
    """
    owner = str(
        connection.scalar(
            text("SELECT nspowner::regrole::text FROM pg_namespace WHERE nspname = 'public'")
        )
    ).strip('"')
    prefix, separator, name = owner.rpartition("_")
    if not separator or name != DatabaseRole.OWNER:
        return
    existing = set(
        connection.scalars(
            text("SELECT rolname FROM pg_roles WHERE rolname = ANY(:names)"),
            {"names": [role.named(prefix) for role in PRIVILEGES]},
        )
    )
    for role, tables in PRIVILEGES.items():
        if role.named(prefix) not in existing:
            continue
        grantee = sql.Identifier(role.named(prefix))
        _execute(
            connection,
            sql.SQL("REVOKE ALL ON ALL TABLES IN SCHEMA public FROM {}").format(grantee),
        )
        for table, privileges in tables.items():
            _execute(
                connection,
                sql.SQL("GRANT {} ON public.{} TO {}").format(
                    sql.SQL(privileges),
                    sql.Identifier(table),
                    grantee,
                ),
            )


def _create_role(connection: Connection, name: str, password: str) -> None:
    exists = connection.scalar(text("SELECT 1 FROM pg_roles WHERE rolname = :name"), {"name": name})
    # Hashed here, so that the password cannot end up in the log of the server.
    verifier = (
        _driver(connection)
        .pgconn.encrypt_password(password.encode(), name.encode(), b"scram-sha-256")
        .decode()
    )
    _execute(
        connection,
        sql.SQL(
            "{} ROLE {} LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS"
            " PASSWORD {}"
        ).format(
            sql.SQL("ALTER" if exists else "CREATE"), sql.Identifier(name), sql.Literal(verifier)
        ),
    )


def _objects_not_owned_by(connection: Connection, owner: str) -> list[tuple[str, str]]:
    rows = connection.execute(
        text("""
            SELECT 'TABLE', c.oid::regclass::text
            FROM pg_class c
            WHERE c.relnamespace = 'public'::regnamespace AND c.relkind IN ('r', 'p')
              AND c.relowner <> CAST(:owner AS regrole)
            UNION ALL
            SELECT 'FUNCTION', p.oid::regprocedure::text
            FROM pg_proc p
            WHERE p.pronamespace = 'public'::regnamespace AND p.proname LIKE 'taskrail%'
              AND p.proowner <> CAST(:owner AS regrole)
        """),
        {"owner": owner},
    )
    return [(kind, name) for kind, name in rows]


def _execute(connection: Connection, statement: sql.Composed | sql.SQL) -> None:
    connection.exec_driver_sql(statement.as_string(_driver(connection)).replace("%", "%%"))


def _driver(connection: Connection) -> psycopg.Connection[Any]:
    return cast("psycopg.Connection[Any]", connection.connection.driver_connection)
