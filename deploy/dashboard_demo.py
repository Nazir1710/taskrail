"""Fill a local stack with example jobs, workflows and schedules to look at in the dashboard.

    python3 deploy/dashboard_demo.py [base-url]

Everything is created through the public API, so what the dashboard then shows is real state of
your local stack. Running it again with the same credential adds nothing: every request carries
an idempotency key or workflow version. Standard library only. Needs a running API, worker and
maintenance process, and the key of an operator in TASKRAIL_API_KEY.
"""

import json
import os
import sys
import time
import urllib.request
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.error import HTTPError
from urllib.parse import urlsplit

from smoke_test import read_local_json

BASE_URL = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8000"
KEY = "dashboard-demo"


def call(path: str, body: object = None, *, key: str | None = None, method: str = "") -> Any:
    api_key = os.environ.get("TASKRAIL_API_KEY")
    if not api_key:
        raise SystemExit("set TASKRAIL_API_KEY to the key of an operator or administrator")
    headers = {"Content-Type": "application/json", "Authorization": f"Bearer {api_key}"}
    if key:
        headers["Idempotency-Key"] = f"{KEY}-{key}"
    request = urllib.request.Request(  # noqa: S310 - the address is the operator's argument
        f"{BASE_URL}{path}",
        data=None if body is None else json.dumps(body).encode(),
        headers=headers,
        method=method or ("POST" if body is not None else "GET"),
    )
    return read_local_json(request, timeout=15)


def job(key: str, task: str, version: int, task_input: object, **options: object) -> str:
    body = {"task_name": task, "task_version": version, "input": task_input, **options}
    return str(call("/api/v1/jobs", body, key=key)["id"])


def wait(path: str, done: tuple[str, ...]) -> str:
    deadline = time.monotonic() + 90
    while True:
        state = str(call(path)["state"])
        if state in done:
            return state
        if time.monotonic() > deadline:
            raise SystemExit(f"{path} is still {state}; are a worker and maintenance running?")
        time.sleep(0.25)


def output(node: str, *path: str) -> dict[str, object]:
    return {"$ref": {"source": "node_output", "node": node, "path": list(path)}}


def node(node_id: str, task: str, version: int, task_input: object, **extra: object) -> object:
    return {
        "id": node_id,
        "task_name": task,
        "task_version": version,
        "input": task_input,
        **extra,
    }


def total(node_id: str, *parents: str, values: list[object] | None = None) -> object:
    inputs = values or [output(parent, "total") for parent in parents]
    return node(node_id, "demo.sum", 2, {"values": inputs}, depends_on=list(parents))


def large_workflow() -> list[object]:
    """One start, seven chains of five nodes and one end: 37 nodes."""
    nodes = [total("start", values=[1])]
    for chain in range(1, 8):
        previous = "start"
        for step in range(1, 6):
            name = f"shard{chain}-step{step}"
            nodes.append(total(name, previous))
            previous = name
    nodes.append(total("merge", *[f"shard{chain}-step5" for chain in range(1, 8)]))
    return nodes


WORKFLOWS: dict[str, list[object]] = {
    "demo.daily_report": [
        total("extract", values=[120, 80, 45]),
        total("transform", "extract"),
        node("publish", "demo.echo", 1, {"message": "report ready"}, depends_on=["transform"]),
    ],
    "demo.fan_in": [
        total("load", values=[1, 2, 3]),
        total("orders", "load"),
        total("refunds", "load"),
        node("pause", "demo.sleep", 1, {"seconds": 2}, depends_on=["load"]),
        total(
            "combine",
            "orders",
            "refunds",
            "pause",
            values=[
                output("orders", "total"),
                output("refunds", "total"),
                output("pause", "slept_seconds"),
            ],
        ),
    ],
    "demo.failing_import": [
        total("fetch", values=[10]),
        node("enrich", "demo.fail", 2, {"succeed_on_attempt": 2}, depends_on=["fetch"]),
        node("validate", "demo.fail", 2, {"permanent": True}, depends_on=["fetch"]),
        node("load", "demo.echo", 1, {"message": "load"}, depends_on=["validate", "enrich"]),
        node("notify", "demo.echo", 1, {"message": "done"}, depends_on=["load"]),
    ],
    # "summarize" refers to a field that "count" does not return, so it fails before any attempt.
    "demo.broken_reference": [
        total("count", values=[5]),
        node(
            "summarize",
            "demo.sum",
            2,
            {"values": [output("count", "median")]},
            depends_on=["count"],
        ),
    ],
    "demo.sharded_totals": large_workflow(),
    "demo.long_export": [
        total("prepare", values=[1]),
        node("export", "demo.sleep", 1, {"seconds": 45}, depends_on=["prepare"]),
        node("announce", "demo.echo", 1, {"message": "exported"}, depends_on=["export"]),
    ],
}


