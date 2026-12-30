"""The workflow routes against real PostgreSQL."""

from collections.abc import AsyncIterator
from uuid import uuid4

import httpx
import pytest
from pydantic import JsonValue

from api_support import admin_client, make_app, running
from support import claim, complete, fetch_all, submit
from taskrail_core.domain.jobs import Failure
from taskrail_core.domain.tasks import TaskManifest
from taskrail_core.persistence.engine import SessionFactory
from workflow_support import claim_nodes, output, reconcile, run_input, succeed

DEFINITIONS = "/api/v1/workflow-definitions"
RUNS = "/api/v1/workflow-runs"


def body(name: str = "test.workflow", version: int = 1) -> dict[str, JsonValue]:
    """Two nodes: ``second`` adds a private constant to the total of ``first``."""
    return {
        "name": name,
        "version": version,
        "nodes": [
            {
                "id": "second",
                "task_name": "demo.sum",
                "task_version": 2,
                "depends_on": ["first"],
                "input": {"values": [output("first", "total"), 987654]},
                "max_attempts": 1,
            },
            {
                "id": "first",
                "task_name": "demo.sum",
                "task_version": 2,
                "input": {"values": run_input("values")},
            },
        ],
    }


RUN: dict[str, JsonValue] = {
    "workflow_name": "test.workflow",
    "workflow_version": 1,
    "input": {"values": [123456, 1]},
}


@pytest.fixture
async def client(database_url: str, sessions: SessionFactory) -> AsyncIterator[httpx.AsyncClient]:
    # ``sessions`` empties the database before the test.
    async with admin_client(database_url, sessions) as client:
        yield client


async def test_publish_and_read_a_definition(client: httpx.AsyncClient) -> None:
    created = await client.post(DEFINITIONS, json=body())
    assert created.status_code == 201
    definition = created.json()
    assert created.headers["Location"] == f"{DEFINITIONS}/{definition['id']}"
    assert (definition["name"], definition["version"], definition["node_count"]) == (
        "test.workflow",
        1,
        2,
    )
    first, second = definition["nodes"]
    assert (first["id"], first["depends_on"]) == ("first", [])
    assert first["references"] == [{"source": "run_input", "path": ["values"]}]
    assert (second["id"], second["depends_on"], second["max_attempts"]) == ("second", ["first"], 1)
    assert second["references"] == [{"source": "node_output", "node": "first", "path": ["total"]}]
    # Constants may be private, so only the author has them.
    assert "987654" not in created.text
    assert (await client.get(created.headers["Location"])).json() == definition

    again = await client.post(DEFINITIONS, json=body())
    assert (again.status_code, again.headers["Idempotency-Replayed"]) == (201, "true")
    assert again.json() == definition
    changed = body() | {
        "nodes": [
            {"id": "x", "task_name": "demo.echo", "task_version": 1, "input": {"message": "x"}}
        ]
    }
    conflict = await client.post(DEFINITIONS, json=changed)
    assert (conflict.status_code, conflict.json()["code"]) == (409, "workflow_version_conflict")
    missing = await client.get(f"{DEFINITIONS}/{uuid4()}")
    assert (missing.status_code, missing.json()["code"]) == (404, "workflow_definition_not_found")


async def test_list_definitions(client: httpx.AsyncClient) -> None:
    for name, version in (("a", 1), ("a", 2), ("b", 1)):
        assert (await client.post(DEFINITIONS, json=body(name, version))).status_code == 201

    async def listed(**params: str) -> list[tuple[str, int]]:
        found: list[tuple[str, int]] = []
        cursor: dict[str, str] = {}
        while True:
            page = (await client.get(DEFINITIONS, params=params | cursor)).json()
            found += [(item["name"], item["version"]) for item in page["items"]]
            if page["next_cursor"] is None:
                return found
            cursor = {"cursor": page["next_cursor"]}

    assert await listed(limit="1") == [("b", 1), ("a", 2), ("a", 1)]
    assert await listed(name="a") == [("a", 2), ("a", 1)]
    assert await listed(version="1") == [("b", 1), ("a", 1)]


