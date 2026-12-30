# How the job engine works

The protocol uses short transactions to claim a job, renew its lease, record its result and
recover it. Follow the SQL in
[`claims.py`](../../packages/taskrail-core/src/taskrail_core/persistence/claims.py),
[`leases.py`](../../packages/taskrail-core/src/taskrail_core/persistence/leases.py),
[`completions.py`](../../packages/taskrail-core/src/taskrail_core/persistence/completions.py),
[`recovery.py`](../../packages/taskrail-core/src/taskrail_core/persistence/recovery.py),
[`cancellations.py`](../../packages/taskrail-core/src/taskrail_core/persistence/cancellations.py) and
[`schedules.py`](../../packages/taskrail-core/src/taskrail_core/persistence/schedules.py).

## The life of a job

```mermaid
sequenceDiagram
    participant C as Client
    participant A as API
    participant P as PostgreSQL
    participant W as Worker
    C->>A: POST /api/v1/jobs
    A->>P: BEGIN, insert idempotency key, job, event, COMMIT
    A-->>C: 202 (only after the commit)
    W->>P: BEGIN, SELECT … FOR UPDATE SKIP LOCKED
    W->>P: job RUNNING, insert attempt and event, COMMIT
    Note over W: Handler runs in a child process. No transaction held.
    loop every 10 s
        W->>P: BEGIN, renew unexpired leases, COMMIT
    end
    W->>P: BEGIN, lock job, check worker id, epoch and expiry
    W->>P: job SUCCEEDED, DEAD, CANCELLED or READY again, close attempt, event, COMMIT
```

```mermaid
stateDiagram-v2
    [*] --> READY: submitted
    READY --> RUNNING: claimed
    RUNNING --> SUCCEEDED: result recorded
    RUNNING --> READY: failed, timed out or lease lost, with attempts left
    RUNNING --> DEAD: permanent failure, or no attempts left
    READY --> CANCELLED: cancelled
    RUNNING --> CANCELLED: cancellation requested, then confirmed
    SUCCEEDED --> [*]
    DEAD --> [*]
    CANCELLED --> [*]
```

A delayed job and a job that waits for a retry are both `READY` with `available_at` in the
future. Jobs that are nodes of a workflow can also be `BLOCKED` before they are `READY`, or end as
`SKIPPED`. [How workflows work](workflows.md) explains both. Everything on this page applies to them too.

## Claiming

Two workers must never own the same job, and one slow worker must not hold up the others.

**`FOR UPDATE`** locks the selected rows until commit. **`SKIP LOCKED`** makes other claimers
pass over locked rows instead of waiting for them. Without `SKIP LOCKED`, all workers would
queue behind the same first row.

Under READ COMMITTED a query works from a snapshot, so it can pick a row that someone else has
claimed since. After taking the lock, PostgreSQL re-evaluates the `WHERE` clause on the newest
version of the row and drops it if it is no longer `READY`. That recheck, together with the
lock, is what makes the claim safe.

Claiming takes several statements in one transaction rather than one large one. A new statement
gets a new snapshot, so everything after the locking `SELECT` sees what the previous lock holder
committed. Event sequence numbers (`max + 1`) depend on this.

If the worker dies before the commit, PostgreSQL rolls back: the job is `READY` and no attempt
was used.

**Ordering** among due jobs is priority (-100 to 100, higher first), then due time, then id. For
one claim this order is deterministic. Two guarantees do not follow from it:

- **No strict first-in, first-out order.** Claimers skip rows that others have locked, a claim
  that is rolled back makes its jobs available again later, and jobs run in parallel for different
  times. A retry or a delayed job sorts by the time it is due, not by the time it was submitted.
- **No freedom from starvation.** Priority is absolute and does not age. While enough
  higher-priority work keeps arriving, lower priorities wait. Give work that must progress its own
  queue and its own workers.

