"""Delayed execution, automatic retries, and running a failed job again.

    python examples/sdk/delayed_and_retries.py        # needs TASKRAIL_API_KEY

``demo.fail`` fails on purpose, so that there is something to retry.
"""

import os
from datetime import UTC, datetime, timedelta

from taskrail_sdk import TaskRailClient, paginate

BASE_URL = os.environ.get("TASKRAIL_BASE_URL", "http://127.0.0.1:8000")


def main() -> None:
    with TaskRailClient(BASE_URL) as client:
        run_at = datetime.now(UTC) + timedelta(seconds=3)
        delayed = client.jobs.submit("demo.echo", 1, {"message": "later"}, run_at=run_at)
        print(f"delayed job {delayed.id}: {delayed.state}, due {delayed.available_at}")
        print(f"  ran: {client.jobs.wait(delayed.id).result}")

        # Fails twice and then succeeds. The retry delays are random, up to these limits.
        flaky = client.jobs.submit(
            "demo.fail",
            2,
            {"succeed_on_attempt": 3},
            max_attempts=5,
            retry_initial_delay_seconds=0.5,
            retry_max_delay_seconds=2,
        )
        flaky = client.jobs.wait(flaky.id)
        print(f"flaky job: {flaky.state} on attempt {flaky.attempt_count}")
        for attempt in paginate(client.jobs.list_attempts, flaky.id):
            print(f"  attempt {attempt.attempt_no}: {attempt.outcome} {attempt.error_code or ''}")

        # A permanent failure is not retried: the job is DEAD after one attempt.
        broken = client.jobs.submit("demo.fail", 2, {"permanent": True})
        broken = client.jobs.wait(broken.id)
        print(f"broken job: {broken.state} ({broken.error_code})")
        dead = client.jobs.list_dead_letters(task_name="demo.fail", limit=10)
        print(f"  among the dead letters: {broken.id in {job.id for job in dead.items}}")

        # A redrive is a new job with the same input. The DEAD one stays as it is.
        again = client.jobs.redrive(broken.id, idempotency_key=f"redrive-{broken.id}")
        again = client.jobs.wait(again.id)
        # It fails again here, because the input still asks for that.
        print(f"  redriven as {again.id}: {again.state}, redrive of {again.original_job_id}")


if __name__ == "__main__":
    main()
