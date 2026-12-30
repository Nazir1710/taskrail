# How workflows work

A workflow is a fixed graph of tasks. Each node is an ordinary job: the same workers claim it, under
the same leases, retries, timeouts and fencing as described in
[How the job engine works](job-engine.md). What workflows add is a state in which a job waits for others,
and a loop that ends the wait. Follow the code in
[`domain/workflows.py`](../../packages/taskrail-core/src/taskrail_core/domain/workflows.py) (rules),
[`persistence/workflows.py`](../../packages/taskrail-core/src/taskrail_core/persistence/workflows.py)
(publish, submit, rerun) and
[`persistence/reconciliation.py`](../../packages/taskrail-core/src/taskrail_core/persistence/reconciliation.py)
(everything that happens to a run afterwards).

## Definitions

A definition is identified by a name and a version and never changes. Publishing the same content again
returns the existing one. Different content under the same version gets 409. Runs refer to an
exact version, so publishing version 2 has no effect on runs of version 1.

Definitions are validated before anything is stored, in this order. Each stage reports all of its
problems with their location, and later stages can rely on the earlier ones:

1. **Size:** at least one node, at most 100 nodes and 500 dependencies.
2. **Dependencies:** unique node ids; every dependency exists, is listed once and is not the node itself.
3. **Cycles:** a topological sort (`graphlib`) in levels. A node's level is the length of the longest path
   leading to it. If the sort gets stuck, the members of one cycle are reported.
4. **Depth:** at most 50 levels.
5. **Tasks and inputs:** the exact task version is in the manifest, references are well formed and
   point to direct dependencies, and the parts of the input without references match the task's model.

Several roots and disconnected branches are allowed. The three limits are settings of the API.

Nodes are stored ordered by level and id, with every default written out. The order in which an
author lists nodes therefore does not matter, and a later change of a default does not change a
published workflow. A SHA-256 hash of this form decides whether two definitions are the same.

## Passing data

A reference is an object with the single key `$ref`. It can stand anywhere in a node's input, also
for the whole input:

```json
{"$ref": {"source": "run_input", "path": ["customer", "id"]}}
{"$ref": {"source": "node_output", "node": "load", "path": ["rows", 0]}}
```

A path is a list of at most 16 object keys and array indexes. Resolving it is a lookup. There are no
expressions, defaults or conversions, and an inserted value is data: something that looks like a
reference inside an output is not followed. Other keys that start with `$` are rejected.

A node can refer only to its direct dependencies. All of them have succeeded when it is released, so
their results are final. The inserted values together with the rest must stay within
`TASKRAIL_MAX_INPUT_BYTES`. The limit applies while the input is being built.

What is wrong is reported as early as it can be known:

| Known | Problem | Result |
|---|---|---|
| when publishing | malformed reference, unknown field, wrong constant | 422, nothing stored |
| when submitting | a required run-input path is missing or a node input can already be resolved and fails validation | 422, no run or jobs stored |
| when releasing | an output lacks a value | node `DEAD` with `reference_not_found` |
| when releasing | an output has the wrong type or is too large | node `DEAD` with `invalid_input` |

A node that dies at its release has no attempt. Its `job.dead` event names the reason and, for a missing
value, the reference. Trying again could not help, because a stored result never changes.
An explicit JSON `null` at the referenced path is passed to the task input validator.

## The life of a run

Submission creates the run, one job per node, the edges and the first events in one transaction. Nodes
without dependencies are `READY` with their resolved input. All others are `BLOCKED` with no input yet.

```mermaid
stateDiagram-v2
    state "Run" as run {
        [*] --> RUN_RUNNING: submitted
        RUN_RUNNING --> RUN_SUCCEEDED: every node succeeded
        RUN_RUNNING --> RUN_FAILED: every node ended, not all succeeded
        RUN_RUNNING --> RUN_CANCELLED: cancellation requested, every node ended
    }
    state "Node, before it is an ordinary job" as node {
        [*] --> BLOCKED: has dependencies
        BLOCKED --> READY: every direct dependency succeeded
        BLOCKED --> DEAD: input cannot be resolved
        BLOCKED --> SKIPPED: a direct dependency failed, was skipped or cancelled
        BLOCKED --> CANCELLED: cancelled
    }
```

