"""The ``taskrail`` command against a fake API: arguments, output, errors and exit codes."""

import json
import os
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest
from typer.testing import CliRunner, Result

import sdk_support as fake
from sdk_support import API_KEY, CREDENTIAL_ID, DEFINITION_ID, JOB_ID, RUN_ID, SCHEDULE_ID, FakeApi
from support import REPO_ROOT
from taskrail_sdk import TaskRailClient
from taskrail_sdk.cli import common
from taskrail_sdk.cli.app import app

J, R, S, C = str(JOB_ID), str(RUN_ID), str(SCHEDULE_ID), str(CREDENTIAL_ID)
EXAMPLE = str(REPO_ROOT / "examples" / "workflows" / "parallel_totals.json")
SUBMIT = ["jobs", "submit", "demo.sum", "--task-version", "2"]
JOBS = "/api/v1/jobs"
RUNS = "/api/v1/workflow-runs"
SCHEDULES = "/api/v1/schedules"
CREDENTIALS = "/api/v1/credentials"

type Invoke = Callable[..., Result]


@pytest.fixture
def api(monkeypatch: pytest.MonkeyPatch) -> FakeApi:
    api = FakeApi()

    def client(base_url: str, **options: Any) -> TaskRailClient:
        return TaskRailClient(base_url, transport=api.transport, **options)

    monkeypatch.setattr(common, "TaskRailClient", client)
    for name in (
        "TASKRAIL_BASE_URL",
        "TASKRAIL_JSON",
        "TASKRAIL_REQUEST_TIMEOUT",
        "TASKRAIL_ALLOW_INSECURE_HTTP",
    ):
        monkeypatch.delenv(name, raising=False)
    return api


@pytest.fixture
def invoke() -> Invoke:
    runner = CliRunner()

    def run(*arguments: str, **options: Any) -> Result:
        return runner.invoke(app, list(arguments), **options)

    return run


COMMANDS: list[tuple[list[str], str, str]] = [
    (["health"], "GET", "/health/ready"),
    (SUBMIT, "POST", JOBS),
    (["jobs", "get", J], "GET", f"{JOBS}/{J}"),
    (["jobs", "list", "--state", "DEAD"], "GET", JOBS),
    (["jobs", "attempts", J], "GET", f"{JOBS}/{J}/attempts"),
    (["jobs", "events", J], "GET", f"{JOBS}/{J}/events"),
    (["jobs", "wait", J], "GET", f"{JOBS}/{J}"),
    (["jobs", "cancel", J, "--yes"], "POST", f"{JOBS}/{J}/cancel"),
    (["jobs", "dead-letters"], "GET", "/api/v1/dead-letters"),
    (["jobs", "redrive", J, "-y"], "POST", f"{JOBS}/{J}/redrive"),
    (["workflows", "publish", EXAMPLE], "POST", "/api/v1/workflow-definitions"),
    (["workflows", "list"], "GET", "/api/v1/workflow-definitions"),
    (
        ["workflows", "get", str(DEFINITION_ID)],
        "GET",
        f"/api/v1/workflow-definitions/{DEFINITION_ID}",
    ),
    (["workflows", "submit", "test.flow", "--workflow-version", "1"], "POST", RUNS),
    (["workflows", "list-runs", "--state", "RUNNING"], "GET", RUNS),
    (["workflows", "get-run", R], "GET", f"{RUNS}/{R}"),
    (["workflows", "run-events", R], "GET", f"{RUNS}/{R}/events"),
    (["workflows", "wait", R], "GET", f"{RUNS}/{R}"),
    (["workflows", "cancel-run", R, "--yes"], "POST", f"{RUNS}/{R}/cancel"),
    (["workflows", "rerun", R, "--yes"], "POST", f"{RUNS}/{R}/rerun"),
    (
        ["schedules", "create", "demo.echo", "--task-version", "1", "--cron", "0 6 * * *"],
        "POST",
        SCHEDULES,
    ),
    (["schedules", "get", S], "GET", f"{SCHEDULES}/{S}"),
    (["schedules", "list", "--disabled"], "GET", SCHEDULES),
    (["schedules", "update", S, "--priority", "1"], "PATCH", f"{SCHEDULES}/{S}"),
    (["schedules", "enable", S], "PATCH", f"{SCHEDULES}/{S}"),
    (["schedules", "disable", S], "PATCH", f"{SCHEDULES}/{S}"),
    (["schedules", "occurrences", S], "GET", f"{SCHEDULES}/{S}/occurrences"),
    (["workers", "list"], "GET", "/api/v1/workers"),
    (["whoami"], "GET", "/api/v1/session"),
    (["credentials", "list"], "GET", CREDENTIALS),
    (["credentials", "revoke", C, "--yes"], "POST", f"{CREDENTIALS}/{C}/revoke"),
]


