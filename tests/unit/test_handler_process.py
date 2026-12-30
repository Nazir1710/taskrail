"""Supervision of the process that runs one handler."""

import asyncio
import os
import socket
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
from pydantic import JsonValue

from process_handlers import registry
from support import Gate, process_is_running, wait_until
from taskrail_core.domain.jobs import ClaimedJob, Completion, Failure, Success
from taskrail_core.domain.tasks import TaskRef
from taskrail_core.manifest import ECHO_V1, FAIL_V1, SUM_V1
from taskrail_worker import handler_process as supervisor
from taskrail_worker.handler_process import HandlerProcess, _receive_report


def handler_process(
    task: TaskRef,
    task_input: JsonValue,
    *,
    start_deadline: float | None = None,
    timeout_seconds: float = 60,
) -> HandlerProcess:
    claim = ClaimedJob(uuid4(), task, "default", task_input, 1, 1, uuid4(), timeout_seconds)
    return HandlerProcess(registry, claim, max_result_bytes=1024, start_deadline=start_deadline)


def test_handler_that_crashes_its_process_is_a_failure() -> None:
    completion = handler_process(FAIL_V1, {"reason": "x"}).run()
    assert completion == Failure("handler_crashed", "handler process ended with code -11")


async def test_subprocesses_do_not_outlive_the_attempt() -> None:
    handler = handler_process(SUM_V1, {"a": 1, "b": 2})
    completion = await asyncio.to_thread(handler.run)
    assert isinstance(completion, Success)
    pid = completion.result
    assert isinstance(pid, int)
    await wait_until(lambda: not process_is_running(pid))


def test_running_handler_can_be_killed_from_another_thread(tmp_path: Path) -> None:
    gate = Gate(tmp_path)
    handler = handler_process(ECHO_V1, gate.job_input)
    outcome: list[Completion | None] = []
    thread = threading.Thread(target=lambda: outcome.append(handler.run()))
    thread.start()
    while not gate.started:
        assert thread.is_alive()
        thread.join(0.005)
    [pid] = gate.started.values()
    assert pid != os.getpid()
    handler.kill()
    thread.join(10)
    assert outcome == [None]
    assert not process_is_running(pid)


async def test_crashed_handler_cannot_leave_its_result_channel_open(tmp_path: Path) -> None:
    (tmp_path / "fork-and-crash").touch()
    handler = handler_process(ECHO_V1, Gate(tmp_path).job_input)
    run = asyncio.create_task(asyncio.to_thread(handler.run))
    try:
        outcome = await asyncio.wait_for(asyncio.shield(run), 4)
        assert outcome == Failure("handler_crashed", "handler process ended with code 23")
        pid = int((tmp_path / "descendant").read_text())
        await wait_until(lambda: not process_is_running(pid))
    finally:
        handler.kill()
        await asyncio.wait_for(run, 10)


@pytest.mark.parametrize("task", [ECHO_V1, FAIL_V1])
def test_handler_killed_before_it_starts_never_runs(task: TaskRef, tmp_path: Path) -> None:
    gate = Gate(tmp_path)
    handler = handler_process(task, gate.job_input)
    handler.kill()
    assert handler.run() is None
    assert gate.started == {}


def test_handler_does_not_start_after_its_initial_lease_deadline(tmp_path: Path) -> None:
    gate = Gate(tmp_path)
    handler = handler_process(ECHO_V1, gate.job_input, start_deadline=time.monotonic() - 1)
    assert handler.run() is None
    assert gate.started == {}


def test_hanging_handler_is_killed_at_its_timeout(tmp_path: Path) -> None:
    gate = Gate(tmp_path)
    started_at = time.monotonic()
    outcome = handler_process(ECHO_V1, gate.job_input, timeout_seconds=1.5).run()
    assert 1.5 <= time.monotonic() - started_at < 10
    assert outcome == Failure("execution_timeout", "handler ran longer than 1.5 seconds")
    [pid] = gate.started.values()
    assert not process_is_running(pid)


def test_report_after_the_timeout_is_not_accepted() -> None:
    """The report is already waiting in both cases; only the deadline differs."""
    receiver, sender = socket.socketpair()
    alive, alive_writer = os.pipe()
    try:
        sender.sendall(b'{"result":1}\n')
        with pytest.raises(TimeoutError):
            _receive_report(receiver, alive, 100, time.monotonic())
        report = _receive_report(receiver, alive, 100, time.monotonic() + 10)
        assert report == b'{"result":1}\n'
    finally:
        receiver.close()
        sender.close()
        os.close(alive)
        os.close(alive_writer)


def test_report_is_rejected_if_supervisor_wakes_after_deadline(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = 9.0
    receiver, sender = socket.socketpair()
    alive, alive_writer = os.pipe()

    def wake_late(_channels: object, _remaining: float) -> list[socket.socket]:
        nonlocal now
        now = 11.0
        return [receiver]

    monkeypatch.setattr(supervisor, "time", SimpleNamespace(monotonic=lambda: now))
    monkeypatch.setattr(supervisor, "wait", wake_late)
    try:
        sender.sendall(b'{"result":1}\n')
        with pytest.raises(TimeoutError):
            _receive_report(receiver, alive, 100, deadline=10.0)
    finally:
        receiver.close()
        sender.close()
        os.close(alive)
        os.close(alive_writer)


def test_cancellation_keeps_a_report_already_received(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gate = Gate(tmp_path)
    gate.release()
    handler = handler_process(ECHO_V1, gate.job_input)
    received, release = threading.Event(), threading.Event()
    results: list[Completion | None] = []

    def receive(
        receiver: socket.socket,
        sentinel: int,
        limit: int,
        deadline: float,
    ) -> bytes | None:
        report = _receive_report(receiver, sentinel, limit, deadline)
        received.set()
        assert release.wait(5)
        return report

    monkeypatch.setattr(supervisor, "_receive_report", receive)
    thread = threading.Thread(target=lambda: results.append(handler.run()))
    thread.start()
    try:
        assert received.wait(5)
        handler.kill()
    finally:
        release.set()
        thread.join(10)
    assert results == [Success({"attempt_no": 1})]


def test_endless_partial_report_does_not_extend_the_timeout() -> None:
    receiver, sender = socket.socketpair()
    alive, alive_writer = os.pipe()
    stop = threading.Event()

    def drip() -> None:
        while not stop.wait(0.01):
            sender.sendall(b"x")

    thread = threading.Thread(target=drip)
    thread.start()
    try:
        with pytest.raises(TimeoutError):
            _receive_report(receiver, alive, 10_000, time.monotonic() + 0.3)
    finally:
        stop.set()
        thread.join()
        receiver.close()
        sender.close()
        os.close(alive)
        os.close(alive_writer)
