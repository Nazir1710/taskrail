"""The SDK against a fake API: what it sends, what it returns and what it raises."""

import json
import math
import traceback
from collections.abc import Callable
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from uuid import UUID

import httpx
import pytest
from pydantic import ValidationError

import sdk_support as fake
from sdk_support import API_KEY, CREDENTIAL_ID, DEFINITION_ID, JOB_ID, RUN_ID, SCHEDULE_ID, FakeApi
from support import REPO_ROOT
from taskrail_sdk import (
    APIConnectionError,
    APIError,
    APITimeoutError,
    AuthenticationError,
    ConflictError,
    InvalidRequestError,
    JobState,
    NotFoundError,
    PermissionDeniedError,
    RateLimitError,
    Role,
    ServerError,
    TaskRailClient,
    TaskRailError,
    UnexpectedResponseError,
    WorkflowDefinition,
    WorkflowNode,
    WorkflowRunState,
    node_output,
    paginate,
    run_input,
)

JOBS = "/api/v1/jobs"
RUNS = "/api/v1/workflow-runs"
SCHEDULES = "/api/v1/schedules"
DEFINITIONS = "/api/v1/workflow-definitions"
CREDENTIALS = "/api/v1/credentials"
EXAMPLE = REPO_ROOT / "examples" / "workflows" / "parallel_totals.json"
DEFINITION = WorkflowDefinition(
    name="test.flow",
    version=1,
    nodes=[WorkflowNode(id="load", task_name="demo.sum", task_version=2)],
)


def connect(api: FakeApi, base_url: str = fake.BASE_URL, **options: Any) -> TaskRailClient:
    return TaskRailClient(base_url, transport=api.transport, **options)


type Call = Callable[[TaskRailClient], object]

