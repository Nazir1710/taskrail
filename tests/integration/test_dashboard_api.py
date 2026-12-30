"""What the dashboard reads: totals, registered tasks, change hints and the cross-site guard."""

import asyncio
import json
import signal
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import text

from api_support import admin_client, bearer, issue_key
from support import add_schedule, claim, complete, fetch_all, free_port, service, submit
from taskrail_core.domain.jobs import Failure, Success
from taskrail_core.domain.tasks import TaskRef
from taskrail_core.manifest import ECHO_V1, MANIFEST, SUM_V2
from taskrail_core.persistence.engine import SessionFactory
from taskrail_core.persistence.workers import register_worker
from workflow_support import publish, reconcile, start, total


@pytest.fixture
async def client(database_url: str, sessions: SessionFactory) -> AsyncIterator[httpx.AsyncClient]:
    async with admin_client(database_url, sessions) as client:
        yield client


async def test_overview_counts_the_current_state(
    client: httpx.AsyncClient, sessions: SessionFactory
) -> None:
    alive, lost, stopped = uuid4(), uuid4(), uuid4()
    async with sessions.begin() as session:
        for worker_id in (alive, lost, stopped):
            await register_worker(
                session,
                worker_id=worker_id,
                label="worker",
                queues=["default"],
                tasks=[ECHO_V1],
                slots=4,
                liveness_timeout=timedelta(minutes=5),
            )
        await session.execute(
            text(
                "UPDATE workers SET last_heartbeat_at = now() - interval '1 hour'"
                " WHERE incarnation_id = :id"
            ),
            {"id": lost},
        )
        await session.execute(
            text("UPDATE workers SET shutdown_at = now() WHERE incarnation_id = :id"),
            {"id": stopped},
        )

    await submit(sessions)
    assert len(await claim(sessions, worker_id=alive)) == 1
    await submit(sessions)  # due, and the live worker can run it
    await submit(sessions, run_at=datetime.now(UTC) + timedelta(hours=1))
    # Due, but nobody can run them: a queue without workers, and a task without a handler.
    await submit(sessions, queue="reports")
    await submit(sessions, SUM_V2, {"values": [1]})
    schedule_id = await add_schedule(sessions)
    await publish(sessions, [total("first"), total("second", ["first"])])
    await start(sessions)

    body = (await client.get("/api/v1/overview")).json()

    assert {state: count for state, count in body["jobs"].items() if count} == {
        "READY": 5,
        "RUNNING": 1,
        "BLOCKED": 1,
    }
    assert body["workflow_runs"]["RUNNING"] == 1
    default, reports = body["queues"]
    assert (default["queue"], default["running"], default["due"], default["waiting"]) == (
        "default",
        1,
        3,
        1,
    )
    assert (default["blocked"], default["live_workers"]) == (1, 1)
    assert (reports["queue"], reports["due"], reports["live_workers"]) == ("reports", 1, 0)
    assert sorted(
        (item["queue"], item["task_name"], item["task_version"], item["due_jobs"])
        for item in body["unserved"]
    ) == [("default", "demo.sum", 2, 2), ("reports", "demo.echo", 1, 1)]
    assert body["workers"] == {
        "alive": 1,
        "lost": 1,
        "stopped": 1,
        "slots": 4,
        "active_jobs": 1,
    }
    [(identifier, due)] = await fetch_all(sessions, "SELECT id, next_due_at FROM schedules")
    assert identifier == schedule_id
    assert isinstance(due, datetime)
    assert body["schedules"]["enabled"] == 1
    assert datetime.fromisoformat(body["schedules"]["next_due_at"]) == due


async def test_tasks_are_the_manifest_with_their_input_schemas(client: httpx.AsyncClient) -> None:
    items = (await client.get("/api/v1/tasks")).json()["items"]

    assert {TaskRef(item["name"], item["version"]) for item in items} == {
        spec.ref for spec in MANIFEST
    }
    echo = next(item for item in items if item["name"] == "demo.echo")
    assert echo["input_schema"]["required"] == ["message"]


@pytest.mark.parametrize(
    ("provenance", "status"),
    [
        ({"Sec-Fetch-Site": "cross-site"}, 403),
        ({"Sec-Fetch-Site": "same-site"}, 403),
        ({"Sec-Fetch-Site": "same-origin"}, 202),
        ({"Sec-Fetch-Site": "none"}, 202),
        ({"Sec-Fetch-Site": "unknown"}, 403),
        ({"Origin": "null"}, 403),
        ({"Origin": "http://example.test"}, 403),
        ({"Origin": "http://localhost:5173"}, 403),
        ({"Origin": "http://localhost:5173", "Host": "localhost:5173"}, 202),
        ({"Origin": "http://localhost"}, 202),
        ({}, 202),
    ],
)
async def test_only_requests_of_the_same_origin_change_anything(
    client: httpx.AsyncClient,
    sessions: SessionFactory,
    provenance: dict[str, str],
    status: int,
) -> None:
    job_id = await submit(sessions)

    response = await client.post(f"/api/v1/jobs/{job_id}/cancel", headers=provenance)

    assert response.status_code == status
    [(state,)] = await fetch_all(sessions, "SELECT state FROM jobs")
    assert state == ("CANCELLED" if status == 202 else "READY")