@pytest.mark.parametrize(("arguments", "method", "path"), COMMANDS, ids=lambda value: str(value))
def test_every_command_in_both_output_formats(
    api: FakeApi, invoke: Invoke, arguments: list[str], method: str, path: str
) -> None:
    text = invoke(*arguments)
    assert (text.exit_code, text.stderr) == (0, ""), text.output
    assert text.stdout.strip()
    assert (api.requests[-1].method, api.requests[-1].url.path) == (method, path)

    machine = invoke("--json", *arguments)
    assert (machine.exit_code, machine.stderr) == (0, ""), machine.output
    assert isinstance(json.loads(machine.stdout), dict)


def test_human_output(api: FakeApi, invoke: Invoke) -> None:
    lines = invoke("jobs", "get", J).stdout.splitlines()
    assert lines[0].split() == ["id", J]
    assert ["state", "SUCCEEDED"] in [line.split() for line in lines]
    assert 'result        {"total": 6}' in lines
    header, row = invoke("jobs", "list").stdout.splitlines()
    assert header.split() == ["ID", "TASK", "STATE", "ATTEMPTS", "QUEUE", "CREATED"]
    assert row.split()[:5] == [J, "demo.sum@2", "SUCCEEDED", "1/5", "default"]
    api.replies.append(httpx.Response(200, json=fake.page()))
    assert invoke("workers", "list").stdout == "no results\n"


def test_json_output_is_the_resource(api: FakeApi, invoke: Invoke) -> None:
    job = json.loads(invoke("--json", "jobs", "get", J).stdout)
    assert (job["id"], job["state"], job["result"]) == (J, "SUCCEEDED", {"total": 6})


def test_a_further_page_is_announced_on_stderr_and_all_follows_it(
    api: FakeApi, invoke: Invoke
) -> None:
    first = httpx.Response(200, json=fake.page(fake.job_summary(), next_cursor="second"))
    api.replies = [first]
    one = invoke("jobs", "list")
    assert "--cursor second" in one.stderr
    assert len(one.stdout.splitlines()) == 2

    api.replies = [
        httpx.Response(200, json=fake.page(fake.job_summary(), next_cursor="second")),
        httpx.Response(200, json=fake.page(fake.job_summary())),
    ]
    every = json.loads(invoke("--json", "jobs", "list", "--all").stdout)
    assert (len(every["items"]), every["next_cursor"]) == (2, None)
    assert api.requests[-1].url.params["cursor"] == "second"


def test_options_become_the_request(api: FakeApi, invoke: Invoke, tmp_path: Path) -> None:
    file = tmp_path / "input.json"
    file.write_text('{"values": [1, 2]}')
    result = invoke(
        *SUBMIT,
        "--input-file",
        str(file),
        "--queue",
        "reports",
        "--priority",
        "5",
        "--max-attempts",
        "2",
        "--execution-timeout",
        "30",
        "--retry-initial-delay",
        "0.5",
        "--retry-max-delay",
        "4",
        "--run-at",
        "2030-01-01T09:00:00Z",
        "--idempotency-key",
        "order-7",
    )
    assert result.exit_code == 0, result.output
    assert api.sent.headers["Idempotency-Key"] == "order-7"
    assert api.body() == {
        "task_name": "demo.sum",
        "task_version": 2,
        "input": {"values": [1, 2]},
        "queue": "reports",
        "priority": 5,
        "max_attempts": 2,
        "timeout_seconds": 30,
        "retry_initial_delay_seconds": 0.5,
        "retry_max_delay_seconds": 4,
        "run_at": "2030-01-01T09:00:00+00:00",
    }


@pytest.mark.parametrize("value", [{"values": [3]}, None])
def test_input_from_stdin(api: FakeApi, invoke: Invoke, value: object) -> None:
    assert invoke(*SUBMIT, "--input-file", "-", input=json.dumps(value)).exit_code == 0
    assert api.body()["input"] == value


