"""Create a recurring schedule, see it submit a job, change it and pause it.

    python examples/sdk/recurring_schedule.py        # needs TASKRAIL_API_KEY

The shortest interval is one minute, so this takes up to a minute. Cron expressions are
evaluated in UTC.
"""

import os
import time

from taskrail_sdk import TaskRailClient

BASE_URL = os.environ.get("TASKRAIL_BASE_URL", "http://127.0.0.1:8000")


def main() -> None:
    with TaskRailClient(BASE_URL) as client:
        schedule = client.schedules.create(
            "demo.echo",
            1,
            {"message": "tick"},
            cron_expression="* * * * *",
            misfire_grace_seconds=600,
        )
        print(f"schedule {schedule.id}, next due {schedule.next_due_at}")
        try:
            deadline = time.monotonic() + 90
            while not (occurrences := client.schedules.list_occurrences(schedule.id).items):
                if time.monotonic() > deadline:
                    raise SystemExit("no job after 90 s: is the maintenance process running?")
                time.sleep(0.5)
            job = client.jobs.wait(occurrences[-1].job_id)
            print(f"first occurrence ran as job {job.id}: {job.state} {job.result}")

            changed = client.schedules.update(schedule.id, cron_expression="0 6 * * MON-FRI")
            print(f"now {changed.cron_expression}, next due {changed.next_due_at}")
        finally:
            paused = client.schedules.disable(schedule.id)
            print(f"disabled: enabled={paused.enabled}")


if __name__ == "__main__":
    main()
