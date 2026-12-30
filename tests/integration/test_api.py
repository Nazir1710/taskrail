"""The HTTP API against real PostgreSQL."""

from collections.abc import AsyncIterator
from typing import cast
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import event, text
from sqlalchemy.engine import AdaptedConnection, Connection
from sqlalchemy.ext.asyncio import AsyncEngine

from api_support import admin_client, issue_key, make_app, running
from support import (
    LEASE,
    add_schedule,
    claim,
    complete,
    fetch_all,
    process_schedules,
    submit,
)
from taskrail_core.domain.jobs import Failure, Success
from taskrail_core.domain.tasks import TaskManifest
from taskrail_core.manifest import SUM_V1
from taskrail_core.persistence.completions import complete_attempt
from taskrail_core.persistence.engine import SCHEMA_REVISION, SessionFactory
from taskrail_core.persistence.workers import register_worker

VALID = {"task_name": "demo.echo", "task_version": 1, "input": {"message": "hi"}}


@pytest.fixture
async def client(database_url: str, sessions: SessionFactory) -> AsyncIterator[httpx.AsyncClient]:
    async with admin_client(database_url, sessions) as client:
        yield client


async def test_ready_with_the_expected_schema(client: httpx.AsyncClient) -> None:
    response = await client.get("/health/ready")
    assert (response.status_code, response.json()) == (200, {"status": "ready"})


async def test_not_ready_with_another_schema_revision(
    client: httpx.AsyncClient, sessions: SessionFactory
) -> None:
    async def set_revision(revision: str) -> None:
        async with sessions.begin() as session:
            await session.execute(
                text("UPDATE alembic_version SET version_num = :revision"), {"revision": revision}
            )

    await set_revision("9999")
    try:
        response = await client.get("/health/ready")
    finally:
        await set_revision(SCHEMA_REVISION)
    assert (response.status_code, response.json()["code"]) == (503, "schema_incompatible")


async def test_not_ready_without_migrations(empty_database_url: str) -> None:
    async with running(make_app(empty_database_url)) as client:
        response = await client.get("/health/ready")
    assert (response.status_code, response.json()["code"]) == (503, "schema_incompatible")


async def test_submitted_job_is_durable_and_readable(
    client: httpx.AsyncClient, sessions: SessionFactory
) -> None:
    response = await client.post("/api/v1/jobs", json=VALID)
    assert response.status_code == 202
    body = response.json()
    assert body["state"] == "READY"
    assert body["queue"] == "default"
    assert body["created_at"].endswith("Z")
    assert body["latest_attempt"] is None
    assert "input" not in body
    assert await fetch_all(sessions, "SELECT id::text, input FROM jobs") == [
        (body["id"], VALID["input"])
    ]
    assert response.headers["Location"] == f"/api/v1/jobs/{body['id']}"
    fetched = await client.get(response.headers["Location"])
    assert (fetched.status_code, fetched.json()) == (200, body)


async def test_rejected_submission_stores_nothing(
    client: httpx.AsyncClient, sessions: SessionFactory
) -> None:
    response = await client.post("/api/v1/jobs", json=VALID | {"task_version": 2})
    assert response.status_code == 422
    assert await fetch_all(sessions, "SELECT 1 FROM jobs") == []


async def test_idempotent_replay_and_conflict(
    client: httpx.AsyncClient, sessions: SessionFactory
) -> None:
    headers = {"Idempotency-Key": "order-42"}
    first = await client.post("/api/v1/jobs", json=VALID, headers=headers)
    assert "Idempotency-Replayed" not in first.headers
    [claimed] = await claim(sessions)
    async with sessions.begin() as session:
        await complete_attempt(session, claimed, Success("done"))

    replay = await client.post("/api/v1/jobs", json=VALID, headers=headers)
    assert replay.status_code == 202
    assert replay.headers["Idempotency-Replayed"] == "true"
    assert replay.json()["id"] == first.json()["id"]
    assert replay.json()["state"] == "SUCCEEDED"
    assert replay.json()["latest_attempt"]["outcome"] == "SUCCEEDED"

    conflict = await client.post("/api/v1/jobs", json=VALID | {"queue": "other"}, headers=headers)
    assert (conflict.status_code, conflict.json()["code"]) == (409, "idempotency_conflict")
    assert await fetch_all(sessions, "SELECT count(*) FROM jobs") == [(1,)]


