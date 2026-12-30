"""Alembic environment. Runs online only, against TASKRAIL_DATABASE_URL."""

from collections.abc import Collection, Mapping
from typing import Any

from alembic import context
from alembic.runtime.migration import MigrationContext, MigrationInfo
from sqlalchemy import create_engine, pool

from taskrail_core.persistence.engine import SCHEMA_REVISION
from taskrail_core.persistence.models import Base
from taskrail_core.persistence.roles import grant_privileges
from taskrail_core.settings import DatabaseSettings


def grant_after_upgrade(
    ctx: MigrationContext, step: MigrationInfo, heads: Collection[Any], run_args: Mapping[str, Any]
) -> None:
    """Open new tables to the services in the transaction that creates them."""
    if step.is_upgrade and set(heads) == {SCHEMA_REVISION} and ctx.connection is not None:
        grant_privileges(ctx.connection)


def run_migrations() -> None:
    url = DatabaseSettings().database_url.get_secret_value()
    # lock_timeout: a migration waiting for a table lock would otherwise queue every
    # other query on that table behind it.
    engine = create_engine(
        url,
        poolclass=pool.NullPool,
        connect_args={"application_name": "taskrail-migrate", "options": "-c lock_timeout=10000"},
    )
    with engine.connect() as connection:
        context.configure(
            connection=connection,
            target_metadata=Base.metadata,
            on_version_apply=grant_after_upgrade,
        )
        with context.begin_transaction():
            context.run_migrations()
    engine.dispose()


if context.is_offline_mode():
    raise SystemExit("offline migrations are not supported")
run_migrations()
