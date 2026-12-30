"""Send a notification through a provider that is down at first.

    python examples/use_cases/email_notification.py        # needs TASKRAIL_API_KEY

The provider is a mock and refuses the first two attempts. TaskRail tries again with a growing
delay. The handler passes the job id as idempotency key, which is what keeps a repeated attempt
from sending the message twice with a real provider.
"""

import os
from uuid import uuid4

from taskrail_sdk import JobState, TaskRailClient, paginate

BASE_URL = os.environ.get("TASKRAIL_BASE_URL", "http://127.0.0.1:8000")


def main() -> None:
    with TaskRailClient(BASE_URL) as client:
        job = client.jobs.submit(
            "example.send_email",
            1,
            {
                "to": "customer@example.com",
                "subject": "Your order has shipped",
                "body": "It should arrive on Thursday.",
                "outages": 2,
            },
            idempotency_key=uuid4().hex,
            max_attempts=5,
            retry_initial_delay_seconds=0.5,
        )
        job = client.jobs.wait(job.id, timeout=60)
        for attempt in paginate(client.jobs.list_attempts, job.id):
            print(f"attempt {attempt.attempt_no}: {attempt.outcome}")
        if job.state is not JobState.SUCCEEDED:
            raise SystemExit(f"not sent: {job.state} {job.error_code}")
        print(f"accepted by the provider: {job.result}")


if __name__ == "__main__":
    main()
