"""Run one attempt in its own process, so that it can be stopped at any time.

The process isolates the worker from crashes, blocking code and a held GIL. It is not a
security sandbox: handlers are trusted code with the worker's privileges and environment.
"""

import json
import logging
import multiprocessing
import os
import signal
import socket
import sys
import threading
import time
from collections.abc import Iterable
from contextlib import suppress
from multiprocessing.connection import wait
from types import FrameType

from taskrail_core.domain.jobs import (
    MAX_ERROR_DETAIL_CHARS,
    ClaimedJob,
    Failure,
    Success,
)
from taskrail_core.domain.json_values import canonical_json
from taskrail_core.logs import configure_logging
from taskrail_worker.executor import execute
from taskrail_worker.registry import HandlerRegistry

# A fork server starts each child from a clean, single-threaded process that has already
# imported the handlers. Forking the worker itself would copy its threads' locks and its
# database connections; a full spawn would import everything again for every job.
_CONTEXT = multiprocessing.get_context("forkserver")

# multiprocessing keeps a module-wide table of children that is not thread-safe.
_process_table = threading.Lock()


def preload_handlers(modules: Iterable[str]) -> None:
    """Import ``modules`` once in the fork server. Has no effect after the first start."""
    _CONTEXT.set_forkserver_preload([__name__, *modules])


class HandlerProcess:
    def __init__(
        self,
        registry: HandlerRegistry,
        claim: ClaimedJob,
        *,
        max_result_bytes: int,
        start_deadline: float | None = None,
        log_level: str = "INFO",
    ) -> None:
        self._arguments = (registry, claim, max_result_bytes, start_deadline, log_level)
        # A JSON string can use six bytes to escape one diagnostic character.
        self._report_limit = max(max_result_bytes, 6 * MAX_ERROR_DETAIL_CHARS) + 1024
        self._timeout_seconds = claim.timeout_seconds
        self._lock = threading.Lock()
        self._pid: int | None = None
        self._sentinel: int | None = None
        self._killed = threading.Event()

    def run(self) -> Success | Failure | None:
        """Return the handler's outcome, or ``None`` if ``kill`` stopped it.

        Whether a handler finished or timed out is decided here, once. A report that arrives
        after the timeout is never read.
        """
        timeout = self._timeout_seconds
        timed_out = False
        receiver, sender = socket.socketpair()
        with receiver:
            with sender:
                if self._killed.is_set():
                    return None
                with _process_table:
                    deadline = time.monotonic() + timeout
                    process = _CONTEXT.Process(
                        target=_child_main, args=(sender, *self._arguments, deadline)
                    )
                    process.start()
            with self._lock:
                self._pid = process.pid
                self._sentinel = process.sentinel
                if self._killed.is_set():
                    self._kill_process_group()
            report = None
            try:
                report = _receive_report(receiver, process.sentinel, self._report_limit, deadline)
            except TimeoutError:
                timed_out = True
            except OSError:
                report = None
            finally:
                # When the channel closes first, allow the fork server to report the
                # handler's true exit status before sending SIGKILL.
                if report is None and not timed_out:
                    wait([process.sentinel], 1)
                with self._lock:
                    self._kill_process_group()
                    self._pid = self._sentinel = None

        # The fork server reaps the handler. Keep this wait outside the global lock
        # that protects other handlers' starts and multiprocessing bookkeeping.
        if not wait([process.sentinel], 2):
            raise RuntimeError("handler process did not exit after SIGKILL")
        with _process_table:
            process.join(0)
            exit_code = process.exitcode
            process.close()
        if report is not None:
            return _decode(report)
        if self._killed.is_set():
            return None
        if timed_out:
            return Failure("execution_timeout", f"handler ran longer than {timeout:g} seconds")
        return Failure("handler_crashed", f"handler process ended with code {exit_code}")

    def kill(self) -> None:
        """Stop the handler and everything it started. Safe to call from any thread."""
        with self._lock:
            self._killed.set()
            self._kill_process_group()

    def _kill_process_group(self) -> None:
        if self._pid is None or self._sentinel is None:
            return
        with suppress(ProcessLookupError):
            try:
                os.killpg(self._pid, signal.SIGKILL)
            except ProcessLookupError:
                # The handler may not have called setsid() yet. If it already exited,
                # avoid a direct signal to a PID the system could have reused.
                if not wait([self._sentinel], 0):
                    os.kill(self._pid, signal.SIGKILL)


def _receive_report(
    receiver: socket.socket, sentinel: int, limit: int, deadline: float
) -> bytes | None:
    # A forked descendant can inherit the socket and keep it open after the handler dies.
    # Watch the handler's exit independently, and accept only a complete JSON line.
    # Raises TimeoutError at the deadline, even if the handler is still sending.
    report = bytearray()
    while True:
        remaining = deadline - time.monotonic()
        ready = wait([receiver, sentinel], remaining) if remaining > 0 else []
        if not ready or time.monotonic() >= deadline:
            raise TimeoutError
        if receiver not in ready:
            return None
        data = receiver.recv(65536)
        if not data:
            return None
        report.extend(data)
        if len(report) > limit:
            return None
        if data.endswith(b"\n"):
            if time.monotonic() >= deadline:
                raise TimeoutError
            return bytes(report)


def _child_main(
    sender: socket.socket,
    registry: HandlerRegistry,
    claim: ClaimedJob,
    max_result_bytes: int,
    start_deadline: float | None,
    log_level: str,
    execution_deadline: float,
) -> None:
    os.setsid()
    # The worker decides when a handler ends. Ctrl-C and service managers signal every
    # process, which would otherwise turn a graceful drain into failed jobs.
    for signum in (signal.SIGINT, signal.SIGTERM):
        signal.signal(signum, _ignore_signal)
    worker = multiprocessing.parent_process()
    if worker is None or not worker.is_alive():
        return
    threading.Thread(target=_die_with_worker, name="die-with-worker", daemon=True).start()
    configure_logging("taskrail-worker", level=log_level)

    with sender:
        now = time.monotonic()
        if start_deadline is not None and now >= start_deadline:
            sender.sendall(b"null\n")
            return
        if now >= execution_deadline:
            return
        completion = execute(registry, claim, max_result_bytes=max_result_bytes)
        # The worker kills the group as soon as it has the report.
        logging.shutdown()
        sys.stdout.flush()
        sys.stderr.flush()
        sender.sendall(_encode(completion) + b"\n")


def _ignore_signal(_signum: int, _frame: FrameType | None) -> None:
    # A function rather than SIG_IGN, which subprocesses of the handler would inherit.
    pass


def _die_with_worker() -> None:
    worker = multiprocessing.parent_process()
    if worker is not None:
        worker.join()
        os.killpg(os.getpgrp(), signal.SIGKILL)


# Reports are JSON so that the worker never unpickles data produced by a handler process.
def _encode(completion: Success | Failure) -> bytes:
    if isinstance(completion, Success):
        message: dict[str, object] = {"result": completion.result}
    else:
        message = {
            "code": completion.code,
            "detail": completion.detail,
            "retryable": completion.retryable,
        }
    return canonical_json(message).encode("utf-8")


def _decode(report: bytes) -> Success | Failure | None:
    message = json.loads(report)
    if message is None:
        return None
    if "code" in message:
        return Failure(message["code"], message["detail"], message["retryable"])
    return Success(message["result"])
