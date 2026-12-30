"""Errors, idempotency keys, and repeating a submission whose outcome is unknown.

    python examples/sdk/error_handling.py        # needs TASKRAIL_API_KEY

The SDK never repeats a request that changes something. Whether to repeat it is the caller's
decision, and with the same idempotency key a repeat cannot create a second job.
"""

import os
import time
from uuid import uuid4

from taskrail_sdk import (
    APIConnectionError,
    ConflictError,
    InvalidRequestError,
    Job,
    NotFoundError,
    TaskRailClient,
    TaskRailError,
)

BASE_URL = os.environ.get("TASKRAIL_BASE_URL", "http://127.0.0.1:8000")


def submit_until_answered(
    client: TaskRailClient, task_input: dict[str, object], key: str, attempts: int = 4
) -> Job:
    """Submit ``demo.sum``, repeating it with the same key while there is no clear answer."""
    for attempt in range(1, attempts + 1):
        try:
            return client.jobs.submit("demo.sum", 2, task_input, idempotency_key=key)
        except TaskRailError as error:
            # Worth repeating: no connection, or it is unknown whether the job was created.
            repeatable = error.outcome_unknown or isinstance(error, APIConnectionError)
            if not repeatable or attempt == attempts:
                raise
            time.sleep(2**attempt / 4)
    raise ValueError("attempts must be at least 1")


def main() -> None:
    with TaskRailClient(BASE_URL, timeout=10) as client:
        key = uuid4().hex
        first = submit_until_answered(client, {"values": [1, 2]}, key)
        second = submit_until_answered(client, {"values": [1, 2]}, key)
        print(f"same key, same request: one job, {first.id == second.id}")

        try:
            submit_until_answered(client, {"values": [3]}, key)
        except ConflictError as error:
            print(f"same key, other request: {error.code}")

        try:
            client.jobs.submit("demo.sum", 2, {"values": "not a list"})
        except InvalidRequestError as error:
            print(f"invalid input: {error.code} at {error.details[0]['loc']}")

        try:
            client.jobs.get(uuid4())
        except NotFoundError as error:
            print(f"unknown job: {error.code}, request id {error.request_id}")


if __name__ == "__main__":
    main()