# Every operation: the call, then the method, path and query of the one request it makes.
OPERATIONS: dict[str, tuple[Call, str, str, dict[str, str]]] = {
    "live": (lambda c: c.live(), "GET", "/health/live", {}),
    "ready": (lambda c: c.ready(), "GET", "/health/ready", {}),
    "overview": (lambda c: c.overview(), "GET", "/api/v1/overview", {}),
    "tasks": (lambda c: c.tasks(), "GET", "/api/v1/tasks", {}),
    "whoami": (lambda c: c.whoami(), "GET", "/api/v1/session", {}),
    "statistics": (lambda c: c.statistics("6h"), "GET", "/api/v1/statistics", {"window": "6h"}),
    "credentials.create": (
        lambda c: c.credentials.create("ci", Role.SUBMITTER),
        "POST",
        CREDENTIALS,
        {},
    ),
    "credentials.list": (
        lambda c: c.credentials.list(limit=2, cursor="c"),
        "GET",
        CREDENTIALS,
        {"limit": "2", "cursor": "c"},
    ),
    "credentials.rotate": (
        lambda c: c.credentials.rotate(CREDENTIAL_ID),
        "POST",
        f"{CREDENTIALS}/{CREDENTIAL_ID}/rotate",
        {},
    ),
    "credentials.revoke": (
        lambda c: c.credentials.revoke(CREDENTIAL_ID),
        "POST",
        f"{CREDENTIALS}/{CREDENTIAL_ID}/revoke",
        {},
    ),
    "jobs.submit": (lambda c: c.jobs.submit("demo.sum", 2), "POST", JOBS, {}),
    "jobs.get": (lambda c: c.jobs.get(str(JOB_ID)), "GET", f"{JOBS}/{JOB_ID}", {}),
    "jobs.list": (
        lambda c: c.jobs.list(
            state=JobState.DEAD,
            queue="default",
            task_name="demo.sum",
            original_job_id=JOB_ID,
            limit=2,
            cursor="abc",
        ),
        "GET",
        JOBS,
        {
            "state": "DEAD",
            "queue": "default",
            "task_name": "demo.sum",
            "original_job_id": str(JOB_ID),
            "limit": "2",
            "cursor": "abc",
        },
    ),
    "jobs.list_attempts": (
        lambda c: c.jobs.list_attempts(JOB_ID, limit=1, after=0),
        "GET",
        f"{JOBS}/{JOB_ID}/attempts",
        {"limit": "1", "after": "0"},
    ),
    "jobs.list_events": (
        lambda c: c.jobs.list_events(JOB_ID, limit=1, after=2),
        "GET",
        f"{JOBS}/{JOB_ID}/events",
        {"limit": "1", "after": "2"},
    ),
    "jobs.cancel": (lambda c: c.jobs.cancel(JOB_ID), "POST", f"{JOBS}/{JOB_ID}/cancel", {}),
    "jobs.redrive": (lambda c: c.jobs.redrive(JOB_ID), "POST", f"{JOBS}/{JOB_ID}/redrive", {}),
    "jobs.list_dead_letters": (
        lambda c: c.jobs.list_dead_letters(
            queue="default", task_name="demo.fail", error_code="task_error", limit=1, cursor="c"
        ),
        "GET",
        "/api/v1/dead-letters",
        {
            "queue": "default",
            "task_name": "demo.fail",
            "error_code": "task_error",
            "limit": "1",
            "cursor": "c",
        },
    ),
    "jobs.wait": (lambda c: c.jobs.wait(JOB_ID), "GET", f"{JOBS}/{JOB_ID}", {}),
    "workflows.publish": (
        lambda c: c.workflows.publish(DEFINITION),
        "POST",
        DEFINITIONS,
        {},
    ),
    "workflows.list_definitions": (
        lambda c: c.workflows.list_definitions(name="test.flow", version=1, limit=2, cursor="c"),
        "GET",
        DEFINITIONS,
        {"name": "test.flow", "version": "1", "limit": "2", "cursor": "c"},
    ),
    "workflows.get_definition": (
        lambda c: c.workflows.get_definition(DEFINITION_ID),
        "GET",
        f"{DEFINITIONS}/{DEFINITION_ID}",
        {},
    ),
    "workflows.submit": (lambda c: c.workflows.submit("test.flow", 1), "POST", RUNS, {}),
    "workflows.list_runs": (
        lambda c: c.workflows.list_runs(
            state=WorkflowRunState.FAILED,
            workflow_name="test.flow",
            workflow_version=1,
            original_run_id=RUN_ID,
            limit=2,
            cursor="c",
        ),
        "GET",
        RUNS,
        {
            "state": "FAILED",
            "workflow_name": "test.flow",
            "workflow_version": "1",
            "original_run_id": str(RUN_ID),
            "limit": "2",
            "cursor": "c",
        },
    ),
    "workflows.get_run": (lambda c: c.workflows.get_run(RUN_ID), "GET", f"{RUNS}/{RUN_ID}", {}),
    "workflows.cancel_run": (
        lambda c: c.workflows.cancel_run(RUN_ID),
        "POST",
        f"{RUNS}/{RUN_ID}/cancel",
        {},
    ),
    "workflows.rerun": (
        lambda c: c.workflows.rerun(RUN_ID),
        "POST",
        f"{RUNS}/{RUN_ID}/rerun",
        {},
    ),
    "workflows.list_run_events": (
        lambda c: c.workflows.list_run_events(RUN_ID, limit=3, cursor="c"),
        "GET",
        f"{RUNS}/{RUN_ID}/events",
        {"limit": "3", "cursor": "c"},
    ),
    "workflows.wait": (lambda c: c.workflows.wait(RUN_ID), "GET", f"{RUNS}/{RUN_ID}", {}),
    "schedules.create": (
        lambda c: c.schedules.create("demo.echo", 1, cron_expression="0 6 * * *"),
        "POST",
        SCHEDULES,
        {},
    ),
    "schedules.get": (
        lambda c: c.schedules.get(SCHEDULE_ID),
        "GET",
        f"{SCHEDULES}/{SCHEDULE_ID}",
        {},
    ),
    "schedules.list": (
        lambda c: c.schedules.list(enabled=False, limit=2, cursor="c"),
        "GET",
        SCHEDULES,
        {"enabled": "false", "limit": "2", "cursor": "c"},
    ),
    "schedules.update": (
        lambda c: c.schedules.update(SCHEDULE_ID, priority=1),
        "PATCH",
        f"{SCHEDULES}/{SCHEDULE_ID}",
        {},
    ),
    "schedules.enable": (
        lambda c: c.schedules.enable(SCHEDULE_ID),
        "PATCH",
        f"{SCHEDULES}/{SCHEDULE_ID}",
        {},
    ),
    "schedules.disable": (
        lambda c: c.schedules.disable(SCHEDULE_ID),
        "PATCH",
        f"{SCHEDULES}/{SCHEDULE_ID}",
        {},
    ),
    "schedules.list_occurrences": (
        lambda c: c.schedules.list_occurrences(SCHEDULE_ID, limit=2, cursor="next"),
        "GET",
        f"{SCHEDULES}/{SCHEDULE_ID}/occurrences",
        {"limit": "2", "cursor": "next"},
    ),
    "workers.list": (
        lambda c: c.workers.list(limit=5, cursor="c"),
        "GET",
        "/api/v1/workers",
        {"limit": "5", "cursor": "c"},
    ),
}


