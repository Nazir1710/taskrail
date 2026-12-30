"""The lease reaper: finds jobs whose worker stopped renewing and recovers them.

It keeps no state of its own, so it can be stopped, restarted or replicated freely.
"""

import asyncio
import logging

from taskrail_core.domain.jobs import JobState
from taskrail_core.persistence.engine import (
    STORAGE_UNAVAILABLE_ERRORS,
    SessionFactory,
    bounded_transaction,
)
from taskrail_core.persistence.recovery import recover_expired_jobs
from taskrail_core.service import wait_until_set
from taskrail_core.telemetry.tracing import mark_failed, traced
from taskrail_maintenance import metrics
from taskrail_maintenance.settings import MaintenanceSettings

logger = logging.getLogger(__name__)

# Longer than the server-side statement timeout, which normally ends a slow scan first.
_TRANSACTION_SECONDS = 20.0

_MESSAGES = {
    JobState.READY: "expired lease recovered",
    JobState.DEAD: "expired lease recovered, attempts exhausted",
    JobState.CANCELLED: "expired lease recovered, job was cancelled",
}


async def run_reaper(
    sessions: SessionFactory, settings: MaintenanceSettings, stop: asyncio.Event
) -> None:
    metrics.note_progress("reaper")
    logger.info("reaper started", extra={"interval_seconds": settings.reaper_interval_seconds})
    while not stop.is_set():
        recovered = 0
        try:
            recovered = await recover_batch(sessions, limit=settings.reaper_batch_size)
            metrics.note_pass("reaper")
        except STORAGE_UNAVAILABLE_ERRORS as exc:
            metrics.note_pass("reaper", failed=True)
            logger.error("recovery failed, will retry", extra={"error_type": type(exc).__name__})
        # A full batch suggests a backlog, for example after an outage: continue at once.
        if recovered < settings.reaper_batch_size:
            await wait_until_set(stop, settings.reaper_interval_seconds)
    logger.info("reaper stopped")


async def recover_batch(sessions: SessionFactory, *, limit: int) -> int:
    async with bounded_transaction(sessions, seconds=_TRANSACTION_SECONDS) as session:
        recovered = await recover_expired_jobs(session, limit=limit)
    for job in recovered:
        metrics.LEASES_RECOVERED.labels(job.state).inc()
        # The worker that is gone cannot report the end of its attempt. This shows it instead.
        with traced(
            "job lease expired",
            {
                "taskrail.job.id": job.job_id,
                "taskrail.job.attempt": job.attempt_no,
                "taskrail.job.state": job.state,
                "taskrail.worker.id": job.worker_id,
            },
            parent=job.trace_parent,
        ) as span:
            mark_failed(span, "lease_expired")
            logger.warning(
                _MESSAGES[job.state],
                extra={
                    "job_id": job.job_id,
                    "state": job.state,
                    "attempt_no": job.attempt_no,
                    "lease_epoch": job.lease_epoch,
                    "worker_id": job.worker_id,
                    "retry_delay_seconds": job.retry_delay_seconds,
                },
            )
    return len(recovered)
