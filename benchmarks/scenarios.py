"""The workloads. Each function measures one repetition on a database of its own.

Submission, execution and end-to-end latency are separate scenarios with separate numbers:

- ``submission_*``: HTTP requests that made a job durable, with no worker running
- ``execution_*``: attempts finished per second out of a backlog that was there before
- ``steady_*``: time from submission to result at a load the stack can easily carry
"""

import asyncio
import json
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import timedelta
from statistics import median
from typing import Any
from uuid import UUID

import httpx

from benchmarks import load, seed
from benchmarks.environment import Database, Stack, stack, wait_for
from benchmarks.sampling import ResourceSampler
from benchmarks.summary import milliseconds

type Measurement = dict[str, Any]

ECHO_BODY: dict[str, object] = {
    "task_name": "demo.echo",
    "task_version": 1,
    "input": {"message": "hello"},
}
SLOTS = 4


@dataclass(frozen=True, slots=True)
class Scenario:
    measure: Callable[..., Measurement]
    summary: str
    # The value in a measurement that tells repetitions apart, such as a throughput.
    headline: str
    unit: str
    parameters: dict[str, Any] = field(default_factory=dict)
    repeats: int = 3

    def run(self, server: Database) -> Measurement:
        return self.measure(server, **self.parameters)


def submission(server: Database, *, clients: int, processes: int) -> Measurement:
    with stack(server) as services:
        for _ in range(processes):
            services.start_api()
        with ResourceSampler(services.process_groups(), services.container_usage()) as sampler:
            result = asyncio.run(
                load.closed(
                    services.urls,
                    services.key,
                    load.submission(ECHO_BODY),
                    clients=clients,
                    seconds=6,
                )
            )
        stored = services.count("SELECT count(*) FROM jobs")
        return {
            "requests_per_second": result.per_second,
            "latency_ms": result.latencies,
            "errors": result.errors,
            "jobs_stored": stored,
            "resources": sampler.usage(),
            "machine": sampler.machine(),
        }


def execution(
    server: Database,
    *,
    work: seed.Work,
    workers: int,
    backlog: int,
    seconds: float = 10,
    history: int = 0,
    concurrency: int = SLOTS,
) -> Measurement:
    """Attempts that end within a window that starts after the workers have warmed up."""
    with stack(server) as services:
        if history:
            seed.finished_jobs(services.connection, history)
        seed.waiting_jobs(services.connection, work, backlog)
        services.start_workers(workers, concurrency=concurrency)
        time.sleep(2)
        with ResourceSampler(services.process_groups(), services.container_usage()) as sampler:
            begin = services.rows("SELECT clock_timestamp()")[0][0]
            time.sleep(seconds)
            end = services.rows("SELECT clock_timestamp()")[0][0]
        left = services.count("SELECT count(*) FROM jobs WHERE state = 'READY'")
        if not left:
            raise RuntimeError("the backlog ran out, so the workers were idle for a while")
        [(finished, succeeded, busy)] = services.rows(
            """
            SELECT count(*) FILTER (WHERE finished_at BETWEEN %(begin)s AND %(end)s),
                   count(*) FILTER (WHERE finished_at BETWEEN %(begin)s AND %(end)s
                                     AND outcome = 'SUCCEEDED'),
                   extract(epoch FROM sum(
                       least(coalesce(finished_at, %(end)s), %(end)s)
                       - greatest(claimed_at, %(begin)s)))
            FROM job_attempts
            WHERE claimed_at < %(end)s AND coalesce(finished_at, %(end)s) > %(begin)s
            """.replace("%(begin)s", f"'{begin.isoformat()}'::timestamptz").replace(
                "%(end)s", f"'{end.isoformat()}'::timestamptz"
            )
        )
        durations = [
            float(row[0])
            for row in services.rows(
                "SELECT extract(epoch FROM finished_at - claimed_at) FROM job_attempts"
                " WHERE finished_at BETWEEN %s AND %s",
                begin,
                end,
            )
        ]
        span = (end - begin).total_seconds()
        return {
            "attempts_per_second": finished / span,
            "finished_attempts": finished,
            "successful_attempts": succeeded,
            # From the claim to the stored result, so it includes what TaskRail adds.
            "attempt_ms": durations,
            "slots_occupied": float(busy) / (workers * concurrency * span),
            "resources": sampler.usage(),
            "machine": sampler.machine(),
        }


