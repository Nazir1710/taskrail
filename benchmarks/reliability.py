"""Failures under load: what is lost, what runs twice, and how long recovery takes.

Every experiment sends jobs through the API with idempotency keys while something breaks, waits
until all work has ended and then compares three independent records:

- what the client was told: job ids that the API confirmed
- what TaskRail believes: the database, checked against ``INVARIANTS``
- what really ran: the file that ``benchmarks.worker`` writes
"""

import asyncio
import itertools
import random
import re
import signal
import socket
import threading
import time
from collections import Counter
from collections.abc import Callable, Collection, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import httpx

from benchmarks import load
from benchmarks.environment import REPOSITORY, Database, Service, Stack, free_port, run, stack
from benchmarks.environment import wait_for as wait_until
from benchmarks.invariants import INVARIANTS
from benchmarks.scenarios import workflow_graph
from benchmarks.summary import milliseconds
from benchmarks.worker import EXECUTIONS_VARIABLE

type Outcome = dict[str, Any]

JOB: dict[str, object] = {
    "task_name": "demo.sleep",
    "task_version": 1,
    "input": {"seconds": 0.2},
    "retry_initial_delay_seconds": 0.1,
    "retry_max_delay_seconds": 1,
}

# At 12 per second they fill three quarters of 16 slots, so a killed worker has work to lose.
LONG_JOB = JOB | {"input": {"seconds": 1}}


@dataclass
class Traffic:
    """What a careful client saw: it repeats a request without an answer, with the same key."""

    confirmed: dict[str, UUID] = field(default_factory=dict)
    repeated: int = 0
    unanswered: list[str] = field(default_factory=list)
    longest_wait_seconds: float = 0.0