async def test_failed_job_shows_attempt_and_events(
    client: httpx.AsyncClient, sessions: SessionFactory
) -> None:
    job_id = await submit(sessions)
    [claimed] = await claim(sessions)
    async with sessions.begin() as session:
        await complete_attempt(session, claimed, Failure("task_error", "no", retryable=False))

    job = (await client.get(f"/api/v1/jobs/{job_id}")).json()
    assert (job["state"], job["error_code"], job["result"]) == ("DEAD", "task_error", None)
    assert "input" not in job
    assert job["latest_attempt"]["error_detail"] is None

    attempts = (await client.get(f"/api/v1/jobs/{job_id}/attempts")).json()
    assert [item["outcome"] for item in attempts["items"]] == ["FAILED"]
    assert attempts["items"][0]["error_detail"] is None
    assert attempts["next_after"] is None

    url = f"/api/v1/jobs/{job_id}/events"
    first = (await client.get(url, params={"limit": 2})).json()
    assert [item["event_type"] for item in first["items"]] == ["job.submitted", "job.claimed"]
    rest = (await client.get(url, params={"limit": 2, "after": first["next_after"]})).json()
    assert [item["event_type"] for item in rest["items"]] == ["job.dead"]
    assert rest["next_after"] is None


async def test_job_and_attempt_are_read_from_one_snapshot(
    database_url: str, sessions: SessionFactory
) -> None:
    job_id = await submit(sessions)
    _, key = await issue_key(sessions)
    app = make_app(database_url)
    engine: AsyncEngine = app.state.sessions.kw["bind"]
    claim_committed = False

    @event.listens_for(engine.sync_engine, "after_cursor_execute")
    def claim_after_job_read(
        connection: Connection, _cursor: object, statement: str, *_: object
    ) -> None:
        nonlocal claim_committed
        if not claim_committed and statement.lstrip().startswith("SELECT jobs."):
            # Commit on a second connection after PostgreSQL has executed the job query.
            driver_adapter = cast(AdaptedConnection, connection.connection.dbapi_connection)
            driver_adapter.run_async(lambda _raw: claim(sessions))
            claim_committed = True

    async with running(app, key) as client:
        response = await client.get(f"/api/v1/jobs/{job_id}")
        assert response.status_code == 200
        assert claim_committed
        read = response.json()
        assert (read["state"], read["attempt_count"], read["latest_attempt"]) == ("READY", 0, None)
        next_read = (await client.get(f"/api/v1/jobs/{job_id}")).json()
        assert (next_read["state"], next_read["latest_attempt"]["attempt_no"]) == ("RUNNING", 1)


@pytest.mark.parametrize("suffix", ["", "/attempts", "/events"])
async def test_unknown_job_is_404(client: httpx.AsyncClient, suffix: str) -> None:
    response = await client.get(f"/api/v1/jobs/{uuid4()}{suffix}")
    assert (response.status_code, response.json()["code"]) == (404, "job_not_found")
    assert (await client.get(f"/api/v1/jobs/not-a-uuid{suffix}")).status_code == 422


async def test_keyset_pages_cover_every_job_once_despite_equal_timestamps(
    client: httpx.AsyncClient, sessions: SessionFactory
) -> None:
    for _ in range(5):
        await submit(sessions)
    async with sessions.begin() as session:
        await session.execute(text("UPDATE jobs SET created_at = now()"))
    seen: list[str] = []
    cursor: str | None = None
    for _ in range(3):
        params = {"limit": "2"} | ({"cursor": cursor} if cursor else {})
        page = (await client.get("/api/v1/jobs", params=params)).json()
        seen += [item["id"] for item in page["items"]]
        assert "input" not in page["items"][0]
        cursor = page["next_cursor"]
    assert cursor is None
    assert len(seen) == 5
    assert set(seen) == {row[0] for row in await fetch_all(sessions, "SELECT id::text FROM jobs")}


