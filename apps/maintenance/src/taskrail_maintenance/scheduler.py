"""The recurring scheduler: creates the job of every due schedule occurrence.

Like the reaper it keeps no state of its own. A crash before the commit leaves the schedule
due, a crash after it leaves nothing to repeat, and replicas divide the work between them.
"""

import asyncio
import logging

from taskrail_core.persistence.engine import (
    STORAGE_UNAVAILABLE_ERRORS,
    SessionFactory,
    bounded_transaction,
)
from taskrail_core.persistence.schedules import process_due_schedules
from taskrail_core.service import wait_until_set
from taskrail_maintenance import metrics
from taskrail_maintenance.settings import MaintenanceSettings

logger = logging.getLogger(__name__)

_TRANSACTION_SECONDS = 20.0


async def run_scheduler(
    sessions: SessionFactory, settings: MaintenanceSettings, stop: asyncio.Event
) -> None:
    metrics.note_progress("scheduler")
    logger.info(
        "scheduler started", extra={"interval_seconds": settings.scheduler_interval_seconds}
    )
    while not stop.is_set():
        processed = 0
        try:
            processed = await process_batch(sessions, limit=settings.scheduler_batch_size)
            metrics.note_pass("scheduler")
        except STORAGE_UNAVAILABLE_ERRORS as exc:
            metrics.note_pass("scheduler", failed=True)
            logger.error("scheduling failed, will retry", extra={"error_type": type(exc).__name__})
        # A schedule can have several occurrences to catch up on, one per pass.
        if processed == 0:
            await wait_until_set(stop, settings.scheduler_interval_seconds)
    logger.info("scheduler stopped")


async def process_batch(sessions: SessionFactory, *, limit: int) -> int:
    async with bounded_transaction(sessions, seconds=_TRANSACTION_SECONDS) as session:
        processed = await process_due_schedules(session, limit=limit)
    for item in processed:
        context = {"schedule_id": item.schedule_id, "next_due_at": item.next_due_at}
        if item.missed_since is not None:
            metrics.SCHEDULES_BEHIND.inc()
            logger.warning(
                "missed occurrences skipped", extra=context | {"missed_since": item.missed_since}
            )
        if item.job_id is not None:
            metrics.SCHEDULED_JOBS.inc()
            logger.info(
                "scheduled job created",
                extra=context | {"job_id": item.job_id, "scheduled_for": item.scheduled_for},
            )
        if item.next_due_at is None:
            metrics.SCHEDULES_ENDED.inc()
            logger.error("schedule has no next occurrence and was disabled", extra=context)
    return len(processed)