@pytest.mark.parametrize("route", ["jobs/{id}/redrive", "workflow-runs/{id}/rerun"])
async def test_other_write_routes_enforce_the_origin_policy(
    client: httpx.AsyncClient, route: str
) -> None:
    response = await client.post(
        "/api/v1/" + route.format(id=uuid4()), headers={"Origin": "http://example.test"}
    )
    assert response.status_code == 403
    assert response.json()["code"] == "cross_site_request"
    assert "Access-Control-Allow-Origin" not in response.headers


async def _next_event(lines: AsyncIterator[str]) -> tuple[str, object]:
    name = ""
    async for line in lines:
        if line.startswith("event: "):
            name = line.removeprefix("event: ")
        elif line.startswith("data: "):
            return name, json.loads(line.removeprefix("data: "))
    raise AssertionError("the stream ended")


async def test_event_stream_hints_at_changes_within_its_limit_and_ends_on_shutdown(
    database_url: str, sessions: SessionFactory
) -> None:
    _, key = await issue_key(sessions)
    port = free_port()
    stream = "/api/v1/events/stream"

    async with (
        service(
            "taskrail_api",
            database_url,
            TASKRAIL_API_PORT=str(port),
            TASKRAIL_SSE_MAX_STREAMS="1",
            TASKRAIL_SSE_POLL_SECONDS="0.1",
        ) as api,
        httpx.AsyncClient(
            base_url=f"http://127.0.0.1:{port}", headers=bearer(key), timeout=30
        ) as client,
    ):
        async with asyncio.timeout(20):
            while True:
                try:
                    (await client.get("/health/ready")).raise_for_status()
                    break
                except httpx.TransportError:
                    await asyncio.sleep(0.05)

        async with client.stream("GET", stream) as response:
            lines = response.aiter_lines()
            assert response.headers["content-type"].startswith("text/event-stream")
            assert await _next_event(lines) == ("ready", {})

            refused = await client.get(stream)
            assert (refused.status_code, refused.json()["code"]) == (503, "too_many_streams")

            submitted = await client.post(
                "/api/v1/jobs",
                json={"task_name": "demo.echo", "task_version": 1, "input": {"message": "x"}},
            )
            assert submitted.status_code == 202
            # PostgreSQL may report the counters of an idle connection seconds later.
            async with asyncio.timeout(30):
                name, data = await _next_event(lines)
                while name == "ping":
                    name, data = await _next_event(lines)
            assert name == "invalidate"
            assert isinstance(data, dict)
            assert "jobs" in data["topics"]

        # Closing gave the place back.
        async with asyncio.timeout(10):
            while True:
                async with client.stream("GET", stream) as response:
                    if response.status_code == 200:
                        lines = response.aiter_lines()
                        await _next_event(lines)
                        api.send_signal(signal.SIGTERM)
                        # The open stream ends instead of delaying the shutdown.
                        assert [line async for line in lines if line.startswith("event")] == []
                        break
                await asyncio.sleep(0.05)

        code, output = await asyncio.wait_for(api.finish(), timeout=10)
    # Uvicorn finishes its shutdown and then ends by the signal that asked for it.
    assert code == -signal.SIGTERM, output
    assert "Application shutdown complete" in output


async def test_statistics_describe_what_finished_and_admit_what_is_unknown(
    client: httpx.AsyncClient, sessions: SessionFactory
) -> None:
    empty = (await client.get("/api/v1/statistics")).json()
    assert len(empty["buckets"]) == 30
    unknown = {"samples": 0, "p50": None, "p95": None}
    assert (empty["execution"], empty["waiting"], empty["workflow_duration"]) == (unknown,) * 3

    for _ in range(3):
        await submit(sessions)
    done, failed, lost = await claim(sessions, limit=3)
    async with sessions.begin() as session:
        await session.execute(
            text(
                "UPDATE job_attempts SET claimed_at = now() - interval '4 seconds'"
                " WHERE finished_at IS NULL"
            )
        )
    await complete(sessions, done, Success({"message": "hi"}))
    await complete(sessions, failed, Failure("task_error", "x", retryable=False))
    assert lost.attempt_no == 1  # still running, so in no figure below
    await start(sessions, [total("only")])
    while claimed := await claim(sessions, tasks=frozenset({SUM_V2})):
        await complete(sessions, claimed[0], Success({"total": 1, "count": 1}))
    await reconcile(sessions)

    body = (await client.get("/api/v1/statistics", params={"window": "1h"})).json()
    newest = body["buckets"][-1]
    previous = body["buckets"][-2]
    assert [newest[name] + previous[name] for name in ("succeeded", "dead", "cancelled")] == [
        2,
        1,
        0,
    ]
    assert body["attempts"] == {"SUCCEEDED": 2, "FAILED": 1, "EXPIRED": 0, "CANCELLED": 0}
    assert body["execution"]["samples"] == 3
    assert 3.5 < body["execution"]["p95"] < 10
    assert body["waiting"]["samples"] == 3
    assert body["workflow_runs"] == {"SUCCEEDED": 1, "FAILED": 0, "CANCELLED": 0}
    assert body["workflow_duration"]["samples"] == 1
    assert (await client.get("/api/v1/statistics?window=1y")).status_code == 422
