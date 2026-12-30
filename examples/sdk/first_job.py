"""Submit a job and wait for its result: the smallest complete use of the SDK.

    python examples/sdk/first_job.py

Like every example here it needs a running API, worker and maintenance process, and uses
TASKRAIL_BASE_URL if set. The client takes the API key from TASKRAIL_API_KEY. ``demo.sum`` is one
of the tasks that the workers have registered.
"""

import os
from uuid import uuid4

from taskrail_sdk import JobState, TaskRailClient

BASE_URL = os.environ.get("TASKRAIL_BASE_URL", "http://127.0.0.1:8000")


def main() -> None:
    with TaskRailClient(BASE_URL) as client:
        # The key makes it safe to repeat this call if the response gets lost.
        job = client.jobs.submit("demo.sum", 2, {"values": [1, 2, 3]}, idempotency_key=uuid4().hex)
        print(f"submitted {job.id}: {job.state}")

        job = client.jobs.wait(job.id, timeout=60)
        if job.state is not JobState.SUCCEEDED:
            raise SystemExit(f"job ended as {job.state}: {job.error_code}")
        print(f"result: {job.result}")


if __name__ == "__main__":
    main()
