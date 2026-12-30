"""Run the example workflows through success, retries, a killed worker, failure and cancellation.

    python deploy/workflow_demo.py [base-url] [--project taskrail]

Needs a running stack with at least two workers (``--scale worker=2``). It kills one of them.
Needs the key of an operator in TASKRAIL_API_KEY. Standard library only.
"""

import json
import sys
import time
from pathlib import Path
from typing import Any

from crash_demo import kill, parse_arguments, running_workers, worker_label
from smoke_test import call, check

EXAMPLES = Path(__file__).resolve().parent.parent / "examples" / "workflows"


class Workflows:
    def __init__(self, base: str) -> None:
        self.base = base
        self.runs = f"{base}/api/v1/workflow-runs"

    def publish(self, filename: str) -> None:
        definition = json.loads((EXAMPLES / filename).read_text())
        call(f"{self.base}/api/v1/workflow-definitions", definition)

    def submit(self, name: str, run_input: dict[str, Any]) -> str:
        body = {"workflow_name": name, "workflow_version": 1, "input": run_input}
        return str(call(self.runs, body)["id"])

    def node(self, run_id: str, node_id: str) -> dict[str, Any]:
        nodes: list[dict[str, Any]] = call(f"{self.runs}/{run_id}")["nodes"]
        return next(node for node in nodes if node["node_id"] == node_id)

    def wait_until_running(
        self, run_id: str, node_id: str, *, attempt: int = 1, timeout: float = 30
    ) -> dict[str, Any]:
        deadline = time.monotonic() + timeout
        while True:
            node = self.node(run_id, node_id)
            observed = node["state"] == "RUNNING" or (attempt > 1 and node["state"] == "SUCCEEDED")
            if node["attempt_count"] == attempt and observed:
                return node
            if time.monotonic() > deadline:
                raise SystemExit(
                    f"node {node_id} did not start attempt {attempt} within {timeout}s"
                )
            time.sleep(0.1)

    def finish(self, run_id: str) -> tuple[str, dict[str, tuple[str, int]]]:
        """Wait for the end of a run. Returns its state, and state and attempts of its nodes."""
        started = time.monotonic()
        while True:
            run = call(f"{self.runs}/{run_id}")
            if run["state"] != "RUNNING":
                break
            if time.monotonic() - started > 120:
                raise SystemExit(f"run {run_id} is still active after 120 s: {run['node_counts']}")
            time.sleep(0.2)
        sys.stdout.write(
            f"    run {run_id} ended after another {time.monotonic() - started:.1f} s\n"
        )
        for node in run["nodes"]:
            result = call(f"{self.base}/api/v1/jobs/{node['id']}")["result"]
            sys.stdout.write(
                f"      {node['node_id']:<12} {node['state']:<10}"
                f" attempts={node['attempt_count']} result={json.dumps(result)}\n"
            )
        return run["state"], {
            node["node_id"]: (node["state"], node["attempt_count"]) for node in run["nodes"]
        }


def main() -> None:
    args = parse_arguments(__doc__)
    containers = running_workers(args.project)
    workflows = Workflows(args.base_url)
    workflows.publish("parallel_totals.json")
    workflows.publish("failing_branch.json")
    ok, skipped = ("SUCCEEDED", 1), ("SKIPPED", 0)

    run = workflows.submit("example.parallel_totals", {"values": [1, 2, 3], "pause_seconds": 1})
    check(
        "successful run",
        workflows.finish(run),
        ("SUCCEEDED", {"load": ok, "double": ok, "pause": ok, "combine": ok}),
    )
    combined = workflows.node(run, "combine")["id"]
    check(
        "outputs reached the dependent nodes",
        call(f"{args.base_url}/api/v1/jobs/{combined}")["result"]["total"],
        13,
    )

    run = workflows.submit(
        "example.failing_branch", {"values": [1, 2, 3], "check": {"succeed_on_attempt": 3}}
    )
    check(
        "node that fails twice and then succeeds",
        workflows.finish(run),
        ("SUCCEEDED", {"load": ok, "check": ("SUCCEEDED", 3), "after-check": ok, "double": ok}),
    )

    run = workflows.submit("example.parallel_totals", {"values": [1, 2, 3], "pause_seconds": 5})
    attempt = workflows.wait_until_running(run, "pause")["latest_attempt"]
    container = worker_label(args.base_url, attempt["worker_id"])
    if container not in containers:
        raise SystemExit(f"the node's worker is outside Compose project {args.project!r}")
    kill(containers[container])
    killed_at = time.monotonic()
    sys.stdout.write(f"    sent SIGKILL to {container}, which was running 'pause'\n")
    workflows.wait_until_running(run, "pause", attempt=2, timeout=120)
    sys.stdout.write(
        f"    replacement attempt observed {time.monotonic() - killed_at:.1f} s after kill\n"
    )
    state, nodes = workflows.finish(run)
    sys.stdout.write(f"    workflow completed {time.monotonic() - killed_at:.1f} s after kill\n")
    check(
        "run after the death of a worker", (state, nodes["pause"]), ("SUCCEEDED", ("SUCCEEDED", 2))
    )

    run = workflows.submit(
        "example.failing_branch", {"values": [1, 2, 3], "check": {"permanent": True}}
    )
    check(
        "permanent failure skips only the nodes behind it",
        workflows.finish(run),
        ("FAILED", {"load": ok, "check": ("DEAD", 1), "after-check": skipped, "double": ok}),
    )

    run = workflows.submit("example.parallel_totals", {"values": [1, 2, 3], "pause_seconds": 50})
    workflows.wait_until_running(run, "pause")
    call(f"{workflows.runs}/{run}/cancel", method="POST")
    state, nodes = workflows.finish(run)
    check(
        "cancelled run",
        (state, nodes["pause"], nodes["combine"]),
        ("CANCELLED", ("CANCELLED", 1), ("CANCELLED", 0)),
    )


if __name__ == "__main__":
    main()