def start_run(name: str, key: str) -> str:
    body = {"workflow_name": name, "workflow_version": 1, "input": {}}
    return str(call("/api/v1/workflow-runs", body, key=key)["id"])


def main() -> None:
    target = urlsplit(BASE_URL)
    if target.scheme not in {"http", "https"} or target.hostname not in {"127.0.0.1", "localhost"}:
        raise SystemExit("Use a disposable local TaskRail stack for demo data.")
    for name, nodes in WORKFLOWS.items():
        call("/api/v1/workflow-definitions", {"name": name, "version": 1, "nodes": nodes})

    finished = [
        job("sum-1", "demo.sum", 2, {"values": [3, 5, 8]}),
        job("sum-2", "demo.sum", 1, {"a": 40, "b": 2}, priority=5),
        job("echo-1", "demo.echo", 1, {"message": "hello"}),
    ]
    dead = [
        job("permanent", "demo.fail", 2, {"permanent": True}),
        job(
            "exhausted",
            "demo.fail",
            1,
            {"reason": "upstream unavailable"},
            max_attempts=3,
            retry_initial_delay_seconds=0,
            retry_max_delay_seconds=0,
        ),
    ]
    for job_id in finished:
        wait(f"/api/v1/jobs/{job_id}", ("SUCCEEDED",))
    for job_id in dead:
        wait(f"/api/v1/jobs/{job_id}", ("DEAD",))
    call(f"/api/v1/jobs/{dead[0]}/redrive", method="POST", key="redrive")

    later = (datetime.now(UTC) + timedelta(hours=6)).replace(microsecond=0, second=0)
    try:
        job("delayed", "demo.echo", 1, {"message": "later"}, priority=7, run_at=later.isoformat())
    except HTTPError as error:
        # A later invocation computes a different start time for the same demo key.
        if error.code != 409 or json.load(error).get("code") != "idempotency_conflict":
            raise
    job(
        "retrying",
        "demo.fail",
        1,
        {},
        max_attempts=5,
        retry_initial_delay_seconds=3600,
        retry_max_delay_seconds=3600,
    )
    # No worker subscribes to this queue, which the overview reports.
    job("unserved", "demo.sum", 2, {"values": [1]}, queue="reports")
    cancelled = job("cancelled", "demo.sleep", 1, {"seconds": 30}, queue="reports")
    call(f"/api/v1/jobs/{cancelled}/cancel", method="POST")

    for name in (
        "demo.daily_report",
        "demo.fan_in",
        "demo.failing_import",
        "demo.broken_reference",
        "demo.sharded_totals",
    ):
        run_id = start_run(name, name)
        wait(f"/api/v1/workflow-runs/{run_id}", ("SUCCEEDED", "FAILED", "CANCELLED"))
    cancel_run = start_run("demo.long_export", "cancelled-export")
    call(f"/api/v1/workflow-runs/{cancel_run}/cancel", method="POST")
    start_run("demo.long_export", "running-export")
    job("long-running", "demo.sleep", 1, {"seconds": 60}, timeout_seconds=120)

    for key, body in {
        "weekday": {
            "cron_expression": "30 6 * * MON-FRI",
            "task_name": "demo.sum",
            "task_version": 2,
            "input": {"values": [1, 2]},
        },
        "minutely": {
            "cron_expression": "* * * * *",
            "task_name": "demo.echo",
            "task_version": 1,
            "input": {"message": "tick"},
        },
        "paused": {
            "cron_expression": "0 2 1 * *",
            "task_name": "demo.echo",
            "task_version": 1,
            "input": {"message": "monthly"},
            "enabled": False,
        },
    }.items():
        call("/api/v1/schedules", body, key=f"schedule-{key}")
    sys.stdout.write("Synthetic demo data is in the local database. Open the dashboard.\n")


if __name__ == "__main__":
    main()