@dataclass
class Bench:
    services: Stack
    executions: Path

    def start_workers(self, count: int, settings: Mapping[str, str] | None = None) -> list[Service]:
        recording = {"PYTHONPATH": str(REPOSITORY), EXECUTIONS_VARIABLE: str(self.executions)}
        env = self.services.environment("worker", {**recording, **(settings or {})})
        alive = "SELECT count(*) FROM workers"
        expected = self.services.count(alive) + count
        started = [
            Service("worker", "benchmarks.worker", env, self.services.directory)
            for _ in range(count)
        ]
        self.services.workers.extend(started)
        wait_until(lambda: self.services.count(alive) >= expected, "the workers")
        return started

    def now(self) -> float:
        return float(self.services.rows("SELECT extract(epoch FROM clock_timestamp())")[0][0])

    def stop_busy(self, workers: list[Service]) -> list[UUID]:
        """Send SIGSTOP while they have jobs, and return these jobs."""
        ids = []
        for worker in workers:
            # Its id is in its first log line.
            match = re.search(r'"worker_id": ?"([0-9a-f-]{36})"', worker.log.read_text())
            if match is None:
                raise RuntimeError("the worker did not log its id")
            ids.append(UUID(match.group(1)))
        for _ in range(200):
            for worker in workers:
                worker.process.send_signal(signal.SIGSTOP)
            running = "SELECT id FROM jobs WHERE lease_owner = ANY(%s)"
            if jobs := [row[0] for row in self.services.rows(running, ids)]:
                return jobs
            for worker in workers:
                worker.process.send_signal(signal.SIGCONT)
            time.sleep(0.02)
        raise RuntimeError("no job was running there, so the experiment would show nothing")

    def finish(self, seconds: float = 150) -> None:
        def ended() -> bool:
            return not self.services.count(
                "SELECT count(*) FROM jobs WHERE state IN ('BLOCKED', 'READY', 'RUNNING')"
            ) and not self.services.count(
                "SELECT count(*) FROM workflow_runs WHERE state = 'RUNNING'"
            )

        wait_until(ended, "all work to end", seconds)

    def reclaim_seconds(self, jobs: list[UUID], since: float) -> list[float]:
        """How long after the failure each of these jobs was claimed again."""
        return [
            float(row[0]) - since
            for row in self.services.rows(
                "SELECT extract(epoch FROM min(claimed_at)) FROM job_attempts"
                " WHERE job_id = ANY(%s) AND claimed_at > to_timestamp(%s) GROUP BY job_id",
                jobs,
                since,
            )
        ]

    def longest_gap_seconds(self, begin: float, end: float) -> float:
        """The longest time without any completion between two moments."""
        times = [
            float(row[0])
            for row in self.services.rows(
                "SELECT extract(epoch FROM finished_at) FROM job_attempts"
                " WHERE outcome = 'SUCCEEDED'"
                " AND finished_at BETWEEN to_timestamp(%s) AND to_timestamp(%s) ORDER BY 1",
                begin,
                end,
            )
        ]
        points = [begin, *times, end]
        return max(after - before for before, after in itertools.pairwise(points))

    def verdict(
        self, traffic: Traffic | None = None, *, scheduled_jobs: Collection[UUID] = ()
    ) -> Outcome:
        """Compare the three records. ``correct`` allows repeated executions, nothing else."""
        services = self.services
        starts: Counter[tuple[str, str]] = Counter()
        jobs_started: Counter[str] = Counter()
        if self.executions.exists():
            for line in self.executions.read_text().splitlines():
                _, event, job_id, attempt = line.split()
                if event == "start":
                    starts[job_id, attempt] += 1
                    jobs_started[job_id] += 1
        logs = "".join(worker.log.read_text(errors="replace") for worker in services.workers)
        violations = {
            name: len(rows) for name, query in INVARIANTS.items() if (rows := services.rows(query))
        }
        stored = {row[0]: row[1] for row in services.rows("SELECT id, state FROM jobs")}
        # A success nobody executed would be a corrupted state.
        invented = sum(
            state == "SUCCEEDED" and str(job_id) not in jobs_started
            for job_id, state in stored.items()
        )
        result: Outcome = {
            "jobs": len(stored),
            "states": dict(sorted(Counter(stored.values()).items())),
            "attempts": services.count("SELECT count(*) FROM job_attempts"),
            "attempt_outcomes": dict(
                services.rows("SELECT outcome, count(*) FROM job_attempts GROUP BY 1 ORDER BY 1")
            ),
            "handler_executions": sum(jobs_started.values()),
            "jobs_executed_more_than_once": sum(n > 1 for n in jobs_started.values()),
            "attempts_executed_more_than_once": sum(n > 1 for n in starts.values()),
            "stale_reports_refused": logs.count("completion rejected as stale"),
            "violated_invariants": violations,
            "succeeded_without_execution": invented,
        }
        correct = not violations and not invented and not result["attempts_executed_more_than_once"]
        if traffic is not None:
            ids = list(traffic.confirmed.values())
            result |= {
                "submissions_confirmed": len(ids),
                "submissions_repeated": traffic.repeated,
                "submissions_unanswered": len(traffic.unanswered),
                "confirmed_but_missing": sum(job_id not in stored for job_id in ids),
                "keys_sharing_a_job": len(ids) - len(set(ids)),
                "jobs_nobody_asked_for": len(stored.keys() - set(ids) - set(scheduled_jobs)),
                "longest_wait_for_confirmation_seconds": round(traffic.longest_wait_seconds, 2),
            }
            correct = correct and not (
                result["confirmed_but_missing"]
                or result["keys_sharing_a_job"]
                or result["jobs_nobody_asked_for"]
                or traffic.unanswered
            )
        result["correct"] = correct
        return result


@contextmanager
def bench(server: Database) -> Iterator[Bench]:
    with stack(server) as services:
        yield Bench(services, services.directory / "executions.txt")


