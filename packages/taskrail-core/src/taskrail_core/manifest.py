"""The approved task manifest for this deployment.

The API accepts only what is declared here; a worker may only register handlers for what
is declared here. A published name/version is a contract: change behaviour or input shape
by adding a new version, never by editing an existing one, because jobs already stored in
PostgreSQL refer to the exact version.

The demo tasks are safe and synthetic. They exist to exercise the engine end to end. The
example tasks show how real work maps to jobs.
"""

from typing import Annotated

from pydantic import Field

from taskrail_core.domain.tasks import TaskInput, TaskManifest, TaskRef, TaskSpec
from taskrail_core.example_tasks import EXAMPLE_TASKS

type Number = Annotated[float, Field(allow_inf_nan=False, ge=-1e12, le=1e12)]


class EchoInput(TaskInput):
    message: str = Field(max_length=10_000)


class SumInputV1(TaskInput):
    a: Number
    b: Number


class SumInputV2(TaskInput):
    values: list[Number] = Field(min_length=1, max_length=1000)


class SleepInput(TaskInput):
    seconds: float = Field(ge=0, le=60)


class FailInput(TaskInput):
    reason: str = Field(default="requested failure", max_length=200)


class FailInputV2(TaskInput):
    permanent: bool = False
    succeed_on_attempt: int | None = Field(default=None, ge=2, le=100)


ECHO_V1 = TaskRef("demo.echo", 1)
SUM_V1 = TaskRef("demo.sum", 1)
SUM_V2 = TaskRef("demo.sum", 2)
SLEEP_V1 = TaskRef("demo.sleep", 1)
FAIL_V1 = TaskRef("demo.fail", 1)
FAIL_V2 = TaskRef("demo.fail", 2)

MANIFEST = TaskManifest(
    [
        TaskSpec(ECHO_V1, EchoInput, "Return the message unchanged."),
        TaskSpec(SUM_V1, SumInputV1, "Add two numbers."),
        TaskSpec(SUM_V2, SumInputV2, "Add a list of numbers."),
        TaskSpec(SLEEP_V1, SleepInput, "Sleep, to simulate slow I/O."),
        TaskSpec(FAIL_V1, FailInput, "Fail on purpose, to show failure handling."),
        TaskSpec(FAIL_V2, FailInputV2, "Fail permanently, always, or until a given attempt."),
        *EXAMPLE_TASKS,
    ]
)