@pytest.mark.parametrize(
    ("arguments", "message"),
    [
        (["jobs", "submit", "demo.sum"], "--task-version"),
        (["jobs", "get", "nope"], "UUID"),
        (["jobs", "list", "--state", "PAUSED"], "PAUSED"),
        ([*SUBMIT, "--input", '{"token": "s3cret"'], "not valid JSON (line 1"),
        (["schedules", "update", S, "--input", "null"], "is null"),
        ([*SUBMIT, "--input", "{}", "--input-file", "x"], "not both"),
        ([*SUBMIT, "--input-file", "/does/not/exist"], "cannot read"),
        ([*SUBMIT, "--input", '{"values": [NaN]}'], "not JSON compliant"),
        ([*SUBMIT, "--run-at", "tomorrow"], "ISO 8601"),
        ([*SUBMIT, "--run-at", "2030-01-01T09:00:00"], "time zone"),
        ([*SUBMIT, "--idempotency-key", "a b"], "idempotency key"),
        (["--base-url", "nope", "health"], "base_url"),
        (["--request-timeout", "0", "health"], "timeout"),
        (["jobs", "wait", J, "--wait-timeout", "-1"], "timeout"),
        ([*SUBMIT, "--wait", "--wait-timeout", "-1"], "timeout"),
        (
            [
                "workflows",
                "submit",
                "test.flow",
                "--workflow-version",
                "1",
                "--wait",
                "--wait-timeout",
                "nan",
            ],
            "timeout",
        ),
        (["schedules", "update", S], "nothing to change"),
        (["workflows", "publish", str(REPO_ROOT / "alembic.ini")], "not a workflow definition"),
    ],
)
def test_invalid_arguments_exit_2_without_a_request(
    api: FakeApi, invoke: Invoke, arguments: list[str], message: str
) -> None:
    result = invoke(*arguments)
    assert result.exit_code == 2, result.output
    assert message in result.stderr
    assert result.stdout == ""
    assert "s3cret" not in result.output
    assert api.requests == []


def test_a_misspelled_definition_field_is_named_without_the_values(
    api: FakeApi, invoke: Invoke, tmp_path: Path
) -> None:
    file = tmp_path / "flow.json"
    node = {"id": "a", "task_name": "demo.echo", "task_version": 1, "depend_on": ["s3cret"]}
    file.write_text(json.dumps({"name": "test.flow", "version": 1, "nodes": [node]}))
    result = invoke("workflows", "publish", str(file))
    assert result.exit_code == 2
    assert "nodes.0.depend_on" in result.stderr
    assert "s3cret" not in result.output


@pytest.mark.parametrize(
    ("reply", "arguments", "exit_code"),
    [
        (httpx.Response(400, json=fake.error("invalid_cursor")), ["jobs", "list"], 3),
        (httpx.Response(422, json=fake.error("unknown_task")), SUBMIT, 3),
        (httpx.Response(404, json=fake.error("job_not_found")), ["jobs", "get", J], 4),
        (httpx.Response(409, json=fake.error("conflict")), SUBMIT, 5),
        (httpx.ConnectError("refused"), SUBMIT, 6),
        (httpx.ReadTimeout("slow"), ["jobs", "get", J], 6),
        (httpx.ReadTimeout("slow"), SUBMIT, 7),
        (httpx.Response(503, json=fake.error("storage_unavailable")), SUBMIT, 7),
        (httpx.Response(503, json=fake.error("storage_unavailable")), ["jobs", "get", J], 1),
        (httpx.Response(200, text="<html>"), ["jobs", "get", J], 1),
    ],
)
def test_exit_codes(
    api: FakeApi,
    invoke: Invoke,
    reply: httpx.Response | Exception,
    arguments: list[str],
    exit_code: int,
) -> None:
    api.replies = [reply]
    result = invoke(*arguments)
    assert result.exit_code == exit_code, result.output
    assert result.stdout == ""
    assert result.stderr.startswith("error: ")
    assert len(api.requests) == 1


def test_an_unknown_outcome_says_how_to_repeat_safely(api: FakeApi, invoke: Invoke) -> None:
    api.replies = [httpx.ReadTimeout("slow"), httpx.ReadTimeout("slow")]
    with_key = invoke(*SUBMIT, "--idempotency-key", "order-9")
    assert "may or may not" in with_key.stderr
    assert "same --idempotency-key" in with_key.stderr
    without = invoke(*SUBMIT)
    assert "can create a duplicate" in without.stderr


