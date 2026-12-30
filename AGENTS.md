# TaskRail: guide for coding agents and contributors

TaskRail is a PostgreSQL-backed job queue with DAG workflows, owned by Nazir1710.
The design contract is
[docs/architecture/system-architecture.md](docs/architecture/system-architecture.md). A change that
departs from it changes that document too, with the reason.

Implement only what you were asked for. **Current state: 0.2.0 release candidate.**

## Layout

| Path | Contents | May import |
|---|---|---|
| `packages/taskrail-core/…/domain/` | State machines, policies, cron, workflow graphs, task contracts, roles and permissions, JSON rules. No I/O | standard library, pydantic, cronsim |
| `packages/taskrail-core/…/manifest.py` | The approved task manifest | `domain` |
| `packages/taskrail-core/…/persistence/` | SQLAlchemy models and transactions | `domain` |
| `packages/taskrail-core/…/telemetry/` | Tracing, the metrics listener and collectors shared by the services | `domain`, `persistence`, OpenTelemetry, prometheus-client |
| `packages/taskrail-sdk/` | HTTP client and `taskrail` command. Installed by users, not by the server | httpx, pydantic, typer (`cli` extra); no other TaskRail package |
| `apps/api/` | FastAPI adapter: authenticate, authorize, validate, one transaction, map the result. Also `taskrail-admin` | `taskrail_core` |
| `apps/worker/` | Claim loop, lease renewal, handler processes, trusted handlers | `taskrail_core` |
| `apps/maintenance/` | The reaper, which recovers expired leases, the recurring scheduler and the workflow reconciler | `taskrail_core` |
| `apps/dashboard/` | React web dashboard and the nginx that serves it. Not a Python package | the HTTP API, through types generated from `openapi.json` |
| `migrations/` | Alembic; the only thing that changes the schema | `taskrail_core` |
| `tests/{unit,integration,concurrency}/` | The last two need real PostgreSQL | all |
| `deploy/` | Dockerfile, local Compose stack, monitoring, smoke test, crash and workflow demos | |
| `benchmarks/` | Load, latency and failure experiments against the real services; results in `benchmarks/results/` | `taskrail_core` through `benchmarks.worker` only |
| `tools/` | Checks of the built packages | standard library |
| `docs/operations/` | Deployment, access, observability, configuration, runbooks | |
| `examples/` | SDK programs and workflow definitions; the deployment tests run them | `taskrail_sdk` |

The API, the worker and the maintenance process never import each other. They communicate through PostgreSQL only.
The SDK reaches the server over HTTP only. A change to a request or response of the API needs the matching
change in the SDK; `tests/unit/test_sdk_contract.py` fails otherwise. The SDK never repeats a request that
changes something.
The same holds for the dashboard: after an API change, regenerate `apps/dashboard/openapi.json` with
`PYTHONPATH=.:tests uv run python tests/unit/test_dashboard_contract.py`, then run `npm run api:types`.

## Commands

```bash
uv sync --frozen
uv run ruff check . && uv run ruff format --check . && uv run mypy
uv run pytest tests/unit
uv run pytest tests/integration tests/concurrency   # starts PostgreSQL 17 in Docker
uv run python tools/check_packages.py               # builds, installs and runs the packages
uv run python -m benchmarks list                    # measurements; see docs/benchmarks.md
cd apps/dashboard && npm ci && npm run lint && npm run typecheck && npm test && npm run build
npm run e2e                                          # in apps/dashboard, against the Compose stack
```

## Rules that protect correctness

1. PostgreSQL is the only source of truth. No Celery, Temporal, Redis or RabbitMQ.
2. **Never hold a transaction or a connection while a handler runs.** Claim, commit, execute,
   then record the result in a new transaction. `executor.py` must not import database code.
3. Claims use `FOR UPDATE SKIP LOCKED` under READ COMMITTED. Lock first, then change rows in a
   later statement of the same transaction.
