import asyncio
import logging
import sys
import threading
from collections.abc import Generator
from uuid import uuid4

import pytest
from pydantic import JsonValue

from taskrail_core.domain.jobs import ClaimedJob, Completion, Failure, Success
from taskrail_core.domain.tasks import TaskRef
from taskrail_core.manifest import ECHO_V1, FAIL_V1, FAIL_V2, MANIFEST, SUM_V1, SUM_V2, EchoInput
from taskrail_worker.executor import execute
from taskrail_worker.handlers import registry as demo_registry
from taskrail_worker.registry import Handler, HandlerRegistry, TaskContext, TaskError


def claim_for(ref: TaskRef, task_input: JsonValue) -> ClaimedJob:
    return ClaimedJob(uuid4(), ref, "default", task_input, 1, 1, uuid4(), 60)


def run(handler: Handler, *, max_result_bytes: int = 1000) -> Completion:
    registry = HandlerRegistry(MANIFEST)
    registry.register(ECHO_V1)(handler)
    return execute(
        registry, claim_for(ECHO_V1, {"message": "hi"}), max_result_bytes=max_result_bytes
    )


def test_handler_receives_validated_input_and_attempt_identity() -> None:
    seen: list[tuple[object, TaskContext]] = []

    def handler(task_input: EchoInput, context: TaskContext) -> object:
        seen.append((task_input, context))
        return {"ok": True}

    assert run(handler) == Success({"ok": True})
    [(task_input, context)] = seen
    assert task_input == EchoInput(message="hi")
    assert context.attempt_no == 1


def test_async_handler_runs_in_its_own_loop() -> None:
    async def handler(task_input: EchoInput, _context: TaskContext) -> object:
        await asyncio.sleep(0)
        return task_input.message

    assert run(handler) == Success("hi")


def test_handler_can_return_an_awaitable() -> None:
    class DeferredResult:
        def __await__(self) -> Generator[object, None, str]:
            return asyncio.sleep(0, result="finished").__await__()

    assert run(lambda _input, _context: DeferredResult()) == Success("finished")


def test_none_is_a_valid_result() -> None:
    assert run(lambda _input, _context: None) == Success(None)


def test_task_error_message_is_discarded() -> None:
    def handler(_input: EchoInput, _context: TaskContext) -> object:
        raise TaskError("upstream said no")

    assert run(handler) == Failure("task_error", "handler reported a task failure")


def test_unexpected_exception_records_only_its_type(caplog: pytest.LogCaptureFixture) -> None:
    def handler(_input: EchoInput, _context: TaskContext) -> object:
        raise RuntimeError("card number 4111")

    with caplog.at_level(logging.DEBUG):
        assert run(handler) == Failure("handler_error", "RuntimeError")
    assert "4111" not in caplog.text


@pytest.mark.parametrize("error", [SystemExit, KeyboardInterrupt, StopIteration])
def test_control_flow_exceptions_fail_the_job_not_the_worker(error: type[BaseException]) -> None:
    def handler(_input: EchoInput, _context: TaskContext) -> object:
        raise error

    assert run(handler) == Failure("handler_error", error.__name__)


@pytest.mark.parametrize("result", [object(), float("nan"), "\x00", threading.Lock()])
def test_unstorable_result_fails_the_job(result: object) -> None:
    completion = run(lambda _input, _context: result)
    assert isinstance(completion, Failure)
    assert completion.code == "invalid_result"


def test_oversized_result_fails_the_job() -> None:
    completion = run(lambda _input, _context: "x" * 100, max_result_bytes=100)
    assert completion == Failure("invalid_result", "value exceeds the limit of 100 bytes", False)


def test_input_that_no_longer_matches_the_contract_is_not_executed() -> None:
    completion = execute(demo_registry, claim_for(ECHO_V1, {"message": 1}), max_result_bytes=100)
    assert completion == Failure("invalid_input", "stored input has 1 validation error(s)", False)


@pytest.mark.parametrize(
    ("ref", "task_input", "expected"),
    [
        (ECHO_V1, {"message": "x"}, Success({"message": "x"})),
        (SUM_V1, {"a": 1, "b": 2}, Success({"total": 3.0})),
        (SUM_V2, {"values": [0.1] * 10}, Success({"total": 1.0, "count": 10})),
        (FAIL_V1, {"reason": "why"}, Failure("task_error", "handler reported a task failure")),
        (
            FAIL_V2,
            {"permanent": True},
            Failure("task_error", "handler reported a permanent task failure", retryable=False),
        ),
        (
            FAIL_V2,
            {"succeed_on_attempt": 2},
            Failure("task_error", "handler reported a task failure"),
        ),
    ],
)
def test_demo_handlers(ref: TaskRef, task_input: JsonValue, expected: Completion) -> None:
    assert execute(demo_registry, claim_for(ref, task_input), max_result_bytes=1000) == expected


def test_demo_worker_handles_the_whole_manifest() -> None:
    assert demo_registry.refs == {spec.ref for spec in MANIFEST}


def test_registry_refuses_undeclared_and_duplicate_handlers() -> None:
    from taskrail_core.domain.errors import UnknownTaskError

    registry = HandlerRegistry(MANIFEST)
    with pytest.raises(UnknownTaskError):
        registry.register(TaskRef("demo.undeclared", 1))
    registry.register(ECHO_V1)(lambda _input, _context: None)
    with pytest.raises(ValueError, match="already registered"):
        registry.register(ECHO_V1)


def test_execution_and_registration_code_cannot_reach_the_database() -> None:
    """Handlers must never run inside a transaction, so the executor has no way to open one."""
    import subprocess

    script = (
        "import sys, taskrail_worker.executor, taskrail_worker.registry\n"
        "assert not {'sqlalchemy', 'psycopg'} & set(sys.modules)"
    )
    subprocess.run([sys.executable, "-c", script], check=True, timeout=30)