async def test_list_filters(client: httpx.AsyncClient, sessions: SessionFactory) -> None:
    running = await submit(sessions)
    await claim(sessions)
    total = await submit(sessions, SUM_V1, {"a": 1, "b": 2}, queue="math")

    async def listed(**params: str) -> list[str]:
        response = await client.get("/api/v1/jobs", params=params)
        assert response.status_code == 200, response.text
        return [item["id"] for item in response.json()["items"]]

    assert await listed() == [str(total), str(running)]
    assert await listed(state="RUNNING") == [str(running)]
    assert await listed(queue="math") == [str(total)]
    assert await listed(task_name="demo.echo") == [str(running)]
    assert await listed(state="DEAD") == []
    for params in ({"state": "PAUSED"}, {"limit": "0"}, {"limit": "101"}):
        assert (await client.get("/api/v1/jobs", params=params)).status_code == 422
    bad_cursor = await client.get("/api/v1/jobs", params={"cursor": "zzz"})
    assert (bad_cursor.status_code, bad_cursor.json()["code"]) == (400, "invalid_cursor")


async def test_workers_are_listed_with_capabilities_and_usage(
    client: httpx.AsyncClient, sessions: SessionFactory
) -> None:
    older, newer = uuid4(), uuid4()
    for worker_id in (older, newer):
        async with sessions.begin() as session:
            await register_worker(
                session,
                worker_id=worker_id,
                label="host-1",
                queues=["default"],
                tasks=[SUM_V1],
                slots=4,
                liveness_timeout=LEASE,
            )
    await submit(sessions)
    await claim(sessions, worker_id=newer)

    first = (await client.get("/api/v1/workers", params={"limit": 1})).json()
    [item] = first["items"]
    assert item.pop("started_at") == item.pop("last_heartbeat_at")
    assert item == {
        "id": str(newer),
        "label": "host-1",
        "state": "ALIVE",
        "queues": ["default"],
        "tasks": [{"name": "demo.sum", "version": 1}],
        "slots": 4,
        "active_jobs": 1,
        "shutdown_at": None,
    }
    parameters = {"limit": 1, "cursor": first["next_cursor"]}
    second = (await client.get("/api/v1/workers", params=parameters)).json()
    assert [worker["id"] for worker in second["items"]] == [str(older)]
    assert second["next_cursor"] is None


# --- retries, delays, cancellation and dead letters ---------------------------------------


async def test_execution_options_are_stored_and_returned(
    client: httpx.AsyncClient, sessions: SessionFactory
) -> None:
    options = {
        "priority": 10,
        "max_attempts": 2,
        "timeout_seconds": 5.0,
        "retry_initial_delay_seconds": 0.5,
        "retry_max_delay_seconds": 30.0,
    }
    headers = {"Idempotency-Key": "delayed"}
    body = VALID | options | {"run_at": "2100-01-01T02:00:00+02:00"}
    job = (await client.post("/api/v1/jobs", json=body, headers=headers)).json()
    assert {name: job[name] for name in options} == options
    assert job["available_at"] == "2100-01-01T00:00:00Z"
    assert await claim(sessions) == []

    # The same moment in another notation is the same request; another moment is not.
    same = body | {"run_at": "2100-01-01T00:00:00Z"}
    replay = await client.post("/api/v1/jobs", json=same, headers=headers)
    assert replay.json()["id"] == job["id"]
    other = body | {"run_at": "2100-01-01T00:00:01Z"}
    conflict = await client.post("/api/v1/jobs", json=other, headers=headers)
    assert conflict.status_code == 409


async def test_cancel_through_the_api(client: httpx.AsyncClient, sessions: SessionFactory) -> None:
    running = await submit(sessions)
    [claimed] = await claim(sessions)
    queued = await submit(sessions)
    for job_id, state in ((queued, "CANCELLED"), (running, "RUNNING")):
        for _ in range(2):
            response = await client.post(f"/api/v1/jobs/{job_id}/cancel")
            assert response.status_code == 202
            assert response.json()["state"] == state
            assert response.json()["cancel_requested_at"].endswith("Z")
            assert "input" not in response.json()
    await complete(sessions, claimed, Success("too late"))
    job = (await client.get(f"/api/v1/jobs/{running}")).json()
    assert (job["state"], job["result"]) == ("CANCELLED", None)
    assert job["latest_attempt"]["outcome"] == "SUCCEEDED"

    missing = await client.post(f"/api/v1/jobs/{uuid4()}/cancel")
    assert (missing.status_code, missing.json()["code"]) == (404, "job_not_found")


