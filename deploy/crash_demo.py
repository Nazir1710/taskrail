"""Kill the worker container that runs a job and watch the job recover.

    python deploy/crash_demo.py [base-url] [--project taskrail]

Needs a running stack with at least two workers (``--scale worker=2``), and nothing else
submitting jobs, and the key of an operator in TASKRAIL_API_KEY. Standard library only.
"""

import argparse
import os
import subprocess
import sys
import time
from typing import Any

from smoke_test import call

TASK = {"task_name": "demo.sleep", "task_version": 1, "input": {"seconds": 5}}


def parse_arguments(description: str | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=description)
    parser.add_argument("base_url", nargs="?", default="http://127.0.0.1:8000")
    parser.add_argument("--project", default=os.environ.get("COMPOSE_PROJECT_NAME", "taskrail"))
    return parser.parse_args()


def running_workers(project: str) -> dict[str, str]:
    """Return the containers of the project's workers by short id, which is the worker's label."""
    workers = subprocess.run(  # noqa: S603
        [  # noqa: S607
            "docker",
            "ps",
            "--no-trunc",
            "--format",
            "{{.ID}}",
            "--filter",
            f"label=com.docker.compose.project={project}",
            "--filter",
            "label=com.docker.compose.service=worker",
        ],
        check=True,
        capture_output=True,
        text=True,
        timeout=10,
    )
    containers = {container[:12]: container for container in workers.stdout.splitlines()}
    if len(containers) < 2:
        raise SystemExit(f"Compose project {project!r} needs at least two running workers")
    return containers


def worker_label(base: str, worker_id: str) -> str:
    workers = call(f"{base}/api/v1/workers?limit=100")["items"]
    return next(str(worker["label"]) for worker in workers if worker["id"] == worker_id)


def kill(container: str) -> None:
    subprocess.run(  # noqa: S603
        ["docker", "kill", "--signal", "SIGKILL", container],  # noqa: S607
        check=True,
        capture_output=True,
        timeout=10,
    )


def main() -> None:
    args = parse_arguments(__doc__)
    base = args.base_url
    started = time.monotonic()

    def report(message: str) -> None:
        sys.stdout.write(f"{time.monotonic() - started:6.1f} s  {message}\n")
        sys.stdout.flush()

    def wait_for(states: set[str], attempt: int) -> dict[str, Any]:
        while True:
            current = call(f"{base}/api/v1/jobs/{job['id']}")
            if current["state"] in states and current["attempt_count"] == attempt:
                return current
            if time.monotonic() - started > 120:
                raise SystemExit(f"job is still {current['state']} after 120 s")
            time.sleep(0.2)

    def attempts() -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = call(f"{base}/api/v1/jobs/{job['id']}/attempts")["items"]
        return sorted(items, key=lambda item: item["attempt_no"])

    worker_containers = running_workers(args.project)
    job = call(f"{base}/api/v1/jobs", TASK)
    report(f"submitted {job['id']}")
    wait_for({"RUNNING"}, 1)
    container = worker_label(base, attempts()[0]["worker_id"])
    if container not in worker_containers:
        raise SystemExit(f"the job's worker is outside Compose project {args.project!r}")
    report(f"attempt 1 runs in container {container}")
    kill(worker_containers[container])
    killed_at = time.monotonic()
    report("sent SIGKILL to that container")
    second = wait_for({"RUNNING", "SUCCEEDED"}, 2)
    observed_after = time.monotonic() - killed_at
    worker = worker_label(base, attempts()[1]["worker_id"])
    report(f"attempt 2 {second['state']} in container {worker}, {observed_after:.2f} s after kill")
    wait_for({"SUCCEEDED"}, 2)
    report("job succeeded")

    for attempt in attempts():
        sys.stdout.write(f"  attempt {attempt['attempt_no']}: {attempt['outcome']}\n")
    for event in call(f"{base}/api/v1/jobs/{job['id']}/events")["items"]:
        sys.stdout.write(f"  event {event['sequence']}: {event['event_type']}\n")


if __name__ == "__main__":
    main()