def steady(
    server: Database, *, rate: float, seconds: float, workers: int, maintenance: bool = True
) -> Measurement:
    with stack(server) as services:
        url = services.start_api()
        services.start_workers(workers)
        if maintenance:
            services.start_maintenance()
        asyncio.run(
            load.steady(url, services.key, load.submission(ECHO_BODY), rate=rate, seconds=2)
        )
        begin = services.rows("SELECT clock_timestamp()")[0][0]
        sent_at: dict[UUID, float] = {}

        def remember(response: httpx.Response, started: float) -> None:
            sent_at[UUID(response.json()["id"])] = started

        with ResourceSampler(services.process_groups(), services.container_usage()) as sampler:
            result = asyncio.run(
                load.steady(
                    url,
                    services.key,
                    load.submission(ECHO_BODY),
                    rate=rate,
                    seconds=seconds,
                    observe=remember,
                )
            )
        wait_for(lambda: not _unfinished(services), "the jobs")
        rows = services.rows(
            "SELECT j.id, j.state, extract(epoch FROM j.finished_at),"
            " extract(epoch FROM a.claimed_at - j.available_at),"
            " extract(epoch FROM j.finished_at - j.created_at),"
            " floor(extract(epoch FROM j.finished_at - %s) / 30)"
            " FROM jobs j LEFT JOIN job_attempts a"
            " ON a.job_id = j.id AND a.attempt_no = j.attempt_count"
            " WHERE j.created_at >= %s",
            begin,
            begin,
        )
        per_interval: dict[int, int] = {}
        succeeded = [row for row in rows if row[1] == "SUCCEEDED" and row[0] in sent_at]
        for *_, interval in succeeded:
            per_interval[int(interval)] = per_interval.get(int(interval), 0) + 1
        return {
            "completions_per_second": len(succeeded) / seconds,
            "acknowledged_jobs": len(sent_at),
            "successful_jobs": len(succeeded),
            "queue_wait_ms": [float(row[3]) for row in succeeded],
            "end_to_end_ms": [float(row[4]) for row in succeeded],
            "client_to_result_ms": [float(row[2]) - sent_at[row[0]] for row in succeeded],
            "submission_ms": result.latencies,
            "errors": result.errors,
            "completions_per_30s": [per_interval[key] for key in sorted(per_interval)],
            "resources": sampler.usage(),
            "machine": sampler.machine(),
        }


def priorities(server: Database, *, jobs: int, workers: int) -> Measurement:
    """A backlog in which three priorities alternate. Higher ones must start first."""
    with stack(server) as services:
        seed.waiting_jobs(services.connection, seed.MINIMAL, jobs, priorities=(0, 50, 100))
        services.start_workers(workers)
        wait_for(lambda: not _unfinished(services), "the jobs", 120)
        rows = services.rows(
            "SELECT j.priority, extract(epoch FROM a.claimed_at - min(a.claimed_at) OVER ())"
            " FROM jobs j JOIN job_attempts a ON a.job_id = j.id ORDER BY a.claimed_at"
        )
        started = {priority: [float(at) for p, at in rows if p == priority] for priority, _ in rows}
        # Jobs that started although a more urgent one was still waiting.
        overtaken = sum(
            any(started[other][-1] > at and other > priority for other in started)
            for priority, at in rows
        )
        return {
            "jobs_per_second": jobs / float(rows[-1][1]),
            "started_ms": {str(priority): started[priority] for priority in sorted(started)},
            "started_before_a_more_urgent_job": overtaken,
        }


def retries(server: Database, *, jobs: int, workers: int) -> Measurement:
    """Every job fails twice and succeeds at its third attempt."""
    work = seed.Work("demo.fail", 2, '{"succeed_on_attempt": 3}', retry_delay_seconds=0.1)
    with stack(server) as services:
        seed.waiting_jobs(services.connection, work, jobs)
        services.start_workers(workers)
        wait_for(lambda: not _unfinished(services), "the jobs", 180)
        [(attempts, seconds, least, most)] = services.rows(
            "SELECT count(*), extract(epoch FROM max(finished_at) - min(claimed_at)),"
            " (SELECT min(attempt_count) FROM jobs WHERE state = 'SUCCEEDED'),"
            " (SELECT max(attempt_count) FROM jobs WHERE state = 'SUCCEEDED') FROM job_attempts"
        )
        return {
            "attempts_per_second": attempts / float(seconds),
            "jobs_per_second": jobs / float(seconds),
            "attempts": attempts,
            "attempts_per_job": [least, most],
            "succeeded": services.count("SELECT count(*) FROM jobs WHERE state = 'SUCCEEDED'"),
        }


