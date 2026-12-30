"""Metrics, traces and logs of real processes, and jobs that do not depend on any of them."""

import asyncio
import json
import socket
import threading
import time
from collections import Counter
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager, contextmanager, suppress
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import httpx
import pytest
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest
from opentelemetry.proto.trace.v1.trace_pb2 import Span
from prometheus_client.parser import text_string_to_metric_families

from api_support import bearer, issue_key
from support import (
    DatabaseProxy,
    ServiceProcess,
    assert_database_invariants,
    fetch_all,
    free_port,
    service,
    submit,
    wait_for_states,
)
from taskrail_core.persistence.engine import SessionFactory

WORKER = {
    "TASKRAIL_WORKER_POLL_SECONDS": "0.02",
    "TASKRAIL_WORKER_MAX_IDLE_SECONDS": "0.1",
    "TASKRAIL_LEASE_SECONDS": "2",
    "TASKRAIL_HEARTBEAT_SECONDS": "0.3",
}
MAINTENANCE = {
    "TASKRAIL_REAPER_INTERVAL_SECONDS": "0.1",
    "TASKRAIL_SCHEDULER_INTERVAL_SECONDS": "0.1",
    "TASKRAIL_RECONCILER_INTERVAL_SECONDS": "0.1",
    "TASKRAIL_SNAPSHOT_INTERVAL_SECONDS": "1",
}
PAYLOAD = "private-payload"
WORKFLOW = {
    "name": "test.traced",
    "version": 1,
    "nodes": [
        {"id": "first", "task_name": "demo.sum", "task_version": 2, "input": {"values": [1]}},
        {
            "id": "second",
            "task_name": "demo.echo",
            "task_version": 1,
            "depends_on": ["first"],
            "input": {"message": PAYLOAD},
        },
    ],
}

type Samples = dict[tuple[str, frozenset[tuple[str, str]]], float]


async def scrape(port: int) -> Samples:
    async with httpx.AsyncClient() as client:
        response = await client.get(f"http://127.0.0.1:{port}/metrics")
    response.raise_for_status()
    return {
        (sample.name, frozenset(sample.labels.items())): sample.value
        for family in text_string_to_metric_families(response.text)
        for sample in family.samples
    }


def value(samples: Samples, name: str, **labels: str) -> float | None:
    return samples.get((name, frozenset(labels.items())))


def total(replicas: list[Samples], name: str, by: str) -> dict[str, float]:
    """What ``sum by (label) (metric)`` gives over the replicas, without zeros."""
    sums: Counter[str] = Counter()
    for samples in replicas:
        for (sample, labels), number in samples.items():
            if sample == name and number:
                sums[dict(labels)[by]] += int(number)
    return dict(sums)


def label_values(samples: Samples, label: str) -> set[str]:
    return {found for _, labels in samples for name, found in labels if name == label}


async def eventually(port: int, name: str, **labels: str) -> float:
    async with asyncio.timeout(20):
        while True:
            with suppress(httpx.TransportError):  # The process may still be starting.
                if (found := value(await scrape(port), name, **labels)) is not None:
                    return found
            await asyncio.sleep(0.1)


@asynccontextmanager
async def running_api(
    database_url: str, sessions: SessionFactory, **env: str
) -> AsyncIterator[tuple[httpx.AsyncClient, ServiceProcess]]:
    _, key = await issue_key(sessions)
    port = free_port()
    async with (
        service("taskrail_api", database_url, TASKRAIL_API_PORT=str(port), **env) as process,
        httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}", headers=bearer(key)) as client,
    ):
        async with asyncio.timeout(20):
            while True:
                try:
                    (await client.get("/health/ready")).raise_for_status()
                    break
                except httpx.TransportError:
                    await asyncio.sleep(0.05)
        yield client, process


async def post(client: httpx.AsyncClient, path: str, body: object) -> dict[str, Any]:
    response = await client.post(f"/api/v1{path}", json=body)
    assert response.is_success, response.text
    reply: dict[str, Any] = response.json()
    return reply


