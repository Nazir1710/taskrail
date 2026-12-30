"""End-to-end check of a running stack: python deploy/smoke_test.py [base-url]

Needs the key of an operator or administrator in TASKRAIL_API_KEY.

Submits demo jobs over HTTP and waits for the workers to finish them. Takes up to a minute and
a half, because the shortest recurring schedule is one minute. Standard library only.
"""

import json
import os
import sys
import time
import urllib.request
from datetime import UTC, datetime, timedelta
from http.client import HTTPMessage
from typing import IO, Any
from urllib.parse import urlsplit

FINAL_STATES = {"SUCCEEDED", "DEAD", "CANCELLED"}
QUICK_RETRY = {"retry_initial_delay_seconds": 0.1, "retry_max_delay_seconds": 1}


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(
        self,
        req: urllib.request.Request,
        fp: IO[bytes],
        code: int,
        msg: str,
        headers: HTTPMessage,
        newurl: str,
    ) -> None:
        return None


_LOCAL_HTTP = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())


def read_local_json(request: urllib.request.Request, *, timeout: float) -> Any:
    target = urlsplit(request.full_url)
    if (
        target.scheme not in {"http", "https"}
        or target.hostname not in {"127.0.0.1", "localhost"}
        or target.username is not None
    ):
        raise SystemExit("use a disposable local TaskRail stack")
    with _LOCAL_HTTP.open(request, timeout=timeout) as response:
        return json.load(response)


def call(
    url: str, body: dict[str, Any] | None = None, *, method: str | None = None
) -> dict[str, Any]:
    key = os.environ.get("TASKRAIL_API_KEY")
    if not key:
        raise SystemExit("set TASKRAIL_API_KEY to the key of an operator or administrator")
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(  # noqa: S310
        url,
        data,
        {"Content-Type": "application/json", "Authorization": f"Bearer {key}"},
        method=method,
    )
    reply: dict[str, Any] = read_local_json(request, timeout=10)
    return reply


def check(name: str, actual: object, expected: object) -> None:
    if actual != expected:
        raise SystemExit(f"{name}: expected {expected}, got {actual}")
    sys.stdout.write(f"ok  {name}\n")
    sys.stdout.flush()


class Stack:
    def __init__(self, base: str) -> None:
        self.api = f"{base}/api/v1"

    def submit(self, name: str, version: int, task_input: object, **options: object) -> str:
        body = {"task_name": name, "task_version": version, "input": task_input, **options}
        return str(call(f"{self.api}/jobs", body)["id"])

    def wait(self, job_id: str, states: set[str] = FINAL_STATES) -> dict[str, Any]:
        deadline = time.monotonic() + 45
        while True:
            job: dict[str, Any] = call(f"{self.api}/jobs/{job_id}")
            if job["state"] in states:
                return job
            if time.monotonic() > deadline:
                raise SystemExit(f"job {job_id} is still {job['state']} after 45 s")
            time.sleep(0.2)

    def cancel(self, job_id: str) -> str:
        return str(call(f"{self.api}/jobs/{job_id}/cancel", method="POST")["state"])


def check_jobs(stack: Stack) -> None:
    # Submitted together, so that several workers share them.
    echo = stack.submit("demo.echo", 1, {"message": "hello"})
    total = stack.submit("demo.sum", 2, {"values": [1, 2, 3]}, priority=10)
    recovering = stack.submit("demo.fail", 2, {"succeed_on_attempt": 3}, **QUICK_RETRY)
    exhausted = stack.submit("demo.fail", 1, {}, max_attempts=2, **QUICK_RETRY)
    permanent = stack.submit("demo.fail", 2, {"permanent": True})
    hanging = stack.submit("demo.sleep", 1, {"seconds": 60}, timeout_seconds=1, max_attempts=1)
    long_running = stack.submit("demo.sleep", 1, {"seconds": 50})
    run_at = datetime.now(UTC) + timedelta(seconds=3)
    delayed = stack.submit("demo.echo", 1, {"message": "later"}, run_at=run_at.isoformat())
    postponed = stack.submit("demo.echo", 1, {"message": "never"}, run_at="2100-01-01T00:00:00Z")

    check("cancel a delayed job", stack.cancel(postponed), "CANCELLED")
    stack.wait(long_running, {"RUNNING"})
    check("request cancellation of a running job", stack.cancel(long_running), "RUNNING")

    def outcome(job_id: str) -> tuple[str, int, object, object]:
        job = stack.wait(job_id)
        return job["state"], job["attempt_count"], job["error_code"], job["result"]

    check("success", outcome(echo), ("SUCCEEDED", 1, None, {"message": "hello"}))
    check("priority job", outcome(total), ("SUCCEEDED", 1, None, {"total": 6, "count": 3}))
    check("retry until success", outcome(recovering), ("SUCCEEDED", 3, None, {"attempt_no": 3}))
    check("attempts exhausted", outcome(exhausted), ("DEAD", 2, "task_error", None))
    check("permanent failure", outcome(permanent), ("DEAD", 1, "task_error", None))
    check("execution timeout", outcome(hanging), ("DEAD", 1, "execution_timeout", None))
    check("running job cancelled", outcome(long_running), ("CANCELLED", 1, None, None))
    check("delayed job", outcome(delayed), ("SUCCEEDED", 1, None, {"message": "later"}))
    claimed_at = datetime.fromisoformat(stack.wait(delayed)["latest_attempt"]["claimed_at"])
    check("delayed job was not claimed early", claimed_at >= run_at, True)

    dead = {item["id"] for item in call(f"{stack.api}/dead-letters?limit=100")["items"]}
    check("dead letters", {exhausted, permanent, hanging} <= dead, True)
    redriven = call(f"{stack.api}/jobs/{permanent}/redrive", method="POST")
    check("redrive link", redriven["original_job_id"], permanent)
    check("redriven job", outcome(redriven["id"]), ("DEAD", 1, "task_error", None))


def check_schedule(stack: Stack, schedule: dict[str, Any]) -> None:
    path = f"{stack.api}/schedules/{schedule['id']}"
    deadline = time.monotonic() + 75
    while not (occurrences := call(f"{path}/occurrences")["items"]):
        if time.monotonic() > deadline:
            raise SystemExit("no scheduled job after 75 s")
        time.sleep(0.5)
    disabled = call(path, {"enabled": False}, method="PATCH")
    check("schedule disabled", disabled["next_due_at"], None)
    first = occurrences[-1]
    check("scheduled occurrence", first["scheduled_for"], schedule["next_due_at"])
    check("scheduled job", stack.wait(first["job_id"])["state"], "SUCCEEDED")


def main() -> None:
    base = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8000"
    check("ready", call(f"{base}/health/ready"), {"status": "ready"})
    stack = Stack(base)
    schedule = call(
        f"{stack.api}/schedules",
        {
            "task_name": "demo.echo",
            "task_version": 1,
            "input": {"message": "every minute"},
            "cron_expression": "* * * * *",
        },
    )
    check_jobs(stack)
    check_schedule(stack, schedule)


if __name__ == "__main__":
    main()
