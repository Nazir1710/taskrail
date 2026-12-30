"""Authentication, roles, browser sessions and limits of the API against real PostgreSQL."""

import asyncio
import os
import re
import sys
import time
from collections.abc import AsyncIterator, Iterator
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI
from fastapi.dependencies.models import Dependant
from fastapi.routing import iter_route_contexts
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from api_support import ORIGIN, bearer, issue_key, make_app, running
from support import (
    DatabaseProxy,
    fetch_all,
    free_port,
    service,
    submit,
    wait_until_blocked,
)
from taskrail_core.domain.auth import Permission, Role, hash_secret
from taskrail_core.persistence.credentials import (
    authenticate_key,
    authenticate_session,
    open_session,
    revoke_credential,
    rotate_credential,
)
from taskrail_core.persistence.engine import SessionFactory, read_schema_revision

API = "/api/v1"
SESSION = f"{API}/session"
CREDENTIALS = f"{API}/credentials"
JOB = {"task_name": "demo.echo", "task_version": 1, "input": {"message": "hi"}}
SAME_ORIGIN = {"Origin": ORIGIN}
COOKIE = "taskrail_session"

# The documented matrix, written out so that a changed route or role has to be changed here too.
VIEWER = {"read"}
SUBMITTER = VIEWER | {"jobs:submit", "workflows:start"}
OPERATOR = SUBMITTER | {
    "jobs:cancel",
    "jobs:redrive",
    "workflows:publish",
    "workflows:cancel",
    "workflows:rerun",
    "schedules:manage",
}
ROLES = {
    Role.VIEWER: VIEWER,
    Role.SUBMITTER: SUBMITTER,
    Role.OPERATOR: OPERATOR,
    Role.ADMINISTRATOR: OPERATOR | {"credentials:manage"},
}
WRITES = {
    ("POST", "/jobs"): "jobs:submit",
    ("POST", "/jobs/{job_id}/cancel"): "jobs:cancel",
    ("POST", "/jobs/{job_id}/redrive"): "jobs:redrive",
    ("POST", "/schedules"): "schedules:manage",
    ("PATCH", "/schedules/{schedule_id}"): "schedules:manage",
    ("POST", "/workflow-definitions"): "workflows:publish",
    ("POST", "/workflow-runs"): "workflows:start",
    ("POST", "/workflow-runs/{run_id}/cancel"): "workflows:cancel",
    ("POST", "/workflow-runs/{run_id}/rerun"): "workflows:rerun",
    ("GET", "/credentials"): "credentials:manage",
    ("POST", "/credentials"): "credentials:manage",
    ("POST", "/credentials/{credential_id}/rotate"): "credentials:manage",
    ("POST", "/credentials/{credential_id}/revoke"): "credentials:manage",
}
READS = {
    "/jobs",
    "/jobs/{job_id}",
    "/jobs/{job_id}/attempts",
    "/jobs/{job_id}/events",
    "/dead-letters",
    "/schedules",
    "/schedules/{schedule_id}",
    "/schedules/{schedule_id}/occurrences",
    "/workflow-definitions",
    "/workflow-definitions/{definition_id}",
    "/workflow-runs",
    "/workflow-runs/{run_id}",
    "/workflow-runs/{run_id}/events",
    "/workers",
    "/overview",
    "/statistics",
    "/tasks",
    "/events/stream",
}


@pytest.fixture
def app(database_url: str, sessions: SessionFactory) -> FastAPI:
    return make_app(database_url)