@contextmanager
def traffic(
    url: str, key: str, *, rate: float, seconds: float, body: dict[str, object] = JOB
) -> Iterator[Traffic]:
    """Submit in the background while the block breaks things. Leaves when all were sent."""
    seen = Traffic()

    async def submit(http: httpx.AsyncClient) -> None:
        idempotency_key = uuid4().hex
        started = time.monotonic()
        while time.monotonic() - started < 60:
            try:
                answer = await http.post(
                    "/api/v1/jobs", json=body, headers={"Idempotency-Key": idempotency_key}
                )
                if answer.status_code < 500:
                    answer.raise_for_status()
                    seen.confirmed[idempotency_key] = UUID(answer.json()["id"])
                    waited = time.monotonic() - started
                    seen.longest_wait_seconds = max(seen.longest_wait_seconds, waited)
                    return
            except httpx.TransportError:
                pass
            seen.repeated += 1
            await asyncio.sleep(0.25)
        seen.unanswered.append(idempotency_key)

    async def send() -> None:
        async with load.client(url, key) as http, asyncio.TaskGroup() as group:
            started = time.monotonic()
            for number in range(round(rate * seconds)):
                await asyncio.sleep(max(0, started + number / rate - time.monotonic()))
                group.create_task(submit(http))

    failure: list[BaseException] = []

    def work() -> None:
        try:
            asyncio.run(send())
        except BaseException as exc:
            failure.append(exc)

    thread = threading.Thread(target=work, name="traffic")
    thread.start()
    try:
        yield seen
    finally:
        thread.join()
    if failure:
        raise failure[0]


def _leases(seconds: int, heartbeat: int) -> dict[str, str]:
    return {"TASKRAIL_LEASE_SECONDS": str(seconds), "TASKRAIL_HEARTBEAT_SECONDS": str(heartbeat)}


def _recovery(times: list[float]) -> dict[str, float | int]:
    return {
        "jobs": len(times),
        "first_seconds": round(min(times), 1) if times else 0,
        "last_seconds": round(max(times), 1) if times else 0,
    }


def worker_killed(server: Database, *, kill: int = 1, replace: int = 0) -> Outcome:
    with bench(server) as it:
        url = it.services.start_api()
        workers = it.start_workers(4)
        it.services.start_maintenance()
        with traffic(url, it.services.key, rate=12, seconds=30, body=LONG_JOB) as seen:
            time.sleep(8)
            victims = workers[:kill]
            jobs = it.stop_busy(victims)
            for worker in victims:
                worker.process.kill()
            killed_at = it.now()
            if replace:
                time.sleep(3)
                it.start_workers(replace)
        it.finish()
        times = it.reclaim_seconds(jobs, killed_at)
        return {
            "killed_workers": kill,
            "jobs_running_on_them": len(jobs),
            "claimed_again_after": _recovery(times),
            "longest_gap_without_completion_seconds": round(
                it.longest_gap_seconds(killed_at, killed_at + 15), 2
            ),
            **it.verdict(seen),
        }


def worker_frozen(server: Database) -> Outcome:
    """A worker that stops for longer than its lease and then continues, as after a suspended
    virtual machine. Its handlers keep running, so they overlap with the second attempts."""
    with bench(server) as it:
        url = it.services.start_api()
        workers = it.start_workers(2, _leases(6, 2))
        it.services.start_maintenance({"TASKRAIL_REAPER_INTERVAL_SECONDS": "1"})
        body = JOB | {"input": {"seconds": 3}}
        with traffic(url, it.services.key, rate=2, seconds=20, body=body) as seen:
            time.sleep(6)
            jobs = it.stop_busy(workers[:1])
            frozen_at = it.now()
            time.sleep(12)
            workers[0].process.send_signal(signal.SIGCONT)
        it.finish()
        log = workers[0].log.read_text()
        return {
            "jobs_running_on_it": len(jobs),
            "claimed_again_after": _recovery(it.reclaim_seconds(jobs, frozen_at)),
            "handlers_stopped_by_it": log.count("stopping handler"),
            **it.verdict(seen),
        }


