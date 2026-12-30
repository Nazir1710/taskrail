"""HTTP behaviour that must hold without a database."""

import base64
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI
from hypothesis import given
from hypothesis import strategies as st
from pydantic import SecretStr

from api_support import FixedIdentity, make_app
from taskrail_api.errors import ApiError
from taskrail_api.pagination import decode_cursor, encode_cursor
from taskrail_api.settings import ApiSettings
from taskrail_core.logs import JsonFormatter

# Port 1 refuses connections immediately, which is what an unreachable database looks like.
UNREACHABLE = "postgresql+psycopg://user:hunter2@127.0.0.1:1/none"
VALID = {"task_name": "demo.echo", "task_version": 1, "input": {"message": "hi"}}


@pytest.fixture
def app() -> FastAPI:
    app = make_app(UNREACHABLE, max_input_bytes=200, max_request_bytes=1000)
    app.state.authenticator = FixedIdentity()
    return app


@pytest.fixture
async def client(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as client:
        yield client


def assert_error(response: httpx.Response, status: int, code: str) -> dict[str, object]:
    assert response.status_code == status, response.text
    body: dict[str, object] = response.json()
    assert body["code"] == code
    assert body["request_id"] == response.headers["X-Request-ID"]
    assert set(body) <= {"code", "message", "request_id", "details"}
    return body


def test_default_bind_address_is_loopback() -> None:
    assert ApiSettings(database_url=SecretStr(UNREACHABLE)).api_host == "127.0.0.1"


async def test_live_does_not_need_the_database(client: httpx.AsyncClient) -> None:
    response = await client.get("/health/live")
    assert (response.status_code, response.json()) == (200, {"status": "alive"})


async def test_unreachable_database_is_503_without_leaking_details(
    client: httpx.AsyncClient,
) -> None:
    assert_error(await client.get("/health/ready"), 503, "storage_unavailable")
    for response in (
        await client.post("/api/v1/jobs", json=VALID),
        await client.get("/api/v1/jobs"),
        await client.get(f"/api/v1/jobs/{uuid4()}"),
    ):
        assert_error(response, 503, "storage_unavailable")
        assert "hunter2" not in response.text
        assert "127.0.0.1" not in response.text


@pytest.mark.parametrize(
    ("change", "code"),
    [
        ({"task_name": "demo.unknown"}, "unknown_task"),
        ({"task_version": 99}, "unknown_task"),
        ({"task_name": "os; rm -rf"}, "validation_error"),
        ({"task_version": "1"}, "validation_error"),
        ({"task_version": True}, "validation_error"),
        ({"queue": "Not Valid"}, "validation_error"),
        ({"priority": 101}, "validation_error"),
        ({"priority": 1.5}, "validation_error"),
        ({"run_at": "2030-01-01T00:00:00"}, "validation_error"),
        ({"run_at": "0001-01-01T00:00:00+14:00"}, "validation_error"),
        ({"max_attempts": 0}, "validation_error"),
        ({"timeout_seconds": 0.5}, "validation_error"),
        ({"timeout_seconds": 1e9}, "validation_error"),
        ({"retry_initial_delay_seconds": 301}, "validation_error"),
        ({"input": {"message": 5}}, "invalid_task_input"),
        ({"input": None}, "invalid_task_input"),
        ({"input": {"message": "a\x00b"}}, "invalid_task_input"),
        ({"input": {"message": "x" * 300}}, "invalid_task_input"),
    ],
)
async def test_invalid_submissions_are_rejected_before_storage(
    client: httpx.AsyncClient, change: dict[str, object], code: str
) -> None:
    assert_error(await client.post("/api/v1/jobs", json=VALID | change), 422, code)


@pytest.mark.parametrize(
    ("body", "code", "location"),
    [
        (VALID | {"private-marker": "private-value"}, "validation_error", ["body"]),
        (
            VALID | {"input": {"message": "hi", "private-marker": "private-value"}},
            "invalid_task_input",
            ["input"],
        ),
    ],
)
async def test_validation_errors_do_not_echo_unknown_fields(
    client: httpx.AsyncClient, body: dict[str, object], code: str, location: list[str]
) -> None:
    response = await client.post("/api/v1/jobs", json=body)
    detail = assert_error(response, 422, code)
    assert "private-marker" not in response.text
    assert "private-value" not in response.text
    assert detail["details"] == [
        {"loc": location, "message": "Extra inputs are not permitted", "type": "extra_forbidden"}
    ]


SCHEDULE = VALID | {"cron_expression": "0 9 * * *"}


@pytest.mark.parametrize(
    ("change", "code"),
    [
        ({"cron_expression": "private-marker * * *"}, "validation_error"),
        ({"cron_expression": "0 0 31 2 *"}, "validation_error"),
        ({"timezone": "Europe/Berlin"}, "validation_error"),
        ({"run_at": "2030-01-01T00:00:00Z"}, "validation_error"),
        ({"misfire_grace_seconds": -1}, "validation_error"),
        ({"enabled": "yes"}, "validation_error"),
        ({"task_version": 99}, "unknown_task"),
        ({"input": {}}, "invalid_task_input"),
    ],
)
async def test_invalid_schedules_are_rejected_before_storage(
    client: httpx.AsyncClient, change: dict[str, object], code: str
) -> None:
    response = await client.post("/api/v1/schedules", json=SCHEDULE | change)
    assert_error(response, 422, code)
    assert "private-marker" not in response.text


NODE = {"id": "a", "task_name": "demo.echo", "task_version": 1, "input": {"message": "hi"}}


@pytest.mark.parametrize(
    ("nodes", "code"),
    [
        ([], "invalid_workflow"),
        ([NODE, NODE], "invalid_workflow"),
        ([NODE | {"depends_on": ["a"]}], "invalid_workflow"),
        ([NODE | {"task_version": 99}], "invalid_workflow"),
        ([NODE | {"input": {"message": {"$private": 1}}}], "invalid_workflow"),
        ([NODE | {"id": f"n{index}"} for index in range(4)], "invalid_workflow"),
        ([NODE | {"id": "not valid"}], "validation_error"),
        ([NODE | {"private-field": 1}], "validation_error"),
        ([NODE | {"max_attempts": 0}], "validation_error"),
    ],
)
async def test_invalid_workflows_are_rejected_before_storage(
    nodes: list[dict[str, object]], code: str
) -> None:
    app = make_app(UNREACHABLE, workflow_max_nodes=3)
    app.state.authenticator = FixedIdentity()
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app), base_url="http://localhost"
    ) as client:
        response = await client.post(
            "/api/v1/workflow-definitions", json={"name": "test", "version": 1, "nodes": nodes}
        )
    assert_error(response, 422, code)
    assert "private" not in response.text