@pytest.fixture
async def anonymous(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    async with running(app) as client:
        yield client


def _permissions(dependant: Dependant) -> Iterator[str]:
    for dependency in dependant.dependencies:
        permission = getattr(dependency.call, "permission", None)
        if permission is not None:
            yield str(permission)
        yield from _permissions(dependency)


def _api_routes(app: FastAPI) -> Iterator[tuple[str, str, Dependant]]:
    for route in iter_route_contexts(app.routes):
        if route.path is not None and route.path.startswith(API):
            for method in route.methods or ():
                yield method, route.path.removeprefix(API), route.dependant


# --- what is protected ----------------------------------------------------------------------


def test_every_route_states_the_documented_permission(app: FastAPI) -> None:
    needed = {
        (method, path): set(_permissions(dependant))
        for method, path, dependant in _api_routes(app)
        if path != "/session"
    }
    expected: dict[tuple[str, str], set[str]] = {("GET", path): {"read"} for path in READS}
    for operation, permission in WRITES.items():
        manages = permission == "credentials:manage"
        expected[operation] = {permission} if manages else {"read", permission}
    assert needed == expected
    assert {str(permission) for permission in Permission} == set(WRITES.values()) | {"read"}


@pytest.mark.parametrize("role", Role)
async def test_a_role_can_do_what_the_matrix_says_and_nothing_else(
    app: FastAPI, sessions: SessionFactory, role: Role
) -> None:
    _, key = await issue_key(sessions, role)
    async with running(app, key) as client:
        me = (await client.get(SESSION)).json()
        assert (me["role"], set(me["permissions"])) == (role, ROLES[role])
        for method, path, _ in _api_routes(app):
            if path in ("/session", "/events/stream"):
                continue
            url = API + re.sub(r"\{\w+\}", str(uuid4()), path)
            permission = WRITES.get((method, path), "read")
            response = await client.request(method, url, json={} if method != "GET" else None)
            if permission in ROLES[role]:
                assert response.status_code in (200, 404, 422), (method, path, response.text)
            else:
                assert response.status_code == 403, (method, path, response.text)
                assert response.json()["code"] == "permission_denied"


async def test_nothing_is_answered_without_a_credential(
    app: FastAPI, anonymous: httpx.AsyncClient
) -> None:
    requests = [
        (method, API + re.sub(r"\{\w+\}", str(uuid4()), path))
        for method, path, _ in _api_routes(app)
        if not (path == "/session" and method != "GET")
    ]
    # Unknown addresses, the API description and near misses of public ones say nothing either.
    requests += [
        ("GET", path) for path in ("/nope", "/docs", "/openapi.json", "/metrics", "/health/live/")
    ]
    for method, url in requests:
        response = await anonymous.request(method, url)
        assert response.status_code == 401, (method, url)
        assert response.json()["code"] == "authentication_required"
        assert response.headers["WWW-Authenticate"] == "Bearer"
    for path in ("/health/live", "/health/ready"):
        assert (await anonymous.get(path)).status_code == 200


async def test_an_unauthenticated_body_is_not_read(anonymous: httpx.AsyncClient) -> None:
    parts_read = 0

    async def body() -> AsyncIterator[bytes]:
        nonlocal parts_read
        for _ in range(100):
            parts_read += 1
            yield b"x" * 1000

    response = await anonymous.post(f"{API}/jobs", content=body())
    assert (response.status_code, parts_read) == (401, 0)


# --- keys -----------------------------------------------------------------------------------


async def test_only_valid_keys_are_accepted(
    anonymous: httpx.AsyncClient, sessions: SessionFactory
) -> None:
    async def status(authorization: str | list[str]) -> int:
        values = [authorization] if isinstance(authorization, str) else authorization
        response = await anonymous.get(
            f"{API}/jobs", headers=[("Authorization", value) for value in values]
        )
        if response.status_code == 401:
            assert response.json()["code"] == "invalid_credentials"
        return response.status_code

    identifier, key = await issue_key(sessions)
    assert await status(f"Bearer {key}") == 200
    assert await status(f"bearer {key}") == 200
    for wrong in (
        "",
        "Bearer",
        f"Basic {key}",
        key,
        f"Bearer {key[:-1]}",
        f"Bearer {key}x",
        f"Bearer {key.swapcase()}",
        f"Bearer {hash_secret(key)}",
        "Bearer trk_" + "a" * 43,
        "Bearer ' OR 1=1 --",
    ):
        assert await status(wrong) == 401, wrong
    # A proxy and the server could disagree about which of two keys counts.
    assert await status([f"Bearer {key}", f"Bearer {key}"]) == 401

    async with sessions.begin() as session:
        await session.execute(
            text(
                "UPDATE api_credentials SET created_at = created_at, expires_at = now()"
                " + interval '100 milliseconds'"
            )
        )
        await session.execute(text("SELECT pg_sleep(0.15)"))
    assert await status(f"Bearer {key}") == 401

    _, other = await issue_key(sessions)
    assert await status(f"Bearer {other}") == 200
    async with sessions.begin() as session:
        await session.execute(
            text("UPDATE api_credentials SET revoked_at = now() WHERE id <> :id"),
            {"id": identifier},
        )
    assert await status(f"Bearer {other}") == 401


async def test_the_database_holds_no_key_and_no_token(
    anonymous: httpx.AsyncClient, sessions: SessionFactory
) -> None:
    _, key = await issue_key(sessions)
    await _sign_in(anonymous, key)
    token = anonymous.cookies[COOKIE]
    stored = str(await fetch_all(sessions, "SELECT * FROM api_credentials"))
    stored += str(await fetch_all(sessions, "SELECT * FROM browser_sessions"))
    assert hash_secret(key) in stored
    assert hash_secret(token) in stored
    assert key not in stored
    assert token not in stored
    # The hint identifies a key. What is missing from it has more than 200 random bits.
    assert key[:12] in stored
    assert key[:13] not in stored


async def test_credentials_are_managed_over_the_api(app: FastAPI, sessions: SessionFactory) -> None:
    own_id, admin = await issue_key(sessions, name="root")
    async with running(app, admin) as client:

        async def works(key: str) -> bool:
            response = await client.get(f"{API}/jobs", headers=bearer(key))
            return response.status_code == 200

        created = await client.post(CREDENTIALS, json={"name": "ci", "role": "submitter"})
        assert created.status_code == 201, created.text
        first = created.json()
        assert created.headers["Cache-Control"] == "no-store"
        assert await works(first["api_key"])

        taken = await client.post(CREDENTIALS, json={"name": "ci", "role": "viewer"})
        assert (taken.status_code, taken.json()["code"]) == (409, "credential_conflict")

        path = f"{CREDENTIALS}/{first['id']}"
        rotated = (await client.post(f"{path}/rotate", json={"grace_seconds": 600})).json()
        assert await works(first["api_key"])
        assert await works(rotated["api_key"])
        final = (await client.post(f"{path}/rotate", json={})).json()
        # The first key is gone although its grace period has not ended.
        assert [await works(item["api_key"]) for item in (first, rotated, final)] == [
            False,
            False,
            True,
        ]

        listed = (await client.get(CREDENTIALS)).json()["items"]
        assert [item["name"] for item in listed] == ["ci", "root"]
        assert "api_key" not in listed[0]
        assert listed[0]["key_hint"] == final["api_key"][:12]
        assert listed[0]["last_used_at"] is not None

        own = await client.post(f"{CREDENTIALS}/{own_id}/revoke")
        assert (own.status_code, own.json()["code"]) == (409, "credential_in_use")
        for _ in range(2):
            revoked = await client.post(f"{path}/revoke")
            assert revoked.json()["revoked_at"] is not None
        assert not await works(final["api_key"])
        again = await client.post(f"{path}/rotate", json={})
        assert (again.status_code, again.json()["code"]) == (409, "credential_conflict")
        # The name is free again.
        reused = await client.post(CREDENTIALS, json={"name": "ci", "role": "viewer"})
        assert reused.status_code == 201

        for body in (
            {"name": "x", "role": "root"},
            {"name": "", "role": "viewer"},
            {"name": "a\nb", "role": "viewer"},
            {"name": "x", "role": "viewer", "expires_at": "2020-01-01T00:00:00Z"},
            {"name": "x", "role": "viewer", "expires_at": "2030-01-01T00:00:00"},
            {"name": "x", "role": "viewer", "api_key": "chosen"},
        ):
            refused = await client.post(CREDENTIALS, json=body)
            assert refused.status_code == 422, body
        assert (await client.post(f"{CREDENTIALS}/{uuid4()}/revoke")).status_code == 404


async def test_a_credential_cannot_gain_rights_or_come_back(sessions: SessionFactory) -> None:
    identifier, _ = await issue_key(sessions, Role.VIEWER)

    async def change(assignment: str) -> None:
        async with sessions.begin() as session:
            await session.execute(
                text(f"UPDATE api_credentials SET {assignment} WHERE id = :id"),  # noqa: S608
                {"id": identifier},
            )

    for assignment in ("role = 'administrator'", "name = 'other'"):
        with pytest.raises(DBAPIError):
            await change(assignment)
    await change("revoked_at = now()")
    with pytest.raises(DBAPIError):
        await change("revoked_at = NULL")


async def test_idempotency_keys_belong_to_the_identity(
    app: FastAPI, sessions: SessionFactory
) -> None:
    identifier, key = await issue_key(sessions)
    _, other = await issue_key(sessions)
    async with running(app) as client:

        async def submit_with(api_key: str) -> str:
            headers = {"Idempotency-Key": "same", **bearer(api_key)}
            return str((await client.post(f"{API}/jobs", json=JOB, headers=headers)).json()["id"])

        original = await submit_with(key)
        async with sessions.begin() as session:
            rotated = await rotate_credential(session, identifier, grace=timedelta(0))
        assert rotated is not None
        assert await submit_with(rotated.key) == original
        assert await submit_with(other) != original


# --- browser sessions -----------------------------------------------------------------------


async def _sign_in(client: httpx.AsyncClient, key: str) -> httpx.Response:
    response = await client.post(SESSION, json={"api_key": key}, headers=SAME_ORIGIN)
    assert response.status_code == 200, response.text
    return response


async def test_signing_in_and_out(anonymous: httpx.AsyncClient, sessions: SessionFactory) -> None:
    identifier, key = await issue_key(sessions, Role.OPERATOR)
    signed_in = await _sign_in(anonymous, key)
    assert signed_in.json()["credential_id"] == str(identifier)
    assert key not in signed_in.text
    cookie = signed_in.headers["Set-Cookie"]
    assert re.fullmatch(COOKIE + r"=trs_[\w-]{43}; HttpOnly; Path=/; SameSite=strict", cookie), (
        cookie
    )
    assert (await anonymous.get(SESSION)).json()["role"] == "operator"

    kept = {"Cookie": f"{COOKIE}={anonymous.cookies[COOKIE]}"}
    assert (await anonymous.delete(SESSION, headers=SAME_ORIGIN)).status_code == 204
    assert dict(anonymous.cookies) == {}
    # The server forgot the session too, not only this browser.
    replayed = await anonymous.get(SESSION, headers=kept)
    assert (replayed.status_code, replayed.json()["code"]) == (401, "session_expired")
    assert (await anonymous.delete(SESSION, headers=SAME_ORIGIN)).status_code == 204


async def test_a_session_is_new_with_every_sign_in(
    anonymous: httpx.AsyncClient, sessions: SessionFactory
) -> None:
    """Session fixation: a token that the browser had before never becomes a signed-in one."""
    _, key = await issue_key(sessions)
    planted = "trs_" + "p" * 43
    anonymous.cookies.set(COOKIE, planted, domain="localhost.local", path="/")
    response = await _sign_in(anonymous, key)
    first = response.cookies[COOKIE]
    assert first != planted
    anonymous.cookies.clear()
    anonymous.cookies.set(COOKIE, first)
    second = (await _sign_in(anonymous, key)).cookies[COOKIE]
    assert second != first
    anonymous.cookies.clear()
    old = await anonymous.get(SESSION, headers={"Cookie": f"{COOKIE}={first}"})
    assert old.status_code == 401
    assert await fetch_all(sessions, "SELECT count(*) FROM browser_sessions") == [(1,)]


async def test_signing_in_is_refused_with_a_wrong_key_or_from_elsewhere(
    anonymous: httpx.AsyncClient, sessions: SessionFactory
) -> None:
    _, key = await issue_key(sessions)
    wrong = await anonymous.post(SESSION, json={"api_key": "trk_" + "a" * 43}, headers=SAME_ORIGIN)
    assert (wrong.status_code, wrong.json()["code"]) == (401, "invalid_credentials")
    for headers in (
        {},
        {"Origin": "http://example.test"},
        {"Origin": "null"},
        {"Origin": "https://localhost"},
        SAME_ORIGIN | {"Sec-Fetch-Site": "cross-site"},
    ):
        refused = await anonymous.post(SESSION, json={"api_key": key}, headers=headers)
        assert (refused.status_code, refused.json()["code"]) == (403, "cross_site_request")
    oversized = await anonymous.post(SESSION, json={"api_key": "x" * 5000}, headers=SAME_ORIGIN)
    assert oversized.status_code == 413
    echoed = await anonymous.post(SESSION, json={"api_key": [key]}, headers=SAME_ORIGIN)
    assert echoed.status_code == 422
    assert key not in echoed.text
    assert await fetch_all(sessions, "SELECT 1 FROM browser_sessions") == []


async def test_a_page_of_another_site_cannot_use_the_session(
    anonymous: httpx.AsyncClient, sessions: SessionFactory
) -> None:
    _, key = await issue_key(sessions)
    await _sign_in(anonymous, key)
    job_id = await submit(sessions)
    path = f"{API}/jobs/{job_id}/cancel"
    # Without an Origin too: an SDK may leave it out, but a signed-in browser never does.
    for headers in ({}, {"Origin": "http://example.test"}, {"Origin": "http://localhost:81"}):
        refused = await anonymous.post(path, headers=headers)
        assert (refused.status_code, refused.json()["code"]) == (403, "cross_site_request")
    assert await fetch_all(sessions, "SELECT state FROM jobs") == [("READY",)]
    assert (await anonymous.post(path, headers=SAME_ORIGIN)).status_code == 202


async def test_a_stated_key_beats_the_session(
    anonymous: httpx.AsyncClient, sessions: SessionFactory
) -> None:
    _, admin = await issue_key(sessions)
    _, viewer = await issue_key(sessions, Role.VIEWER)
    await _sign_in(anonymous, admin)
    assert (await anonymous.get(SESSION, headers=bearer(viewer))).json()["role"] == "viewer"
    wrong = await anonymous.get(SESSION, headers=bearer("trk_" + "a" * 43))
    assert wrong.status_code == 401


@pytest.mark.parametrize(
    "ending",
    [
        "UPDATE browser_sessions SET created_at = now() - interval '2 days',"
        " expires_at = now() - interval '1 second'",
        "UPDATE browser_sessions SET last_seen_at = now() - interval '61 minutes'",
        "UPDATE api_credentials SET revoked_at = now()",
        "UPDATE api_credentials SET created_at = created_at, expires_at ="
        " created_at + interval '1 microsecond'",
    ],
    ids=["lifetime", "idle", "revoked", "expired"],
)
async def test_a_session_ends_with_its_limits_and_its_credential(
    anonymous: httpx.AsyncClient, sessions: SessionFactory, ending: str
) -> None:
    _, key = await issue_key(sessions)
    await _sign_in(anonymous, key)
    async with sessions.begin() as session:
        await session.execute(text(ending))
    response = await anonymous.get(f"{API}/jobs")
    assert (response.status_code, response.json()["code"]) == (401, "session_expired")


async def test_revoking_and_rotating_end_other_sessions(
    app: FastAPI, sessions: SessionFactory
) -> None:
    identifier, key = await issue_key(sessions)
    async with running(app) as here, running(app) as there:
        await _sign_in(here, key)
        await _sign_in(there, key)
        rotated = await here.post(
            f"{CREDENTIALS}/{identifier}/rotate", json={}, headers=SAME_ORIGIN
        )
        assert rotated.status_code == 200
        assert (await here.get(SESSION)).status_code == 200
        assert (await there.get(SESSION)).status_code == 401


async def test_plain_http_is_only_for_this_computer(
    sessions: SessionFactory, database_url: str
) -> None:
    _, key = await issue_key(sessions)
    app = make_app(database_url, api_allowed_hosts=["taskrail.test"])
    async with running(app) as client:

        async def sign_in(origin: str) -> httpx.Response:
            return await client.post(
                f"{origin}{SESSION}", json={"api_key": key}, headers={"Origin": origin}
            )

        plain = await sign_in("http://taskrail.test")
        assert (plain.status_code, plain.json()["code"]) == (403, "https_required")
        secure = await sign_in("https://taskrail.test")
        assert secure.status_code == 200
        assert secure.headers["Set-Cookie"].startswith("__Host-taskrail_session=trs_")
        assert "; Secure" in secure.headers["Set-Cookie"]


async def test_a_session_of_a_replaced_key_cannot_be_opened_during_the_rotation(
    sessions: SessionFactory,
) -> None:
    identifier, key = await issue_key(sessions)

    async def sign_in() -> bool:
        async with sessions.begin() as session:
            principal = await authenticate_key(session, key, hold=True)
            if principal is None:
                return False
            await open_session(session, principal, lifetime=timedelta(hours=1))
            return True

    async with sessions.begin() as session:
        await rotate_credential(session, identifier, grace=timedelta(0))
        attempt = asyncio.create_task(sign_in())
        await wait_until_blocked(sessions)
    assert await attempt is False
    assert await fetch_all(sessions, "SELECT 1 FROM browser_sessions") == []


async def test_a_rotation_cannot_undo_a_revocation(sessions: SessionFactory) -> None:
    identifier, _ = await issue_key(sessions)

    async def rotate() -> str:
        try:
            async with sessions.begin() as session:
                await rotate_credential(session, identifier, grace=timedelta(0))
        except Exception as exc:
            return type(exc).__name__
        return "rotated"

    async with sessions.begin() as session:
        await revoke_credential(session, identifier)
        attempt = asyncio.create_task(rotate())
        await wait_until_blocked(sessions)
    assert await attempt == "CredentialConflictError"


async def test_session_activity_updates_the_credential_before_the_session(
    sessions: SessionFactory,
) -> None:
    identifier, key = await issue_key(sessions)
    idle = timedelta(hours=1)
    async with sessions.begin() as session:
        principal = await authenticate_key(session, key)
        assert principal is not None
        _, token = await open_session(session, principal, lifetime=idle)
        await session.execute(
            text("UPDATE browser_sessions SET last_seen_at = now() - interval '2 minutes'")
        )
        await session.execute(
            text("UPDATE api_credentials SET last_used_at = now() - interval '2 minutes'")
        )

    async def record_activity() -> bool:
        async with sessions.begin() as session:
            return await authenticate_session(session, token, idle=idle) is not None

    async with sessions.begin() as owner:
        await owner.execute(
            text("SELECT id FROM api_credentials WHERE id = :id FOR UPDATE"), {"id": identifier}
        )
        async with asyncio.TaskGroup() as background:
            activity = background.create_task(record_activity())
            try:
                await wait_until_blocked(sessions)
                async with sessions.begin() as observer:
                    row = await observer.scalar(
                        text("SELECT id FROM browser_sessions FOR UPDATE NOWAIT")
                    )
                    assert row is not None
            finally:
                await owner.commit()
    assert activity.result()


async def _ready(client: httpx.AsyncClient) -> None:
    async with asyncio.timeout(20):
        while True:
            try:
                (await client.get("/health/ready")).raise_for_status()
                return
            except httpx.TransportError:
                await asyncio.sleep(0.05)


@pytest.mark.parametrize("ending", ["revoked key", "signed out", "database gone"])
async def test_an_open_stream_ends_with_the_right_to_read(
    database_url: str, sessions: SessionFactory, ending: str
) -> None:
    identifier, key = await issue_key(sessions, Role.VIEWER)
    port = free_port()
    origin = f"http://127.0.0.1:{port}"
    async with (
        DatabaseProxy(database_url).serving() as proxy,
        service("taskrail_api", proxy.url, TASKRAIL_API_PORT=str(port)),
        httpx.AsyncClient(base_url=origin, timeout=30) as client,
        httpx.AsyncClient(base_url=origin, timeout=30, headers=bearer(key)) as other,
    ):
        await _ready(client)
        body = {"api_key": key}
        assert (await client.post(SESSION, json=body, headers={"Origin": origin})).is_success
        reader = client if ending == "signed out" else other
        async with reader.stream("GET", f"{API}/events/stream") as response:
            lines = response.aiter_lines()
            async for line in lines:
                if line == "event: ready":
                    break
            if ending == "revoked key":
                async with sessions.begin() as session:
                    await revoke_credential(session, identifier)
            elif ending == "signed out":
                assert (await client.delete(SESSION, headers={"Origin": origin})).is_success
            else:
                proxy.cut()
            # The credential is checked every five seconds.
            async with asyncio.timeout(20):
                async for line in lines:
                    assert not line.startswith("event: invalidate")
        if ending != "database gone":
            assert (await reader.get(f"{API}/events/stream")).status_code == 401


async def test_credentials_are_managed_on_the_server(
    database_url: str, sessions: SessionFactory
) -> None:
    async def admin(*arguments: str) -> tuple[int | None, str, str]:
        process = await asyncio.create_subprocess_exec(
            *(sys.executable, "-m", "taskrail_api.admin", *arguments),
            env={**os.environ, "TASKRAIL_DATABASE_URL": database_url},
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        out, err = await asyncio.wait_for(process.communicate(), 30)
        return process.returncode, out.decode(), err.decode()

    async def owner(key: str) -> str | None:
        async with sessions.begin() as session:
            principal = await authenticate_key(session, key.strip())
        return f"{principal.name}:{principal.role}" if principal else None

    create = ("create-key", "--name", "root", "--role", "administrator")
    results = await asyncio.gather(
        admin(*create, "--expires-in-days", "90"), admin(*create, "--expires-in-days", "90")
    )
    (code, key, notes), (conflict, extra, problem) = sorted(
        results, key=lambda answer: answer[0] or 0
    )
    assert code == 0, notes
    assert (conflict, extra) == (1, "")
    assert "has this name" in problem
    assert re.fullmatch(r"trk_[\w-]{43}\n", key)
    assert key.strip() not in notes
    assert await owner(key) == "root:administrator"

    code, out, err = await admin(*create)
    assert (code, out) == (1, "")
    assert "has this name" in err
    assert (await admin("create-key", "--name", "x", "--role", "root"))[0] == 2

    code, rotated, _ = await admin("rotate-key", "root")
    assert (code, await owner(key), await owner(rotated)) == (0, None, "root:administrator")
    code, listing, _ = await admin("list-keys")
    assert code == 0
    assert rotated[:12] in listing
    assert rotated.strip() not in listing
    assert (await admin("revoke-key", "root"))[0] == 0
    assert await owner(rotated) is None
    code, _, err = await admin("revoke-key", "root")
    assert (code, "no credential in use" in err) == (1, True)


# --- failures and limits --------------------------------------------------------------------


async def test_an_unavailable_database_lets_nobody_in(
    database_url: str, sessions: SessionFactory
) -> None:
    _, key = await issue_key(sessions)
    async with (
        DatabaseProxy(database_url).serving() as proxy,
        running(make_app(proxy.url), key) as client,
    ):
        assert (await client.get(f"{API}/tasks")).status_code == 200
        proxy.cut()
        # The answer would not need the database, but the identity does.
        response = await client.get(f"{API}/tasks")
        assert (response.status_code, response.json()["code"]) == (503, "storage_unavailable")
        proxy.restore()
        assert (await client.get(f"{API}/tasks")).status_code == 200


async def test_attempts_to_sign_in_are_limited(database_url: str, sessions: SessionFactory) -> None:
    _, key = await issue_key(sessions)
    async with running(make_app(database_url, sign_in_attempts_per_minute=2)) as client:

        async def attempt(value: str) -> httpx.Response:
            return await client.post(SESSION, json={"api_key": value}, headers=SAME_ORIGIN)

        assert [(await attempt("trk_" + "a" * 43)).status_code for _ in range(2)] == [401, 401]
        refused = await attempt(key)
        assert (refused.status_code, refused.json()["code"]) == (429, "rate_limited")
        assert 1 <= int(refused.headers["Retry-After"]) <= 30


async def test_guessing_stops_reaching_the_database_and_locks_nobody_out(
    database_url: str, sessions: SessionFactory
) -> None:
    identifier, working = await issue_key(sessions)
    _, unseen = await issue_key(sessions)
    async with running(make_app(database_url, failed_authentications_per_minute=3)) as client:
        assert (await client.get(f"{API}/jobs", headers=bearer(working))).status_code == 200
        browser = await client.post(SESSION, json={"api_key": working}, headers=SAME_ORIGIN)
        cookie = {"Cookie": browser.headers["Set-Cookie"].partition(";")[0]}
        client.cookies.clear()
        guesses = [
            await client.get(f"{API}/jobs", headers=bearer("trk_" + digit * 43))
            for digit in "123456"
        ]
        assert [guess.status_code for guess in guesses] == [401] * 3 + [429] * 3
        assert guesses[-1].json()["code"] == "rate_limited"
        assert 1 <= int(guesses[-1].headers["Retry-After"]) <= 20

        # No other way in either: sessions, signing in and signing out share the limit.
        token = {"Cookie": f"taskrail_session=trs_{'x' * 43}"}
        assert (await client.get(f"{API}/jobs", headers=token)).status_code == 429
        signing_out = await client.delete(SESSION, headers=SAME_ORIGIN | token)
        assert signing_out.status_code == 429
        signing_in = await client.post(
            SESSION, json={"api_key": "trk_" + "z" * 43}, headers=SAME_ORIGIN
        )
        assert signing_in.status_code == 429
        # A valid key that this process has not seen yet has to wait too: it was not looked up.
        assert (await client.get(f"{API}/jobs", headers=bearer(unseen))).status_code == 429

        # Clients at work are not affected, though they have the same address.
        assert (await client.get(f"{API}/jobs", headers=bearer(working))).status_code == 200
        assert (await client.get(f"{API}/jobs", headers=cookie)).status_code == 200
        # Having worked before is not an authorization.
        async with sessions.begin() as session:
            await revoke_credential(session, identifier)
        assert (await client.get(f"{API}/jobs", headers=bearer(working))).status_code == 401
        assert (await client.get(f"{API}/jobs", headers=cookie)).status_code == 401
        assert (await client.get(f"{API}/jobs", headers=bearer(working))).status_code == 429


async def test_anonymous_health_checks_share_one_query_a_second(
    database_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    queries = 0

    async def count(session: AsyncSession) -> str | None:
        nonlocal queries
        queries += 1
        return await read_schema_revision(session)

    monkeypatch.setattr("taskrail_api.routes.read_schema_revision", count)
    async with running(make_app(database_url)) as client:
        started = time.monotonic()
        answers = await asyncio.gather(*(client.get("/health/ready") for _ in range(50)))
        elapsed = time.monotonic() - started
    assert {answer.status_code for answer in answers} == {200}
    assert 1 <= queries <= 1 + elapsed


async def test_requests_are_limited_per_credential(
    database_url: str, sessions: SessionFactory
) -> None:
    _, busy = await issue_key(sessions)
    _, quiet = await issue_key(sessions)
    async with running(make_app(database_url, rate_limit_per_second=0.5)) as client:
        first = await client.get(f"{API}/jobs", headers=bearer(busy))
        second = await client.get(f"{API}/jobs", headers=bearer(busy))
        assert (first.status_code, second.status_code) == (200, 429)
        assert second.headers["Retry-After"] in ("1", "2")
        assert (await client.get(f"{API}/jobs", headers=bearer(quiet))).status_code == 200


async def test_a_full_queue_refuses_new_work_but_not_replays(
    database_url: str, sessions: SessionFactory
) -> None:
    _, key = await issue_key(sessions)
    async with running(make_app(database_url, max_waiting_jobs=2), key) as client:
        headers = {"Idempotency-Key": "first"}
        original = await client.post(f"{API}/jobs", json=JOB, headers=headers)
        assert original.status_code == 202
        for _ in range(3):
            await submit(sessions)
        # The count is read at most once a second.
        async with asyncio.timeout(10):
            while (refused := await client.post(f"{API}/jobs", json=JOB)).status_code == 202:
                await asyncio.sleep(0.1)
        assert (refused.status_code, refused.json()["code"]) == (429, "queue_full")
        assert "Retry-After" in refused.headers

        stored = await fetch_all(sessions, "SELECT count(*) FROM jobs")
        fresh = await client.post(f"{API}/jobs", json=JOB, headers={"Idempotency-Key": "second"})
        assert fresh.status_code == 429
        replayed = await client.post(f"{API}/jobs", json=JOB, headers=headers)
        assert (replayed.status_code, replayed.json()["id"]) == (202, original.json()["id"])
        # The refused request left neither a job nor its idempotency key.
        assert await fetch_all(sessions, "SELECT count(*) FROM jobs") == stored
        assert await fetch_all(sessions, "SELECT key FROM idempotency_keys") == [("first",)]


async def test_expired_sessions_are_deleted_at_the_next_sign_in(
    anonymous: httpx.AsyncClient, sessions: SessionFactory
) -> None:
    identifier, key = await issue_key(sessions)
    async with sessions.begin() as session:
        await session.execute(
            text(
                "INSERT INTO browser_sessions (id, credential_id, token_hash, created_at,"
                " expires_at) VALUES (:id, :credential, :hash, now() - interval '2 hours',"
                " now() - interval '1 hour')"
            ),
            {"id": uuid4(), "credential": identifier, "hash": "0" * 64},
        )
    await _sign_in(anonymous, key)
    [(created,)] = await fetch_all(sessions, "SELECT created_at FROM browser_sessions")
    assert isinstance(created, datetime)
    assert datetime.now(UTC) - created < timedelta(minutes=5)


@pytest.mark.parametrize("trusted", [False, True])
async def test_forwarded_headers_count_only_from_a_trusted_proxy(
    database_url: str, sessions: SessionFactory, trusted: bool
) -> None:
    _, key = await issue_key(sessions)
    port = free_port()
    origin = "https://taskrail.test"
    async with (
        service(
            "taskrail_api",
            database_url,
            TASKRAIL_API_PORT=str(port),
            TASKRAIL_API_ALLOWED_HOSTS='["127.0.0.1", "taskrail.test"]',
            TASKRAIL_TRUSTED_PROXIES='["127.0.0.1/32"]' if trusted else "[]",
        ) as api,
        httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}", timeout=30) as client,
    ):
        await _ready(client)
        response = await client.post(
            SESSION,
            json={"api_key": key},
            headers={
                "Host": "taskrail.test",
                "Origin": origin,
                "X-Forwarded-Proto": "https",
                "X-Forwarded-For": "203.0.113.9",
            },
        )
        api.send_signal(15)
        _, output = await api.finish()
    if trusted:
        assert response.status_code == 200, response.text
        assert "; Secure" in response.headers["Set-Cookie"]
    else:
        # The connection was not encrypted, whatever the headers say.
        assert response.json()["code"] == "cross_site_request"
    assert ('"client": "203.0.113.9"' in output) is trusted