async def test_run_from_submission_to_success(
    client: httpx.AsyncClient, sessions: SessionFactory
) -> None:
    await client.post(DEFINITIONS, json=body())
    submitted = await client.post(RUNS, json=RUN, headers={"Idempotency-Key": "k"})
    assert submitted.status_code == 202
    run = submitted.json()
    url = submitted.headers["Location"]
    assert url == f"{RUNS}/{run['id']}"
    assert (run["state"], run["node_counts"]) == ("RUNNING", {"READY": 1, "BLOCKED": 1})
    assert [(node["node_id"], node["state"], node["depends_on"]) for node in run["nodes"]] == [
        ("first", "READY", []),
        ("second", "BLOCKED", ["first"]),
    ]
    again = await client.post(RUNS, json=RUN, headers={"Idempotency-Key": "k"})
    assert (again.json()["id"], again.headers["Idempotency-Replayed"]) == (run["id"], "true")
    conflict = await client.post(
        RUNS, json=RUN | {"input": {"values": [1]}}, headers={"Idempotency-Key": "k"}
    )
    assert (conflict.status_code, conflict.json()["code"]) == (409, "idempotency_conflict")

    early = await client.post(f"{url}/rerun")
    assert (early.status_code, early.json()["code"]) == (409, "workflow_state_conflict")
    for total in (123457, 1111111):
        await succeed(sessions, (await claim_nodes(sessions)).values(), {"total": total})
        await reconcile(sessions)
    finished = await client.get(url)
    assert (finished.json()["state"], finished.json()["node_counts"]) == (
        "SUCCEEDED",
        {"SUCCEEDED": 2},
    )
    second = finished.json()["nodes"][1]
    assert second["latest_attempt"]["outcome"] == "SUCCEEDED"
    job = (await client.get(f"/api/v1/jobs/{second['id']}")).json()
    assert (job["result"], job["workflow_run_id"], job["node_id"]) == (
        {"total": 1111111},
        run["id"],
        "second",
    )

    events: list[tuple[str | None, str]] = []
    texts = [submitted.text, finished.text]
    params = {"limit": "3"}
    while True:
        page = await client.get(f"{url}/events", params=params)
        texts.append(page.text)
        events += [(item["node_id"], item["event_type"]) for item in page.json()["items"]]
        if page.json()["next_cursor"] is None:
            break
        params["cursor"] = page.json()["next_cursor"]
    assert sorted(events[:3], key=str) == [
        ("first", "job.submitted"),
        ("second", "job.submitted"),
        (None, "workflow.submitted"),
    ]
    assert events[3:] == [
        ("first", "job.claimed"),
        ("first", "job.succeeded"),
        ("second", "job.released"),
        ("second", "job.claimed"),
        ("second", "job.succeeded"),
        (None, "workflow.succeeded"),
    ]
    # Neither the input of the run nor that of a node is shown anywhere.
    assert not any("123456" in text or "987654" in text for text in texts)


async def test_failure_cancellation_rerun_and_filters(
    client: httpx.AsyncClient, sessions: SessionFactory
) -> None:
    await client.post(DEFINITIONS, json=body())
    failed = (await client.post(RUNS, json=RUN)).json()["id"]
    await complete(
        sessions, (await claim_nodes(sessions))["first"], Failure("x", "secret", retryable=False)
    )
    await reconcile(sessions)
    state = (await client.get(f"{RUNS}/{failed}")).json()
    assert (state["state"], state["node_counts"]) == ("FAILED", {"DEAD": 1, "SKIPPED": 1})
    refused = await client.post(f"{RUNS}/{failed}/cancel")
    assert (refused.status_code, refused.json()["code"]) == (409, "workflow_state_conflict")
    redrive = await client.post(f"/api/v1/jobs/{state['nodes'][0]['id']}/redrive")
    assert (redrive.status_code, redrive.json()["code"]) == (409, "job_state_conflict")

    rerun = await client.post(f"{RUNS}/{failed}/rerun", headers={"Idempotency-Key": "k"})
    assert (rerun.status_code, rerun.json()["original_run_id"]) == (202, failed)
    repeated = await client.post(f"{RUNS}/{failed}/rerun", headers={"Idempotency-Key": "k"})
    assert repeated.json()["id"] == rerun.json()["id"] != failed
    assert repeated.headers["Idempotency-Replayed"] == "true"
    cancelled = await client.post(f"{RUNS}/{rerun.json()['id']}/cancel")
    assert (cancelled.status_code, cancelled.json()["state"]) == (202, "CANCELLED")
    active = (await client.post(RUNS, json=RUN)).json()["id"]

    newest_first = [active, rerun.json()["id"], failed]
    for params, expected in (
        ({}, newest_first),
        ({"state": "FAILED"}, [failed]),
        ({"state": "RUNNING", "workflow_name": "test.workflow"}, [active]),
        ({"workflow_name": "other"}, []),
        ({"workflow_version": "2"}, []),
        ({"original_run_id": failed}, [rerun.json()["id"]]),
    ):
        page = (await client.get(RUNS, params=params)).json()
        assert [item["id"] for item in page["items"]] == expected, params
    first = (await client.get(RUNS, params={"limit": "2"})).json()
    rest = (await client.get(RUNS, params={"limit": "2", "cursor": first["next_cursor"]})).json()
    assert [item["id"] for item in first["items"] + rest["items"]] == newest_first
    assert rest["next_cursor"] is None

    for method, path in (("GET", ""), ("POST", "/cancel"), ("POST", "/rerun"), ("GET", "/events")):
        response = await client.request(method, f"{RUNS}/{uuid4()}{path}")
        assert (response.status_code, response.json()["code"]) == (404, "workflow_run_not_found")


