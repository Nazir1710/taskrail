"""A fake TaskRail API for tests of the SDK and the command line, and the payloads it returns."""

import json
import re
from collections.abc import Callable
from typing import Any
from uuid import UUID

import httpx

BASE_URL = "http://taskrail.test"
JOB_ID = UUID("00000000-0000-4000-8000-000000000001")
RUN_ID = UUID("00000000-0000-4000-8000-000000000002")
SCHEDULE_ID = UUID("00000000-0000-4000-8000-000000000003")
DEFINITION_ID = UUID("00000000-0000-4000-8000-000000000004")
WORKER_ID = UUID("00000000-0000-4000-8000-000000000005")
CREDENTIAL_ID = UUID("00000000-0000-4000-8000-000000000006")
API_KEY = "trk_" + "k" * 43
NOW = "2030-01-01T09:00:00Z"

type Payload = dict[str, Any]


def attempt(**changes: object) -> Payload:
    return {
        "attempt_no": 1,
        "worker_id": str(WORKER_ID),
        "claimed_at": NOW,
        "finished_at": NOW,
        "outcome": "SUCCEEDED",
        "error_code": None,
        "error_detail": None,
    } | changes


def job_summary(**changes: object) -> Payload:
    return {
        "id": str(JOB_ID),
        "task_name": "demo.sum",
        "task_version": 2,
        "queue": "default",
        "state": "SUCCEEDED",
        "priority": 0,
        "available_at": NOW,
        "attempt_count": 1,
        "max_attempts": 5,
        "timeout_seconds": 60.0,
        "retry_initial_delay_seconds": 1.0,
        "retry_max_delay_seconds": 300.0,
        "error_code": None,
        "cancel_requested_at": None,
        "original_job_id": None,
        "workflow_run_id": None,
        "node_id": None,
        "created_at": NOW,
        "updated_at": NOW,
        "finished_at": NOW,
    } | changes


def job(**changes: object) -> Payload:
    return job_summary() | {"result": {"total": 6}, "latest_attempt": attempt()} | changes


def event(**changes: object) -> Payload:
    return {
        "sequence": 1,
        "event_type": "job.submitted",
        "metadata": {"queue": "default"},
        "occurred_at": NOW,
    } | changes


def schedule(**changes: object) -> Payload:
    return {
        "id": str(SCHEDULE_ID),
        "task_name": "demo.echo",
        "task_version": 1,
        "queue": "default",
        "cron_expression": "0 6 * * *",
        "misfire_grace_seconds": 300.0,
        "enabled": True,
        "next_due_at": NOW,
        "priority": 0,
        "max_attempts": 5,
        "timeout_seconds": 60.0,
        "retry_initial_delay_seconds": 1.0,
        "retry_max_delay_seconds": 300.0,
        "created_at": NOW,
        "updated_at": NOW,
    } | changes


def occurrence() -> Payload:
    return {"scheduled_for": NOW, "job_id": str(JOB_ID), "created_at": NOW}


def worker() -> Payload:
    return {
        "id": str(WORKER_ID),
        "label": "worker-a",
        "state": "ALIVE",
        "queues": ["default"],
        "tasks": [{"name": "demo.sum", "version": 2}],
        "slots": 4,
        "active_jobs": 1,
        "started_at": NOW,
        "last_heartbeat_at": NOW,
        "shutdown_at": None,
    }


def definition_summary() -> Payload:
    return {
        "id": str(DEFINITION_ID),
        "name": "test.flow",
        "version": 1,
        "node_count": 1,
        "created_at": NOW,
    }


def definition() -> Payload:
    node = {
        "id": "load",
        "task_name": "demo.sum",
        "task_version": 2,
        "depends_on": [],
        "references": [],
        "queue": "default",
        "priority": 0,
        "max_attempts": 5,
        "timeout_seconds": 60.0,
        "retry_initial_delay_seconds": 1.0,
        "retry_max_delay_seconds": 300.0,
    }
    return definition_summary() | {"nodes": [node]}