@pytest.mark.parametrize("body", [{}, {"queue": None}, {"task_name": "demo.sum"}])
async def test_invalid_schedule_updates_are_rejected_before_storage(
    client: httpx.AsyncClient, body: dict[str, object]
) -> None:
    response = await client.patch(f"/api/v1/schedules/{uuid4()}", json=body)
    assert_error(response, 422, "validation_error")


@pytest.mark.parametrize(
    "content",
    [
        b"{not json",
        b"",
        b'{"task_name":"demo.echo","task_version":1,"input":{"message":"\\ud800"}}',
        b'{"task_name":"demo.echo","task_version":1,"input":NaN}',
        b"[" * 900,
        b"\xff\xfe",
    ],
    ids=["syntax", "empty", "surrogate", "nan", "deep", "not-utf8"],
)
async def test_hostile_bodies_are_client_errors(client: httpx.AsyncClient, content: bytes) -> None:
    response = await client.post(
        "/api/v1/jobs", content=content, headers={"Content-Type": "application/json"}
    )
    assert response.status_code in (400, 422), response.text
    assert response.json()["request_id"] == response.headers["X-Request-ID"]


async def test_malformed_json_is_400(client: httpx.AsyncClient) -> None:
    response = await client.post(
        "/api/v1/jobs", content=b"{", headers={"Content-Type": "application/json"}
    )
    assert_error(response, 400, "malformed_json")