def api_killed(server: Database) -> Outcome:
    with bench(server) as it:
        port = free_port()
        url = it.services.start_api(port=port)
        it.start_workers(3)
        it.services.start_maintenance()
        with traffic(url, it.services.key, rate=40, seconds=25) as seen:
            for _ in range(3):
                time.sleep(5)
                it.services.api[-1].stop(signal.SIGKILL)
                time.sleep(1)
                it.services.start_api(port=port)
        it.finish()
        return {"api_kills": 3, **it.verdict(seen)}


def database_killed(server: Database) -> Outcome:
    """PostgreSQL is killed and restarted twice. Everything reconnects by itself."""
    with bench(server) as it:
        url = it.services.start_api()
        it.start_workers(3)
        it.services.start_maintenance()
        gaps = []
        with traffic(url, it.services.key, rate=30, seconds=35) as seen:
            for _ in range(2):
                time.sleep(7)
                begin = it.now()
                it.services.connection.close()
                run("docker", "restart", "--signal", "KILL", server.container)
                wait_until(server.is_ready, "PostgreSQL")
                it.services.connection = server.connect(it.services.database)
                ready = it.now()
                time.sleep(5)
                gaps.append((begin, ready))
        it.finish()
        resumed = []
        for _, ready in gaps:
            row = it.services.rows(
                "SELECT extract(epoch FROM min(claimed_at)) FROM job_attempts"
                " WHERE claimed_at > to_timestamp(%s)",
                ready,
            )
            resumed.append(round(float(row[0][0]) - ready, 2))
        exits = [service.process.poll() for service in (*it.services.workers, *it.services.api)]
        return {
            "database_kills": 2,
            "unavailable_seconds": [round(ready - begin, 2) for begin, ready in gaps],
            "first_claim_after_ready_seconds": resumed,
            "services_that_ended": sum(code is not None for code in exits),
            **it.verdict(seen),
        }


def maintenance_killed(server: Database) -> Outcome:
    """No maintenance for 20 s while a schedule falls due and a worker dies."""
    with bench(server) as it:
        url = it.services.start_api()
        workers = it.start_workers(3)
        it.services.start_maintenance()

        async def schedule() -> None:
            async with load.client(url, it.services.key) as http:
                for _ in range(5):
                    body = JOB | {"cron_expression": "* * * * *", "misfire_grace_seconds": 300}
                    (await http.post("/api/v1/schedules", json=body)).raise_for_status()

        asyncio.run(schedule())
        with traffic(url, it.services.key, rate=8, seconds=30, body=LONG_JOB) as seen:
            time.sleep(4)
            it.services.maintenance[0].stop(signal.SIGKILL)
            jobs = it.stop_busy(workers[:1])
            workers[0].process.kill()
            killed_at = it.now()
            # Due while nobody looks. The occurrence stays in the row until somebody does.
            it.services.rows(
                "WITH due AS (UPDATE schedules SET next_due_at = date_trunc('minute', now())"
                " RETURNING 1) SELECT count(*) FROM due"
            )
            time.sleep(20)
            missed = it.services.count("SELECT count(*) FROM schedule_occurrences")
            it.services.start_maintenance()
            it.services.start_maintenance()
            restarted_at = it.now()
        wait_until(
            lambda: it.services.count("SELECT count(*) FROM schedule_occurrences") >= 5,
            "the missed occurrences",
        )
        dispatched = it.services.rows(
            "SELECT extract(epoch FROM max(created_at)) - %s FROM schedule_occurrences"
            " WHERE scheduled_for <= to_timestamp(%s)",
            restarted_at,
            restarted_at,
        )[0][0]
        it.services.rows(
            "WITH off AS (UPDATE schedules SET enabled = false, next_due_at = NULL RETURNING 1)"
            " SELECT count(*) FROM off"
        )
        it.finish()
        scheduled = {
            job_id for (job_id,) in it.services.rows("SELECT job_id FROM schedule_occurrences")
        }
        return {
            "occurrences_during_the_outage": missed,
            "occurrences_after_restart": len(scheduled),
            "missed_occurrences_dispatched_after_restart_seconds": round(float(dispatched), 2),
            "claimed_again_after": _recovery(it.reclaim_seconds(jobs, killed_at)),
            **it.verdict(seen, scheduled_jobs=scheduled),
        }