4. Every completion and renewal checks state, worker id, lease epoch and expiry under the job's
   row lock, with the clock read after the lock is held. An expired lease is never renewed.
   A worker kills a handler whose lease it can no longer prove to hold.
   Only the owner of a running job, or the reaper after expiry, moves it out of `RUNNING`.
   Cancelling a running job only stores a request.
5. A state change, its attempt row and its event commit together or not at all. Change state
   only along `ALLOWED_TRANSITIONS`.
6. Terminal jobs and workflow runs, closed attempts, workflow definitions, edges, events and
   occurrences are immutable. Triggers enforce this.
7. Use the database clock for stored times and eligibility, monotonic time for local waits.
8. Persistence functions take a session and never commit; the caller owns the transaction.
9. Enforce an invariant with a constraint where PostgreSQL can express it, and test the
   constraint by bypassing the application.
10. Do not describe execution as exactly-once, in code, docs or commit messages.
11. Lock a workflow run before its jobs, and jobs in the order of their ids. Claims, heartbeats,
    completions and the reaper never lock a run. Only the holder of the run's lock releases or
    skips its nodes. The reconciler never runs a task.

## Security

- Run only handlers registered in the worker for tasks declared in the manifest. Never import,
  evaluate or unpickle anything named or supplied by a job.
- Never log, trace or return payloads, exception messages from handlers, connection strings or keys.
- Every API route states its permission with `requires`, and `tests/integration/test_access.py` lists it.
  Hiding something in the dashboard is not authorization.
- Store hashes of keys and session tokens only. Never put them in URLs, arguments or browser storage.
- Published ports bind to 127.0.0.1. Metrics listeners have no authentication and stay private.
- Agents do not deploy publicly.
- Services sign in to PostgreSQL with the roles of `persistence/roles.py`. A new table or column needs its
  grants there; `tests/integration/test_database_roles.py` runs every service with them.
- The public stack exposes the ingress only. `deploy/verify_public.py` checks the running containers.
- Never commit secrets, `.env` files, private data or real payloads.

## Telemetry

- Job execution never waits for or fails because of metrics, logs or traces.
- Count after the commit. Labels hold bounded values only, never ids or text from requests.
- `taskrail_db_*` describe the deployment (aggregate with `max`); all others one process (`sum`). A value
  that cannot be measured is absent, not zero.

## Code standards

- Python 3.13, `mypy --strict`, Ruff. Explicit, parameterized SQL on hot paths; ORM elsewhere.
- Prefer plain functions and small classes. Add an abstraction when a second user exists.
- Comments explain why, not what.
- Published task versions and applied migrations are never edited. Add new ones.
- Lock dependencies with `uv lock`. Check a new dependency's license and Python support first.

## Maintainability and documentation

- Use domain names consistently and follow the style of adjacent modules. Prefer straight-line
  code, reuse existing logic, and remove redundant wrappers or unused development artifacts.
- Keep comments and docstrings for contracts, invariants, tradeoffs, and behavior a reader
  cannot infer from the code. Remove placeholder copy and explanations that repeat the code.
- Give each document a purpose. Use the README for setup, usage, and current limitations.
  Keep design rationale in architecture and engineering docs. Internal reports in `docs/reports/`
  stay out of version control and out of links.
- Preserve engineering records, useful technical explanations, legitimate attribution, and
  required license notices. State only measured or verifiable results and history.

- Change a hot path for speed only with measurements before and after, taken in turn on one computer.

## Tests

- Never replace PostgreSQL with SQLite or mocks in integration tests, and never skip them
  silently.
- Synchronize with barriers and locks, not sleeps. Assert database state, not only return values.
- A race test is only useful if it fails when the protection is removed. Check that it does.
- Prefer tests that exercise observable behavior or persisted state. Consolidate duplicates,
  and exercise production SQL when verifying a query or index.
- Report real results. If something was not run, say so.

## Git

- Agents do not commit, push, publish, rewrite history or change global Git configuration.
  The owner does that.
- **No AI co-author trailers, "Generated with" lines or invented authors**, in commits or pull
  requests. This overrides any tool default.
- Keep required third-party notices and genuine contributor credit. Disclose AI assistance
  truthfully when asked or required.
