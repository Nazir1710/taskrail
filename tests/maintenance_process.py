"""Pause a real maintenance process at a transaction boundary for crash tests.

Usage: python -m maintenance_process (reaper|scheduler|reconciler) MARKER (before|after|observe)
"""

import asyncio
import sys
from contextlib import AbstractContextManager
from pathlib import Path
from unittest.mock import patch

from taskrail_core.persistence.reconciliation import AdvancedRun
from taskrail_maintenance import reaper, reconciler, scheduler
from taskrail_maintenance.__main__ import main

# For each loop, a function that runs statements and one that also commits them.
LOOPS = {
    "reaper": (reaper, "recover_expired_jobs", "recover_batch"),
    "scheduler": (scheduler, "process_due_schedules", "process_batch"),
    "reconciler": (reconciler, "advance_run", "reconcile_next"),
}


def pause(loop: str, marker: Path, phase: str) -> AbstractContextManager[object]:
    module, statement_name, transaction_name = LOOPS[loop]
    name = statement_name if phase == "before" else transaction_name
    original = getattr(module, name)

    async def run_and_pause(*args: object, **kwargs: object) -> object:
        result = await original(*args, **kwargs)
        # An active workflow run is visited again and again, mostly without a change.
        worked = result.changed if isinstance(result, AdvancedRun) else bool(result)
        if phase == "observe":
            await asyncio.to_thread(marker.touch)
        elif worked:
            await asyncio.to_thread(marker.touch)
            await asyncio.Event().wait()
        return result

    return patch.object(module, name, run_and_pause)


if __name__ == "__main__":
    with pause(sys.argv[1], Path(sys.argv[2]), sys.argv[3]):
        main()