async def test_node_that_died_without_an_attempt_is_a_dead_letter(
    client: httpx.AsyncClient, sessions: SessionFactory
) -> None:
    await client.post(DEFINITIONS, json=body())
    await client.post(RUNS, json=RUN)
    await succeed(sessions, (await claim_nodes(sessions)).values(), {"wrong": 1})
    await reconcile(sessions)
    standalone = await submit(sessions)
    [attempt] = await claim(sessions)
    await complete(sessions, attempt, Failure("task_error", "safe detail", retryable=False))
    page = (await client.get("/api/v1/dead-letters", params={"limit": 1})).json()
    [job_letter] = page["items"]
    assert job_letter["id"] == str(standalone)
    assert job_letter["node_id"] is None
    assert job_letter["latest_attempt"]["attempt_no"] == 1
    [letter] = (
        await client.get(
            "/api/v1/dead-letters",
            params={
                "cursor": page["next_cursor"],
            },
        )
    ).json()["items"]
    assert (letter["node_id"], letter["error_code"], letter["latest_attempt"]) == (
        "second",
        "reference_not_found",
        None,
    )


async def test_cycle_with_independent_root_is_rejected(
    client: httpx.AsyncClient, sessions: SessionFactory
) -> None:
    definition = body()
    definition["nodes"] = [
        {
            "id": name,
            "depends_on": [*parents],
            "task_name": "demo.echo",
            "task_version": 1,
            "input": {"message": name},
        }
        for name, parents in (("root", []), ("a", ["b"]), ("b", ["a"]))
    ]
    response = await client.post(DEFINITIONS, json=definition)
    assert response.status_code == 422
    assert {problem["type"] for problem in response.json()["details"]} == {"cycle"}
    assert (await client.post(RUNS, json=RUN)).status_code == 422
    for table in ("workflow_definitions", "workflow_runs", "jobs", "workflow_edges"):
        assert await fetch_all(sessions, f"SELECT 1 FROM {table}") == []  # noqa: S608


async def test_rejected_runs_are_not_stored(
    client: httpx.AsyncClient, sessions: SessionFactory
) -> None:
    await client.post(DEFINITIONS, json=body())
    unknown = await client.post(RUNS, json=RUN | {"workflow_version": 2})
    assert (unknown.status_code, unknown.json()["code"]) == (422, "unknown_workflow")
    for run_input_value in ({}, {"values": ["private-text"]}):
        response = await client.post(RUNS, json=RUN | {"input": run_input_value})
        assert (response.status_code, response.json()["code"]) == (422, "invalid_workflow")
        assert "private-text" not in response.text
        assert "first" in str(response.json()["details"])
    assert await fetch_all(sessions, "SELECT 1 FROM workflow_runs") == []


async def test_retired_task_blocks_new_runs_but_not_replays(
    client: httpx.AsyncClient, database_url: str
) -> None:
    await client.post(DEFINITIONS, json=body())
    original = await client.post(RUNS, json=RUN, headers={"Idempotency-Key": "k"})
    async with running(make_app(database_url, TaskManifest([]))) as later:
        # Idempotency keys belong to the credential, so the same one has to ask again.
        later.headers["Authorization"] = client.headers["Authorization"]
        replay = await later.post(RUNS, json=RUN, headers={"Idempotency-Key": "k"})
        assert (replay.status_code, replay.json()["id"]) == (202, original.json()["id"])
        fresh = await later.post(RUNS, json=RUN)
        assert (fresh.status_code, fresh.json()["code"]) == (422, "unknown_task")
