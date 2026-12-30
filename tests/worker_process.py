"""A real worker process with the test handlers: python -m worker_process [--die-after-claim]"""

import os
import signal
import sys
import threading
from pathlib import Path
from typing import Never

from process_handlers import registry


def die(*_arguments: object) -> Never:
    os.kill(os.getpid(), signal.SIGKILL)
    raise AssertionError("unreachable")


if __name__ == "__main__":
    from taskrail_core.domain.jobs import Failure, Success
    from taskrail_worker.handler_process import HandlerProcess
    from taskrail_worker.service import run_worker
    from taskrail_worker.worker import Worker

    if "--die-after-claim" in sys.argv:
        # _start is the first thing the worker does once the claim transaction is committed.
        Worker._start = die  # type: ignore[assignment,method-assign]
    if "--stall-launch" in sys.argv:
        marker = Path(sys.argv[-1])

        def stall(self: HandlerProcess) -> Success | Failure | None:
            marker.touch()
            threading.Event().wait()
            return None

        HandlerProcess.run = stall  # type: ignore[method-assign]
    sys.exit(run_worker(registry))