async def test_replicas_add_up_and_totals_agree(
    database_url: str, sessions: SessionFactory
) -> None:
    ports = [free_port() for _ in range(5)]
    api_port, *worker_ports = ports[:3]
    maintenance_ports = ports[3:]

    def listening(port: int) -> dict[str, str]:
        return {"TASKRAIL_METRICS_PORT": str(port)}

    async with (
        running_api(database_url, sessions, **listening(api_port)) as (client, _),
        service("taskrail_worker", database_url, **WORKER, **listening(worker_ports[0])),
        service("taskrail_worker", database_url, **WORKER, **listening(worker_ports[1])),
        service(
            "taskrail_maintenance", database_url, **MAINTENANCE, **listening(maintenance_ports[0])
        ),
        service(
            "taskrail_maintenance", database_url, **MAINTENANCE, **listening(maintenance_ports[1])
        ),
    ):
        quick = {"retry_initial_delay_seconds": 0, "retry_max_delay_seconds": 0}
        for index in range(12):
            await post(
                client,
                "/jobs",
                {"task_name": "demo.echo", "task_version": 1, "input": {"message": str(index)}},
            )
        for task_input in ({"succeed_on_attempt": 2}, {"permanent": True}):
            await post(
                client,
                "/jobs",
                {"task_name": "demo.fail", "task_version": 2, "input": task_input, **quick},
            )
        await post(client, "/workflow-definitions", WORKFLOW)
        run = await post(
            client, "/workflow-runs", {"workflow_name": "test.traced", "workflow_version": 1}
        )
        await wait_for_states(sessions, {"SUCCEEDED": 15, "DEAD": 1})
        async with asyncio.timeout(20):
            while (await client.get(f"/api/v1/workflow-runs/{run['id']}")).json()[
                "state"
            ] == "RUNNING":
                await asyncio.sleep(0.05)
        # Anybody who may submit can invent a queue. That must not create a time series.
        for index in range(24):
            await submit(sessions, queue=f"invented-by-a-caller-{index}")

        api = await scrape(api_port)
        workers = [await scrape(port) for port in worker_ports]
        async with asyncio.timeout(20):
            while True:
                maintenance = [await scrape(port) for port in maintenance_ports]
                ready = [value(item, "taskrail_db_jobs", state="READY") for item in maintenance]
                if ready == [24, 24]:
                    break
                await asyncio.sleep(0.2)

    [(attempts,)] = await fetch_all(sessions, "SELECT count(*) FROM job_attempts")
    assert total(workers, "taskrail_attempts_finished_total", "outcome") == {
        "succeeded": 15,
        "task_error": 2,
    }
    assert total(workers, "taskrail_attempts_finished_total", "job_state") == {
        "SUCCEEDED": 15,
        "READY": 1,
        "DEAD": 1,
    }
    executed = total(workers, "taskrail_attempt_execution_seconds_count", "task")
    assert sum(executed.values()) == attempts
    assert total(workers, "taskrail_job_wait_seconds_count", "queue") == {"default": attempts}
    assert [value(item, "taskrail_worker_slots") for item in workers] == [4, 4]
    assert [value(item, "taskrail_worker_slots_in_use") for item in workers] == [0, 0]

    assert total([api], "taskrail_jobs_submitted_total", "source") == {"submit": 14}
    assert total([api], "taskrail_workflow_runs_submitted_total", "source") == {"submit": 1}
    assert total([api], "taskrail_http_request_duration_seconds_count", "route").keys() >= {
        "/api/v1/jobs",
        "/api/v1/workflow-runs/{run_id}",
    }
    assert value(api, "taskrail_db_pool_size") == 5

    # Each run and each released node was counted by exactly one of the two.
    assert total(maintenance, "taskrail_workflow_run_duration_seconds_count", "state") == {
        "SUCCEEDED": 1
    }
    assert total(maintenance, "taskrail_workflow_nodes_total", "result") == {"released": 1}
    # The totals of the database are the same everywhere, so they must not be added up.
    for item in maintenance:
        assert value(item, "taskrail_db_jobs", state="SUCCEEDED") == 15
        assert value(item, "taskrail_db_jobs", state="DEAD") == 1
        assert value(item, "taskrail_db_workers", state="ALIVE") == 2
        assert value(item, "taskrail_db_worker_slots") == 8
        assert value(item, "taskrail_db_unclaimable_jobs") == 24
        assert value(item, "taskrail_db_queue_jobs", queue="(unserved)", status="due") == 24
        assert value(item, "taskrail_db_queue_jobs", queue="default", status="due") == 0
        assert label_values(item, "queue") == {"default", "(unserved)"}
    everything = str([api, workers, maintenance])
    assert "invented-by-a-caller" not in everything
    assert str(run["id"]) not in everything


