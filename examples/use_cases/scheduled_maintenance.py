"""Clean up old files every night, and once now.

    python examples/use_cases/scheduled_maintenance.py        # needs TASKRAIL_API_KEY

The task deletes the reports that ``sales_etl.py`` left in the workspace of the worker, and
nothing else. The example disables its schedule at the end; a real one would stay.
"""

import os

from taskrail_sdk import JobState, TaskRailClient

BASE_URL = os.environ.get("TASKRAIL_BASE_URL", "http://127.0.0.1:8000")
TASK = ("example.clean_workspace", 1)


def main() -> None:
    with TaskRailClient(BASE_URL) as client:
        schedule = client.schedules.create(
            *TASK,
            {"older_than_seconds": 7 * 86_400},
            cron_expression="30 3 * * *",
            # If maintenance was down at 03:30, still clean up until 05:30, but not at noon.
            misfire_grace_seconds=7200,
        )
        print(f"every night at 03:30 UTC, next at {schedule.next_due_at}")
        try:
            job = client.jobs.wait(client.jobs.submit(*TASK, {"older_than_seconds": 0}).id)
            if job.state is not JobState.SUCCEEDED:
                raise SystemExit(f"clean-up ended as {job.state}: {job.error_code}")
            print(f"cleaned now: {job.result}")
        finally:
            client.schedules.disable(schedule.id)
            print("schedule disabled again")


if __name__ == "__main__":
    main()
