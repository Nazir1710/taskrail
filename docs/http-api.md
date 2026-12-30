# HTTP API

Everything that the dashboard, the SDK and the command line do goes through this API. It speaks JSON
under `/api/v1`. The machine-readable description is
[`apps/dashboard/openapi.json`](../apps/dashboard/openapi.json); with `TASKRAIL_API_DOCS=true` a server
also shows it at `/docs`, which is off by default because it needs no key.

Python programs should use the [SDK](../packages/taskrail-sdk/README.md), which handles keys, errors,
paging and safe repetition.

## Authentication

Send an API key with every request:

```text
Authorization: Bearer trk_…
```

Only `/health/live` and `/health/ready` need none. Browsers exchange the key for a session cookie at
`/api/v1/session`. A request without a valid key gets `401`, one that the
[role](operations/access.md#permissions) does not allow gets `403`.

## Routes

| Route | Purpose | Permission |
|---|---|---|
| `POST /jobs` | Submit a job | `jobs:submit` |
| `GET /jobs`, `GET /jobs/{id}` | List jobs, or show one with its result | `read` |
| `GET /jobs/{id}/attempts`, `GET /jobs/{id}/events` | Its attempts and history | `read` |
| `POST /jobs/{id}/cancel` | Cancel | `jobs:cancel` |
| `POST /jobs/{id}/redrive` | Submit a dead job again, as a new job | `jobs:redrive` |
| `GET /dead-letters` | Dead jobs with the failure of their last attempt | `read` |
| `POST /workflow-definitions` | Publish a version of a workflow | `workflows:publish` |
| `GET /workflow-definitions`, `GET /workflow-definitions/{id}` | Published versions | `read` |
| `POST /workflow-runs` | Start a run | `workflows:start` |
| `GET /workflow-runs`, `GET /workflow-runs/{id}` | List runs, or show one with its nodes | `read` |
| `GET /workflow-runs/{id}/events` | History of a run and its nodes | `read` |
| `POST /workflow-runs/{id}/cancel` | Cancel a run | `workflows:cancel` |
| `POST /workflow-runs/{id}/rerun` | Run it again from the start, as a new run | `workflows:rerun` |
| `POST /schedules`, `PATCH /schedules/{id}` | Create, change, enable or disable a schedule | `schedules:manage` |
| `GET /schedules`, `GET /schedules/{id}`, `GET /schedules/{id}/occurrences` | Schedules and the jobs they created | `read` |
| `GET /tasks`, `GET /workers` | Tasks that can be submitted, workers and what they run | `read` |
| `GET /overview`, `GET /statistics?window=1h\|6h\|24h` | Current totals, recent results | `read` |
| `GET /events/stream` | Server-sent events that say which data changed | `read` |
| `POST`, `GET`, `DELETE /session` | Sign in, show who is calling, sign out | none, any, none |
| `GET`, `POST /credentials`, `POST /credentials/{id}/rotate`, `POST /credentials/{id}/revoke` | Manage API keys | `credentials:manage` |

All of them are below `/api/v1`.

## Submitting a job

```bash
printf 'Authorization: Bearer %s\n' "$TASKRAIL_API_KEY" | \
  curl -s http://127.0.0.1:8000/api/v1/jobs -H @- -H 'Content-Type: application/json' \
  -H 'Idempotency-Key: report-2026-01' \
  -d '{"task_name": "demo.sum", "task_version": 2, "input": {"values": [1, 2, 3]}}'
```

The answer is `202` with the stored job. Then `GET /api/v1/jobs/{id}` until `state` is `SUCCEEDED`,
`DEAD`, `CANCELLED` or `SKIPPED`.

| Field | Default | Meaning |
|---|---|---|
| `task_name`, `task_version` | required | An entry of `GET /tasks` |
| `input` | `null` | Checked against the input of that task version |
| `queue` | `default` | A name such as `default` or `reports` |
| `priority` | `0` | −100 to 100; higher starts first |
| `run_at` | now | Earliest start, with a UTC offset |
| `max_attempts` | `5` | 1 to 100 |
| `timeout_seconds` | `60` | 1 to 86,400, for each attempt |
| `retry_initial_delay_seconds` | `1` | Doubles with each attempt; the actual delay is random up to that |
| `retry_max_delay_seconds` | `300` | Upper limit of the delay, at most 86,400 |

Workflow nodes and schedules accept the same options. [Workflows](engineering/workflows.md) describes
definitions, references between nodes and failures.

## Repeating requests

If an answer is lost, you cannot know whether the job was stored. Send an `Idempotency-Key` with
submissions, redrives, reruns and new schedules: 1 to 255 printable ASCII characters without spaces.

- The same key with the same content returns what was created the first time.
- The same key with other content gets `409 idempotency_conflict`.
- Keys belong to the credential that sent them and never expire.

Publishing the same workflow version with the same content is harmless too. Repeat other changes only
after you have looked at the current state.

## Lists

`limit` is 1 to 100, 50 by default. A list returns `items` and `next_cursor`; pass it as `cursor` for
the next page. Attempts and events of a job are numbered, so they use `after`, the last number you have
seen, and return `next_after`. Both are `null` on
the last page. Lists are newest first, histories oldest first.

Filters: jobs by `state`, `queue`, `task_name` and `original_job_id`; dead letters by `queue`,
`task_name` and `error_code`; runs by `state`, `workflow_name`, `workflow_version` and
`original_run_id`; definitions by `name` and `version`; schedules by `enabled`.

## Errors

```json
{"code": "unknown_task", "message": "…", "request_id": "…", "details": [{"loc": ["…"], "message": "…"}]}
```

`code` is stable, `message` is for people, and `details` is there for validation errors. `request_id`
is also in the header `X-Request-ID` and in the server's logs.

| Status | Codes | What to do |
|---|---|---|
| 400 | `malformed_json`, `invalid_cursor` | Correct the request |
| 401 | `authentication_required`, `invalid_credentials`, `session_expired` | Send a valid key, or sign in |
| 403 | `permission_denied`, `cross_site_request` | Use a key with the needed role |
| 404 | `job_not_found` and others that end in `_not_found` | |
| 409 | `idempotency_conflict`, `job_state_conflict`, `workflow_state_conflict`, `workflow_version_conflict`, `credential_conflict` | Look at the current state |
| 413 | `content_too_large` | Pass large data by reference |
| 422 | `validation_error`, `unknown_task`, `invalid_task_input`, `unknown_workflow`, `invalid_workflow` | Correct the content; see `details` |
| 429 | `rate_limited`, `queue_full` | Wait as long as `Retry-After` says |
| 500 | `internal_error` | Report it with the `request_id` |
| 503 | `storage_unavailable`, `schema_incompatible`, `too_many_streams` | Repeat later, submissions with the same key |

## Change notifications

`GET /api/v1/events/stream` sends `invalidate` events with the topics that changed, for example
`{"topics": ["jobs"]}`. They are hints for reading again, not a history: events can be missed while the
connection is down.
