"""A worker whose handlers also record each execution in a file, outside TaskRail's control.

The database shows what TaskRail believes. This file shows what really ran, including attempts
whose worker died before it could report anything.
"""

import os
import sys
import time
from pathlib import Path

from taskrail_core.manifest import ECHO_V1, MANIFEST, SLEEP_V1, EchoInput, SleepInput
from taskrail_worker.registry import HandlerRegistry, TaskContext

EXECUTIONS_VARIABLE = "TASKRAIL_BENCH_EXECUTIONS"

registry = HandlerRegistry(MANIFEST)


def _record(event: str, context: TaskContext) -> None:
    line = f"{time.time():.6f} {event} {context.job_id} {context.attempt_no}\n"
    # One short write in append mode, so lines of concurrent processes do not mix.
    file = os.open(Path(os.environ[EXECUTIONS_VARIABLE]), os.O_WRONLY | os.O_APPEND | os.O_CREAT)
    try:
        os.write(file, line.encode())
    finally:
        os.close(file)


@registry.register(ECHO_V1)
def echo(task_input: EchoInput, context: TaskContext) -> object:
    _record("start", context)
    _record("end", context)
    return {"message": task_input.message}


@registry.register(SLEEP_V1)
def sleep(task_input: SleepInput, context: TaskContext) -> object:
    _record("start", context)
    time.sleep(task_input.seconds)
    _record("end", context)
    return {"slept_seconds": task_input.seconds}


if __name__ == "__main__":
    # Under its importable name, because handler processes look the functions up by module.
    from benchmarks.worker import registry as importable
    from taskrail_worker.service import run_worker

    sys.exit(run_worker(importable))