def run_summary(**changes: object) -> Payload:
    return {
        "id": str(RUN_ID),
        "definition_id": str(DEFINITION_ID),
        "workflow_name": "test.flow",
        "workflow_version": 1,
        "state": "SUCCEEDED",
        "node_counts": {"SUCCEEDED": 1},
        "cancel_requested_at": None,
        "original_run_id": None,
        "created_at": NOW,
        "updated_at": NOW,
        "finished_at": NOW,
    } | changes


def run(**changes: object) -> Payload:
    node = job_summary(workflow_run_id=str(RUN_ID), node_id="load")
    nodes = [node | {"depends_on": [], "latest_attempt": attempt()}]
    return run_summary() | {"nodes": nodes} | changes


def run_event() -> Payload:
    return event(event_type="job.released", node_id="load", job_id=str(JOB_ID))


def page(*items: Payload, next_cursor: str | None = None) -> Payload:
    return {"items": list(items), "next_cursor": next_cursor}


def sequence_page(*items: Payload, next_after: int | None = None) -> Payload:
    return {"items": list(items), "next_after": next_after}


def error(code: str, message: str = "refused", **changes: object) -> Payload:
    return {"code": code, "message": message, "request_id": "req-1"} | changes


def overview() -> Payload:
    queue = {"queue": "default", "running": 1, "due": 2, "waiting": 0, "blocked": 0}
    return {
        "generated_at": NOW,
        "jobs": {"READY": 2, "RUNNING": 1},
        "workflow_runs": {"SUCCEEDED": 1},
        "queues": [queue | {"oldest_due_at": NOW, "live_workers": 1}],
        "unserved": [{"queue": "other", "task_name": "demo.sum", "task_version": 2, "due_jobs": 1}],
        "workers": {"alive": 1, "lost": 0, "stopped": 0, "slots": 4, "active_jobs": 1},
        "schedules": {"enabled": 1, "disabled": 0, "next_due_at": NOW},
    }


def tasks() -> Payload:
    task = {"name": "demo.sum", "version": 2, "description": "Add a list of numbers."}
    return {"items": [task | {"input_schema": {"type": "object"}}]}


def principal() -> Payload:
    return {
        "credential_id": str(CREDENTIAL_ID),
        "name": "ci",
        "role": "submitter",
        "permissions": ["jobs:submit", "read", "workflows:start"],
        "expires_at": None,
    }


def credential(**changes: object) -> Payload:
    return {
        "id": str(CREDENTIAL_ID),
        "name": "ci",
        "role": "submitter",
        "key_hint": "trk_kkkkkkkk",
        "created_at": NOW,
        "expires_at": NOW,
        "rotated_at": None,
        "previous_key_valid_until": None,
        "last_used_at": None,
        "revoked_at": None,
    } | changes


def statistics() -> Payload:
    empty = {"samples": 0, "p50": None, "p95": None}
    return {
        "since": NOW,
        "until": NOW,
        "bucket_seconds": 120.0,
        "buckets": [{"start": NOW, "succeeded": 1, "dead": 0, "cancelled": 0}],
        "attempts": {"SUCCEEDED": 1, "FAILED": 0, "EXPIRED": 0, "CANCELLED": 0},
        "execution": {"samples": 1, "p50": 0.2, "p95": 0.2},
        "waiting": empty,
        "workflow_runs": {"SUCCEEDED": 0, "FAILED": 0, "CANCELLED": 0},
        "workflow_duration": empty,
    }