async def test_dead_letter_inspection_and_redrive(
    client: httpx.AsyncClient, sessions: SessionFactory
) -> None:
    ids = []
    for code in ("handler_error", "task_error"):
        ids.append(str(await submit(sessions, task_input={"message": "hunter2"})))
        [claimed] = await claim(sessions)
        await complete(sessions, claimed, Failure(code, "hunter2", retryable=False))

    first = (await client.get("/api/v1/dead-letters", params={"limit": 1})).json()
    rest = await client.get("/api/v1/dead-letters", params={"cursor": first["next_cursor"]})
    items = first["items"] + rest.json()["items"]
    assert [item["id"] for item in items] == ids[::-1]
    assert all("input" not in item for item in items)
    # The message of a TaskError is never shown, not even one stored by an old worker.
    assert items[0]["latest_attempt"]["error_detail"] is None
    filtered = await client.get("/api/v1/dead-letters", params={"error_code": "handler_error"})
    assert [item["id"] for item in filtered.json()["items"]] == ids[:1]

    headers = {"Idempotency-Key": "again"}
    responses = [
        await client.post(f"/api/v1/jobs/{ids[0]}/redrive", headers=headers) for _ in range(2)
    ]
    assert [response.status_code for response in responses] == [202, 202]
    assert "Idempotency-Replayed" not in responses[0].headers
    assert responses[1].headers["Idempotency-Replayed"] == "true"
    redriven = responses[0].json()
    assert responses[1].json() == redriven
    assert (redriven["state"], redriven["original_job_id"]) == ("READY", ids[0])
    assert responses[0].headers["Location"] == f"/api/v1/jobs/{redriven['id']}"
    descendants = await client.get("/api/v1/jobs", params={"original_job_id": ids[0]})
    assert [item["id"] for item in descendants.json()["items"]] == [redriven["id"]]

    for path, code in (
        (f"{ids[0]}/cancel", "job_state_conflict"),
        (f"{redriven['id']}/redrive", "job_state_conflict"),
        (f"{ids[1]}/redrive", "idempotency_conflict"),
    ):
        refused = await client.post(f"/api/v1/jobs/{path}", headers=headers)
        assert (refused.status_code, refused.json()["code"]) == (409, code)


async def test_job_of_a_retired_task_cannot_be_redriven(
    database_url: str, sessions: SessionFactory
) -> None:
    job_id = await submit(sessions)
    [claimed] = await claim(sessions)
    await complete(sessions, claimed, Failure("x", "x", retryable=False))
    async with admin_client(database_url, sessions, TaskManifest([])) as client:
        response = await client.post(f"/api/v1/jobs/{job_id}/redrive")
    assert (response.status_code, response.json()["code"]) == (422, "unknown_task")


async def test_existing_redrive_can_be_replayed_after_task_retirement(
    client: httpx.AsyncClient, database_url: str, sessions: SessionFactory
) -> None:
    job_id = await submit(sessions)
    [claimed] = await claim(sessions)
    await complete(sessions, claimed, Failure("x", "x", retryable=False))
    path = f"/api/v1/jobs/{job_id}/redrive"
    headers = {"Idempotency-Key": "already-redriven"}
    original_response = await client.post(path, headers=headers)
    assert original_response.status_code == 202
    # Idempotency keys belong to the credential, so the same one has to ask again.
    headers["Authorization"] = client.headers["Authorization"]
    async with running(make_app(database_url, TaskManifest([]))) as after_retirement:
        response = await after_retirement.post(path, headers=headers)
    assert response.status_code == 202
    assert response.headers["Idempotency-Replayed"] == "true"
    assert response.json()["id"] == original_response.json()["id"]
    assert await fetch_all(sessions, "SELECT count(*) FROM jobs") == [(2,)]


# --- schedules ----------------------------------------------------------------------------

SCHEDULE = VALID | {"cron_expression": "0 0 * * *"}