async def test_a_killed_worker_is_visible_and_its_job_recovers(
    database_url: str, sessions: SessionFactory
) -> None:
    port = free_port()
    async with (
        service("taskrail_worker", database_url, **WORKER) as victim,
        service(
            "taskrail_maintenance", database_url, **MAINTENANCE, TASKRAIL_METRICS_PORT=str(port)
        ),
    ):
        from taskrail_core.manifest import SLEEP_V1

        await submit(sessions, SLEEP_V1, {"seconds": 1})
        await wait_for_states(sessions, {"RUNNING": 1})
        await victim.kill()
        async with service("taskrail_worker", database_url, **WORKER):
            await wait_for_states(sessions, {"SUCCEEDED": 1})
        samples = await scrape(port)
    assert value(samples, "taskrail_leases_recovered_total", job_state="READY") == 1
    assert value(samples, "taskrail_leases_recovered_total", job_state="DEAD") == 0
    await assert_database_invariants(sessions)


async def test_unknown_totals_are_absent_and_not_zero(
    database_url: str, sessions: SessionFactory
) -> None:
    port = free_port()
    await submit(sessions)
    async with (
        DatabaseProxy(database_url).serving() as proxy,
        service("taskrail_maintenance", proxy.url, **MAINTENANCE, TASKRAIL_METRICS_PORT=str(port)),
        httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}") as client,
    ):
        await eventually(port, "taskrail_db_jobs", state="READY")
        proxy.cut()
        async with asyncio.timeout(30):
            while True:
                samples = await scrape(port)
                if not any(name.startswith("taskrail_db_jobs") for name, _ in samples):
                    break
                await asyncio.sleep(0.1)
        assert (value(samples, "taskrail_maintenance_failures_total", loop="snapshot") or 0) >= 1
        # A restart would not bring the database back.
        assert (await client.get("/healthz")).status_code == 200
        assert (await client.get("/")).status_code == 404
        proxy.restore()
        assert await eventually(port, "taskrail_db_jobs", state="READY") == 1


class Collector:
    """Receives spans the way an OpenTelemetry collector does."""

    def __init__(self) -> None:
        self.raw = b""
        self.spans: list[tuple[str, Span]] = []

    @contextmanager
    def serving(self) -> Iterator[str]:
        collector = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                body = self.rfile.read(int(self.headers["Content-Length"]))
                collector.raw += body
                for resource in ExportTraceServiceRequest.FromString(body).resource_spans:
                    service_name = next(
                        item.value.string_value
                        for item in resource.resource.attributes
                        if item.key == "service.name"
                    )
                    for scope in resource.scope_spans:
                        collector.spans += [(service_name, span) for span in scope.spans]
                self.send_response(200)
                self.send_header("Content-Length", "0")
                self.end_headers()

            def log_message(self, format: str, *args: object) -> None:
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            yield f"http://127.0.0.1:{server.server_port}/v1/traces"
        finally:
            server.shutdown()
            server.server_close()


