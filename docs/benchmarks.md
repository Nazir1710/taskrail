# Benchmarks

What TaskRail does on one laptop, how that was measured, and what limits it. The per-run results are in
[`benchmarks/results/`](../benchmarks/results).

## Independent v0.2.0 measurements

| Workload | Independent result |
|---|---|
| Minimal jobs, 1 worker | 50.65–60.99 successful attempts/s |
| Minimal jobs, 4 workers | 98.54–101.16 successful attempts/s |
| Minimal jobs, 4 workers, 300,000 waiting jobs | 74.59–94.79 successful attempts/s |
| Client request start to stored result, target 20 submissions/s | p50 144 ms, p95 287 ms, p99 371 ms |
| Stored job creation to stored result, same load | p50 127 ms |
| Workflow with 1 node, 8 parallel nodes, then 1 node | Trial medians of 4.075 s and 4.086 s, 20 successful runs |

Each workload ran twice. The latency tests ran for 55 seconds each, and all 2,158 acknowledged jobs
succeeded. The execution rates count attempts that finished successfully in the measurement window.
The audit used the final claim query and ran scenarios sequentially at niceness 5 on the same
laptop as the earlier benchmarks. The observed ranges reflect that host's competing work and
variable clock speed. Earlier trials measured a median of 140 minimal attempts/s with four workers.
The independent throughput described here was lower. [Independent trial data](../benchmarks/results/reproduced-v0.2.0.json).

```bash
uv run python -m benchmarks run execution_minimal_1_workers execution_minimal_4_workers \
  execution_deep_backlog steady_20_per_second workflow_fan_out --repeats 2 \
  --output /tmp/taskrail-performance.json
```

## Conditions

| | |
|---|---|
| Computer | Laptop, Intel Core i5-8365U (4 cores, 8 threads), 7 GB of memory, SSD |
| Software | Linux 7.0, Python 3.13.18, PostgreSQL 17.12 in Docker with the settings of its image: 128 MB `shared_buffers`, `fsync` and `synchronous_commit` on |
| Load generator | On the same computer, so it competes for the CPU |
| API limits | The limit per credential and the limit of waiting jobs are off, because one key stands for many clients |

