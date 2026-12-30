"""Cancel a job that waits and one that is running.

    python examples/sdk/cancellation.py        # needs TASKRAIL_API_KEY

A running job stops when its worker notices the request, at its next heartbeat (by default
within 10 seconds). Cancelling does not undo effects that the handler already had.
"""

import os
import time
from datetime import UTC, datetime, timedelta

from taskrail_sdk import JobState, TaskRailClient

BASE_URL = os.environ.get("TASKRAIL_BASE_URL", "http://127.0.0.1:8000")


def main() -> None:
    with TaskRailClient(BASE_URL) as client:
        tomorrow = datetime.now(UTC) + timedelta(days=1)
        waiting = client.jobs.submit("demo.echo", 1, {"message": "never"}, run_at=tomorrow)
        print(f"waiting job after cancel: {client.jobs.cancel(waiting.id).state}")

        running = client.jobs.submit("demo.sleep", 1, {"seconds": 45})
        deadline = time.monotonic() + 30
        while client.jobs.get(running.id).state is JobState.READY:
            if time.monotonic() > deadline:
                raise SystemExit("no worker claimed the job: is one running?")
            time.sleep(0.2)

        requested = client.jobs.cancel(running.id)
        print(f"running job after cancel: {requested.state}, request stored")
        print(f"after the worker stopped it: {client.jobs.wait(running.id, timeout=30).state}")


if __name__ == "__main__":
    main()