@pytest.mark.parametrize("name", OPERATIONS)
def test_operation_sends_one_request_and_parses_the_response(name: str) -> None:
    call, method, path, query = OPERATIONS[name]
    api = FakeApi()
    with connect(api) as client:
        response = call(client)
    assert (api.sent.method, api.sent.url.path) == (method, path)
    assert dict(api.sent.url.params) == query
    assert response is not None


def test_responses_are_typed_and_unknown_fields_are_ignored() -> None:
    api = FakeApi(httpx.Response(200, json=fake.job(added_in_a_later_version=1)))
    with connect(api) as client:
        job = client.jobs.get(JOB_ID)
        run = client.workflows.get_run(RUN_ID)
    assert (job.id, job.state, job.result) == (JOB_ID, JobState.SUCCEEDED, {"total": 6})
    assert job.created_at.utcoffset() == timedelta(0)
    assert job.latest_attempt is not None
    assert isinstance(job.latest_attempt.worker_id, UUID)
    assert run.node("load").state is JobState.SUCCEEDED
    with pytest.raises(KeyError):
        run.node("absent")


def test_only_what_was_passed_is_sent() -> None:
    api = FakeApi()
    with connect(api) as client:
        client.jobs.submit("demo.sum", 2)
    assert api.body() == {"task_name": "demo.sum", "task_version": 2}
    assert "idempotency-key" not in api.sent.headers


def test_submission_with_every_option() -> None:
    api = FakeApi()
    run_at = datetime(2030, 1, 1, 9, tzinfo=timezone(timedelta(hours=2)))
    with connect(api) as client:
        client.jobs.submit(
            "demo.sum",
            2,
            {"values": [1]},
            run_at=run_at,
            idempotency_key="order-1",
            queue="reports",
            priority=10,
            max_attempts=3,
            timeout_seconds=30,
            retry_initial_delay_seconds=0.5,
            retry_max_delay_seconds=5,
        )
    assert api.sent.headers["Idempotency-Key"] == "order-1"
    assert api.body() == {
        "task_name": "demo.sum",
        "task_version": 2,
        "input": {"values": [1]},
        "run_at": "2030-01-01T09:00:00+02:00",
        "queue": "reports",
        "priority": 10,
        "max_attempts": 3,
        "timeout_seconds": 30,
        "retry_initial_delay_seconds": 0.5,
        "retry_max_delay_seconds": 5,
    }


@pytest.mark.parametrize(
    "call",
    [
        lambda c: c.jobs.redrive(JOB_ID, idempotency_key="key-1"),
        lambda c: c.workflows.submit("test.flow", 1, idempotency_key="key-1"),
        lambda c: c.workflows.rerun(RUN_ID, idempotency_key="key-1"),
        lambda c: c.schedules.create(
            "demo.echo", 1, cron_expression="0 6 * * *", idempotency_key="key-1"
        ),
    ],
)
def test_idempotency_key_is_sent(call: Call) -> None:
    api = FakeApi()
    with connect(api) as client:
        call(client)
    assert api.sent.headers["Idempotency-Key"] == "key-1"