def collectors_down(server: Database) -> Outcome:
    """Traces go to an address that refuses, then to one that accepts and never answers."""
    results: Outcome = {}
    with socket.create_server(("127.0.0.1", 0)) as silent:
        addresses = {
            "without_tracing": "",
            "collector_refuses": f"http://127.0.0.1:{free_port()}/v1/traces",
            "collector_hangs": f"http://127.0.0.1:{silent.getsockname()[1]}/v1/traces",
        }
        for name, address in addresses.items():
            tracing = {"TASKRAIL_OTLP_TRACES_ENDPOINT": address}
            with bench(server) as it:
                url = it.services.start_api(settings=tracing)
                it.start_workers(2, tracing)
                it.services.start_maintenance()
                with traffic(url, it.services.key, rate=15, seconds=15) as seen:
                    pass
                it.finish()
                waits = it.services.rows(
                    "SELECT extract(epoch FROM j.finished_at - j.created_at) FROM jobs j"
                )
                verdict = it.verdict(seen)
                results[name] = {
                    "end_to_end": milliseconds([float(row[0]) for row in waits]),
                    "jobs": verdict["jobs"],
                    "correct": verdict["correct"],
                }
    results["correct"] = all(results[name]["correct"] for name in addresses)
    return results


def backlog(server: Database) -> Outcome:
    """Submissions go on without any worker; then workers start and catch up."""
    with bench(server) as it:
        url = it.services.start_api()
        it.services.start_maintenance()
        body = JOB | {"task_name": "demo.echo", "input": {"message": "hello"}}
        with traffic(url, it.services.key, rate=60, seconds=25, body=body) as seen:
            time.sleep(15)
            waiting = it.services.count("SELECT count(*) FROM jobs WHERE state = 'READY'")
            it.start_workers(3)
            started = time.monotonic()

            def caught_up() -> bool:
                return (
                    it.services.count(
                        "SELECT count(*) FROM jobs WHERE state = 'READY'"
                        " AND available_at < now() - interval '2 seconds'"
                    )
                    == 0
                )

            wait_until(caught_up, "the backlog", 120)
            seconds = time.monotonic() - started
        it.finish()
        return {
            "waiting_when_workers_started": waiting,
            "caught_up_after_seconds": round(seconds, 1),
            **it.verdict(seen),
        }