async def test_retired_task_schedule_can_still_be_disabled(
    database_url: str, sessions: SessionFactory
) -> None:
    schedule_id = await add_schedule(sessions, days_overdue=1)
    async with admin_client(database_url, sessions, TaskManifest([])) as client:
        response = await client.patch(f"/api/v1/schedules/{schedule_id}", json={"enabled": False})
    assert response.status_code == 200
    assert await fetch_all(sessions, "SELECT enabled, next_due_at FROM schedules") == [
        (False, None)
    ]
    assert await process_schedules(sessions) == []


async def test_schedule_life_cycle(client: httpx.AsyncClient, sessions: SessionFactory) -> None:
    headers = {"Idempotency-Key": "nightly"}
    created = await client.post("/api/v1/schedules", json=SCHEDULE, headers=headers)
    assert created.status_code == 201, created.text
    schedule = created.json()
    path = created.headers["Location"]
    assert path == f"/api/v1/schedules/{schedule['id']}"
    assert schedule["next_due_at"].endswith("T00:00:00Z")
    assert schedule["misfire_grace_seconds"] == 300
    assert "input" not in schedule
    assert (await client.get(path)).json() == schedule
    replay = await client.post("/api/v1/schedules", json=SCHEDULE, headers=headers)
    assert (replay.json(), replay.headers["Idempotency-Replayed"]) == (schedule, "true")

    changed = await client.patch(path, json={"priority": 9, "input": {"message": "new"}})
    assert changed.status_code == 200, changed.text
    expected = schedule | {"priority": 9, "updated_at": changed.json()["updated_at"]}
    assert changed.json() == expected
    assert await fetch_all(sessions, "SELECT input FROM schedules") == [({"message": "new"},)]

    disabled = await client.patch(path, json={"enabled": False})
    assert (disabled.json()["enabled"], disabled.json()["next_due_at"]) == (False, None)
    listed = await client.get("/api/v1/schedules", params={"enabled": "true"})
    assert listed.json() == {"items": [], "next_cursor": None}
    enabled = await client.patch(path, json={"enabled": True, "cron_expression": "0 0 1 1 *"})
    assert enabled.json()["next_due_at"].endswith("-01-01T00:00:00Z")


@pytest.mark.parametrize(
    ("change", "code"),
    [
        ({"retry_initial_delay_seconds": 301}, "validation_error"),
        ({"input": {"message": 5}}, "invalid_task_input"),
    ],
)
async def test_update_is_validated_against_the_stored_schedule(
    client: httpx.AsyncClient, change: dict[str, object], code: str
) -> None:
    created = await client.post("/api/v1/schedules", json=SCHEDULE)
    path = created.headers["Location"]
    response = await client.patch(path, json=change)
    assert (response.status_code, response.json()["code"]) == (422, code)
    assert (await client.get(path)).json() == created.json()


async def test_schedules_and_occurrences_are_paged(
    client: httpx.AsyncClient, sessions: SessionFactory
) -> None:
    schedule_id = str(await add_schedule(sessions, days_overdue=2))
    while await process_schedules(sessions):
        pass
    newer = str(await add_schedule(sessions))
    first = (await client.get("/api/v1/schedules", params={"limit": 1})).json()
    rest = await client.get("/api/v1/schedules", params={"cursor": first["next_cursor"]})
    assert [item["id"] for item in first["items"] + rest.json()["items"]] == [newer, schedule_id]

    path = f"/api/v1/schedules/{schedule_id}/occurrences"
    first = (await client.get(path, params={"limit": 2})).json()
    rest = (await client.get(path, params={"cursor": first["next_cursor"]})).json()
    items = first["items"] + rest["items"]
    assert rest["next_cursor"] is None
    assert [item["scheduled_for"] for item in items] == sorted(
        (item["scheduled_for"] for item in items), reverse=True
    )
    assert {item["job_id"] for item in items} == {
        row[0] for row in await fetch_all(sessions, "SELECT id::text FROM jobs")
    }
    assert len(items) == 3


async def test_unknown_schedule_is_404(client: httpx.AsyncClient) -> None:
    path = f"/api/v1/schedules/{uuid4()}"
    for response in (
        await client.get(path),
        await client.get(f"{path}/occurrences"),
        await client.patch(path, json={"enabled": False}),
    ):
        assert (response.status_code, response.json()["code"]) == (404, "schedule_not_found")