The services run as normal processes with their [least-privileged database
roles](operations/access.md#database-roles) and without tracing. Each measurement gets a new, migrated
database. Workers have 4 slots.

A laptop is a poor laboratory: under load the clock of this one drops from about 3 to 2 GHz, and other
programs were running. Most historical scenarios ran three times. The tables show the median of the
runs with the lowest and highest. The result files record the clock and CPU use of the whole computer
and retain per-run latency summaries. Pooled percentiles use all samples across the runs and appear
only if at least ten samples lie beyond them.

- **Submission** counts successful HTTP responses. The closed-loop generator discards its first second.
- **Execution** counts completed attempts in a timed database-clock window after a two-second warm-up.
  The current runner also reports how many of those attempts succeeded. Large-backlog runs sample
  a steady window with jobs still waiting when it ends.
- **Result latency** in the historical measurements starts at persisted row creation. The current
  runner also measures from the start of the corresponding HTTP call to the stored result for each
  acknowledged job that succeeds. These timestamps share the same host clock in this benchmark.

## Historical measurements

The sections below preserve the original measurements and their earlier comparisons. The raw
historical summaries are in [performance.json](../benchmarks/results/performance.json) and
[reliability.json](../benchmarks/results/reliability.json).

### Submission

`POST /api/v1/jobs` with a small input. Each client sends its next request when the last one is answered.

| Clients | API processes | Requests/s | p50 | p95 | p99 | API CPU | PostgreSQL CPU |
|---:|---:|---:|---:|---:|---:|---:|---:|
| 1 | 1 | 90 (89–90) | 11 ms | 12 ms | 20 ms | 0.6 cores | 0.1 |
| 8 | 1 | 138 (118–140) | 59 ms | 79 ms | 112 ms | 1.0 | 0.2 |
| 32 | 1 | 131 (121–132) | 238 ms | 389 ms | 500 ms | 1.0 | 0.2 |
| 32 | 2 | 191 (190–194) | 161 ms | 209 ms | 441 ms | 2.0 | 0.4 |

An API process uses one core. From there on more clients only wait longer, and more processes help. Each
submission is durable before it is answered.

### Execution

Attempts per second from a full queue. A minimal job returns its input.

| Jobs | Workers | Attempts/s | Claim to result, p50 | p95 | p99 | Worker CPU | PostgreSQL CPU | Worker memory |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| Minimal | 1 | 87 (84–88) | 28 ms | 37 ms | 41 ms | 1.8 cores | 0.5 | 93 MB |
| Minimal | 2 | 121 (109–121) | 40 ms | 53 ms | 67 ms | 3.4 | 0.9 | 174 MB |
| Minimal | 4 | 140 (134–142) | 65 ms | 89 ms | 105 ms | 5.3 | 1.3 | 335 MB |
| Minimal | 8 | 140 (133–143) | 137 ms | 194 ms | 223 ms | 5.3 | 1.3 | 640 MB |
| 50 ms | 4 | 131 (123–132) | 97 ms | 115 ms | 128 ms | 4.6 | 1.2 | 348 MB |
| 1 s | 4 | 14.6 (14.4–15.0) | 1.04 s | 1.06 s | | 0.5 | 0.2 | 388 MB |
| Minimal, 300,000 waiting | 4 | 139 (130–142) | 66 ms | 92 ms | 113 ms | 5.2 | 1.3 | 333 MB |
| Minimal, 300,000 finished | 4 | 133 (123–138) | 66 ms | 102 ms | 139 ms | 4.9 | 1.2 | 325 MB |

With four workers all eight threads are busy, so eight workers do no more. For jobs of a second, 16 slots
could do 16 per second at best; they were occupied 97% of the time and added about 40 ms to each job.

An attempt costs about 25 ms of CPU while cores are free and 45 ms when all threads are busy.
PostgreSQL has about a fifth of that. Most of the rest is the process in which each attempt runs, which
is what makes it possible to [stop any handler at any moment](engineering/job-engine.md#execution-timeouts).
For jobs that take a second or more this does not matter. For thousands of tiny jobs per second, use a
message broker.

### Moderate load

20 submissions per second at random moments, 2 workers, for five minutes: 5,975 jobs, all completed, none
refused, with a steady rate of 571 to 623 completions in every 30 s.

| | p50 | p95 | p99 | Longest |
|---|---:|---:|---:|---:|
| Answer to the submission | 21 ms | 53 ms | 67 ms | 158 ms |
| Wait until a worker claims the job | 79 ms | 207 ms | 270 ms | 458 ms |
| **Job row creation to stored result** | **122 ms** | **260 ms** | **324 ms** | **484 ms** |

This used 0.3 cores for the API, 0.5 for the workers and 0.2 for PostgreSQL. The wait is mostly the polling
interval of a worker, which starts at 0.25 s. After a pause it grows up to 2 s
(`TASKRAIL_WORKER_MAX_IDLE_SECONDS`), so the first job after a quiet time can wait that long.

### Priorities, retries, delays and schedules

| Scenario | Result |
|---|---|
| 1,500 waiting jobs of three priorities | 121 jobs/s (115–125). No job started while a more urgent one waited |
| 500 jobs that fail twice and then succeed | 118 attempts/s (115–118), exactly three for each job |
| 400 jobs that fall due over 20 s | Started 68 ms after their time (p50), 188 ms (p95), 384 ms at most, none early |
| 100 schedules due in the same minute, two schedulers | All jobs submitted within 0.9 s and started within 3.8 s. 200 occurrences, none twice |

### Workflows

| Shape | Reconciler interval | Time for a run, median | Longest |
|---|---:|---:|---:|
| 1 node, then 8 in parallel, then 1 | 1 s (default) | 4.1 s | 5.1 s |
| The same | 0.25 s | 1.2 s | 1.8 s |
| 5 nodes in a chain | 1 s | 6.3 s | 7.3 s |

The nodes themselves take milliseconds. The time is the interval in which the reconciler visits a run
(`TASKRAIL_RECONCILER_INTERVAL_SECONDS`): one visit for each level and one to finish. Each visit updates
one row, even if nothing is to be done. With 100 runs that only wait, that costs 0.35 cores at an interval
of 1 s and 0.83 at 0.25 s. The default favors many long runs. Shorten the interval if you have few
runs of short steps.

### Reading a long history

One request at a time, with 300,000 finished jobs in a database of 424 MB:

| Request | p50 | Longest |
|---|---:|---:|
| One job | 9 ms | 15 ms |
| List of jobs | 9 ms | 11 ms |
| List of dead jobs | 8 ms | 21 ms |
| Statistics of the last hour | 15 ms | 17 ms |
| Statistics of the last 24 hours | 61 ms | 64 ms |
| Overview | 57 ms | 78 ms |

The overview counts all jobs, so its time grows with the history. Remove
[old history](operations/runbooks.md#delete-old-history) before it reaches many millions of jobs.

### What the measurements changed

Both comparisons ran the old and the new code in turn (old, new, new, old, old, new) with the same
parameters. All runs are in [`before-after.json`](../benchmarks/results/before-after.json).

| Scenario | Before | After | |
|---|---:|---:|---:|
| 4 workers, 300,000 jobs waiting | 11.1/s | 141.0/s | ×12.7 |
| 4 workers, 10,000 jobs waiting | 114.9/s | 143.2/s | +25% |
| 4 workers, 300,000 finished jobs | 116.9/s | 143.9/s | +23% |
| Submission, 8 clients | 126.1/s | 140.3/s | +11% |

#### Claiming from a deep backlog

The original claim query selected `queue = ANY(…)`. PostgreSQL could not use the index to provide
one global order, so its plan read and sorted the waiting jobs. The historical comparison above used
separate ordered index scans with a fixed cap before locking. The current query skips locked rows
within each queue's scan, limits it to one batch and merges the candidates. A regression test locks
1,000 urgent jobs and verifies that the next unlocked urgent job still beats lower-priority work.
The 11.1 to 141.0 attempts/s comparison predates that correctness fix. The independent v0.2.0
trials measured the final query against the deep backlog. [How claiming works](engineering/job-engine.md#claiming).

#### One statement less for each request

Every request sent an `UPDATE` to note when its key was last used, although that is written once a minute
only. Now the `SELECT` that checks the key also says whether the update is due.

#### Measured and left alone

- **The reconciler interval**, for the reason [above](#workflows).
- **Freezing the garbage collector** before handler processes are forked, a common advice, changed
  nothing measurable.
- **The triggers** that check state changes and attempts. Their queries take about 0.6 ms for each job, and
  they are what keeps a mistake in the code from corrupting stored state.

### Failures under load

Each experiment sends jobs through the API with idempotency keys, breaks something, waits for all work to
end and compares three independent records: what the API confirmed to the client, what the database says,
and a file in which the handlers note every execution.

**In all ten, every confirmed job was there and reached its final state, no success was recorded that
nobody had executed, and no [invariant](../benchmarks/invariants.py) was violated.** Jobs did run twice
where a worker was lost, as [at-least-once execution](engineering/job-engine.md#crash-windows) allows.

| What happened | Jobs | Executed twice | Recovery |
|---|---:|---:|---|
| One of four workers killed | 360 | 4 of the 4 on it | Claimed again after 33.6 s; the others went on, longest pause 0.3 s |
| Three of four workers killed, three new ones after 3 s | 360 | 10 of 10 | After 33 to 34 s |
| A worker frozen for 12 s with a lease of 6 s | 40 | 2 of 2 | Claimed again after 8 to 12 s. When it woke, its 2 late results were refused |
| The only API process killed three times | 1,000 | 0 | Clients repeated 1,008 requests with the same keys: no duplicate, none lost. Longest wait 2.8 s |
| PostgreSQL killed twice | 1,050 | 0 | Down for 0.7 s; first claim 0.2 and 1.5 s after it was ready. No service had to be restarted |
| No maintenance for 20 s, a worker killed, schedules due | 250 | 4 of 4 | Missed schedules submitted 0.7 s after the restart, each once, by two schedulers |
| Trace collector refuses, or accepts and never answers | 3 × 225 | 0 | Median end to end 316 ms for both, 309 ms without tracing |
| 60 submissions/s without a worker for 15 s | 1,500 | 0 | 3 workers worked off 899 waiting jobs in 11.4 s while new ones arrived |
| 400 submissions, half cancelled at random moments | 400 | 0 | All 148 confirmed cancellations ended as `CANCELLED`, nothing else did, none started afterwards |
| 30 workflow runs; a worker, maintenance and the API killed | 300 | 0 | All runs succeeded, no node before its dependencies. The 4 nodes of the worker got another attempt |

The recovery time of a killed worker follows from the settings: the lease (30 s) and the interval in
which expired leases are searched (5 s). Shorter ones recover faster and tolerate shorter interruptions.

While the workers worked off the backlog, single submissions took up to 7.4 s, because the workers took
the CPU from the API on the same computer. Limiting the CPU of the workers, with `cpus` in a Compose
override, prevents that.

## Repeat it

Needs Docker and about 3 GB of free memory. Everything runs on a PostgreSQL container that is removed at the
end; no existing deployment is touched.

```bash
uv sync --frozen
uv run python -m benchmarks list
uv run python -m benchmarks run                              # everything, about 30 minutes
uv run python -m benchmarks run execution_minimal_4_workers --repeats 5 --output /tmp/mine.json
uv run python -m benchmarks reliability                      # about 7 minutes
```

The scenarios, with all parameters, are in [`scenarios.py`](../benchmarks/scenarios.py) and
[`reliability.py`](../benchmarks/reliability.py). To compare two versions, run them in turn on a quiet
computer and look at the spread before the median.