def test_schedule_requests() -> None:
    api = FakeApi()
    with connect(api) as client:
        client.schedules.create(
            "demo.echo",
            1,
            {"message": "hi"},
            cron_expression="0 6 * * *",
            misfire_grace_seconds=60,
            enabled=False,
            priority=1,
        )
        client.schedules.update(SCHEDULE_ID, input={"message": "new"}, queue="reports")
        client.schedules.enable(SCHEDULE_ID)
        client.schedules.disable(SCHEDULE_ID)
    create, update, enable, disable = [json.loads(request.content) for request in api.requests]
    assert create == {
        "task_name": "demo.echo",
        "task_version": 1,
        "input": {"message": "hi"},
        "cron_expression": "0 6 * * *",
        "misfire_grace_seconds": 60,
        "enabled": False,
        "priority": 1,
    }
    assert update == {"input": {"message": "new"}, "queue": "reports"}
    assert (enable, disable) == ({"enabled": True}, {"enabled": False})


def test_a_definition_file_is_published_as_written() -> None:
    api = FakeApi()
    text = EXAMPLE.read_text()
    with connect(api) as client:
        client.workflows.publish(WorkflowDefinition.model_validate_json(text))
    assert api.body() == json.loads(text)


def test_references_have_the_form_that_the_server_reads() -> None:
    assert run_input("customer", 0) == {"$ref": {"source": "run_input", "path": ["customer", 0]}}
    assert node_output("load", "total") == {
        "$ref": {"source": "node_output", "node": "load", "path": ["total"]}
    }


def test_a_misspelled_field_in_a_definition_is_refused() -> None:
    with pytest.raises(ValidationError, match="depend_on") as refused:
        WorkflowNode.model_validate(
            {"id": "a", "task_name": "demo.echo", "task_version": 1, "depend_on": ["s3cret"]}
        )
    assert "s3cret" not in str(refused.value)


@pytest.mark.parametrize(
    ("call", "problem"),
    [
        (lambda c: c.jobs.get("../schedules"), "badly formed"),
        (lambda c: c.jobs.submit("demo.sum", 2, idempotency_key="with space"), "idempotency"),
        (lambda c: c.jobs.submit("demo.sum", 2, idempotency_key="a\r\nX: y"), "idempotency"),
        (lambda c: c.jobs.submit("demo.sum", 2, idempotency_key=""), "idempotency"),
        (lambda c: c.jobs.submit("demo.sum", 2, {"values": [math.nan]}), "not JSON compliant"),
        (lambda c: c.jobs.wait(JOB_ID, timeout=-1), "timeout"),
        (lambda c: c.jobs.wait(JOB_ID, timeout=math.inf), "timeout"),
        (lambda c: c.jobs.wait(JOB_ID, poll_interval=0), "poll_interval"),
    ],
)
def test_an_invalid_value_is_refused_before_anything_is_sent(call: Call, problem: str) -> None:
    api = FakeApi()
    with connect(api) as client, pytest.raises(ValueError, match=problem):
        call(client)
    assert api.requests == []


@pytest.mark.parametrize(
    "base_url",
    [
        "localhost:8000",
        "ftp://localhost",
        "http://",
        "http://localhost?token=x",
        "http://localhost:port",
    ],
)
def test_an_unusable_base_url_is_refused(base_url: str) -> None:
    with pytest.raises(ValueError, match="base_url"):
        TaskRailClient(base_url)


@pytest.mark.parametrize("timeout", [0, -1, math.inf, math.nan])
def test_the_request_timeout_must_be_positive(timeout: float) -> None:
    with pytest.raises(ValueError, match="timeout"):
        TaskRailClient(fake.BASE_URL, timeout=timeout)


def test_a_path_in_the_base_url_is_kept() -> None:
    api = FakeApi(httpx.Response(200, json=fake.job()))
    with connect(api, "http://gateway.test/taskrail/") as client:
        client.jobs.get(JOB_ID)
    assert str(api.sent.url) == f"http://gateway.test/taskrail{JOBS}/{JOB_ID}"


def test_timeout_and_headers_reach_httpx() -> None:
    api = FakeApi()
    with connect(api, timeout=3, headers={"X-Team": "data"}) as client:
        client.live()
    assert api.sent.extensions["timeout"] == {"connect": 3, "read": 3, "write": 3, "pool": 3}
    assert api.sent.headers["X-Team"] == "data"
    assert api.sent.headers["User-Agent"].startswith("taskrail-sdk/")


