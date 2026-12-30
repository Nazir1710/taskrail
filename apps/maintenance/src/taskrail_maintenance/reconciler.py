"""The workflow reconciler: releases nodes whose dependencies succeeded and finishes runs.

Like the other loops it keeps no state of its own. It never runs a task: a released node is an
ordinary job that a worker claims.
"""

import asyncio
import logging
from datetime import timedelta

from psycopg.errors import LockNotAvailable
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, IntegrityError

from taskrail_core.domain.workflows import WorkflowRunState
from taskrail_core.manifest import MANIFEST
from taskrail_core.persistence.engine import (
    STORAGE_UNAVAILABLE_ERRORS,
    SessionFactory,
    bounded_transaction,
)
from taskrail_core.persistence.reconciliation import AdvancedRun, advance_run, lock_next_run
from taskrail_core.service import wait_until_set
from taskrail_core.telemetry.tracing import traced
from taskrail_maintenance import metrics
from taskrail_maintenance.settings import MaintenanceSettings

logger = logging.getLogger(__name__)

_TRANSACTION_SECONDS = 20.0


async def run_reconciler(
    sessions: SessionFactory, settings: MaintenanceSettings, stop: asyncio.Event
) -> None:
    metrics.note_progress("reconciler")
    logger.info(
        "reconciler started", extra={"interval_seconds": settings.reconciler_interval_seconds}
    )
    while not stop.is_set():
        visited = 0
        try:
            visited = await reconcile_batch(sessions, settings)
            metrics.note_pass("reconciler")
        except STORAGE_UNAVAILABLE_ERRORS as exc:
            metrics.note_pass("reconciler", failed=True)
            logger.error(
                "reconciliation failed, will retry", extra={"error_type": type(exc).__name__}
            )
        if visited < settings.reconciler_batch_size:
            await wait_until_set(stop, settings.reconciler_interval_seconds)
    logger.info("reconciler stopped")


async def reconcile_batch(sessions: SessionFactory, settings: MaintenanceSettings) -> int:
    """Visit runs, each in its own transaction, until none is due or the batch is full."""
    for visited in range(settings.reconciler_batch_size):
        if await reconcile_next(sessions, settings) is None:
            return visited
        metrics.note_progress("reconciler")
    return settings.reconciler_batch_size


async def reconcile_next(
    sessions: SessionFactory, settings: MaintenanceSettings
) -> AdvancedRun | None:
    """Visit the run that has waited longest. Returns ``None`` if no run is due."""
    interval = timedelta(seconds=settings.reconciler_interval_seconds)
    async with bounded_transaction(sessions, seconds=_TRANSACTION_SECONDS) as session:
        run_id = await lock_next_run(session, not_within=interval)
        if run_id is None:
            return None
        try:
            async with session.begin_nested():
                # Waiting on a node must not hold up the scan for a full transaction timeout.
                await session.execute(text("SET LOCAL lock_timeout = '1s'"))
                run = await advance_run(
                    session, MANIFEST, run_id, max_input_bytes=settings.max_input_bytes
                )
        except Exception as exc:
            if isinstance(exc, DBAPIError):
                if exc.connection_invalidated:
                    raise
                if isinstance(exc.orig, LockNotAvailable):
                    logger.info(
                        "workflow visit deferred by a lock", extra={"workflow_run_id": run_id}
                    )
                    return AdvancedRun(run_id, WorkflowRunState.RUNNING)
                if not isinstance(exc, IntegrityError):
                    raise
            # A run that cannot be processed keeps its place in the rotation, because the visit
            # is still recorded. Otherwise it would come first every time and block all others.
            metrics.RECONCILE_FAILURES.inc()
            logger.error(
                "workflow run cannot be reconciled",
                extra={"workflow_run_id": run_id, "error_type": type(exc).__name__},
            )
            return AdvancedRun(run_id, WorkflowRunState.RUNNING)
    if run.changed:
        _report(run)
    return run


def _report(run: AdvancedRun) -> None:
    metrics.WORKFLOW_NODES.labels("released").inc(len(run.released))
    metrics.WORKFLOW_NODES.labels("failed").inc(len(run.failed))
    metrics.WORKFLOW_NODES.labels("skipped").inc(len(run.skipped))
    if run.duration_seconds is not None:
        metrics.RUN_DURATION.labels(run.state).observe(run.duration_seconds)
    with traced(
        "workflow advanced",
        {
            "taskrail.workflow_run.id": run.run_id,
            "taskrail.workflow_run.state": run.state,
            "taskrail.workflow_run.released": len(run.released),
        },
        parent=run.trace_parent,
    ):
        logger.info(
            "workflow run advanced",
            extra={
                "workflow_run_id": run.run_id,
                "state": run.state,
                "released": run.released,
                "failed": run.failed,
                "skipped": run.skipped,
            },
        )
