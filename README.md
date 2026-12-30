# TaskRail

A job queue and workflow orchestrator that needs nothing but PostgreSQL.

Clients submit registered tasks over HTTP, alone or as a graph of dependent steps. Workers claim them,
run each attempt in a process of its own and store the result. If a worker dies, another one takes its
jobs over. There is no broker: jobs, attempts, schedules and history are rows that change in one
transaction, so there is one place to look and one thing to back up.

![A workflow run in the dashboard](docs/images/workflow-run.png)

> **Status:** alpha, version 0.2.0. It is tested against killed processes, databases and hostile
> requests, but nobody has reported running it in production. Read the [limitations](#limitations)
> first.

## What it solves

- **Work outlives the process that asked for it.** A submission is stored before it is confirmed, and
  repeating it with the same idempotency key does not create a second job.
- **Workers may crash.** Jobs are held by leases that a worker must renew. A worker that comes back too
  late cannot overwrite the result of its successor.
- **Steps depend on each other.** Workflows run branches in parallel, join them and pass results on.
- **You want to know what happened.** Every attempt and state change is kept and shown.

It fits teams that already run PostgreSQL and have background work from seconds to hours: reports,
imports, notifications, nightly maintenance. For very high rates of very short messages, use a message
broker.

## Capabilities

| | |
|---|---|
| **Jobs** | Priorities, named queues, delayed start, timeouts, retries with backoff and jitter, cancellation, dead letters, redrive |
| **Workflows** | Versioned graphs, validated before they run; parallel branches, joins, cancel, rerun |
| **Schedules** | Cron expressions in UTC, one job for each occurrence, a grace period for missed ones |
| **Clients** | [Dashboard](#dashboard), [Python SDK and command line](#python-sdk-and-command-line), HTTP API |
| **Access** | API keys with four [roles](docs/operations/access.md#permissions), browser sessions, limits |
| **Operation** | Prometheus metrics, Grafana dashboards, alerts, traces, backup, restore and upgrade commands |

## Architecture

```mermaid
flowchart LR
    C[SDK, command line,<br/>dashboard] -->|HTTP| API
    API <--> DB[(PostgreSQL)]
    W[Workers] <--> DB
    M[Maintenance<br/>recovery, schedules, workflows] <--> DB
```

The services meet in PostgreSQL only. Workers claim with `FOR UPDATE SKIP LOCKED`, commit, run the
handler without any open transaction and record the result in a new one, which PostgreSQL accepts only
from the current owner. [System architecture](docs/architecture/system-architecture.md) has the
diagrams, the decisions and what they cost.

## Quick start

Requires Linux, Docker with Compose 2.24.4 or newer, and about 2 GB of free memory. The stack listens
on this computer only.

```bash
cp deploy/.env.example deploy/.env
deploy/taskrail.sh start

# The first key. It is shown only this once.
export TASKRAIL_API_KEY="$(deploy/taskrail.sh admin create-key --name bootstrap --role administrator)"
```

Open <http://127.0.0.1:8080> and sign in with the key, or go on in the terminal.

### Python SDK and command line

The client is a small package without any server code. With Python 3.13:

```bash
python3.13 -m venv ~/.venvs/taskrail && . ~/.venvs/taskrail/bin/activate
pip install "./packages/taskrail-sdk[cli]"
```

**First job:**

```bash
taskrail jobs submit demo.sum --task-version 2 --input '{"values": [1, 2, 3]}' --wait
```

```python
from taskrail_sdk import TaskRailClient

with TaskRailClient("http://127.0.0.1:8000") as client:
    job = client.jobs.submit("demo.sum", 2, {"values": [1, 2, 3]}, idempotency_key="first-job")
    print(client.jobs.wait(job.id, timeout=60).result)  # {'count': 3, 'total': 6.0}
```

**First workflow:** four regions are extracted and transformed in parallel, then loaded as one report.

```bash
python examples/use_cases/sales_etl.py
```

[Examples](examples/README.md) also covers notifications, splitting work, scheduled maintenance,
retries, dead letters and killing a worker. The [SDK reference](packages/taskrail-sdk/README.md)
describes every operation, error and exit code.

### HTTP

Everything goes through the same API:

```bash
printf 'Authorization: Bearer %s\n' "$TASKRAIL_API_KEY" | \
  curl -s http://127.0.0.1:8000/api/v1/jobs -H @- -H 'Content-Type: application/json' \
  -H 'Idempotency-Key: report-2026-01' \
  -d '{"task_name": "demo.sum", "task_version": 2, "input": {"values": [1, 2, 3]},
       "priority": 10, "max_attempts": 3, "timeout_seconds": 30}'
```

The [HTTP API](docs/http-api.md) page lists the routes and fields.

## Add a task

A job names a task that the server knows. It cannot bring code.

1. Declare name, version and input in
   [`manifest.py`](packages/taskrail-core/src/taskrail_core/manifest.py).
2. Register a handler in [`handlers.py`](apps/worker/src/taskrail_worker/handlers.py):

   ```python
   @registry.register(RESIZE_IMAGE_V1)
   def resize_image(task_input: ResizeImageInput, context: TaskContext) -> object:
       # A handler can run more than once for a job. Use the job id to recognize a repetition.
       store.put(key=f"{context.job_id}.png", data=resize(task_input.url, task_input.width))
       return {"width": task_input.width}
   ```

   Any exception leads to another attempt; `PermanentTaskError` ends the job at once.
3. Rebuild and restart: `deploy/taskrail.sh upgrade`.

Never change what a published version means. Jobs in the database refer to it; add a new version.
[`example_tasks.py`](packages/taskrail-core/src/taskrail_core/example_tasks.py) has complete examples.

## Dashboard

| | |
|---|---|
| ![Overview](docs/images/overview.png) | ![Job with its attempts](docs/images/job.png) |
| ![Monitoring](docs/images/monitoring.png) | ![Workflow runs](docs/images/workflows.png) |

Jobs with their attempts and events, runs as graphs, schedules, workers, dead letters and API keys,
updated live. What a role may not do is hidden, and refused by the API in any case.

## Execution guarantees

- A confirmed job is stored. Eligible jobs use **at-least-once** delivery within their attempt limit.
- At most one outcome is accepted for a job, and it never changes.
- A workflow step starts only after everything it depends on has succeeded.
- A scheduled time creates at most one job.

TaskRail does **not** promise to run a handler only once. If a worker dies after an effect and before
it reports, the effect happens again. No queue can prevent that alone, so handlers must be
[idempotent](docs/engineering/job-engine.md#crash-windows).

## Performance

Independently measured for v0.2.0 on one laptop (Intel i5-8365U, 4 cores), with PostgreSQL, the
services and load generator on the same host:

| | |
|---|---|
| Minimal jobs, 4 workers with 4 slots each | 98.54–101.16 successful attempts/s across two runs |
| Same workload with 300,000 jobs waiting | 74.59–94.79 successful attempts/s across two runs |
| HTTP request start to stored result, target 20 jobs/s | p50 144 ms, p99 371 ms across 2,158 successful jobs |
| Workflow with three levels and eight parallel nodes | Median about 4.08 s across two trials |

[Benchmarks](docs/benchmarks.md) has the trial data, measurement boundaries, earlier results and
commands to repeat the runs.

## Deployment, monitoring and security

- [Deployment](docs/operations/deployment.md): the local stack, and a public one behind an HTTPS
  ingress in which nothing else has a port
- [Observability](docs/operations/observability.md): `COMPOSE_PROFILES=monitoring` starts Prometheus
  and Grafana with six dashboards and tested alerts
- [Runbooks](docs/operations/runbooks.md): keys, backup, restore, upgrade, alerts, troubleshooting
- [Configuration](docs/operations/configuration.md): every setting
- [Access and security](docs/operations/access.md): keys, roles, sessions, database roles, threat model

In short: every request needs a key, keys are stored as hashes, each service has a PostgreSQL role with
the least privileges it needs, and jobs are data that select from registered handlers. Handlers are
trusted code and not sandboxed. Please report vulnerabilities [privately](SECURITY.md).

## Limitations

- **One PostgreSQL server, no failover.** While it is down nothing is accepted, started or completed.
- **No strict order.** Jobs start by priority and age, roughly. Constant urgent work starves the rest.
- **Delays of up to a few seconds** before an idle worker notices a job, and for each level of a workflow.
- **Workflows are fixed graphs:** no conditions, loops or steps added at run time. A failed run is
  repeated as a whole.
- **Schedules use UTC** and no interval below a minute.
- **A cancelled or timed-out handler is killed.** What it did outside is not undone. A worker notices
  a cancellation at its next heartbeat, within 10 seconds by default.
- **History is kept forever.** Old jobs can be
  [removed with SQL](docs/operations/runbooks.md#delete-old-history), workflow runs cannot.
- **No user accounts, single sign-on or tenants.** Everybody with a key can read every job and result.
- **Limits of the API** are counted in each process; the ingress counts for all of them.
- **Python only.** Handlers and the SDK need Python 3.13. Other languages can use the HTTP API.

## Develop TaskRail

```bash
uv sync --frozen
deploy/taskrail.sh start && (cd deploy && docker compose stop api worker maintenance)
export TASKRAIL_DATABASE_URL=postgresql+psycopg://taskrail:local-development-only@127.0.0.1:55432/taskrail
uv run alembic upgrade head
uv run taskrail-api              # terminal 1, http://127.0.0.1:8000
uv run taskrail-worker           # terminal 2, with the same TASKRAIL_DATABASE_URL
uv run taskrail-maintenance      # terminal 3, with the same TASKRAIL_DATABASE_URL
```

[Contributing](CONTRIBUTING.md) explains the workflow, [Testing](docs/testing.md) the test suites and
[AGENTS.md](AGENTS.md) the engineering rules. The [dashboard](apps/dashboard/README.md) has its own
page. [Changelog](CHANGELOG.md) · [Releasing](docs/releasing.md)

## License

[Apache-2.0](LICENSE). Among the dependencies, psycopg is licensed under LGPL-3.0 and CronSim under
BSD-3-Clause.