@pytest.mark.parametrize(
    ("status", "error_type"),
    [
        (400, InvalidRequestError),
        (401, AuthenticationError),
        (403, PermissionDeniedError),
        (404, NotFoundError),
        (405, APIError),
        (409, ConflictError),
        (413, InvalidRequestError),
        (422, InvalidRequestError),
        (429, RateLimitError),
        (500, ServerError),
        (503, ServerError),
    ],
)
def test_error_responses(status: int, error_type: type[APIError]) -> None:
    body = fake.error("some_code", "a message", details=[{"loc": ["input"], "message": "m"}])
    api = FakeApi(httpx.Response(status, json=body, headers={"Retry-After": "7"}))
    with connect(api) as client, pytest.raises(APIError) as caught:
        client.jobs.submit("demo.sum", 2, idempotency_key="key-1")
    error = caught.value
    assert type(error) is error_type
    assert (error.status_code, error.code, error.message) == (status, "some_code", "a message")
    assert (error.request_id, error.details) == ("req-1", body["details"])
    assert str(error) == f"HTTP {status} some_code: a message (request id req-1)"
    # A 4xx says that nothing happened. A 5xx does not.
    assert (error.outcome_unknown, error.idempotency_key) == (status >= 500, "key-1")
    assert len(api.requests) == 1
    if isinstance(error, RateLimitError):
        assert error.retry_after == 7


def test_a_proxy_error_page_is_reported_without_its_content() -> None:
    page = httpx.Response(502, text="<html>internal host s3cret</html>")
    with connect(FakeApi(page)) as client, pytest.raises(ServerError) as caught:
        client.jobs.get(JOB_ID)
    assert (caught.value.code, str(caught.value)) == (None, "HTTP 502")
    assert not caught.value.outcome_unknown


@pytest.mark.parametrize(
    "reply",
    [
        httpx.Response(200, text="<html>s3cret</html>"),
        httpx.Response(200, json=fake.job(state="PAUSED", result="s3cret")),
        httpx.Response(200, json={"result": "s3cret"}),
    ],
)
def test_an_unexpected_response_does_not_quote_it(reply: httpx.Response) -> None:
    with connect(FakeApi(reply)) as client, pytest.raises(UnexpectedResponseError) as caught:
        client.jobs.cancel(JOB_ID)
    assert "s3cret" not in str(caught.value)
    assert caught.value.__cause__ is None
    assert (caught.value.status_code, caught.value.outcome_unknown) == (200, True)


def test_redirects_are_not_followed() -> None:
    api = FakeApi(httpx.Response(307, headers={"Location": "http://elsewhere.test/"}))
    with connect(api) as client, pytest.raises(UnexpectedResponseError, match="redirect") as seen:
        client.jobs.submit("demo.sum", 2)
    assert (len(api.requests), seen.value.outcome_unknown) == (1, True)


@pytest.mark.parametrize(
    ("failure", "error_type", "sent"),
    [
        (httpx.ConnectError("refused"), APIConnectionError, False),
        (httpx.ConnectTimeout("slow"), APITimeoutError, False),
        (httpx.PoolTimeout("busy"), APITimeoutError, False),
        (httpx.ReadTimeout("slow"), APITimeoutError, True),
        (httpx.WriteTimeout("slow"), APITimeoutError, True),
        (httpx.ReadError("reset"), APIConnectionError, True),
        (httpx.RemoteProtocolError("closed"), APIConnectionError, True),
    ],
)
def test_no_response(failure: Exception, error_type: type[Exception], sent: bool) -> None:
    calls: list[tuple[Call, bool]] = [
        (lambda c: c.jobs.submit("demo.sum", 2, idempotency_key="key-1"), True),
        (lambda c: c.jobs.get(JOB_ID), False),
    ]
    for call, changes in calls:
        api = FakeApi(failure)
        with connect(api) as client, pytest.raises(APIConnectionError) as caught:
            call(client)
        assert type(caught.value) is error_type
        assert caught.value.__cause__ is None
        assert caught.value.outcome_unknown is (changes and sent)
        assert caught.value.idempotency_key == ("key-1" if changes else None)
        # Nothing is repeated behind the caller's back.
        assert len(api.requests) == 1