def test_errors_as_json(api: FakeApi, invoke: Invoke) -> None:
    details = [{"loc": ["input", "values"], "message": "Field required", "type": "missing"}]
    body = fake.error("invalid_task_input", "does not match", details=details)
    api.replies = [httpx.Response(422, json=body), httpx.Response(422, json=body)]
    result = invoke("--json", *SUBMIT)
    assert result.stdout == ""
    assert json.loads(result.stderr)["error"] == {
        "type": "InvalidRequestError",
        "message": "HTTP 422 invalid_task_input: does not match (request id req-1)",
        "status": 422,
        "code": "invalid_task_input",
        "request_id": "req-1",
        "details": details,
        "outcome_unknown": False,
    }
    assert "  input.values: Field required" in invoke(*SUBMIT).stderr


@pytest.mark.parametrize(
    "arguments",
    [
        ["jobs", "cancel", J],
        ["jobs", "redrive", J],
        ["workflows", "cancel-run", R],
        ["workflows", "rerun", R],
    ],
)
def test_consequential_commands_ask_first(
    api: FakeApi, invoke: Invoke, monkeypatch: pytest.MonkeyPatch, arguments: list[str]
) -> None:
    unattended = invoke(*arguments, input="y\n")
    assert (unattended.exit_code, api.requests) == (2, [])
    assert "--yes" in unattended.stderr

    monkeypatch.setattr(common, "is_interactive", lambda: True)
    refused = invoke(*arguments, input="n\n")
    assert (refused.exit_code, api.requests, refused.stdout) == (1, [], "")
    assert "nothing was changed" in refused.stderr

    accepted = invoke(*arguments, input="y\n")
    assert accepted.exit_code == 0, accepted.output
    assert len(api.requests) == 1


@pytest.mark.parametrize(
    ("arguments", "state", "exit_code"),
    [
        ([*SUBMIT, "--wait"], "SUCCEEDED", 0),
        ([*SUBMIT, "--wait"], "DEAD", 9),
        (["jobs", "wait", J], "CANCELLED", 9),
    ],
)
def test_waiting_for_a_job(
    api: FakeApi, invoke: Invoke, arguments: list[str], state: str, exit_code: int
) -> None:
    finished = httpx.Response(200, json=fake.job(state=state))
    submitted = [httpx.Response(202, json=fake.job(state="READY"))]
    api.replies = [*(submitted if "submit" in arguments else []), finished]
    result = invoke("--json", *arguments)
    assert result.exit_code == exit_code, result.output
    assert json.loads(result.stdout)["state"] == state


def test_giving_up_waiting_names_the_job(api: FakeApi, invoke: Invoke) -> None:
    ready = httpx.Response(200, json=fake.job(state="READY"))
    api.replies = [httpx.Response(202, json=fake.job(state="READY")), ready]
    result = invoke(*SUBMIT, "--wait", "--wait-timeout", "0")
    assert result.exit_code == 8, result.output
    assert f"submitted job {J}" in result.stderr
    assert f"stopped waiting for job {J}" in result.stderr


def test_json_poll_error_after_submission_preserves_the_known_id(
    api: FakeApi, invoke: Invoke
) -> None:
    api.replies = [httpx.Response(202, json=fake.job(state="READY")), httpx.ConnectError("down")]
    result = invoke("--json", *SUBMIT, "--wait")
    assert result.exit_code == 6
    assert not result.stdout
    assert json.loads(result.stderr)["error"]["submitted_id"] == J


def test_waiting_for_a_run_that_fails(api: FakeApi, invoke: Invoke) -> None:
    api.replies = [httpx.Response(200, json=fake.run(state="FAILED"))]
    assert invoke("workflows", "wait", R).exit_code == 9


