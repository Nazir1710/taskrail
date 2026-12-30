"""The SDK, the command line and the examples against a running TaskRail deployment.

The API, the workers and the maintenance process are real processes on real PostgreSQL, started
as they are in production, and these tests talk to them only over HTTP.
"""

import json
import os
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from functools import partial
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx
import psycopg
import pytest
from sqlalchemy import make_url

from conftest import migrate
from support import REPO_ROOT, free_port
from taskrail_sdk import (
    APIConnectionError,
    ConflictError,
    ExecutionOptions,
    InvalidRequestError,
    Job,
    JobState,
    NotFoundError,
    TaskRailClient,
    WorkerState,
    WorkflowDefinition,
    WorkflowNode,
    WorkflowRunState,
    node_output,
    paginate,
    run_input,
)

WORKER_SETTINGS = {
    "TASKRAIL_WORKER_POLL_SECONDS": "0.02",
    "TASKRAIL_WORKER_MAX_IDLE_SECONDS": "0.1",
    "TASKRAIL_LEASE_SECONDS": "2",
    "TASKRAIL_HEARTBEAT_SECONDS": "0.3",
}
MAINTENANCE_SETTINGS = {
    "TASKRAIL_REAPER_INTERVAL_SECONDS": "0.1",
    "TASKRAIL_SCHEDULER_INTERVAL_SECONDS": "0.1",
    "TASKRAIL_RECONCILER_INTERVAL_SECONDS": "0.1",
}
QUICK_RETRY: ExecutionOptions = {
    "retry_initial_delay_seconds": 0.1,
    "retry_max_delay_seconds": 0.2,
}