def cancellations(server: Database) -> Outcome:
    """Half of all jobs are cancelled at a random moment, some of them by two clients."""
    with bench(server) as it:
        url = it.services.start_api()
        it.start_workers(2, _leases(6, 1))
        it.services.start_maintenance()
        answers: Counter[int] = Counter()
        cancelled: set[UUID] = set()
        draw = random.Random(1)  # noqa: S311 - a repeatable experiment

        async def one(http: httpx.AsyncClient) -> None:
            answer = await http.post("/api/v1/jobs", json=JOB | {"input": {"seconds": 0.5}})
            answer.raise_for_status()
            job_id = UUID(answer.json()["id"])
            if draw.random() < 0.5:
                await asyncio.sleep(draw.uniform(0, 3))
                replies = await asyncio.gather(
                    *(
                        http.post(f"/api/v1/jobs/{job_id}/cancel")
                        for _ in range(draw.choice((1, 2)))
                    )
                )
                answers.update(reply.status_code for reply in replies)
                if any(reply.is_success for reply in replies):
                    cancelled.add(job_id)

        async def everybody() -> None:
            async with load.client(url, it.services.key) as http, asyncio.TaskGroup() as group:
                for _ in range(400):
                    group.create_task(one(http))
                    await asyncio.sleep(0.04)

        asyncio.run(everybody())
        it.finish()
        states = dict(it.services.rows("SELECT id, state FROM jobs"))
        # A confirmed cancellation is final, and nothing else may be cancelled.
        ignored = sum(states[job_id] != "CANCELLED" for job_id in cancelled)
        unasked = sum(
            state == "CANCELLED" and job_id not in cancelled for job_id, state in states.items()
        )
        # No attempt may begin after the job was cancelled.
        late = it.services.count(
            "SELECT count(*) FROM jobs j JOIN job_attempts a ON a.job_id = j.id"
            " WHERE j.state = 'CANCELLED' AND a.claimed_at > j.cancel_requested_at"
        )
        result = it.verdict()
        result["correct"] = result["correct"] and not (ignored or unasked or late)
        return {
            "answers_to_cancellations": {str(code): n for code, n in sorted(answers.items())},
            "confirmed_cancellations": len(cancelled),
            "confirmed_but_not_cancelled": ignored,
            "cancelled_without_request": unasked,
            "started_after_cancellation": late,
            **result,
        }


def workflows_disrupted(server: Database) -> Outcome:
    """Runs of ten nodes while a worker, the maintenance process and the API are killed."""
    with bench(server) as it:
        port = free_port()
        url = it.services.start_api(port=port)
        workers = it.start_workers(3, _leases(10, 3))
        it.services.start_maintenance()
        runs = 30

        async def start() -> None:
            async with load.client(url, it.services.key) as http:
                graph = workflow_graph("fan_out", 8)
                (await http.post("/api/v1/workflow-definitions", json=graph)).raise_for_status()
                body = {"workflow_name": graph["name"], "workflow_version": 1, "input": None}
                for _ in range(runs):
                    (await http.post("/api/v1/workflow-runs", json=body)).raise_for_status()

        asyncio.run(start())
        jobs = it.stop_busy(workers[:1])
        it.services.maintenance[0].stop(signal.SIGKILL)
        workers[0].stop(signal.SIGKILL)
        it.services.api[0].stop(signal.SIGKILL)
        time.sleep(3)
        it.services.start_maintenance()
        it.services.start_maintenance()
        it.services.start_api(port=port)
        it.finish()
        states = dict(it.services.rows("SELECT state, count(*) FROM workflow_runs GROUP BY state"))
        result = it.verdict()
        result["correct"] = result["correct"] and states == {"SUCCEEDED": runs}
        return {"runs": states, "nodes_running_on_the_worker": len(jobs), **result}


EXPERIMENTS: dict[str, tuple[str, Callable[[Database], Outcome]]] = {
    "worker_killed": ("SIGKILL to one of four workers", worker_killed),
    "three_workers_killed": (
        "SIGKILL to three of four workers at once, three new ones after 3 s",
        lambda server: worker_killed(server, kill=3, replace=3),
    ),
    "worker_frozen": ("SIGSTOP for twice the lease, then SIGCONT", worker_frozen),
    "api_killed": ("SIGKILL to the only API process, three times", api_killed),
    "database_killed": ("SIGKILL to PostgreSQL, twice", database_killed),
    "maintenance_killed": ("no maintenance process for 20 s", maintenance_killed),
    "collectors_down": ("no tracing, a refusing and a hanging collector", collectors_down),
    "backlog": ("60 submissions/s without workers for 15 s, then 3 workers", backlog),
    "cancellations": ("400 submissions, half of them cancelled concurrently", cancellations),
    "workflows_disrupted": (
        "30 runs of 10 nodes; a worker, maintenance and the API are killed",
        workflows_disrupted,
    ),
}