def test_connection_settings_come_from_flags_or_the_environment(
    api: FakeApi, invoke: Invoke, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("TASKRAIL_BASE_URL", "http://from-environment.test")
    monkeypatch.setenv("TASKRAIL_REQUEST_TIMEOUT", "3")
    monkeypatch.setenv("TASKRAIL_JSON", "1")
    result = invoke("jobs", "get", J)
    assert json.loads(result.stdout)["id"] == J
    assert api.requests[-1].url.host == "from-environment.test"
    assert api.requests[-1].extensions["timeout"]["read"] == 3
    invoke("--base-url", "http://from-flag.test", "jobs", "get", J)
    assert api.requests[-1].url.host == "from-flag.test"


def test_a_password_in_the_address_is_not_printed(api: FakeApi, invoke: Invoke) -> None:
    api.replies = [httpx.ConnectError("refused"), httpx.ConnectError("refused")]
    for output in ([], ["--json"]):
        result = invoke("--base-url", "http://me:s3cret@taskrail.test", *output, "health")
        assert result.exit_code == 6
        assert "s3cret" not in result.output


def test_stored_values_cannot_control_the_terminal(api: FakeApi, invoke: Invoke) -> None:
    hostile = "\x1b]0;owned\x07\x1b[2J\r\n\x9b"
    attempt = fake.attempt(error_detail=hostile)
    api.replies = [
        httpx.Response(200, json=fake.job(result=hostile, latest_attempt=attempt)),
        httpx.Response(404, json=fake.error("job_not_found", hostile)),
    ]
    for result in (invoke("jobs", "get", J), invoke("jobs", "get", J)):
        printed = result.output.replace("\n", "")
        assert printed.isprintable(), printed


def test_version_and_help(invoke: Invoke) -> None:
    assert invoke("--version").stdout.startswith("taskrail-sdk ")
    help_text = invoke("--help").stdout
    for group in ("jobs", "workflows", "schedules", "workers", "health"):
        assert group in help_text


@pytest.mark.parametrize(("arguments", "exit_code"), [(["health"], 6), (SUBMIT, 6)])
def test_without_a_running_server(arguments: list[str], exit_code: int) -> None:
    """The real program, with nothing listening on port 1."""
    done = subprocess.run(
        [sys.executable, "-m", "taskrail_sdk.cli", "--base-url", "http://127.0.0.1:1", *arguments],
        capture_output=True,
        text=True,
        timeout=30,
        env={**os.environ, "NO_PROXY": "127.0.0.1"},
    )
    assert done.returncode == exit_code, done.stderr
    assert done.stdout == ""
    assert "could not connect to http://127.0.0.1:1" in done.stderr
    assert "Traceback" not in done.stderr


@pytest.mark.parametrize(
    "arguments",
    [
        ["credentials", "create", "ci", "--role", "submitter", "--expires-in-days", "30"],
        ["credentials", "rotate", C, "--grace-seconds", "60", "--yes"],
    ],
)
def test_a_new_key_is_alone_on_stdout(api: FakeApi, invoke: Invoke, arguments: list[str]) -> None:
    text = invoke(*arguments)
    assert (text.exit_code, text.stdout) == (0, f"{API_KEY}\n")
    assert API_KEY not in text.stderr
    machine = invoke("--json", *arguments)
    assert (json.loads(machine.stdout)["api_key"], machine.stderr) == (API_KEY, "")


def test_the_key_is_an_environment_variable_and_not_an_option(
    api: FakeApi, invoke: Invoke, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Options are visible to every user of the machine and end up in the shell history.
    assert invoke("--api-key", API_KEY, "whoami").exit_code == 2
    assert invoke("whoami").exit_code == 0
    assert "Authorization" not in api.requests[-1].headers

    monkeypatch.setenv("TASKRAIL_API_KEY", API_KEY)
    assert invoke("whoami").exit_code == 0
    assert api.requests[-1].headers["Authorization"] == f"Bearer {API_KEY}"

    refused = invoke("--base-url", "http://taskrail.test", "whoami")
    assert refused.exit_code == 2
    assert "without encryption" in refused.stderr
    allowed = invoke("--base-url", "http://taskrail.test", "--allow-insecure-http", "whoami")
    assert allowed.exit_code == 0


def test_refused_credentials_say_what_to_do(api: FakeApi, invoke: Invoke) -> None:
    api.replies = [
        httpx.Response(401, json=fake.error("authentication_required")),
        httpx.Response(
            403,
            json=fake.error("permission_denied", "the role viewer does not include jobs:submit"),
        ),
    ]
    missing = invoke("jobs", "list")
    assert missing.exit_code == 3
    assert "Set TASKRAIL_API_KEY" in missing.stderr
    forbidden = invoke(*SUBMIT)
    assert forbidden.exit_code == 3
    assert "viewer does not include jobs:submit" in forbidden.stderr
    assert "may or may not" not in forbidden.stderr


def test_revoking_asks_first(api: FakeApi, invoke: Invoke) -> None:
    refused = invoke("credentials", "revoke", C)
    assert refused.exit_code == 2
    assert api.requests == []
