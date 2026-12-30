"""Run one handler and validate its result without database access."""

import asyncio
import inspect
import logging
from collections.abc import Awaitable

from pydantic import ValidationError

from taskrail_core.domain.errors import InvalidJsonValueError
from taskrail_core.domain.jobs import ClaimedJob, Failure, Success
from taskrail_core.domain.json_values import ensure_storable_json
from taskrail_worker.registry import HandlerRegistry, PermanentTaskError, TaskContext, TaskError

logger = logging.getLogger(__name__)


def execute(
    registry: HandlerRegistry, claim: ClaimedJob, *, max_result_bytes: int
) -> Success | Failure:
    """Run a registered handler in the current thread.

    Input or a result that breaks the task's contract is a permanent failure: the next attempt
    would meet the same input, or repeat the side effects for the same result.
    """
    task = registry[claim.task]
    try:
        task_input = task.spec.input_model.model_validate(claim.input)
    except ValidationError as exc:
        return Failure(
            "invalid_input",
            f"stored input has {exc.error_count()} validation error(s)",
            retryable=False,
        )

    context = TaskContext(job_id=claim.job_id, attempt_no=claim.attempt_no)
    try:
        result = task.handler(task_input, context)
        if inspect.isawaitable(result):
            result = asyncio.run(_await_result(result))
    except PermanentTaskError:
        return Failure("task_error", "handler reported a permanent task failure", retryable=False)
    except TaskError:
        return Failure("task_error", "handler reported a task failure")
    except BaseException as exc:
        # BaseException: a handler calling sys.exit() must fail its job, not the worker.
        # Neither the message nor a traceback is logged; both can contain payload data.
        logger.warning(
            "handler raised",
            extra={
                "job_id": claim.job_id,
                "task": str(claim.task),
                "error_type": type(exc).__name__,
            },
        )
        return Failure("handler_error", type(exc).__name__)

    try:
        return Success(ensure_storable_json(result, max_bytes=max_result_bytes))
    except InvalidJsonValueError as exc:
        return Failure("invalid_result", str(exc), retryable=False)


async def _await_result(result: Awaitable[object]) -> object:
    # Python 3.13 asyncio.run requires a coroutine, while handlers can return any awaitable.
    return await result
