"""The handlers of this worker: the demo tasks, and the examples of another module."""

import math
import time

from taskrail_core.example_tasks import (
    CLEAN_WORKSPACE_V1,
    COUNT_WORDS_V1,
    EXTRACT_ORDERS_V1,
    LOAD_SALES_REPORT_V1,
    MERGE_COUNTS_V1,
    SEND_EMAIL_V1,
    TRANSFORM_ORDERS_V1,
)
from taskrail_core.manifest import (
    ECHO_V1,
    FAIL_V1,
    FAIL_V2,
    MANIFEST,
    SLEEP_V1,
    SUM_V1,
    SUM_V2,
    EchoInput,
    FailInput,
    FailInputV2,
    SleepInput,
    SumInputV1,
    SumInputV2,
)
from taskrail_worker import example_handlers
from taskrail_worker.registry import HandlerRegistry, PermanentTaskError, TaskContext, TaskError

registry = HandlerRegistry(MANIFEST)

registry.register(SEND_EMAIL_V1)(example_handlers.send_email)
registry.register(EXTRACT_ORDERS_V1)(example_handlers.extract_orders)
registry.register(TRANSFORM_ORDERS_V1)(example_handlers.transform_orders)
registry.register(LOAD_SALES_REPORT_V1)(example_handlers.load_sales_report)
registry.register(COUNT_WORDS_V1)(example_handlers.count_words)
registry.register(MERGE_COUNTS_V1)(example_handlers.merge_counts)
registry.register(CLEAN_WORKSPACE_V1)(example_handlers.clean_workspace)


@registry.register(ECHO_V1)
def echo(task_input: EchoInput, _context: TaskContext) -> object:
    return {"message": task_input.message}


@registry.register(SUM_V1)
def sum_v1(task_input: SumInputV1, _context: TaskContext) -> object:
    return {"total": task_input.a + task_input.b}


@registry.register(SUM_V2)
def sum_v2(task_input: SumInputV2, _context: TaskContext) -> object:
    return {"total": math.fsum(task_input.values), "count": len(task_input.values)}


@registry.register(SLEEP_V1)
def sleep(task_input: SleepInput, _context: TaskContext) -> object:
    time.sleep(task_input.seconds)
    return {"slept_seconds": task_input.seconds}


@registry.register(FAIL_V1)
def fail_v1(task_input: FailInput, _context: TaskContext) -> object:
    raise TaskError(task_input.reason)


@registry.register(FAIL_V2)
def fail_v2(task_input: FailInputV2, context: TaskContext) -> object:
    if task_input.permanent:
        raise PermanentTaskError
    if task_input.succeed_on_attempt is None or context.attempt_no < task_input.succeed_on_attempt:
        raise TaskError
    return {"attempt_no": context.attempt_no}