class Deployment:
    """Starts TaskRail's processes and stops them again. Their output goes to files."""

    def __init__(self, database_url: str, logs: Path) -> None:
        self.database_url = database_url
        self._logs = logs
        self._processes: list[subprocess.Popen[bytes]] = []
        self.port = free_port()
        self.base_url = f"http://127.0.0.1:{self.port}"

    def start(self, module: str, **settings: str) -> subprocess.Popen[bytes]:
        log = self._logs / f"{module}-{len(self._processes)}.log"
        with log.open("wb") as output:
            process = subprocess.Popen(
                [sys.executable, "-m", module],
                env={**os.environ, "TASKRAIL_DATABASE_URL": self.database_url, **settings},
                stdout=output,
                stderr=subprocess.STDOUT,
            )
        self._processes.append(process)
        return process

    def start_api(self) -> subprocess.Popen[bytes]:
        process = self.start("taskrail_api", TASKRAIL_API_PORT=str(self.port))
        deadline = time.monotonic() + 20
        with TaskRailClient(self.base_url, timeout=1) as client:
            while True:
                try:
                    client.ready()
                    return process
                except APIConnectionError:
                    if time.monotonic() > deadline or process.poll() is not None:
                        raise AssertionError(self.output()) from None
                    time.sleep(0.05)

    def create_key(self, role: str = "administrator", name: str = "tests") -> str:
        """Create a credential the way an operator does it the first time."""
        done = subprocess.run(
            [
                *(sys.executable, "-m", "taskrail_api.admin", "create-key"),
                *("--name", name, "--role", role),
            ],
            env={**os.environ, "TASKRAIL_DATABASE_URL": self.database_url},
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert done.returncode == 0, done.stderr
        return done.stdout.strip()

    def start_worker(self, label: str = "worker-a") -> subprocess.Popen[bytes]:
        return self.start("taskrail_worker", TASKRAIL_WORKER_LABEL=label, **WORKER_SETTINGS)

    def sql(self, statement: str) -> list[tuple[Any, ...]]:
        url = make_url(self.database_url).set(drivername="postgresql")
        dsn = url.render_as_string(hide_password=False)
        with psycopg.connect(dsn, autocommit=True) as connection:
            cursor = connection.execute(statement.encode())
            return cursor.fetchall() if cursor.description else []

    def output(self) -> str:
        return "\n".join(f"== {p.name}\n{p.read_text()}" for p in sorted(self._logs.iterdir()))

    def stop(self) -> None:
        for process in self._processes:
            process.terminate()
        for process in self._processes:
            try:
                process.wait(timeout=20)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()


@contextmanager
def _deployment(database_url: str, logs: Path) -> Iterator[Deployment]:
    """Clients, commands and examples find the administrator's key in the environment."""
    migrate(database_url, "head")
    deployment = Deployment(database_url, logs)
    environment = pytest.MonkeyPatch()
    try:
        environment.setenv("TASKRAIL_API_KEY", deployment.create_key())
        deployment.start_api()
        deployment.start("taskrail_maintenance", **MAINTENANCE_SETTINGS)
        yield deployment
    finally:
        deployment.stop()
        environment.undo()


@pytest.fixture
def deployment(
    empty_database_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[Deployment]:
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    logs = tmp_path / "logs"
    logs.mkdir()
    with _deployment(empty_database_url, logs) as running:
        yield running


@pytest.fixture
def client(deployment: Deployment) -> Iterator[TaskRailClient]:
    with TaskRailClient(deployment.base_url) as client:
        yield client


def wait_until[T](probe: Callable[[], T], timeout: float = 20) -> T:
    deadline = time.monotonic() + timeout
    while not (found := probe()):
        assert time.monotonic() < deadline, "condition was not met in time"
        time.sleep(0.05)
    return found


def test_jobs(deployment: Deployment, client: TaskRailClient) -> None:
    deployment.start_worker()
    key = uuid4().hex

    def submit() -> Job:
        return client.jobs.submit(
            "demo.sum", 2, {"values": [1, 2, 3]}, priority=7, max_attempts=2, idempotency_key=key
        )

    first, again = submit(), submit()
    assert (again.id, first.priority, first.max_attempts) == (first.id, 7, 2)
    with pytest.raises(ConflictError) as conflict:
        client.jobs.submit("demo.sum", 2, {"values": [4]}, idempotency_key=key)
    assert conflict.value.code == "idempotency_conflict"

    done = client.jobs.wait(first.id)
    assert (done.state, done.result) == (JobState.SUCCEEDED, {"total": 6, "count": 3})
    assert client.jobs.get(str(first.id)) == done
    run_at = datetime.now(UTC) + timedelta(seconds=1)
    delayed = client.jobs.submit("demo.echo", 1, {"message": "later"}, run_at=run_at)
    finished = client.jobs.wait(delayed.id)
    assert finished.latest_attempt is not None
    assert finished.latest_attempt.claimed_at >= run_at

    listed = list(paginate(client.jobs.list, state=JobState.SUCCEEDED, limit=1))
    assert [job.id for job in listed] == [delayed.id, first.id]
    assert [job.id for job in client.jobs.list(task_name="demo.sum").items] == [first.id]
    attempts = list(paginate(client.jobs.list_attempts, first.id, limit=1))
    assert [attempt.outcome for attempt in attempts] == ["SUCCEEDED"]
    events = [event.event_type for event in paginate(client.jobs.list_events, first.id, limit=1)]
    assert events == ["job.submitted", "job.claimed", "job.succeeded"]


def test_retries_dead_letters_and_redrive(deployment: Deployment, client: TaskRailClient) -> None:
    deployment.start_worker()
    flaky = client.jobs.submit("demo.fail", 2, {"succeed_on_attempt": 3}, **QUICK_RETRY)
    flaky = client.jobs.wait(flaky.id)
    assert (flaky.state, flaky.attempt_count) == (JobState.SUCCEEDED, 3)

    broken = client.jobs.submit("demo.fail", 2, {"permanent": True}, queue="default")
    assert client.jobs.wait(broken.id).state is JobState.DEAD
    [dead] = client.jobs.list_dead_letters(queue="default", error_code="task_error").items
    assert (dead.id, dead.latest_attempt is not None) == (broken.id, True)

    key = uuid4().hex
    redriven = client.jobs.redrive(broken.id, idempotency_key=key)
    assert client.jobs.redrive(broken.id, idempotency_key=key).id == redriven.id
    assert redriven.original_job_id == broken.id
    assert [job.id for job in client.jobs.list(original_job_id=broken.id).items] == [redriven.id]
    with pytest.raises(ConflictError):
        client.jobs.redrive(flaky.id)

    # The server's execution timeout ends a job. That is not the client giving up.
    hanging = client.jobs.submit(
        "demo.sleep", 1, {"seconds": 30}, timeout_seconds=1, max_attempts=1
    )
    hanging = client.jobs.wait(hanging.id)
    assert (hanging.state, hanging.error_code) == (JobState.DEAD, "execution_timeout")


def test_cancellation(deployment: Deployment, client: TaskRailClient) -> None:
    deployment.start_worker()
    later = datetime.now(UTC) + timedelta(days=1)
    waiting = client.jobs.submit("demo.echo", 1, {"message": "never"}, run_at=later)
    assert client.jobs.cancel(waiting.id).state is JobState.CANCELLED

    running = client.jobs.submit("demo.sleep", 1, {"seconds": 45})
    wait_until(lambda: client.jobs.get(running.id).state is JobState.RUNNING)
    assert client.jobs.cancel(running.id).cancel_requested_at is not None
    assert client.jobs.wait(running.id).state is JobState.CANCELLED

    done = client.jobs.submit("demo.echo", 1, {"message": "done"})
    client.jobs.wait(done.id)
    with pytest.raises(ConflictError):
        client.jobs.cancel(done.id)


def test_errors_from_the_real_api(client: TaskRailClient) -> None:
    for call, code in (
        (lambda: client.jobs.submit("demo.absent", 1), "unknown_task"),
        (lambda: client.jobs.submit("demo.sum", 2, {"values": "x"}), "invalid_task_input"),
        (lambda: client.jobs.submit("demo.echo", 1, priority=1000), "validation_error"),
        (lambda: client.jobs.list(cursor="garbage"), "invalid_cursor"),
        (
            lambda: client.schedules.create("demo.echo", 1, cron_expression="never"),
            "validation_error",
        ),
    ):
        with pytest.raises(InvalidRequestError) as refused:
            call()
        assert (refused.value.code, refused.value.outcome_unknown) == (code, False)
        assert refused.value.request_id
    for missing in (client.jobs.get, client.schedules.get, client.workflows.get_run):
        with pytest.raises(NotFoundError):
            missing(uuid4())


def test_schedules(deployment: Deployment, client: TaskRailClient) -> None:
    deployment.start_worker()
    key = uuid4().hex

    def create() -> Any:
        return client.schedules.create(
            "demo.echo",
            1,
            {"message": "tick"},
            cron_expression="0 0 1 1 *",
            misfire_grace_seconds=600,
            priority=3,
            idempotency_key=key,
        )

    schedule = create()
    assert create().id == schedule.id
    assert client.schedules.get(schedule.id) == schedule
    assert [item.id for item in client.schedules.list(enabled=True).items] == [schedule.id]

    changed = client.schedules.update(schedule.id, cron_expression="0 0 2 1 *", priority=4)
    assert (changed.cron_expression, changed.priority) == ("0 0 2 1 *", 4)
    paused = client.schedules.disable(schedule.id)
    assert (paused.enabled, paused.next_due_at) == (False, None)
    assert client.schedules.list(enabled=True).items == []
    assert client.schedules.enable(schedule.id).next_due_at is not None

    deployment.sql("UPDATE schedules SET next_due_at = now()")
    [occurrence] = wait_until(lambda: client.schedules.list_occurrences(schedule.id).items)
    assert client.jobs.wait(occurrence.job_id).result == {"message": "tick"}


def _flow(name: str, seconds: float = 0.1) -> WorkflowDefinition:
    total = node_output("first", "total")
    return WorkflowDefinition(
        name=name,
        version=1,
        nodes=[
            WorkflowNode(
                id="first",
                task_name="demo.sum",
                task_version=2,
                input={"values": run_input("values")},
            ),
            WorkflowNode(
                id="pause",
                task_name="demo.sleep",
                task_version=1,
                depends_on=["first"],
                input={"seconds": seconds},
            ),
            WorkflowNode(
                id="last",
                task_name="demo.sum",
                task_version=2,
                depends_on=["first", "pause"],
                input={"values": [total, total]},
                max_attempts=2,
            ),
        ],
    )


def test_workflows(deployment: Deployment, client: TaskRailClient) -> None:
    deployment.start_worker()
    published = client.workflows.publish(_flow("test.sdk"))
    assert client.workflows.publish(_flow("test.sdk")).id == published.id
    with pytest.raises(ConflictError) as taken:
        client.workflows.publish(_flow("test.sdk", seconds=2))
    assert taken.value.code == "workflow_version_conflict"
    assert client.workflows.get_definition(published.id) == published
    [summary] = client.workflows.list_definitions(name="test.sdk", version=1).items
    assert (summary.id, summary.node_count) == (published.id, 3)

    key = uuid4().hex
    run = client.workflows.submit("test.sdk", 1, {"values": [2, 3]}, idempotency_key=key)
    again = client.workflows.submit("test.sdk", 1, {"values": [2, 3]}, idempotency_key=key)
    assert again.id == run.id
    run = client.workflows.wait(run.id)
    assert run.state is WorkflowRunState.SUCCEEDED
    assert client.jobs.get(run.node("last").id).result == {"total": 10, "count": 2}
    events = [e.event_type for e in paginate(client.workflows.list_run_events, run.id, limit=2)]
    assert (events[0], events[-1]) == ("workflow.submitted", "workflow.succeeded")

    rerun = client.workflows.wait(client.workflows.rerun(run.id).id)
    assert (rerun.state, rerun.original_run_id) == (WorkflowRunState.SUCCEEDED, run.id)
    assert {node.id for node in rerun.nodes}.isdisjoint(node.id for node in run.nodes)
    [only] = client.workflows.list_runs(original_run_id=run.id).items
    assert only.id == rerun.id
    assert len(list(paginate(client.workflows.list_runs, workflow_name="test.sdk", limit=1))) == 2

    client.workflows.publish(_flow("test.slow", seconds=45))
    slow = client.workflows.submit("test.slow", 1, {"values": [1]})
    wait_until(lambda: client.workflows.get_run(slow.id).node("pause").state is JobState.RUNNING)
    assert client.workflows.cancel_run(slow.id).cancel_requested_at is not None
    slow = client.workflows.wait(slow.id)
    assert (slow.state, slow.node("last").state) == ("CANCELLED", "CANCELLED")
    with pytest.raises(ConflictError):
        client.workflows.cancel_run(run.id)
    with pytest.raises(InvalidRequestError) as missing:
        client.workflows.submit("test.sdk", 1, {})
    assert missing.value.code == "invalid_workflow"


def test_workers(deployment: Deployment, client: TaskRailClient) -> None:
    process = deployment.start_worker("worker-b")
    [worker] = wait_until(lambda: client.workers.list().items)
    assert (worker.label, worker.state, worker.active_jobs) == ("worker-b", WorkerState.ALIVE, 0)
    process.terminate()
    wait_until(lambda: client.workers.list().items[0].state is WorkerState.STOPPED)


def test_workflow_explicit_null_reaches_postgresql(
    deployment: Deployment, client: TaskRailClient
) -> None:
    client.workflows.publish(
        WorkflowDefinition(
            name="test.null",
            version=1,
            nodes=[
                WorkflowNode(
                    id="a", task_name="demo.echo", task_version=1, input={"message": "ready"}
                )
            ],
        )
    )
    omitted = client.workflows.submit("test.null", 1, idempotency_key="omitted")
    explicit = client.workflows.submit("test.null", 1, None, idempotency_key="explicit")
    stored = dict(deployment.sql("SELECT id, input::text FROM workflow_runs"))
    assert stored == {omitted.id: "{}", explicit.id: "null"}
    assert (
        client.workflows.submit("test.null", 1, None, idempotency_key="explicit").id == explicit.id
    )
    with pytest.raises(ConflictError):
        client.workflows.submit("test.null", 1, idempotency_key="explicit")


class LoseFirstResponse(httpx.HTTPTransport):
    """Lets the server handle the first request completely and then drops its response."""

    lost = False

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        response = super().handle_request(request)
        if not self.lost:
            self.lost = True
            response.read()
            response.close()
            raise httpx.ReadError("connection reset")
        return response


def test_a_lost_response_is_repeated_with_the_same_key(deployment: Deployment) -> None:
    key = uuid4().hex
    with TaskRailClient(deployment.base_url, transport=LoseFirstResponse()) as client:
        with pytest.raises(APIConnectionError) as lost:
            client.jobs.submit("demo.sum", 2, {"values": [1]}, idempotency_key=key)
        assert lost.value.outcome_unknown
        # The job exists although the caller saw an error, and the key finds it again.
        [(stored,)] = deployment.sql("SELECT id FROM jobs")
        job = client.jobs.submit("demo.sum", 2, {"values": [1]}, idempotency_key=key)
    assert job.id == stored
    assert deployment.sql("SELECT count(*) FROM jobs") == [(1,)]


class CountingTransport(httpx.HTTPTransport):
    """Counts the requests that got an answer and those that did not."""

    answered = 0
    failed = 0

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        try:
            response = super().handle_request(request)
        except httpx.TransportError:
            self.failed += 1
            raise
        self.answered += 1
        return response


def test_waiting_continues_while_the_api_restarts(
    empty_database_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    migrate(empty_database_url, "head")
    deployment = Deployment(empty_database_url, tmp_path)
    transport = CountingTransport()
    monkeypatch.setenv("TASKRAIL_API_KEY", deployment.create_key())
    try:
        api = deployment.start_api()
        with TaskRailClient(deployment.base_url, transport=transport) as client:
            # No worker yet, so the job cannot finish before the API is back.
            job = client.jobs.submit("demo.echo", 1, {"message": "hi"})
            outcome: list[Job] = []
            waiter = threading.Thread(
                target=lambda: outcome.append(client.jobs.wait(job.id, timeout=30))
            )
            waiter.start()
            wait_until(lambda: transport.answered >= 2)
            api.terminate()
            api.wait(timeout=20)
            wait_until(lambda: transport.failed >= 2)
            deployment.start_api()
            deployment.start_worker()
            waiter.join(timeout=30)
        assert [done.state for done in outcome] == [JobState.SUCCEEDED]
    finally:
        deployment.stop()


def taskrail(deployment: Deployment, *arguments: str, exit_code: int = 0) -> Any:
    """Run the command line as its own process and return its JSON output."""
    done = subprocess.run(
        [sys.executable, "-m", "taskrail_sdk.cli", "--json", *arguments],
        capture_output=True,
        text=True,
        timeout=60,
        env={**os.environ, "TASKRAIL_BASE_URL": deployment.base_url},
    )
    assert done.returncode == exit_code, done.stderr
    return json.loads(done.stdout) if done.stdout else json.loads(done.stderr)


def test_command_line(deployment: Deployment) -> None:
    deployment.start_worker()
    run = partial(taskrail, deployment)
    assert run("health") == {"live": "alive", "ready": "ready"}

    job = run(
        "jobs", "submit", "demo.sum", "--task-version", "2", "--input", '{"values":[4]}', "--wait"
    )
    assert (job["state"], job["result"]) == ("SUCCEEDED", {"total": 4, "count": 1})
    assert [e["event_type"] for e in run("jobs", "events", job["id"])["items"]][-1] == (
        "job.succeeded"
    )
    assert len(run("jobs", "attempts", job["id"])["items"]) == 1
    missing = run("jobs", "get", str(uuid4()), exit_code=4)
    assert missing["error"]["code"] == "job_not_found"

    failing = ("jobs", "submit", "demo.fail", "--task-version", "2", "--input")
    dead = run(*failing, '{"permanent": true}', "--wait", exit_code=9)
    assert [item["id"] for item in run("jobs", "dead-letters")["items"]] == [dead["id"]]
    assert run("jobs", "redrive", dead["id"], "--yes")["original_job_id"] == dead["id"]

    later = run(*failing, "{}", "--run-at", "2100-01-01T00:00:00Z")
    refused = subprocess.run(
        [sys.executable, "-m", "taskrail_sdk.cli", "jobs", "cancel", later["id"]],
        capture_output=True,
        text=True,
        stdin=subprocess.DEVNULL,
        timeout=60,
        env={**os.environ, "TASKRAIL_BASE_URL": deployment.base_url},
    )
    assert refused.returncode == 2, refused.stderr
    assert run("jobs", "get", later["id"])["state"] == "READY"
    assert run("jobs", "cancel", later["id"], "--yes")["state"] == "CANCELLED"

    example = REPO_ROOT / "examples" / "workflows" / "parallel_totals.json"
    definition = run("workflows", "publish", str(example))
    assert run("workflows", "get", definition["id"])["name"] == "example.parallel_totals"
    flow = run(
        "workflows",
        "submit",
        "example.parallel_totals",
        "--workflow-version",
        "1",
        "--input",
        '{"values": [1, 2, 3], "pause_seconds": 0.1}',
        "--wait",
    )
    assert flow["state"] == "SUCCEEDED"
    assert run("workflows", "get-run", flow["id"])["node_counts"] == {"SUCCEEDED": 4}
    again = run("workflows", "rerun", flow["id"], "--yes")
    assert run("workflows", "wait", again["id"])["original_run_id"] == flow["id"]
    assert len(run("workflows", "list-runs")["items"]) == 2
    assert run("workflows", "cancel-run", flow["id"], "--yes", exit_code=5)

    cron = ("--task-version", "1", "--cron", "0 0 1 1 *", "--input", '{"message": "x"}')
    schedule = run("schedules", "create", "demo.echo", *cron)
    assert run("schedules", "update", schedule["id"], "--cron", "0 1 1 1 *")["enabled"]
    assert not run("schedules", "disable", schedule["id"])["enabled"]
    assert run("schedules", "enable", schedule["id"])["next_due_at"]
    assert run("schedules", "occurrences", schedule["id"])["items"] == []
    assert [item["id"] for item in run("schedules", "list")["items"]] == [schedule["id"]]
    assert [item["label"] for item in run("workers", "list")["items"]] == ["worker-a"]


def _example(deployment: Deployment, name: str) -> subprocess.Popen[str]:
    return subprocess.Popen(
        [sys.executable, "-u", str(REPO_ROOT / "examples" / f"{name}.py")],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        env={**os.environ, "TASKRAIL_BASE_URL": deployment.base_url},
    )


def _output(process: subprocess.Popen[str]) -> str:
    try:
        output, _ = process.communicate(timeout=120)
    finally:
        process.kill()
    assert process.returncode == 0, output
    return output


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("sdk/first_job", ["result: {'count': 3, 'total': 6.0}"]),
        (
            "sdk/delayed_and_retries",
            ["SUCCEEDED on attempt 3", "broken job: DEAD (task_error)", "letters: True"],
        ),
        ("sdk/cancellation", ["cancel: CANCELLED", "worker stopped it: CANCELLED"]),
        ("sdk/fan_in_workflow", ["combine  SUCCEEDED  {'count': 2, 'total': 13.0}", "rerun "]),
        (
            "sdk/error_handling",
            ["one job, True", "idempotency_conflict", "invalid_task_input", "job_not_found"],
        ),
        (
            "use_cases/email_notification",
            ["attempt 2: FAILED", "attempt 3: SUCCEEDED", "accepted by the provider"],
        ),
        ("use_cases/sales_etl", ["load             SUCCEEDED", "| west | 3", " EUR |"]),
        ("use_cases/word_count", ["different, in 6 parts", "'word': 'the'"]),
        ("use_cases/scheduled_maintenance", ["cleaned now: {", "schedule disabled again"]),
    ],
)
def test_example(deployment: Deployment, name: str, expected: list[str]) -> None:
    deployment.start_worker()
    output = _output(_example(deployment, name))
    for text in expected:
        assert text in output, output


def test_command_line_example(deployment: Deployment, tmp_path: Path) -> None:
    deployment.start_worker()
    command = tmp_path / "taskrail"
    command.write_text(f'#!/bin/sh\nexec "{sys.executable}" -m taskrail_sdk.cli "$@"\n')
    command.chmod(0o700)
    done = subprocess.run(
        [str(REPO_ROOT / "examples" / "cli_tour.sh")],
        capture_output=True,
        text=True,
        timeout=120,
        env={
            **os.environ,
            "TASKRAIL_BASE_URL": deployment.base_url,
            "PATH": f"{tmp_path}:{os.environ['PATH']}",
        },
    )
    assert done.returncode == 0, done.stderr
    for text in ("mock-", "example.parallel_totals", "worker-a"):
        assert text in done.stdout, done.stdout


def test_recurring_schedule_example(deployment: Deployment) -> None:
    deployment.start_worker()
    example = _example(deployment, "sdk/recurring_schedule")
    # Due now, instead of waiting for the next full minute.
    wait_until(lambda: deployment.sql("UPDATE schedules SET next_due_at = now() RETURNING 1"))
    output = _output(example)
    assert "first occurrence ran as job" in output, output
    assert "disabled: enabled=False" in output, output


def test_crash_recovery_example(deployment: Deployment) -> None:
    workers = {label: deployment.start_worker(label) for label in ("worker-a", "worker-b")}
    with TaskRailClient(deployment.base_url) as client:
        wait_until(lambda: len(client.workers.list().items) == 2)
    example = _example(deployment, "sdk/crash_recovery")
    assert example.stdout is not None
    label = example.stdout.readline().split()[-1]
    workers[label].kill()
    output = _output(example)
    assert "SUCCEEDED after 2 attempt(s)" in output, output
    assert f"EXPIRED on {label}" in output, output
