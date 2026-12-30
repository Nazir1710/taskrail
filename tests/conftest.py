"""Provision isolated PostgreSQL databases on a configured server or a throwaway container."""

import os
from collections.abc import AsyncIterator, Iterator
from contextlib import contextmanager
from uuid import uuid4

import psycopg
import pytest
from alembic import command
from alembic.config import Config
from psycopg import sql
from pydantic import SecretStr
from sqlalchemy import make_url, text
from sqlalchemy.ext.asyncio import AsyncEngine
from testcontainers.community.postgres import PostgresContainer
from testcontainers.core.network import Network

from support import REPO_ROOT
from taskrail_core.persistence.engine import SessionFactory, create_engine, create_session_factory
from taskrail_core.settings import DatabaseSettings

POSTGRES_IMAGE = "postgres:17-alpine"


class DatabaseUrl(str):
    def __repr__(self) -> str:
        return "<PostgreSQL test connection URL>"


@pytest.fixture(autouse=True)
def no_api_key(monkeypatch: pytest.MonkeyPatch) -> None:
    """A key in the environment of the developer must not reach a test."""
    for name in ("TASKRAIL_API_KEY", "TASKRAIL_API_KEY_FILE"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture(scope="session")
def server_url() -> Iterator[str]:
    if configured := os.environ.get("TASKRAIL_TEST_DATABASE_URL"):
        yield DatabaseUrl(configured)
        return
    # Testcontainers delegates the host bind address to Docker for ephemeral ports.
    network_options = {
        "driver": "bridge",
        "options": {"com.docker.network.bridge.host_binding_ipv4": "127.0.0.1"},
    }
    with (
        Network(docker_network_kw=network_options) as network,
        PostgresContainer(POSTGRES_IMAGE, driver="psycopg").with_network(network) as container,
    ):
        yield DatabaseUrl(container.get_connection_url())


@pytest.fixture
def empty_database_url(server_url: str) -> Iterator[str]:
    with _temporary_database(server_url) as url:
        yield url


@pytest.fixture(scope="session")
def database_url(server_url: str) -> Iterator[str]:
    with _temporary_database(server_url) as url:
        migrate(url, "head")
        yield url


@pytest.fixture
async def engine(database_url: str) -> AsyncIterator[AsyncEngine]:
    settings = DatabaseSettings(database_url=SecretStr(database_url), db_pool_size=20)
    engine = create_engine(settings, application_name="taskrail-test")
    async with engine.begin() as connection:
        await connection.execute(
            text(
                "TRUNCATE jobs, job_attempts, execution_events, idempotency_keys, workers,"
                " schedules, schedule_occurrences, workflow_definitions, workflow_runs,"
                " workflow_edges, browser_sessions, api_credentials"
            )
        )
    try:
        yield engine
    finally:
        await engine.dispose()


@pytest.fixture
def sessions(engine: AsyncEngine) -> SessionFactory:
    return create_session_factory(engine)


def alembic_config() -> Config:
    return Config(REPO_ROOT / "alembic.ini")


def migrate(url: str, revision: str) -> None:
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("TASKRAIL_DATABASE_URL", url)
        command.upgrade(alembic_config(), revision)


def downgrade(url: str, revision: str) -> None:
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("TASKRAIL_DATABASE_URL", url)
        command.downgrade(alembic_config(), revision)


@contextmanager
def _temporary_database(server_url: str) -> Iterator[str]:
    url = make_url(server_url)
    name = f"taskrail_test_{uuid4().hex}"
    identifier = sql.Identifier(name)
    dsn = url.set(drivername="postgresql").render_as_string(hide_password=False)
    with psycopg.connect(dsn, autocommit=True) as connection:
        connection.execute(sql.SQL("CREATE DATABASE {}").format(identifier))
    try:
        yield DatabaseUrl(url.set(database=name).render_as_string(hide_password=False))
    finally:
        with psycopg.connect(dsn, autocommit=True) as connection:
            connection.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(identifier))