_ID = r"[0-9a-f-]{36}"
# Every operation of the API, as the fake serves it: method, path, status and payload.
ROUTES: list[tuple[str, str, int, Callable[[], Payload]]] = [
    ("GET", "/health/live", 200, lambda: {"status": "alive"}),
    ("GET", "/health/ready", 200, lambda: {"status": "ready"}),
    ("POST", "/api/v1/jobs", 202, job),
    ("GET", "/api/v1/jobs", 200, lambda: page(job_summary())),
    ("GET", f"/api/v1/jobs/{_ID}", 200, job),
    ("GET", f"/api/v1/jobs/{_ID}/attempts", 200, lambda: sequence_page(attempt())),
    ("GET", f"/api/v1/jobs/{_ID}/events", 200, lambda: sequence_page(event())),
    ("POST", f"/api/v1/jobs/{_ID}/cancel", 202, lambda: job(state="CANCELLED")),
    ("POST", f"/api/v1/jobs/{_ID}/redrive", 202, lambda: job(original_job_id=str(JOB_ID))),
    (
        "GET",
        "/api/v1/dead-letters",
        200,
        lambda: page(job_summary(state="DEAD") | {"latest_attempt": None}),
    ),
    ("GET", "/api/v1/workers", 200, lambda: page(worker())),
    ("GET", "/api/v1/overview", 200, overview),
    ("GET", "/api/v1/tasks", 200, tasks),
    ("GET", "/api/v1/statistics", 200, statistics),
    ("GET", "/api/v1/session", 200, principal),
    ("GET", "/api/v1/credentials", 200, lambda: page(credential())),
    ("POST", "/api/v1/credentials", 201, lambda: credential(api_key=API_KEY)),
    ("POST", f"/api/v1/credentials/{_ID}/rotate", 200, lambda: credential(api_key=API_KEY)),
    ("POST", f"/api/v1/credentials/{_ID}/revoke", 200, lambda: credential(revoked_at=NOW)),
    ("POST", "/api/v1/schedules", 201, schedule),
    ("GET", "/api/v1/schedules", 200, lambda: page(schedule())),
    ("GET", f"/api/v1/schedules/{_ID}", 200, schedule),
    ("PATCH", f"/api/v1/schedules/{_ID}", 200, schedule),
    ("GET", f"/api/v1/schedules/{_ID}/occurrences", 200, lambda: page(occurrence())),
    ("POST", "/api/v1/workflow-definitions", 201, definition),
    ("GET", "/api/v1/workflow-definitions", 200, lambda: page(definition_summary())),
    ("GET", f"/api/v1/workflow-definitions/{_ID}", 200, definition),
    ("POST", "/api/v1/workflow-runs", 202, run),
    ("GET", "/api/v1/workflow-runs", 200, lambda: page(run_summary())),
    ("GET", f"/api/v1/workflow-runs/{_ID}", 200, run),
    ("POST", f"/api/v1/workflow-runs/{_ID}/cancel", 202, lambda: run(state="CANCELLED")),
    ("POST", f"/api/v1/workflow-runs/{_ID}/rerun", 202, lambda: run(original_run_id=str(RUN_ID))),
    ("GET", f"/api/v1/workflow-runs/{_ID}/events", 200, lambda: page(run_event())),
]

type Reply = httpx.Response | Exception


class FakeApi:
    """Records requests. Answers with the queued replies first, then like the API would."""

    def __init__(self, *replies: Reply) -> None:
        self.requests: list[httpx.Request] = []
        self.replies = list(replies)
        self.closed = False

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.replies:
            reply = self.replies.pop(0)
            if isinstance(reply, Exception):
                raise reply
            return reply
        for method, pattern, status, payload in ROUTES:
            if method == request.method and re.fullmatch(pattern, request.url.path):
                return httpx.Response(status, json=payload())
        return httpx.Response(404, json=error("not_found", "Not Found"))

    @property
    def transport(self) -> httpx.MockTransport:
        api = self

        class Transport(httpx.MockTransport):
            def close(self) -> None:
                api.closed = True

        return Transport(self.handle)

    @property
    def sent(self) -> httpx.Request:
        """The only request that was made."""
        [request] = self.requests
        return request

    def body(self) -> Any:
        return json.loads(self.sent.content)
