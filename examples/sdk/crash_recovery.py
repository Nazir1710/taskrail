"""Watch a job survive the death of its worker.

    python examples/sdk/crash_recovery.py        # needs TASKRAIL_API_KEY

Needs at least two workers. When the example names the worker that runs the job, kill that
process or container, for example with ``docker kill <label>``. Its lease expires (after 30 s
by default) and another worker runs the job again. Without a kill the job just succeeds.

Execution is at-least-once: whatever the first attempt already did has happened.
"""

import os
import time

from taskrail_sdk import JobState, TaskRailClient, paginate

BASE_URL = os.environ.get("TASKRAIL_BASE_URL", "http://127.0.0.1:8000")


def main() -> None:
    with TaskRailClient(BASE_URL) as client:
        job = client.jobs.submit("demo.sleep", 1, {"seconds": 15})
        deadline = time.monotonic() + 30
        while (job := client.jobs.get(job.id)).state is JobState.READY:
            if time.monotonic() > deadline:
                raise SystemExit("no worker claimed the job: is one running?")
            time.sleep(0.2)
        attempt = job.latest_attempt
        if attempt is None:
            raise SystemExit(f"job is {job.state} without an attempt")
        labels = {worker.id: worker.label for worker in paginate(client.workers.list)}
        print(f"job {job.id} runs on worker {labels[attempt.worker_id]}", flush=True)
        print("kill that worker now; waiting for the job to finish", flush=True)

        job = client.jobs.wait(job.id, timeout=180)
        print(f"job {job.state} after {job.attempt_count} attempt(s)")
        for item in paginate(client.jobs.list_attempts, job.id):
            print(f"  attempt {item.attempt_no}: {item.outcome} on {labels.get(item.worker_id)}")


if __name__ == "__main__":
    main()