async def test_a_trace_follows_a_workflow_through_all_processes_without_payloads(
    database_url: str, sessions: SessionFactory
) -> None:
    collector = Collector()
    with collector.serving() as endpoint:
        env = {"TASKRAIL_OTLP_TRACES_ENDPOINT": endpoint, "OTEL_BSP_SCHEDULE_DELAY": "100"}
        forged = "00-" + "a" * 32 + "-" + "b" * 16 + "-01"
        async with (
            running_api(database_url, sessions, **env) as (client, api),
            service("taskrail_worker", database_url, **WORKER, **env) as worker,
            service("taskrail_maintenance", database_url, **MAINTENANCE, **env) as maintenance,
        ):
            private_path = "private-path-marker"
            private_query = "private-query-marker"
            response = await client.get(f"/api/v1/{private_path}?value={private_query}")
            assert response.status_code == 404
            await post(client, "/workflow-definitions", WORKFLOW)
            response = await client.post(
                "/api/v1/workflow-runs",
                json={"workflow_name": "test.traced", "workflow_version": 1},
                headers={"traceparent": forged},
            )
            request_id = response.headers["X-Request-ID"]
            await wait_for_states(sessions, {"SUCCEEDED": 2})
            async with asyncio.timeout(20):
                while len([1 for _, span in collector.spans if span.name.startswith("job ")]) < 2:
                    await asyncio.sleep(0.05)
            logs = ""
            for process in (api, worker, maintenance):
                process.send_signal(15)
                logs += (await process.finish())[1]

    [(service_name, submission)] = [
        item for item in collector.spans if item[1].name == "POST /api/v1/workflow-runs"
    ]
    trace = [item for item in collector.spans if item[1].trace_id == submission.trace_id]
    assert service_name == "taskrail-api"
    # Nothing else in the process, such as FastAPI's own instrumentation, exports spans.
    assert {span.name for name, span in collector.spans if name == "taskrail-api"} == {
        "GET unmatched",
        "POST /api/v1/workflow-definitions",
        "POST /api/v1/workflow-runs",
    }
    # A caller cannot join a trace that is not theirs.
    assert submission.trace_id.hex() != "a" * 32
    assert Counter((name, span.name) for name, span in trace) >= Counter(
        {
            ("taskrail-api", "POST /api/v1/workflow-runs"): 1,
            ("taskrail-worker", "job demo.sum@v2"): 1,
            ("taskrail-worker", "job demo.echo@v1"): 1,
            ("taskrail-maintenance", "workflow advanced"): 1,
        }
    )
    attributes = {item.key: item.value for item in submission.attributes}
    assert attributes["taskrail.request_id"].string_value == request_id

    lines = [json.loads(line) for line in logs.splitlines() if line.startswith("{")]
    trace_id = submission.trace_id.hex()
    assert {line["service"] for line in lines if line.get("trace_id") == trace_id} == {
        "taskrail-api",
        "taskrail-worker",
        "taskrail-maintenance",
    }
    key = str(client.headers["Authorization"]).removeprefix("Bearer ")
    for private in (PAYLOAD, key, private_path, private_query):
        assert private not in logs
        assert private.encode() not in collector.raw


@pytest.mark.parametrize("fault", ["refused", "silent"])
async def test_jobs_run_and_processes_stop_without_a_collector(
    database_url: str, sessions: SessionFactory, fault: str
) -> None:
    with socket.create_server(("127.0.0.1", 0)) as silent:
        # The kernel accepts connections, and nobody ever answers.
        port = silent.getsockname()[1] if fault == "silent" else 1
        env = {
            "TASKRAIL_OTLP_TRACES_ENDPOINT": f"http://127.0.0.1:{port}/v1/traces",
            "OTEL_BSP_SCHEDULE_DELAY": "50",
        }
        async with (
            running_api(database_url, sessions, **env) as (client, api),
            service("taskrail_worker", database_url, **WORKER, **env) as worker,
        ):
            for index in range(20):
                await post(
                    client,
                    "/jobs",
                    {"task_name": "demo.echo", "task_version": 1, "input": {"message": str(index)}},
                )
            await wait_for_states(sessions, {"SUCCEEDED": 20})
            for process, expected in ((worker, 0), (api, -15)):
                process.send_signal(15)
                started = time.monotonic()
                code, output = await process.finish()
                assert code == expected, output
                assert time.monotonic() - started < 10
                # An outage is reported, but does not fill the log.
                noise = [line for line in output.splitlines() if '"opentelemetry' in line]
                assert len(noise) <= 3, output


async def test_a_taken_metrics_port_does_not_stop_a_worker(
    database_url: str, sessions: SessionFactory
) -> None:
    await submit(sessions)
    with socket.create_server(("127.0.0.1", 0)) as taken:
        port = str(taken.getsockname()[1])
        async with service(
            "taskrail_worker", database_url, **WORKER, TASKRAIL_METRICS_PORT=port
        ) as worker:
            await worker.wait_for_log("metrics listener could not start")
            await wait_for_states(sessions, {"SUCCEEDED": 1})