From `READY` on, a node follows the [life of a job](job-engine.md#the-life-of-a-job).

**Failure.** A failed attempt with attempts left moves a node back to `READY`, and its dependents stay
`BLOCKED`. Once it is `DEAD`, all its descendants are skipped in one step. Other branches continue. The
run ends when every node has ended, never earlier. Cancelling a single node counts as its failure.

**Cancellation.** A request is stored in the run together with the cancellation of all `BLOCKED` and
`READY` nodes. Running nodes get the request that [single jobs](job-engine.md#cancellation) get, so their
workers stop them at the next heartbeat, or the reaper does when the worker is gone. The run ends as
`CANCELLED` once all nodes have ended. A request that arrives before the run has ended decides its
state, even if the last node has just succeeded. Requests against a succeeded or failed run get 409.
A repeated accepted request succeeds without adding another event. Cancelling leaves external effects in place.

**Rerun.** A finished run can be repeated as a new run with the same definition version and input, new
jobs, full attempt budgets and `original_run_id`. The original is only read. All nodes run again, also
those that had succeeded, and with new job ids. Nodes cannot be redriven on their own, because the
rest of a finished run could not follow.

## The reconciler

The reconciler runs in the maintenance process as an independent loop next to the reaper and the
scheduler. It never runs a task. Every second it visits up to 100 active runs, each in a transaction of
its own:

1. Lock the run that was visited longest ago, `FOR UPDATE SKIP LOCKED`, and record the visit.
2. Lock its `BLOCKED` jobs in the order of their ids, then read the states of all of its jobs.
3. Release every blocked node whose direct dependencies have all succeeded, with its resolved input.
4. Skip every blocked node that can no longer run.
5. If every node has ended, finish the run.

If a cancellation was requested, it only cancels what is left and finishes the run.

**No events or memory are involved.** A visit derives everything from the current rows, so a repeated visit
changes nothing. If the reconciler dies before the commit, PostgreSQL rolls back and the next visit does
the same work. A commit preserves the progress across restarts. Workers do not send notifications. When
there is spare capacity, an eligible node waits for a reconciler visit and a worker poll. Queue backlog,
worker availability and database contention can increase that wait.

**Several replicas** share the work. `SKIP LOCKED` keeps them off the same run. A replica that picked a run
just before another one finished with it finds, after locking, that the visit time has changed, and takes
the next one.
Only the holder of the run's lock can release its nodes, and `BLOCKED → READY` can happen once.

**Fairness.** The order is by last visit. A run is eligible again once its visit interval has elapsed.
Processing happens inside a savepoint. A PostgreSQL lock wait during that work can last one second
per lock acquisition. If it times out, the reconciler rolls back the work of that visit, commits the
visit timestamp, and continues. It uses the same savepoint for a run-specific integrity or application
error. A connection failure rolls back the outer transaction and the loop retries.

### Lock order

Whoever needs both locks the run before its jobs, and jobs in the order of their ids. The claim, heartbeat,
completion and recovery transactions lock only jobs and never a run. Claims, heartbeats and the reaper
also skip locked jobs. This ordering prevents a run-to-job lock cycle among these operations.

| First | Second | Result |
|---|---|---|
| release | cancellation of the run | the released node is cancelled as `READY` |
| cancellation of the run | release | nothing is released |
| claim | cancellation of the run | running node with a stored request |
| cancellation of the run | claim | `CANCELLED`, the claim finds nothing |
| completion | cancellation of the run | the node keeps its outcome, the run ends as `CANCELLED` |
| cancellation of the run | completion | the node ends as `CANCELLED`, a result is discarded |
| end of the run | cancellation of the run | the state stands, the request gets 409 |

## What the database enforces by itself

| Invariant | Mechanism |
|---|---|
| Published definitions are immutable and cannot be deleted. Finished runs and the definition, input and origin of a run are immutable | workflow definition and run triggers |
| One job per run and node | `uq_jobs_workflow_run_id_node_id` |
| Edges connect two different nodes of the same run, and only a blocked node can get one | foreign keys, CHECK constraint and trigger |
| A committed run contains exactly the published jobs and edges, with predecessors before children in the canonical definition | deferred constraint trigger on run creation |
| Node identities and dependencies are fixed after materialization | workflow run, job and edge triggers |
| A node is released only after all its dependencies succeeded, and never after a cancellation request | `jobs_validate_blocked_node` trigger |
| A node is skipped only if a dependency failed, was skipped or was cancelled | the same trigger |
| Only nodes can be `BLOCKED` or `SKIPPED`, and then they have no attempts | `ck_jobs_node_states` |
| A job without an input can never be `READY`, `RUNNING` or `SUCCEEDED` | `ck_jobs_input_known` |
| A run ends only after all its nodes, in a state that matches them | `workflow_runs_validate_transition` trigger |
| `CANCELLED` exactly when a finished run has a cancellation request, which cannot be withdrawn | CHECK constraint and trigger |

The API produces the canonical topological order at publication. The deferred database guard checks
that order and the actual job and dependency rows before any part of a run becomes visible. Task
manifest and template validation stay in the application.

## History

A run has events of its own (`workflow.submitted`, `workflow.cancel_requested` and its end), and so has
each node. `GET /workflow-runs/{id}/events` merges them in the order of their time. While a run is
active, transactions that overlap can commit events out of that order, so a reader who follows the pages
of an active run can miss one. The history of a finished run is complete.
