# Configuration

Every process reads environment variables. Invalid values stop it at startup, with a message that
does not repeat the value. In the Compose stack set them in `deploy/.env`;
[`deploy/.env.example`](../../deploy/.env.example) lists those that the stack passes on.

## All processes

| Variable | Default | Meaning |
|---|---|---|
| `TASKRAIL_DATABASE_URL` | required | Must start with `postgresql+psycopg://` |
| `TASKRAIL_DB_POOL_SIZE` | `5` | Most connections of one process, see [Connections](#database-connections) |
| `TASKRAIL_LOG_LEVEL` | `INFO` | `DEBUG`, `INFO`, `WARNING` or `ERROR` |
| `TASKRAIL_METRICS_PORT` | off | Serves `/metrics` and `/healthz`, without authentication |
| `TASKRAIL_METRICS_HOST` | `127.0.0.1` | Address of that listener. Keep it private |
| `TASKRAIL_OTLP_TRACES_ENDPOINT` | off | OTLP/HTTP collector, such as `http://collector:4318/v1/traces` |
| `TASKRAIL_TRACE_SAMPLE_RATIO` | `1` | Share of requests that are traced, 0 to 1 |
| `OTEL_EXPORTER_OTLP_HEADERS` | none | Credentials for the collector. They are refused in the endpoint URL |

## API

| Variable | Default | Meaning |
|---|---|---|
| `TASKRAIL_API_HOST` / `TASKRAIL_API_PORT` | `127.0.0.1` / `8000` | Listening address |
| `TASKRAIL_API_ALLOWED_HOSTS` | `["127.0.0.1", "localhost"]` | Host names that clients may use (JSON) |
| `TASKRAIL_TRUSTED_PROXIES` | `[]` | Addresses or networks whose `X-Forwarded-For` and `X-Forwarded-Proto` are believed (JSON). A range of all addresses is refused |
| `TASKRAIL_API_DOCS` | `false` | Serves `/docs` and `/openapi.json` to everybody. `/docs` loads scripts from a CDN |
| `TASKRAIL_SESSION_LIFETIME_SECONDS` | `43200` | Longest browser session |
| `TASKRAIL_SESSION_IDLE_SECONDS` | `3600` | Ends a session without requests |
| `TASKRAIL_SSE_MAX_STREAMS` | `20` | Event streams open at once. Further dashboard tabs poll |
| `TASKRAIL_SSE_POLL_SECONDS` | `1` | How often it looks for changes while a stream is open |
| `TASKRAIL_WORKFLOW_MAX_NODES` | `100` | Nodes in a new workflow definition |
| `TASKRAIL_WORKFLOW_MAX_EDGES` | `500` | Dependencies in a new definition |
| `TASKRAIL_WORKFLOW_MAX_DEPTH` | `50` | Nodes on its longest path |

### Limits

Request limits are counted **in each API process**. With two processes a credential can send up to
twice the rate. A value of `0` turns off those marked with *.

| Variable | Default | When exceeded |
|---|---|---|
| `TASKRAIL_RATE_LIMIT_PER_SECOND` * | `200` for each credential, twice that in a burst | 429 `rate_limited` |
| `TASKRAIL_SIGN_IN_ATTEMPTS_PER_MINUTE` * | `30` for each client address | 429 `rate_limited` |
| `TASKRAIL_FAILED_AUTHENTICATIONS_PER_MINUTE` * | `60` wrong keys or sessions for each client address (IPv6: each /64 network) | 429 `rate_limited` |
| `TASKRAIL_UNPROVEN_LOOKUPS_PER_SECOND` * | `50` database lookups for credentials that did not work within the last ten minutes, for all addresses together | 429 `rate_limited` |
| `TASKRAIL_MAX_WAITING_JOBS` * | `100000` jobs in `READY` | 429 `queue_full` for new jobs and runs |
| `TASKRAIL_API_MAX_CONCURRENCY` | `200` requests in progress | 503 |
| `TASKRAIL_MAX_REQUEST_BYTES` | `1048576` | 413 |
| `TASKRAIL_MAX_INPUT_BYTES` | `262144` | 422. Set the same value for the API and maintenance |

The number of waiting jobs is read at most once a second, so concurrent submissions can exceed the
limit slightly. Repeating a submission with its idempotency key still returns the existing job.
Schedules are not subject to this limit.

## Worker

| Variable | Default | Meaning |
|---|---|---|
| `TASKRAIL_WORKER_QUEUES` | `default` | Queues to serve, comma-separated |
| `TASKRAIL_WORKER_LABEL` | host name | Shown in the worker list |
| `TASKRAIL_WORKER_CONCURRENCY` | `4` | Jobs at once, 1 to 64, each in a process of its own |
| `TASKRAIL_WORKER_POLL_SECONDS` | `0.25` | First delay between polls when idle |
| `TASKRAIL_WORKER_MAX_IDLE_SECONDS` | `2` | Longest delay between polls |
| `TASKRAIL_WORKER_SHUTDOWN_GRACE_SECONDS` | `30` | How long a stopping worker lets jobs finish |
| `TASKRAIL_WORKER_COMPLETION_RETRY_SECONDS` | `60` | How long it tries to record a result while the database is away |
| `TASKRAIL_LEASE_SECONDS` | `30` | A dead worker's jobs are recovered after this |
| `TASKRAIL_HEARTBEAT_SECONDS` | `10` | Lease renewal, at most half of the lease |
| `TASKRAIL_MAX_RESULT_BYTES` | `262144` | Largest result |

## Maintenance

| Variable | Default | Meaning |
|---|---|---|
| `TASKRAIL_REAPER_INTERVAL_SECONDS` | `5` | Search for expired leases |
| `TASKRAIL_REAPER_BATCH_SIZE` | `100` | Jobs per transaction |
| `TASKRAIL_SCHEDULER_INTERVAL_SECONDS` | `1` | Search for due schedules |
| `TASKRAIL_SCHEDULER_BATCH_SIZE` | `100` | Schedules per transaction |
| `TASKRAIL_RECONCILER_INTERVAL_SECONDS` | `1` | Also the shortest time between two visits to a run |
| `TASKRAIL_RECONCILER_BATCH_SIZE` | `100` | Runs per pass |
| `TASKRAIL_SNAPSHOT_INTERVAL_SECONDS` | `15` | Count of the `taskrail_db_*` metrics; only with a metrics port |

A workflow advances when the reconciler visits it, once for each level and once to finish, so the
interval decides how fast a workflow of short steps can be. A shorter one costs a row update for each
visit to each running run. [Benchmarks](../benchmarks.md#workflows) has both sides in numbers.

## Dashboard image

| Variable | Default | Meaning |
|---|---|---|
| `DASHBOARD_HOSTS` | `localhost 127.0.0.1` | Host names it answers for, separated by spaces |
| `DASHBOARD_API` | `http://api:8000` | Where it forwards `/api` and `/health` |

## SDK and command line

`TASKRAIL_BASE_URL`, `TASKRAIL_API_KEY`, `TASKRAIL_API_KEY_FILE` and the others are described in the
[SDK reference](../../packages/taskrail-sdk/README.md).

## Compose stack

| Variable | Default | Meaning |
|---|---|---|
| `POSTGRES_PASSWORD` | required | Password of the database administrator. Letters, digits, `-` and `_` only, because it becomes part of a URL |
| `TASKRAIL_DB_OWNER_PASSWORD`, `TASKRAIL_DB_API_PASSWORD`, `TASKRAIL_DB_WORKER_PASSWORD`, `TASKRAIL_DB_MAINTENANCE_PASSWORD` | `POSTGRES_PASSWORD` | Passwords of the [database roles](access.md#database-roles), set again at every start. The public stack requires different ones of at least 24 characters |
| `TASKRAIL_DB_READONLY_PASSWORD` | none | Creates the role `taskrail_readonly` for reports |
| `TASKRAIL_DB_MEMORY`, `TASKRAIL_API_MEMORY`, `TASKRAIL_WORKER_MEMORY`, `TASKRAIL_MAINTENANCE_MEMORY` | `1g`, `512m`, `1g`, `512m` | Memory limit of each container. The worker's includes its handlers |
| `TASKRAIL_WORKER_PIDS` | `1024` | Processes and threads in a worker container |
| `GRAFANA_ADMIN_PASSWORD` | none | Required by the `monitoring` profile |
| `TASKRAIL_API_PORT`, `TASKRAIL_DASHBOARD_PORT`, `TASKRAIL_DB_PORT` | `8000`, `8080`, `55432` | Published ports, on `127.0.0.1` |
| `TASKRAIL_PROMETHEUS_PORT`, `TASKRAIL_GRAFANA_PORT` | `9090`, `3000` | The same for monitoring |
| `PROMETHEUS_RETENTION` | `15d` | How long measurements are kept |
| `TASKRAIL_IMAGE`, `TASKRAIL_DASHBOARD_IMAGE` | `taskrail:local`, `taskrail-dashboard:local` | Images to run |

The public stack also needs:

| Variable | Default | Meaning |
|---|---|---|
| `TASKRAIL_PUBLIC_HOST` | required | The one host name that the ingress answers for |
| `TASKRAIL_TLS_CERTIFICATE`, `TASKRAIL_TLS_KEY` | required | PEM files. User 101 must be able to read them |
| `TASKRAIL_PUBLIC_ADDRESS` | `127.0.0.1` | Address to listen on; `0.0.0.0` for all |
| `TASKRAIL_PUBLIC_HTTPS_PORT`, `TASKRAIL_PUBLIC_HTTP_PORT` | `443`, `80` | Published ports |
| `TASKRAIL_INGRESS_SUBNET` | `172.31.254.0/28` | Network of the ingress and the API. Change it if the computer uses the range already |
| `TASKRAIL_ACME_DIRECTORY` | `deploy/ingress/acme` | Served under `/.well-known/acme-challenge/` |
| `INGRESS_*` | | [Limits for strangers](deployment.md#limits-for-strangers) |

The API, worker and maintenance services receive only the variables that
[`compose.yaml`](../../deploy/compose.yaml) names. Add a line there for any other.

## Database connections

Each process opens at most `TASKRAIL_DB_POOL_SIZE` connections. Keep the sum below PostgreSQL's
`max_connections` (100 by default), with room for migrations, backups and yourself:

```text
(API processes + workers + maintenance processes) × TASKRAIL_DB_POOL_SIZE + 10 < max_connections
```

With the defaults that allows 17 processes. No connection is held while a job runs, so a worker does
not need one for each slot. `taskrail_db_pool_in_use` shows what the API uses.