def test_a_password_in_the_base_url_is_used_and_never_shown(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level("INFO", logger="httpx")
    url = "http://operator:s3cret@taskrail.test"
    api = FakeApi(httpx.ConnectError("refused"), httpx.Response(200, text="not json"))
    with connect(api, url) as client:
        for expected in (APIConnectionError, UnexpectedResponseError):
            with pytest.raises(expected) as caught:
                client.live()
            assert "s3cret" not in str(caught.value)
            assert "http://taskrail.test" in str(caught.value)
    assert api.requests[0].headers["Authorization"].startswith("Basic ")
    assert "s3cret" not in caplog.text
    assert "operator" not in str(api.requests[0].url)


def test_auth_is_handed_to_httpx() -> None:
    api = FakeApi()
    with connect(api, auth=httpx.BasicAuth("operator", "s3cret")) as client:
        client.live()
    assert api.sent.headers["Authorization"].startswith("Basic ")


LOCAL = "http://127.0.0.1:8000"


def test_the_key_comes_from_the_argument_the_variable_or_the_file(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    def sent_key(**options: Any) -> str | None:
        api = FakeApi()
        with connect(api, LOCAL, **options) as client:
            client.overview()
        value: str | None = api.sent.headers.get("Authorization")
        return value

    assert sent_key() is None
    key_file = tmp_path / "key"
    key_file.write_text(f"{'trk_' + 'f' * 43}\n")
    monkeypatch.setenv("TASKRAIL_API_KEY_FILE", str(key_file))
    assert sent_key() == "Bearer trk_" + "f" * 43
    monkeypatch.setenv("TASKRAIL_API_KEY", API_KEY)
    assert sent_key() == f"Bearer {API_KEY}"
    assert sent_key(api_key="trk_" + "a" * 43) == "Bearer trk_" + "a" * 43
    # Another identity replaces the one of the environment instead of mixing with it.
    assert sent_key(auth=httpx.BasicAuth("gateway", "x")) != f"Bearer {API_KEY}"
    assert sent_key(headers={"authorization": "Token x"}) == "Token x"


@pytest.mark.parametrize(
    "options",
    [
        {"auth": httpx.BasicAuth("gateway", "x")},
        {"headers": {"Authorization": "Token x"}},
    ],
)
def test_two_identities_are_refused(options: dict[str, Any]) -> None:
    with pytest.raises(ValueError, match="not both"):
        connect(FakeApi(), LOCAL, api_key=API_KEY, **options)


@pytest.mark.parametrize(
    ("url", "allowed"),
    [
        ("http://127.0.0.1:8000", True),
        ("http://localhost:8000", True),
        ("http://[::1]:8000", True),
        ("https://taskrail.test", True),
        ("http://taskrail.test", False),
        ("http://127.0.0.1.taskrail.test", False),
        ("http://10.0.0.5", False),
    ],
)
def test_a_key_is_not_sent_without_encryption(url: str, allowed: bool) -> None:
    if allowed:
        connect(FakeApi(), url, api_key=API_KEY).close()
        return
    with pytest.raises(ValueError, match="without encryption") as caught:
        connect(FakeApi(), url, api_key=API_KEY)
    assert API_KEY not in str(caught.value)
    connect(FakeApi(), url, api_key=API_KEY, allow_insecure_http=True).close()


def test_keys_are_not_shown(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level("DEBUG")
    mangled = API_KEY + "\n x"
    with pytest.raises(ValueError, match="does not hold a TaskRail API key") as refused:
        connect(FakeApi(), LOCAL, api_key=mangled)
    assert API_KEY not in str(refused.value)

    api = FakeApi(
        httpx.Response(401, json=fake.error("invalid_credentials")),
        httpx.Response(201, json=fake.credential(api_key=API_KEY)),
        httpx.Response(201, json={"api_key": API_KEY}),
    )
    with connect(api, LOCAL, api_key=API_KEY) as client:
        with pytest.raises(AuthenticationError) as failure:
            client.jobs.submit("demo.sum", 2)
        issued = client.credentials.create("ci", "submitter")
        with pytest.raises(UnexpectedResponseError) as unexpected:
            client.credentials.create("ci", "submitter")
        shown = "".join(traceback.format_exception(unexpected.value))
        shown += f"{failure.value!r} {issued!r} {issued} {vars(client)} {caplog.text}"
    assert not failure.value.outcome_unknown
    assert unexpected.value.outcome_unknown
    assert len(api.requests) == 3
    assert API_KEY not in shown
    assert issued.api_key.get_secret_value() == API_KEY


def test_credential_requests() -> None:
    api = FakeApi()
    expires = datetime(2030, 1, 1, tzinfo=UTC)
    with connect(api) as client:
        client.credentials.create("ci", Role.SUBMITTER, expires_at=expires)
        client.credentials.rotate(CREDENTIAL_ID, grace_seconds=60)
    create, rotate = [json.loads(request.content) for request in api.requests]
    assert create == {"name": "ci", "role": "submitter", "expires_at": "2030-01-01T00:00:00+00:00"}
    assert rotate == {"grace_seconds": 60}


def test_mutation_is_never_replayed_by_challenge_authentication() -> None:
    challenge = httpx.Response(
        401, headers={"WWW-Authenticate": 'Digest realm="gateway", nonce="test", qop="auth"'}
    )
    api = FakeApi(challenge, httpx.Response(202, json=fake.job()))
    with (
        connect(api, auth=httpx.DigestAuth("operator", "test")) as client,
        pytest.raises(AuthenticationError),
    ):
        client.jobs.submit("demo.sum", 2, idempotency_key="same-key")
    assert len(api.requests) == 1
    assert api.sent.headers["Idempotency-Key"] == "same-key"


def test_transport_diagnostics_do_not_appear_in_tracebacks() -> None:
    diagnostic = "private header value"
    with (
        connect(FakeApi(httpx.LocalProtocolError(diagnostic))) as client,
        pytest.raises(APIConnectionError) as caught,
    ):
        client.jobs.submit("demo.sum", 2)
    assert caught.value.outcome_unknown
    assert diagnostic not in "".join(traceback.format_exception(caught.value))


def test_explicit_null_and_omitted_input_are_distinct() -> None:
    api = FakeApi()
    with connect(api) as client:
        client.workflows.submit("test.flow", 1)
        client.workflows.submit("test.flow", 1, None)
        client.schedules.create("demo.echo", 1, None, cron_expression="0 6 * * *")
        client.jobs.submit("demo.echo", 1, None)
    omitted, *explicit = (json.loads(request.content) for request in api.requests)
    assert "input" not in omitted
    assert all(body["input"] is None for body in explicit)


def test_paginate_rejects_repeated_cursor() -> None:
    api = FakeApi(
        httpx.Response(200, json=fake.page(fake.job_summary(), next_cursor="same")),
        httpx.Response(200, json=fake.page(fake.job_summary(), next_cursor="same")),
    )
    with connect(api) as client, pytest.raises(TaskRailError, match="pagination"):
        list(paginate(client.jobs.list, cursor="same"))
    assert len(api.requests) == 1


def test_leaving_the_context_closes_the_transport() -> None:
    api = FakeApi()
    with pytest.raises(KeyError), connect(api):
        raise KeyError
    assert api.closed
    client = connect(api)
    client.close()
    with pytest.raises(RuntimeError, match="closed"):
        client.live()


def test_paginate_follows_cursors_one_page_at_a_time() -> None:
    api = FakeApi(
        httpx.Response(200, json=fake.page(fake.job_summary(), next_cursor="second")),
        httpx.Response(200, json=fake.page(fake.job_summary(priority=1))),
    )
    with connect(api) as client:
        jobs = paginate(client.jobs.list, state=JobState.READY, limit=1)
        assert next(jobs).priority == 0
        assert len(api.requests) == 1
        assert [job.priority for job in jobs] == [1]
    assert [dict(request.url.params) for request in api.requests] == [
        {"state": "READY", "limit": "1"},
        {"state": "READY", "limit": "1", "cursor": "second"},
    ]


def test_paginate_follows_sequence_numbers() -> None:
    api = FakeApi(
        httpx.Response(200, json=fake.sequence_page(fake.event(), next_after=1)),
        httpx.Response(200, json=fake.sequence_page(fake.event(sequence=2))),
    )
    with connect(api) as client:
        events = list(paginate(client.jobs.list_events, JOB_ID))
    assert [event.sequence for event in events] == [1, 2]
    assert dict(api.requests[1].url.params) == {"after": "1"}
