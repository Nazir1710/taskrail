"""Clients of the HTTP API that carry a credential."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime
from uuid import UUID, uuid4

import httpx
from fastapi import FastAPI
from pydantic import SecretStr
from starlette.types import Scope

from taskrail_api.access import Authenticator
from taskrail_api.app import create_app
from taskrail_api.settings import ApiSettings
from taskrail_core.domain.auth import Principal, Role
from taskrail_core.domain.tasks import TaskManifest
from taskrail_core.manifest import MANIFEST
from taskrail_core.persistence.credentials import create_credential
from taskrail_core.persistence.engine import SessionFactory

ORIGIN = "http://localhost"


class FixedIdentity(Authenticator):
    """Authenticates everybody, for tests of what follows authentication without a database."""

    def __init__(self, role: Role = Role.ADMINISTRATOR) -> None:
        self._principal = Principal(uuid4(), "test", role, None)

    async def identify(self, scope: Scope) -> Principal:
        return self._principal


async def issue_key(
    sessions: SessionFactory,
    role: Role = Role.ADMINISTRATOR,
    *,
    name: str | None = None,
    expires_at: datetime | None = None,
) -> tuple[UUID, str]:
    """Create a credential. Returns its id and its key."""
    async with sessions.begin() as session:
        issued = await create_credential(
            session, name=name or f"test {uuid4()}", role=role, expires_at=expires_at
        )
    return issued.credential.id, issued.key


def bearer(key: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {key}"}


@asynccontextmanager
async def running(app: FastAPI, key: str | None = None) -> AsyncIterator[httpx.AsyncClient]:
    """Run an application in this process. ``key`` is sent with every request."""
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app),
            base_url=ORIGIN,
            headers=bearer(key) if key else {},
        ) as client,
    ):
        yield client


def make_app(database_url: str, manifest: TaskManifest = MANIFEST, **settings: object) -> FastAPI:
    values: dict[str, object] = {"database_url": SecretStr(database_url), **settings}
    return create_app(ApiSettings.model_validate(values), manifest)


@asynccontextmanager
async def admin_client(
    database_url: str,
    sessions: SessionFactory,
    manifest: TaskManifest = MANIFEST,
    **settings: object,
) -> AsyncIterator[httpx.AsyncClient]:
    _, key = await issue_key(sessions)
    async with running(make_app(database_url, manifest, **settings), key) as client:
        yield client
