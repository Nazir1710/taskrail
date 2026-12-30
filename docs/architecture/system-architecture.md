# System architecture

TaskRail is a job queue and workflow orchestrator that keeps all of its state in PostgreSQL. This page
gives the whole picture and the reasons for it. Two pages go into detail:
[How the job engine works](../engineering/job-engine.md) and
[How workflows work](../engineering/workflows.md).

- [Services](#services)
- [Life of a job](#life-of-a-job)
- [Lease ownership and recovery](#lease-ownership-and-recovery)
- [Workflows](#workflows)
- [Scheduling and retries](#scheduling-and-retries)
- [Who may do what](#who-may-do-what)
- [Monitoring and tracing](#monitoring-and-tracing)
- [Data model](#data-model)
- [Decisions](#decisions)
- [Guarantees](#guarantees)
- [What limits it](#what-limits-it)

## Services

```mermaid
flowchart LR
    subgraph clients [Clients]
        SDK[Python SDK and<br/>command line]
        Browser
    end
    subgraph edge [Public stack only]
        Ingress[Ingress<br/>TLS and limits]
    end
    subgraph services [TaskRail]
        API[API]
        Web[Dashboard<br/>static files]
        W[Workers<br/>1 to n]
        M[Maintenance, 1 to n<br/>reaper, scheduler, reconciler]
    end
    DB[(PostgreSQL)]
    SDK --> Ingress
    Browser --> Ingress
    Ingress --> API
    Ingress --> Web
    API <--> DB
    W <--> DB
    M <--> DB
```

| Service | Does | Never does |
|---|---|---|
| **API** (`apps/api`) | Authenticates, authorizes and validates a request, then runs one transaction | Runs a task |
| **Worker** (`apps/worker`) | Claims jobs, runs each handler in a process of its own, renews leases, records results | Accepts requests |
| **Maintenance** (`apps/maintenance`) | Recovers jobs of dead workers, submits scheduled jobs, moves workflow runs forward | Runs a task |
| **Dashboard** (`apps/dashboard`) | Shows state and sends commands, through the same API as every client | Decides who may do something |

The services never call each other. A worker does not know that there is an API; it sees rows. That is
why any of them can stop, restart or run in several copies without the others noticing more than a
delay. All rules live in one package, `packages/taskrail-core`: `domain` holds state machines and
policies without any I/O, and `persistence` holds the transactions.

## Life of a job

```mermaid
stateDiagram-v2
    [*] --> READY: job, or first node of a workflow
    [*] --> BLOCKED: node that waits for others
    BLOCKED --> READY: all dependencies succeeded
    BLOCKED --> SKIPPED: a dependency failed
    BLOCKED --> DEAD: input cannot be resolved
    BLOCKED --> CANCELLED
    READY --> RUNNING: claimed
    READY --> CANCELLED
    RUNNING --> SUCCEEDED: result recorded
    RUNNING --> READY: failed or lease expired, attempts left
    RUNNING --> DEAD: permanent failure or no attempts left
    RUNNING --> CANCELLED: worker confirmed, or lease expired
```

`READY` includes jobs that are not due yet: a delayed job and a job waiting for its next attempt differ
only in `available_at`. Every change of state commits together with its attempt and an event, or not at
all. Terminal states never change.

## Lease ownership and recovery

A claim is a short transaction. Afterwards nothing is locked, and the worker owns the job because the
row says so: worker id, an **epoch** that grows with every claim, and an expiry.

```mermaid
sequenceDiagram
    participant A as Worker A
    participant P as PostgreSQL
    participant R as Reaper
    participant B as Worker B
    A->>P: claim: RUNNING, owner A, epoch 1, expires in 30 s
    Note over A: runs the handler, no transaction open
    A->>P: heartbeat every 10 s: renew
    Note over A: hangs, or loses its connection
    R->>P: lease expired: close attempt 1, READY after a delay
    B->>P: claim: RUNNING, owner B, epoch 2
    Note over B: runs the handler again
    B->>P: complete with epoch 2: accepted
    A->>P: complete with epoch 1: refused as stale
```

The last line is **fencing**. TaskRail cannot stop a worker that is cut off, but it refuses what that
worker reports. The effects of the first run outside PostgreSQL have still happened, which is why
handlers must be [idempotent](#guarantees).

## Workflows

A workflow definition is an immutable graph under a name and version. Starting a run creates all of its
jobs in one transaction: the first nodes `READY`, the others `BLOCKED`.

```mermaid
flowchart LR
    E1[extract north] --> T1[transform north]
    E2[extract south] --> T2[transform south]
    T1 --> L[load]
    T2 --> L
```

```mermaid
sequenceDiagram
    participant W as Workers
    participant P as PostgreSQL
    participant C as Reconciler
    W->>P: extract north SUCCEEDED
    C->>P: lock run, read its nodes
    C->>P: transform north: resolve input, BLOCKED to READY
    W->>P: transform north and transform south SUCCEEDED
    C->>P: load: all dependencies succeeded, READY
    W->>P: load SUCCEEDED
    C->>P: all nodes ended: run SUCCEEDED
```

Nodes are ordinary jobs, so claims, leases, retries and timeouts work as for any other. The reconciler
visits active runs in turn. It holds no state of its own: after a crash the next visit reads the same
rows and comes to the same conclusion. If a node fails for good, its descendants are `SKIPPED` while
independent branches continue.

## Scheduling and retries

```mermaid
flowchart TD
    S[Schedule due at 06:30] -->|one transaction| O[occurrence row<br/>key: schedule and 06:30]
    O --> J[job READY]
    O --> N[next_due_at = tomorrow 06:30]
    J --> A{attempt}
    A -->|success| OK[SUCCEEDED]
    A -->|temporary failure| L{attempts left?}
    L -->|yes| D[READY again after a random delay<br/>up to min of cap and base × 2^n] --> A
    L -->|no| X[DEAD]
    A -->|permanent failure| X
    X -->|redrive| J2[new job that refers to the old one]
```

The primary key of the occurrence makes it impossible that two schedulers create two jobs for the same
time. Occurrences missed for longer than a grace period are skipped. The random delay keeps jobs that
failed together from coming back together.

## Who may do what

```mermaid
flowchart LR
    Internet([Internet]) -->|HTTPS| I[Ingress]
    subgraph trusted [Internal networks, no published port]
        I -->|"X-Forwarded-*, believed<br/>from this network only"| API
        API -->|taskrail_api| DB[(PostgreSQL)]
        W[Worker] -->|taskrail_worker| DB
        M[Maintenance] -->|taskrail_maintenance| DB
        MG[Migration] -->|taskrail_owner| DB
    end
    W -.->|handlers may| Out([Outside])
```

| Boundary | Check |
|---|---|
| Client to ingress | TLS, host name, limits for each address |
| Ingress to API | API key or browser session, role of the credential, limits for each credential, validation |
| Service to PostgreSQL | A database role with the least privileges that the service needs |
| Job to worker | A job names a registered task. It cannot bring code |
| Handler to worker | None. Handlers are trusted code |

[Access and security](../operations/access.md) has the details and the threat model.

## Monitoring and tracing

```mermaid
flowchart LR
    API & Workers & Maintenance -->|/metrics| P[Prometheus] --> G[Grafana]
    P --> AL[Alert rules]
    API & Workers -.->|OTLP spans| C[Collector]
    API & Workers & Maintenance -->|JSON lines| L[Logs]
    DB[(PostgreSQL)] -->|events and attempts| D[Dashboard]
```

History in PostgreSQL is the record of what happened. Metrics, logs and traces are for operation: they
can be incomplete, and no job waits for them or fails because of them. The trace context is stored with
the job, so one trace leads from the request to every attempt. See
[Observability](../operations/observability.md).

## Data model

```mermaid
erDiagram
    jobs ||--o{ job_attempts : "has"
    workflow_definitions ||--o{ workflow_runs : "is run as"
    workflow_runs ||--o{ jobs : "consists of"
    workflow_runs ||--o{ workflow_edges : "orders its jobs by"
    schedules ||--o{ schedule_occurrences : "is due at"
    schedule_occurrences ||--|| jobs : "created"
    api_credentials ||--o{ browser_sessions : "opened"
```

Besides these there are `execution_events` (append-only history of jobs and runs), `idempotency_keys`
and `workers`. Constraints and triggers enforce the important invariants, so that a defect in the code
fails instead of corrupting state; the engine page
[lists them](../engineering/job-engine.md#what-the-database-enforces-by-itself). Alembic migrations are
the only way the schema changes, and every service refuses to start on a revision that it does not
know.

## Decisions

| Decision | Because | Costs |
|---|---|---|
| **PostgreSQL is queue and store** | State, result, attempt and event change in one transaction. With a separate broker, a crash between the two leaves them in disagreement | Several transactions and row versions for each job; polling; one server to scale |
| **At-least-once execution with fencing** | A handler's effect and a commit in PostgreSQL cannot be made atomic | Handlers must tolerate repetition |
| **Leases in rows instead of open transactions** | A transaction held for minutes would occupy a connection and stop vacuum | Recovery takes as long as the lease |
| **Database clock for everything stored** | Workers' clocks differ | The clock is read again after each lock |
| **A process for each attempt** | It can be killed at any time and cannot take the worker down | [Most of the cost](../benchmarks.md) of a very short job |
| **Polling, no `LISTEN`/`NOTIFY`** | One mechanism that also finds delayed jobs and survives lost connections | Up to 2 s until an idle worker notices a job |
| **A reconciler instead of releasing nodes on completion** | A completion locks only its job; one place decides about a run and can always be repeated | Up to a second or so for each level of a graph |
| **Static, versioned graphs** | They can be validated before they run and explained afterwards | No conditions, loops or nodes added at run time |
| **Registered tasks only** | A job is data. Nobody who can submit jobs can run code | A new task needs a new worker image |
| **Event stream as a hint only** | A dashboard that missed a message just reads the current state | Extra reads |

## Guarantees

TaskRail promises:

- A job is stored before its submission is confirmed. Repeating the request with the same idempotency
  key does not create another.
- A job runs **at least once**, within its attempt limit, unless it is cancelled first or its worker
  dies before the handler starts, every time.
- At most one outcome is accepted for a job, and it never changes.
- A node starts only after all of its dependencies have succeeded.
- A scheduled time creates at most one job.

It does not promise that a handler runs only once, that jobs start in the order of submission, that
low priorities ever run while higher ones keep arriving, or that a cancelled job had no effects.

## What limits it

- **One PostgreSQL server.** While it is down, nothing is accepted, started or completed. Jobs survive.
- **One computer** in the stacks that this repository ships. Workers on others work, if they can reach
  PostgreSQL over a private network; no configuration for that is included or tested.
- **History** grows until somebody [deletes it](../operations/runbooks.md#delete-old-history).
- **Throughput.** [Benchmarks](../benchmarks.md) show how much one computer does, and what it is spent
  on. For very short jobs in large numbers, a broker-based queue is the better tool.