async def test_body_limit_applies_with_and_without_content_length(
    client: httpx.AsyncClient,
) -> None:
    async def stream() -> AsyncIterator[bytes]:
        for _ in range(20):
            yield b" " * 100

    headers = {"Content-Type": "application/json"}
    declared = await client.post("/api/v1/jobs", content=b" " * 2000, headers=headers)
    chunked = await client.post("/api/v1/jobs", content=stream(), headers=headers)
    for response in (declared, chunked):
        assert_error(response, 413, "content_too_large")


async def test_browser_simple_request_cannot_submit(client: httpx.AsyncClient) -> None:
    """text/plain needs no CORS preflight, so accepting it would allow cross-site submission."""
    response = await client.post(
        "/api/v1/jobs",
        content=b'{"task_name":"demo.echo","task_version":1,"input":{"message":"hi"}}',
        headers={"Content-Type": "text/plain"},
    )
    assert_error(response, 422, "validation_error")


async def test_unexpected_host_header_is_refused(client: httpx.AsyncClient) -> None:
    response = await client.get("/health/live", headers={"Host": "evil.example"})
    assert response.status_code == 400


async def test_client_request_id_is_not_trusted(client: httpx.AsyncClient) -> None:
    response = await client.get("/health/live", headers={"X-Request-ID": "forged"})
    assert response.headers["X-Request-ID"] != "forged"


async def test_unknown_route_and_method_use_the_envelope(client: httpx.AsyncClient) -> None:
    assert_error(await client.get("/nope"), 404, "not_found")
    assert_error(await client.delete("/api/v1/jobs"), 405, "method_not_allowed")


async def test_unexpected_error_is_an_opaque_500(
    app: FastAPI, caplog: pytest.LogCaptureFixture
) -> None:
    @app.get("/boom")
    async def boom() -> None:
        raise RuntimeError("hunter2")

    # A propagated exception would be logged by the HTTP server.
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app), base_url="http://localhost"
    ) as client:
        response = await client.get("/boom")
    assert_error(response, 500, "internal_error")
    assert "hunter2" not in response.text
    lines = "\n".join(JsonFormatter().format(record) for record in caplog.records)
    assert "hunter2" not in lines
    assert "RuntimeError" in lines


@pytest.mark.parametrize("key", ["", "has space", "x" * 256, "é".encode("latin-1")])
async def test_malformed_idempotency_keys_are_rejected(
    client: httpx.AsyncClient, key: str | bytes
) -> None:
    raw = key if isinstance(key, bytes) else key.encode()
    response = await client.post("/api/v1/jobs", json=VALID, headers=[(b"Idempotency-Key", raw)])
    assert_error(response, 422, "validation_error")


@given(st.datetimes(timezones=st.just(UTC)), st.uuids())
def test_cursor_round_trip(created_at: datetime, job_id: object) -> None:
    from uuid import UUID

    assert isinstance(job_id, UUID)
    assert decode_cursor(encode_cursor(created_at, job_id)) == (created_at, job_id)


@pytest.mark.parametrize(
    "cursor",
    [
        "",
        "!!!",
        "é",
        base64.urlsafe_b64encode(b"2026-01-01T00:00:00|" + str(uuid4()).encode()).decode(),
        base64.urlsafe_b64encode(b"2026-01-01T00:00:00+00:00").decode(),
        base64.urlsafe_b64encode(b"2026-01-01T00:00:00+00:00|nope").decode(),
    ],
)
def test_bad_cursors_are_client_errors(cursor: str) -> None:
    with pytest.raises(ApiError) as caught:
        decode_cursor(cursor)
    assert caught.value.status == 400
