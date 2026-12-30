# TaskRail Python SDK and CLI

A synchronous Python client and the `taskrail` command for a
[TaskRail](https://github.com/Nazir1710/taskrail) server. It talks to the HTTP API only and needs no
database driver, web framework or worker code. Its runtime dependencies are HTTPX and Pydantic; the
command line adds Typer.

Install it from a checkout of the repository, with Python 3.13:

```bash
pip install ./packages/taskrail-sdk            # the SDK
pip install "./packages/taskrail-sdk[cli]"     # the SDK and the taskrail command
```

`uv pip install` accepts the same arguments. `uv build --package taskrail-sdk` builds a wheel and a
source distribution into `dist/`.

## Quick start

With a TaskRail server running locally and an API key in `TASKRAIL_API_KEY`:

```python
from taskrail_sdk import TaskRailClient

with TaskRailClient("http://127.0.0.1:8000") as client:
    job = client.jobs.submit("demo.sum", 2, {"values": [1, 2, 3]}, idempotency_key="first-job")
    job = client.jobs.wait(job.id, timeout=60)
    print(job.state, job.result)
```

Clients can only submit tasks that the server's workers have registered. The `demo.*` tasks ship
with TaskRail for trying it out, and the `example.*` tasks show how real work maps to jobs. The
[examples](https://github.com/Nazir1710/taskrail/tree/main/examples) use all of them.

## The client

```text
TaskRailClient(base_url, *, api_key=None, timeout=10.0, auth=None, headers=None, transport=None,
               allow_insecure_http=False)
```

`timeout` limits each HTTPX operation, such as connecting or waiting for data. Calls block the
calling thread. Close the client or use it as a context manager. `transport` is an HTTPX transport
for proxies, TLS settings or tests.

### Authentication

An administrator creates API keys; see [Access and security](https://github.com/Nazir1710/taskrail/blob/main/docs/operations/access.md). The
client uses the first of these:

1. `api_key`,
2. the environment variable `TASKRAIL_API_KEY`,
3. the file named by `TASKRAIL_API_KEY_FILE`, for mounted secrets.

The key does not appear in `repr`, exceptions or the CLI's output. **It is not sent over plain HTTP**
except to the same computer: other addresses raise `ValueError`, unless you pass
`allow_insecure_http=True` for a network that you trust. The client never follows redirects.

`client.whoami()` returns the name, role and permissions that the server sees.

`auth`, an `Authorization` entry in `headers`, or credentials in the URL are for a gateway in front.
Any of them turns off the key from the environment, and together with `api_key` they raise
`ValueError`. The client returns a write's authentication challenge without sending the write again.

## Operations

| Method | Command | HTTP |
|---|---|---|
| `jobs.submit(task, version, input, ...)` | `jobs submit` | `POST /jobs` |
| `jobs.get(id)` | `jobs get` | `GET /jobs/{id}` |
| `jobs.list(state=, queue=, task_name=, original_job_id=)` | `jobs list` | `GET /jobs` |
| `jobs.list_attempts(id)`, `jobs.list_events(id)` | `jobs attempts`, `jobs events` | `GET /jobs/{id}/...` |
| `jobs.wait(id, timeout=)` | `jobs wait` | polls `GET /jobs/{id}` |
| `jobs.cancel(id)` | `jobs cancel` | `POST /jobs/{id}/cancel` |
| `jobs.list_dead_letters(...)` | `jobs dead-letters` | `GET /dead-letters` |
| `jobs.redrive(id)` | `jobs redrive` | `POST /jobs/{id}/redrive` |
| `workflows.publish(definition)` | `workflows publish FILE` | `POST /workflow-definitions` |
| `workflows.list_definitions(name=, version=)` | `workflows list` | `GET /workflow-definitions` |
| `workflows.get_definition(id)` | `workflows get` | `GET /workflow-definitions/{id}` |
| `workflows.submit(name, version, input)` | `workflows submit` | `POST /workflow-runs` |
| `workflows.list_runs(...)` | `workflows list-runs` | `GET /workflow-runs` |
| `workflows.get_run(id)` | `workflows get-run` | `GET /workflow-runs/{id}` |
| `workflows.list_run_events(id)` | `workflows run-events` | `GET /workflow-runs/{id}/events` |
| `workflows.wait(id, timeout=)` | `workflows wait` | polls `GET /workflow-runs/{id}` |
| `workflows.cancel_run(id)` | `workflows cancel-run` | `POST /workflow-runs/{id}/cancel` |
| `workflows.rerun(id)` | `workflows rerun` | `POST /workflow-runs/{id}/rerun` |
| `schedules.create(task, version, input, cron_expression=)` | `schedules create` | `POST /schedules` |
| `schedules.get(id)`, `schedules.list(enabled=)` | `schedules get`, `schedules list` | `GET /schedules...` |
| `schedules.update(id, ...)`, `.enable(id)`, `.disable(id)` | `schedules update`, `enable`, `disable` | `PATCH /schedules/{id}` |
| `schedules.list_occurrences(id)` | `schedules occurrences` | `GET /schedules/{id}/occurrences` |
| `workers.list()` | `workers list` | `GET /workers` |
| `live()`, `ready()` | `health` | `GET /health/...` |
| `whoami()` | `whoami` | `GET /session` |
| `overview()`, `tasks()`, `statistics(window)` | none | `GET /overview`, `GET /tasks`, `GET /statistics` |
| `credentials.create(name, role, expires_at=)` | `credentials create` | `POST /credentials` |
| `credentials.list()` | `credentials list` | `GET /credentials` |
| `credentials.rotate(id, grace_seconds=)` | `credentials rotate` | `POST /credentials/{id}/rotate` |
| `credentials.revoke(id)` | `credentials revoke` | `POST /credentials/{id}/revoke` |

Paths other than health are below `/api/v1`. Response model fields are typed and read-only.
Inputs of jobs, schedules and runs are redacted by the server.

The examples below use an open `TaskRailClient` named `client`. List methods return one page.
`paginate` follows the pages:

```python
from taskrail_sdk import JobState, paginate

for job in paginate(client.jobs.list, state=JobState.DEAD):
    print(job.id, job.error_code)
```

### Jobs

`submit` and `schedules.create` accept `queue`, `priority`, `max_attempts`, `timeout_seconds`,
`retry_initial_delay_seconds` and `retry_max_delay_seconds`. The server supplies what you leave out.
`run_at`, a `datetime` with a time zone, delays a job.

Use ordinary dictionaries, `TypedDict` values and lists for JSON payloads and workflow templates.
Omitting a submission input uses the server default. Passing `None` sends JSON `null` for the server
to validate. A schedule update keeps inputs you omit. The schedule PATCH endpoint rejects `null`.

The server retries failed attempts by itself. A job that runs out of attempts, or fails in a way
that cannot succeed, is `DEAD`; `redrive` submits it again as a new job. Execution is
at-least-once: handlers can run more than once, and cancelling does not undo their effects.

### Credentials

For administrators. The key of a new or rotated credential is a `SecretStr` and is returned once:

```python
issued = client.credentials.create("report-service", "submitter")
store_in_secret_manager(issued.api_key.get_secret_value())
```

These calls take no idempotency key, because a repeat could not return the key again. If the outcome
is unknown, look for the name with `credentials.list()` and rotate or revoke it.

### Waiting

`jobs.wait` and `workflows.wait` return the resource in its terminal state. Check `state` for the
outcome. By default the polling interval grows from 0.2 s to 2 s. A positive timeout caps each poll's
HTTPX timeouts to the remaining monotonic budget and prevents new polls after the deadline. The
client checks that budget while reading response body chunks. A synchronous DNS lookup, a response
header arriving slowly, or a custom transport can still overrun the deadline during a poll.
`timeout=0` makes one status request with a per-operation timeout of at most one second.

`WaitTimeoutError` means that **the client** stopped waiting; the job or run continues. The limit on
how long an attempt may run is `timeout_seconds`, which the server enforces and reports as the error
code `execution_timeout`.

If the first poll fails, you get its error. After that, lost connections, request timeouts, 429, 502,
503 and 504 are polled through until the deadline.

### Workflows

```python
from taskrail_sdk import WorkflowDefinition, WorkflowNode, node_output, run_input

definition = WorkflowDefinition(
    name="example.totals",
    version=1,
    nodes=[
        WorkflowNode(
            id="load", task_name="demo.sum", task_version=2, input={"values": run_input("values")}
        ),
        WorkflowNode(
            id="again",
            task_name="demo.sum",
            task_version=2,
            depends_on=["load"],
            input={"values": [node_output("load", "total")]},
        ),
    ],
)
client.workflows.publish(definition)
run = client.workflows.submit("example.totals", 1, {"values": [1, 2]})
run = client.workflows.wait(run.id)
print(run.state, client.jobs.get(run.node("again").id).result)
```

A definition can also be loaded with `WorkflowDefinition.model_validate_json(text)`. The server
validates the graph. A published version never changes: publishing the same content again succeeds,
and other content under the same name and version raises `ConflictError`. `rerun` creates a new run
in which **every** node runs again, including those that had succeeded.

## Errors

HTTP failures raise a subclass of `TaskRailError`. Invalid arguments such as a malformed ID or
idempotency key raise `ValueError` before sending. A payload that cannot be encoded as JSON can
raise `TypeError` or `ValueError`.

| Exception | When |
|---|---|
| `APIConnectionError` | No response: unreachable, or the connection broke |
| `APITimeoutError` | A subclass of the above: no response in time |
| `InvalidRequestError` | 400, 413, 422; `details` locate the problems |
| `AuthenticationError` | 401: no key, or one that is unknown, expired, revoked or replaced |
| `PermissionDeniedError` | 403: the role does not allow it; the message names the permission |
| `NotFoundError`, `ConflictError` | 404, 409 |
| `RateLimitError` | 429, with `retry_after`: too many requests, or too many waiting jobs |
| `ServerError` | 5xx |
| `APIError` | Base of the status errors above, and any other 4xx |
| `UnexpectedResponseError` | Not the API's format, or a redirect; check the base URL |
| `WaitTimeoutError` | A wait reached its deadline |

`APIError` has `status_code`, `code`, `message`, `request_id` and `details`. It can carry the server's
structured error message. Transport errors and unexpected responses report only safe request context,
status and schema field names.

### Retries and idempotency

**The SDK never repeats a request that changes something.** When one fails, `error.outcome_unknown`
says whether the server may have applied it. It is true when a connection breaks or times out after
the request may have been sent, for a redirect or 5xx, and for an unreadable success response.

`jobs.submit`, `jobs.redrive`, `workflows.submit`, `workflows.rerun` and `schedules.create` take an
`idempotency_key`. Choose it before the first call, keep it, and pass it again when you repeat the
call: the server then returns what the first call created. The same key with a different request is a
`ConflictError`. Without a key, a repeat can create a duplicate. A redrive or rerun without a key
creates another job or run every time.

Publishing the same definition is safe to repeat without a key. After an ambiguous cancellation or
schedule change, read the current state before repeating it.

See [`error_handling.py`](https://github.com/Nazir1710/taskrail/blob/main/examples/sdk/error_handling.py) for a bounded retry with a key.

## Command line

```bash
export TASKRAIL_API_KEY=trk_...
taskrail whoami
taskrail jobs submit demo.sum --task-version 2 --input '{"values": [1, 2]}' --wait
taskrail jobs list --state DEAD --all
taskrail jobs cancel JOB_ID            # asks first; --yes for scripts
taskrail workflows publish examples/workflows/parallel_totals.json
taskrail workflows submit example.parallel_totals --workflow-version 1 \
    --input '{"values": [1, 2, 3], "pause_seconds": 1}' --wait
taskrail schedules create demo.echo --task-version 1 --cron '0 6 * * *' \
    --input '{"message": "good morning"}'
taskrail --json workers list
```

`--help` works on every command. Options before the command group apply to all of them:

| Option | Environment variable | Default |
|---|---|---|
| `--base-url` | `TASKRAIL_BASE_URL` | `http://127.0.0.1:8000` |
| `--request-timeout` | `TASKRAIL_REQUEST_TIMEOUT` | `10` |
| `--json` | `TASKRAIL_JSON` | off |
| `--allow-insecure-http` | `TASKRAIL_ALLOW_INSECURE_HTTP` | off |

There is no option for the key, because other users can see the arguments of a process. Set
`TASKRAIL_API_KEY` or `TASKRAIL_API_KEY_FILE`. `credentials create` and `credentials rotate` print the
new key on stdout.

Inputs come from `--input` or from a JSON file with `--input-file` (`-` reads stdin). Results go to
stdout; errors, prompts and notes go to stderr. With `--json`, an error is a JSON object on stderr.
Usage errors are plain text. If `submit --wait` already created a job or run when a poll fails, the
JSON error includes `submitted_id`.

`jobs cancel`, `jobs redrive`, `workflows cancel-run`, `workflows rerun`, `credentials rotate` and
`credentials revoke` ask for confirmation.
Without a terminal they refuse unless `--yes` is passed.

| Exit code | Meaning |
|---|---|
| 0 | Success |
| 1 | Server error, unexpected response, or confirmation declined |
| 2 | Wrong usage or unreadable input; nothing was sent |
| 3 | Rejected by the server (400, 401, 403, 413, 422, 429) |
| 4 | Not found |
| 5 | Conflict |
| 6 | No response, and nothing was changed by the failed request |
| 7 | **Outcome unknown:** the change may or may not have been applied |
| 8 | Stopped waiting; the job or run continues |
| 9 | Waited for a job or run that did not succeed |

## Compatibility

Models ignore response fields that they do not know, so a server may add fields. An unknown state or
outcome value raises `UnexpectedResponseError`: use an SDK at least as new as the server.

Licensed under Apache-2.0.