def delayed(server: Database, *, jobs: int, within_seconds: float, workers: int) -> Measurement:
    """How long after its due time a delayed job starts."""
    with stack(server) as services:
        services.start_workers(workers)
        time.sleep(1)
        seed.waiting_jobs(
            services.connection, seed.MINIMAL, jobs, due_within_seconds=within_seconds
        )
        wait_for(lambda: not _unfinished(services), "the jobs", 120)
        lateness = [
            float(row[0])
            for row in services.rows(
                "SELECT extract(epoch FROM a.claimed_at - j.available_at)"
                " FROM jobs j JOIN job_attempts a ON a.job_id = j.id"
            )
        ]
        ordered = sorted(lateness)
        return {
            "median_lateness_ms": ordered[len(ordered) // 2] * 1000,
            "lateness_ms": lateness,
            "started_early": sum(value < 0 for value in lateness),
        }


def schedules(server: Database, *, count: int, workers: int) -> Measurement:
    """Schedules that are all due at the same minute, the worst case for the scheduler."""
    with stack(server) as services:
        url = services.start_api()

        async def create() -> None:
            async with load.client(url, services.key) as http:
                for _ in range(count):
                    body = {**ECHO_BODY, "cron_expression": "* * * * *"}
                    (await http.post("/api/v1/schedules", json=body)).raise_for_status()

        asyncio.run(create())
        services.start_workers(workers)
        # Two schedulers, as in a deployment that must survive the loss of one.
        services.start_maintenance()
        services.start_maintenance()
        wait_for(
            lambda: services.count("SELECT count(*) FROM schedule_occurrences") >= 2 * count,
            "two occurrences of every schedule",
            150,
        )
        wait_for(lambda: not _unfinished(services), "the jobs")
        rows = services.rows(
            "SELECT extract(epoch FROM o.created_at - o.scheduled_for),"
            " extract(epoch FROM a.claimed_at - o.scheduled_for)"
            " FROM schedule_occurrences o JOIN job_attempts a ON a.job_id = o.job_id"
        )
        submitted = [float(row[0]) for row in rows]
        return {
            "median_submission_lateness_ms": sorted(submitted)[len(submitted) // 2] * 1000,
            "submission_lateness_ms": submitted,
            "start_lateness_ms": [float(row[1]) for row in rows],
            "occurrences": len(rows),
            "duplicate_occurrences": services.count(
                "SELECT count(*) - count(DISTINCT (schedule_id, scheduled_for))"
                " FROM schedule_occurrences"
            ),
        }


def workflow_graph(shape: str, width: int) -> dict[str, object]:
    def node(name: str, *depends_on: str) -> dict[str, object]:
        return {
            "id": name,
            "task_name": "demo.echo",
            "task_version": 1,
            "input": {"message": name},
            "depends_on": list(depends_on),
        }

    if shape == "chain":
        nodes = [node("n0"), *(node(f"n{i}", f"n{i - 1}") for i in range(1, width))]
    else:
        middle = [f"part_{i}" for i in range(width)]
        nodes = [node("first"), *(node(name, "first") for name in middle), node("last", *middle)]
    return {"name": f"bench.{shape}", "version": 1, "nodes": nodes}


def workflows(
    server: Database,
    *,
    shape: str,
    width: int,
    workers: int,
    clients: int,
    seconds: float,
    reconciler_interval: float = 1,
) -> Measurement:
    """``clients`` senders, each of which starts a run when its previous one has ended."""
    with stack(server) as services:
        url = services.start_api()
        services.start_workers(workers)
        services.start_maintenance(
            {"TASKRAIL_RECONCILER_INTERVAL_SECONDS": f"{reconciler_interval:g}"}
        )

        async def everything() -> None:
            async with load.client(url, services.key) as http:
                graph = workflow_graph(shape, width)
                (await http.post("/api/v1/workflow-definitions", json=graph)).raise_for_status()
                end = time.monotonic() + seconds

                async def send() -> None:
                    body = {
                        "workflow_name": graph["name"],
                        "workflow_version": 1,
                        "input": None,
                    }
                    while time.monotonic() < end:
                        answer = await http.post("/api/v1/workflow-runs", json=body)
                        answer.raise_for_status()
                        path = f"/api/v1/workflow-runs/{answer.json()['id']}"
                        while (await http.get(path)).json()["state"] == "RUNNING":  # noqa: ASYNC110
                            await asyncio.sleep(0.1)

                await asyncio.gather(*(send() for _ in range(clients)))

        asyncio.run(everything())
        latencies = [
            float(row[0])
            for row in services.rows(
                "SELECT extract(epoch FROM finished_at - created_at) FROM workflow_runs"
            )
        ]
        [(busy,)] = services.rows(
            "SELECT extract(epoch FROM max(finished_at) - min(created_at)) FROM workflow_runs"
        )
        return {
            "median_run_ms": median(latencies) * 1000,
            "run_ms": latencies,
            "runs_per_second": len(latencies) / float(busy),
            "nodes_per_run": services.count("SELECT count(*) FROM jobs") / len(latencies),
            "succeeded": services.count(
                "SELECT count(*) FROM workflow_runs WHERE state = 'SUCCEEDED'"
            ),
        }


def waiting_runs(
    server: Database, *, runs: int, reconciler_interval: float, seconds: float
) -> Measurement:
    """What it costs to visit runs that have nothing to do, because no worker runs."""
    with stack(server) as services:
        url = services.start_api()
        graph = workflow_graph("chain", 5)

        async def submit() -> None:
            async with load.client(url, services.key) as http:
                (await http.post("/api/v1/workflow-definitions", json=graph)).raise_for_status()
                body = {"workflow_name": graph["name"], "workflow_version": 1, "input": None}
                for _ in range(runs):
                    (await http.post("/api/v1/workflow-runs", json=body)).raise_for_status()

        asyncio.run(submit())
        services.start_maintenance(
            {"TASKRAIL_RECONCILER_INTERVAL_SECONDS": f"{reconciler_interval:g}"}
        )
        time.sleep(3)
        with ResourceSampler(services.process_groups(), services.container_usage()) as sampler:
            time.sleep(seconds)
        usage = sampler.usage()
        return {
            "cpu_cores": usage["maintenance"]["cpu_cores"] + usage["database"]["cpu_cores"],
            "resources": usage,
            "machine": sampler.machine(),
        }


READS = {
    "job list": "/api/v1/jobs?limit=50",
    "dead job list": "/api/v1/jobs?state=DEAD&limit=50",
    "overview": "/api/v1/overview",
    "statistics, 1 hour": "/api/v1/statistics?window=1h",
    "statistics, 24 hours": "/api/v1/statistics?window=24h",
}


def reads(server: Database, *, history: int) -> Measurement:
    """What the dashboard asks for, one request at a time, on a database with a past."""
    with stack(server) as services:
        seed.finished_jobs(services.connection, history)
        url = services.start_api()
        job_id = services.rows("SELECT id FROM jobs LIMIT 1")[0][0]
        found = {}
        for name, path in {**READS, "one job": f"/api/v1/jobs/{job_id}"}.items():
            result = asyncio.run(
                load.closed([url], services.key, load.reading(path), clients=1, seconds=2.5)
            )
            if result.errors:
                raise RuntimeError(f"{path}: {result.errors}")
            found[name] = result.latencies
        ordered = sorted(found["overview"])
        return {
            "median_overview_ms": ordered[len(ordered) // 2] * 1000,
            "latency_by_request_ms": found,
            "database_mib": services.count("SELECT pg_database_size(current_database())") / 2**20,
        }


def _unfinished(services: Stack) -> int:
    return services.count(
        "SELECT count(*) FROM (SELECT FROM jobs WHERE state IN ('READY', 'RUNNING') LIMIT 1) x"
    )


def _execution(work: seed.Work, workers: int, backlog: int, **options: Any) -> dict[str, Any]:
    return {"work": work, "workers": workers, "backlog": backlog, **options}


SCENARIOS: dict[str, Scenario] = {
    **{
        f"submission_{clients}_clients_{processes}_api": Scenario(
            submission,
            f"POST /jobs from {clients} clients to {processes} API process(es)",
            "requests_per_second",
            "requests/s",
            {"clients": clients, "processes": processes},
        )
        for clients, processes in ((1, 1), (8, 1), (32, 1), (32, 2))
    },
    **{
        f"execution_minimal_{workers}_workers": Scenario(
            execution,
            f"backlog of minimal jobs, {workers} worker(s) with {SLOTS} slots",
            "attempts_per_second",
            "attempts/s",
            _execution(seed.MINIMAL, workers, 10_000),
        )
        for workers in (1, 2, 4, 8)
    },
    "execution_50ms": Scenario(
        execution,
        f"backlog of jobs that sleep 50 ms, 4 workers with {SLOTS} slots",
        "attempts_per_second",
        "attempts/s",
        _execution(seed.sleeping(0.05), 4, 10_000),
    ),
    "execution_1s": Scenario(
        execution,
        f"backlog of jobs that sleep 1 s, 4 workers with {SLOTS} slots",
        "attempts_per_second",
        "attempts/s",
        _execution(seed.sleeping(1), 4, 1000),
    ),
    "execution_deep_backlog": Scenario(
        execution,
        f"300,000 waiting minimal jobs, 4 workers with {SLOTS} slots",
        "attempts_per_second",
        "attempts/s",
        _execution(seed.MINIMAL, 4, 300_000),
    ),
    "execution_long_history": Scenario(
        execution,
        f"minimal jobs next to 300,000 finished ones, 4 workers with {SLOTS} slots",
        "attempts_per_second",
        "attempts/s",
        _execution(seed.MINIMAL, 4, 10_000, history=300_000),
    ),
    "steady_20_per_second": Scenario(
        steady,
        "20 submissions/s through the API, 2 workers",
        "completions_per_second",
        "jobs/s",
        {"rate": 20, "seconds": 55, "workers": 2},
    ),
    "sustained_5_minutes": Scenario(
        steady,
        "20 submissions/s for five minutes, 2 workers",
        "completions_per_second",
        "jobs/s",
        {"rate": 20, "seconds": 300, "workers": 2},
        repeats=1,
    ),
    "mixed_priorities": Scenario(
        priorities,
        "1,500 waiting jobs of three priorities, 2 workers",
        "jobs_per_second",
        "jobs/s",
        {"jobs": 1500, "workers": 2},
    ),
    "retry_heavy": Scenario(
        retries,
        "500 jobs that need three attempts each, 2 workers",
        "attempts_per_second",
        "attempts/s",
        {"jobs": 500, "workers": 2},
    ),
    "delayed": Scenario(
        delayed,
        "400 jobs that fall due over 20 s, 2 workers",
        "median_lateness_ms",
        "ms",
        {"jobs": 400, "within_seconds": 20, "workers": 2},
    ),
    "schedules": Scenario(
        schedules,
        "100 schedules due at the same minute, 2 schedulers, 2 workers",
        "median_submission_lateness_ms",
        "ms",
        {"count": 100, "workers": 2},
        repeats=1,
    ),
    "workflow_fan_out": Scenario(
        workflows,
        "one node, then 8 in parallel, then one; 2 clients, 2 workers",
        "median_run_ms",
        "ms",
        {"shape": "fan_out", "width": 8, "workers": 2, "clients": 2, "seconds": 20},
    ),
    "workflow_fan_out_visited_often": Scenario(
        workflows,
        "the same with TASKRAIL_RECONCILER_INTERVAL_SECONDS=0.25",
        "median_run_ms",
        "ms",
        {
            **{"shape": "fan_out", "width": 8, "workers": 2, "clients": 2, "seconds": 20},
            "reconciler_interval": 0.25,
        },
    ),
    **{
        f"waiting_runs_{name}": Scenario(
            waiting_runs,
            f"cost of 100 runs that wait for a worker, visited every {interval:g} s",
            "cpu_cores",
            "cores",
            {"runs": 100, "reconciler_interval": interval, "seconds": 10},
            repeats=1,
        )
        for name, interval in (("visited_every_second", 1), ("visited_often", 0.25))
    },
    "workflow_chain": Scenario(
        workflows,
        "5 nodes one after the other; 2 clients, 2 workers",
        "median_run_ms",
        "ms",
        {"shape": "chain", "width": 5, "workers": 2, "clients": 2, "seconds": 20},
    ),
    "reads_300k_jobs": Scenario(
        reads,
        "requests of the dashboard on 300,000 finished jobs",
        "median_overview_ms",
        "ms",
        {"history": 300_000},
        repeats=1,
    ),
}


def condense(value: object) -> object:
    """Replaces lists of samples in seconds, whose names end in ``_ms``, by distributions."""

    def visit(name: str, item: object) -> object:
        if isinstance(item, dict):
            return {key: visit(name if name.endswith("_ms") else key, v) for key, v in item.items()}
        if name.endswith("_ms") and isinstance(item, list):
            return milliseconds(item)
        if isinstance(item, float):
            return round(item, 3)
        return item

    return visit("", value)


def parameters(scenario: Scenario) -> dict[str, Any]:
    """The parameters in a form that JSON can hold."""
    return {
        key: json.loads(json.dumps(value, default=_plain))
        for key, value in scenario.parameters.items()
    }


def _plain(value: object) -> object:
    if isinstance(value, seed.Work):
        return {"task": f"{value.task}@{value.version}", "input": json.loads(value.input)}
    if isinstance(value, timedelta):
        return value.total_seconds()
    raise TypeError(type(value).__name__)
