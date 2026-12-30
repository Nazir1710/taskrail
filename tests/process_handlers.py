"""Handlers that tests observe and control from other processes, through a directory.

Handlers run in their own process, so a test cannot share threading objects with them. The
job input names a directory: a handler announces its start by creating a file there and
returns once the test creates ``release``.
"""

import os
import signal
import subprocess
import time
import warnings
from pathlib import Path

from taskrail_core.manifest import (
    ECHO_V1,
    FAIL_V1,
    MANIFEST,
    SUM_V1,
    EchoInput,
    FailInput,
    SumInputV1,
)
from taskrail_worker.registry import HandlerRegistry, TaskContext

registry = HandlerRegistry(MANIFEST)


@registry.register(ECHO_V1)
def wait_for_release(task_input: EchoInput, context: TaskContext) -> object:
    directory = Path(task_input.message)
    # A hidden name first, so that nobody reads the file before it has its content.
    partial = directory / f".{context.job_id}.{context.attempt_no}"
    partial.write_text(str(os.getpid()))
    with (directory / "effects").open("a") as effects:
        effects.write(f"{context.job_id}\n")
    # link() fails if the target exists: the same attempt can never start twice unnoticed.
    os.link(partial, directory / f"started.{context.job_id}.{context.attempt_no}")
    if (directory / "fork-and-crash").exists():
        # A fork without an exec inherits the handler's reporting descriptor.
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", DeprecationWarning)
            descendant = os.fork()
        if descendant == 0:
            signal.pause()
            os._exit(0)
        (directory / "descendant").write_text(str(descendant))
        os._exit(23)
    deadline = time.monotonic() + 60
    while not (directory / "release").exists():
        if time.monotonic() > deadline:
            raise TimeoutError
        time.sleep(0.005)
    return {"attempt_no": context.attempt_no}


@registry.register(FAIL_V1)
def crash(_input: FailInput, _context: TaskContext) -> object:
    os.kill(os.getpid(), signal.SIGSEGV)
    return None


@registry.register(SUM_V1)
def leave_subprocess_behind(_input: SumInputV1, _context: TaskContext) -> object:
    return subprocess.Popen(["/bin/sleep", "60"]).pid