Each queue uses the ordered `ix_jobs_ready` index to find up to one batch of eligible,
unlocked rows. The query then merges these candidates in claim order. Any candidates outside the
final batch stay unchanged and remain locked only until the claim transaction ends.

The partial index `ix_jobs_ready` holds the waiting jobs of each queue in claim order, so a claim reads
only the beginning of it, however long the backlog is. That needs care in the query: PostgreSQL gives
up the order of the index when one condition covers several queues, as `queue = ANY(…)` does, and sorts
the whole backlog instead. The query therefore reads each queue in a branch of its own, limits each
branch and merges them. [The benchmarks](../benchmarks.md#claiming-from-a-deep-backlog) show the
difference, and a test counts the pages that a claim reads.

Delayed jobs of a high priority
come before due jobs of a lower one in that index, so a large number of them makes claims in the
same queue slower.

An idle worker polls after 0.25 s, then doubles the delay up to 2 s, with jitter. That bounds how
late an idle worker notices a job that has just become due.

## Why no transaction may stay open during a handler

A handler can take minutes. An open transaction for that long would occupy a connection per
running job, keep row locks, and stop vacuum from removing dead rows in the whole database,
which hurts a queue table most of all. So the claim is made durable as data (`RUNNING`, owner,
epoch) and the lock is released right away.

`executor.py` has no database imports. A test inspects `pg_stat_activity` and the connection
pool while a handler is blocked. The server also ends any TaskRail session that idles in a
transaction for 15 seconds.

## Recording the result

Once the lock is gone, ownership is a claim that has to be proven. Each claim increments
`lease_epoch`. A completion locks the row and requires the same worker id, the same epoch, state
`RUNNING` and an unexpired lease; otherwise nothing changes. This is **fencing**: it cannot stop
an old worker from running, but it stops its report from being accepted.

The worker id identifies one *incarnation* of a worker process. A restarted worker has a new id
and cannot act for its predecessor. The epoch covers the remaining case, a worker that loses a
job and later claims the same job again.

A commit whose response is lost is ambiguous. The worker sends the same report again, and the
engine answers "already recorded" if that attempt closed with that outcome. The handler is never
run again to resolve the ambiguity.

Expiry is judged by the PostgreSQL clock, read in a separate statement *after* the row lock is
held. PostgreSQL evaluates a locking `SELECT` before it waits, so a clock read there could accept
a lease that expired during the wait. An expired report is refused even if no reaper has run.

## Leases and heartbeats

A lease (30 s) says how long a job stays reserved without news from its worker. Every 10 s the
worker renews all its leases in one transaction, whatever the handlers are doing. The rules:

- PostgreSQL rejects expired renewals after taking the job lock. The schema guard samples
  the current clock in its row trigger, so an UPDATE that waited for a lock is also fenced.
- Renewal skips rows that are locked at that moment, so one contended job cannot delay the
  renewal of the others. The next heartbeat decides about it.
- If a lease expires between the bulk update's eligibility check and the row trigger,
  the savepoint rolls the update back. The worker retries the batch for the remaining leases
  and surfaces unrelated constraint failures.
- The configured heartbeat interval can be at most half the lease duration. Leave margin
  for scheduling delays and database round trips.

The worker also keeps its own deadline per job: the time *before* it sent the last successful
claim or renewal, plus the lease. It uses the monotonic clock, so it does not depend on clock
agreement with the server. If the deadline passes, the worker can no longer prove that it owns the
job and signals the handler group. A late claim response or delayed child start can leave
an unused attempt for recovery. While heartbeats fail, the worker claims nothing.

A frozen or delayed worker (`SIGSTOP`, a suspended virtual machine) can miss the local
deadline, so handlers from different attempts can overlap. PostgreSQL still fences their reports.

Worker liveness (`GET /api/v1/workers`) comes from the same heartbeat, but it is only
information. Recovery looks at job leases and never at the worker row.

## Recovery

The reaper (`taskrail-maintenance`) runs every 5 s. In one transaction it

1. selects up to 100 `RUNNING` jobs with an expired lease, `FOR UPDATE SKIP LOCKED`;
2. closes their open attempts as `EXPIRED`;
3. moves each job to `READY` after a [backoff](#retries), to `DEAD` with `attempts_exhausted` when
   it has used all `max_attempts`, or to `CANCELLED` if that was requested;
4. adds the matching event with the lost worker and epoch.

The reaper keeps no local state. Concurrent copies skip each other's locked rows. PostgreSQL
rechecks the scan predicate against a job that was renewed, completed, or recovered while the
scan ran. Completion and recovery serialize on the same row. A completion that finds an
expired lease after locking leaves recovery to the reaper.

Every claim uses up an attempt, including one whose worker died before the handler started.
Otherwise a job that crashes its worker immediately would be retried forever.

## Retries

A failed attempt is either retryable or permanent:

| Retryable | Permanent |
|---|---|
| `task_error` from `TaskError` | `task_error` from `PermanentTaskError` |
| `handler_error`, any other exception | `invalid_input`, the stored input breaks the contract |
| `handler_crashed`, the process ended without a report | `invalid_result`, the result cannot be stored |
| `execution_timeout` | |
| a lost lease | |

A permanent failure moves the job to `DEAD` at once. After a retryable one the job goes back to
`READY` if `attempt_count < max_attempts`, and otherwise to `DEAD`. The delay before attempt
*n* + 1 is drawn uniformly from

```text
[0, min(retry_max_delay_seconds, retry_initial_delay_seconds * 2^(n - 1))]
```

This is exponential backoff with full jitter. Jobs that failed together, for example because a
service they all use went down, come back spread out and not as a wave. The defaults are 5
attempts, 1 s and 300 s. A delay can be close to zero; only its upper limit grows.

The decision is made in the transaction that closes the attempt, from the counters in the locked
job row, and stored as `available_at`. A worker keeps no retry state, so restarts neither lose a
retry nor reset the budget. Failures, timeouts and lost leases use up the same budget.

## Execution timeouts

`timeout_seconds` (1 s to 24 h, default 60 s) limits one attempt. The worker measures it with the
monotonic clock from the start of child launch, and the child checks the deadline before invoking
the handler. Heartbeats run independently while the attempt is supervised.

At the deadline the worker stops reading from the handler, kills its process group with `SIGKILL`
and records `execution_timeout`. A single thread decides between "finished" and "timed out", once:
a report that has not been read by the deadline is never used, even if it was already sent. After
that the usual fencing applies. If the process does not disappear within 2 s, the worker gives the
job up and the reaper recovers it when its lease ends.

Killing a handler does not undo what it already did outside. A request that it sent can still take
effect after the timeout, also while the next attempt is running.

## Cancellation

A job that is `BLOCKED` or `READY`, whether queued, delayed or waiting for a retry, becomes `CANCELLED` in one
transaction. A running job cannot be cancelled from outside, because its handler may be doing
something at this moment. The request is therefore stored first, as `cancel_requested_at`, and the
job stays `RUNNING` under its lease:

1. The next heartbeat renews the lease and returns the request to the worker.
2. The worker kills the handler and reports the cancellation, fenced like any other report.
3. If the worker is gone, the reaper moves the job to `CANCELLED` when the lease expires.

With the default configuration, the worker checks for cancellation on its 10 s heartbeat.
Database delays and missed heartbeats can extend the wait.

Cancellation, claim, completion and recovery all lock the job row, and the first one decides:

| First | Second | Result |
|---|---|---|
| completion | cancellation | the outcome stands, the request gets 409 |
| cancellation | completion | `CANCELLED`, a result is discarded |
| claim | cancellation | running job with a stored request |
| cancellation | claim | `CANCELLED`, the claim skips the job |
| cancellation | reaper | `CANCELLED`, no retry |
| reaper | cancellation | the requeued job is cancelled at once |

A stored request cannot be withdrawn, and a CHECK constraint leaves `CANCELLED` as the only way for
the job to end.

`CANCELLED` says that TaskRail stopped working on the job. It does **not** say that the job had no
effects. The attempt records what is known: `SUCCEEDED` if the handler had already finished,
`FAILED`, `CANCELLED` if the worker stopped it, or `EXPIRED` if nobody knows.

## Dead letters and redrive

`DEAD` jobs stay in the `jobs` table; the dead-letter list is a view of them with their last
attempt. `error_code` names the last failure. After a lost lease there is no report, so the code is
`attempts_exhausted`. The `job.dead` event also has the reason, `permanent_failure`,
`attempts_exhausted` or `lease_expired`.

A redrive reads the `DEAD` job and submits a new one with the same task, input, queue and policy, a
full attempt budget and `original_job_id`. The original is not touched, so its history stays true.
The new job runs the handler again from the start, with a new `job_id`. A handler that uses
`job_id` to deduplicate external effects will not recognize the effects of the original.

Nodes of a workflow cannot be redriven. Rerun the [workflow](workflows.md#the-life-of-a-run) instead. A
node whose input could not be resolved is `DEAD` without any attempt.

Two redrive requests create two jobs unless they carry the same `Idempotency-Key`.

## Recurring schedules

A schedule is a cron expression in UTC and a job template. The scheduler runs in the maintenance
process next to the reaper, as an independent loop. Every second it

1. locks up to 100 enabled schedules with `next_due_at` in the past, `FOR UPDATE SKIP LOCKED`;
2. for each, inserts the job, its `job.submitted` event and a `schedule_occurrences` row;
3. advances `next_due_at` to the occurrence after the one it dispatched, and commits it all.

**One job per occurrence.** A second scheduler skips the locked row. If its scan started before the
commit, PostgreSQL rechecks the row and finds it no longer due. The primary key
`(schedule_id, scheduled_for)` refuses a duplicate even if that logic were wrong. This covers the
creation of the job. Its execution is at-least-once, like that of every job.

**Crashes and outages.** Before the commit nothing has happened and the schedule is still due. After
it there is nothing left to do. The next due time is calculated from the scheduled time and not
from the time of dispatch, so delays do not add up.

**Missed runs.** Each occurrence that is at most `misfire_grace_seconds` old (default 300 s, up to 7
days) is still dispatched, one job each, oldest first. Older ones are skipped with a log entry.
After a 10-minute outage a schedule for every minute therefore creates about 5 jobs, and a daily one
that came due 6 minutes ago creates none.

**Changes.** An update locks the schedule row, so it takes effect either before or after a
dispatch. A new cron expression or enabling a schedule starts from the current database time.
A disable-only request works even after the scheduled task has been retired. Existing jobs keep
their own state and policy.

Expressions have the five standard fields with lists, ranges, steps and English month and day names.
If both day fields are restricted, a day that matches either one matches, as in classic cron.
Seconds, `@daily`, `L` and `#` are not accepted.

## Handler processes

Each attempt runs in its own child process, forked from a clean fork server and not from the
worker. This gives the worker three things a thread cannot: a handler that blocks or holds the
GIL does not stop heartbeats, a handler that crashes becomes a failed attempt instead of a dead
worker, and a handler can be stopped at any time with `SIGKILL`.

The child sends one bounded JSON message over a local socket. The supervisor watches the
child's exit separately so a descendant holding the socket open cannot strand the slot. The
child leads its own process group. The supervisor signals that group when the attempt ends,
and the child watches for the worker process to disappear.

Limits of this isolation:

- It is not a security sandbox. A handler has the worker's user, environment and network access,
  including the database URL.
- A handler can escape cleanup by moving a subprocess to another session.
- `SIGKILL` gives no chance to clean up, and cannot undo effects that already happened.
- Memory and CPU are not limited. Only the [execution time](#execution-timeouts) is.

On `SIGTERM` the worker stops claiming and waits up to 30 s for its active attempts while it
keeps renewing. Then it kills the rest, leaves those jobs to the reaper and exits with code 1.
The supervisor has a separate cleanup budget. If a launch thread never returns, the worker
exits directly. Database operations have deadlines, and driver cleanup can add time after
a connection stops responding.

If a claim runs into that limit, it may still have been committed. The worker does not know about
the job then, and the reaper recovers it when the lease expires.

## Crash windows

| Worker dies… | State afterwards | Consequence |
|---|---|---|
| before the claim commits | `READY` | none, another worker claims it |
| after the claim, before the handler | `RUNNING` | recovered after the lease expires; one attempt used |
| during the handler | `RUNNING` | recovered; side effects may be partial and are repeated |
| after the handler, before the result commits | `RUNNING` | recovered; **side effects happen twice** |
| after the result commits | terminal | none |

The fourth row is why no queue can promise exactly-once *execution*: an external side effect and
a PostgreSQL commit cannot be made atomic. Fencing does not change that. It decides which report
PostgreSQL accepts, but an email service or a payment API never sees the epoch.

TaskRail promises at most one accepted outcome per job, and at-least-once execution within the
attempt budget. Handlers with side effects should pass `context.job_id` to the external system as
a deduplication key.

## Idempotent submission

If the connection drops after the commit, the client does not know whether the job exists. With
an `Idempotency-Key` it can simply send the request again.

The primary key `(principal, action, key)` decides races. The principal is the id of the caller's
credential, so two callers cannot collide or read each other's jobs through a guessed key. A second insert of the same key waits
for the first transaction. If that commits, the second one reads the stored job; if it rolls
back, the second one proceeds as a new submission. A SHA-256 hash of the canonical request (sorted
keys, defaults applied) detects a key reused for something else, which returns 409.

Keys are kept indefinitely for now. Expiry comes with the general history retention policy.

## What the database enforces by itself

| Invariant | Mechanism |
|---|---|
| A job has a lease exactly when it is `RUNNING` | `ck_jobs_lease_iff_running` |
| Result only on success, error only on failure, finish time only when terminal | CHECK constraints |
| One open attempt per job | partial unique index `uq_job_attempts_open` |
| One attempt per number and per epoch | unique constraints |
| A job has a matching open attempt exactly when it is `RUNNING` | deferred constraint triggers on jobs and attempts |
| Attempts stay within `max_attempts`, and a `READY` job has one left | `ck_jobs_attempt_budget` |
| Only a claim increases the epoch, the owner stays fixed, and expired leases cannot be extended | `jobs_validate_lease` and `jobs_validate_lease_expiry` triggers |
| A job with a cancellation request can only end as `CANCELLED`, and the request stays | `ck_jobs_cancellation_consistent` and `jobs_cancellation_immutable` trigger |
| One job per schedule occurrence, and one occurrence per job | primary key and unique constraint of `schedule_occurrences` |
| A schedule has a due time exactly when it is enabled | `ck_schedules_due_iff_enabled` |
| Initial and allowed job states | state-transition trigger and CHECK constraint |
| Unique event order per job or workflow run | unique constraint, with gapless sequence allocation under its row lock |
| Finished jobs, closed attempts, events and occurrences reject edits | `BEFORE UPDATE` triggers |

The triggers do not cover `DELETE`, because a retention job will need it. A foreign key prevents
deleting a job that still has attempts.

## Trust model

Jobs are data. A job names a task that must be in the manifest, at an exact version, with input
that its model accepts, and a worker runs only handlers it was built with. Nothing in a job can
select a module, a file or a command. Handlers themselves are trusted code: they run
with the worker's privileges. Who may submit and control jobs is described in
[Access and security](../operations/access.md).

The API exposes task results and omits the inputs of jobs, schedules and workflows. A handler can signal an expected
failure with `TaskError`. The worker discards exception messages and records only the exception
type for an unexpected handler error.
