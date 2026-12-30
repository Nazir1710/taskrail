"""Gauges that describe the whole deployment, counted in the database.

Every replica reports the same totals. Take the maximum over the replicas, never the sum. The
gauges disappear while the database cannot be read: an unknown backlog is not an empty one.
"""

import asyncio
import logging
from collections.abc import Iterator, Sequence

from prometheus_client.core import GaugeMetricFamily
from prometheus_client.registry import Collector

from taskrail_core.persistence.engine import (
    STORAGE_UNAVAILABLE_ERRORS,
    SessionFactory,
    bounded_transaction,
)
from taskrail_core.persistence.overview import Overview, QueueTotals, read_overview
from taskrail_core.service import wait_until_set
from taskrail_maintenance.metrics import note_pass, note_progress
from taskrail_maintenance.settings import MaintenanceSettings

logger = logging.getLogger(__name__)

_TRANSACTION_SECONDS = 20.0

# Anybody who may submit jobs can invent queue names. Only those that a live worker subscribes
# to become labels; the others share this one, which no queue can have.
OTHER_QUEUES = "(unserved)"


class SnapshotCollector(Collector):
    def __init__(self) -> None:
        self.overview: Overview | None = None

    def collect(self) -> Iterator[GaugeMetricFamily]:
        overview = self.overview
        if overview is None:
            return
        yield _gauge(
            "snapshot_timestamp_seconds",
            "When these totals were counted.",
            overview.generated_at.timestamp(),
        )
        yield _by_label("jobs", "Stored jobs.", "state", overview.jobs)
        yield _by_label("workflow_runs", "Stored runs.", "state", overview.workflow_runs)
        yield _by_label("workers", "Registered worker processes.", "state", overview.workers)
        yield _gauge("worker_slots", "Slots of all live workers.", overview.live_slots)
        yield _gauge(
            "worker_slots_in_use", "Jobs that live workers hold.", overview.live_active_jobs
        )
        yield _gauge(
            "unclaimable_jobs",
            "Due jobs that no live worker can run.",
            overview.unclaimable_jobs,
        )
        yield _gauge("schedules_enabled", "Enabled schedules.", overview.enabled_schedules)
        if overview.next_due_at is not None:
            yield _gauge(
                "schedule_next_due_timestamp_seconds",
                "The earliest next occurrence. In the past if the scheduler is behind.",
                overview.next_due_at.timestamp(),
            )
        yield from self._queues(overview)

    @staticmethod
    def _queues(overview: Overview) -> Iterator[GaugeMetricFamily]:
        jobs = GaugeMetricFamily(
            "taskrail_db_queue_jobs", "Unfinished jobs.", labels=("queue", "status")
        )
        workers = GaugeMetricFamily(
            "taskrail_db_queue_workers", "Live workers of a queue.", labels=("queue",)
        )
        oldest = GaugeMetricFamily(
            "taskrail_db_queue_oldest_due_seconds",
            "How long the oldest due job has waited, 0 if none is due.",
            labels=("queue",),
        )
        groups: dict[str, list[QueueTotals]] = {name: [] for name in overview.queue_workers}
        groups[OTHER_QUEUES] = []
        for queue in overview.queues:
            groups[queue.queue if queue.live_workers else OTHER_QUEUES].append(queue)
        for name, queues in groups.items():
            for status in ("due", "waiting", "running", "blocked"):
                jobs.add_metric((name, status), sum(getattr(queue, status) for queue in queues))
            workers.add_metric((name,), overview.queue_workers.get(name, 0))
            oldest.add_metric((name,), _oldest(overview, queues))
        yield jobs
        yield workers
        yield oldest


async def run_snapshots(
    sessions: SessionFactory,
    settings: MaintenanceSettings,
    stop: asyncio.Event,
    collector: SnapshotCollector,
) -> None:
    note_progress("snapshot")
    while not stop.is_set():
        try:
            async with bounded_transaction(sessions, seconds=_TRANSACTION_SECONDS) as session:
                await session.connection(execution_options={"isolation_level": "REPEATABLE READ"})
                collector.overview = await read_overview(session)
        except STORAGE_UNAVAILABLE_ERRORS as exc:
            collector.overview = None
            note_pass("snapshot", failed=True)
            logger.error("snapshot failed, will retry", extra={"error_type": type(exc).__name__})
        else:
            note_pass("snapshot")
        await wait_until_set(stop, settings.snapshot_interval_seconds)


def _oldest(overview: Overview, queues: Sequence[QueueTotals]) -> float:
    due = [queue.oldest_due_at for queue in queues if queue.oldest_due_at is not None]
    return (overview.generated_at - min(due)).total_seconds() if due else 0.0


def _gauge(name: str, text: str, value: float) -> GaugeMetricFamily:
    return GaugeMetricFamily(f"taskrail_db_{name}", text, value)


def _by_label[Key: str](
    name: str, text: str, label: str, values: dict[Key, int]
) -> GaugeMetricFamily:
    family = GaugeMetricFamily(f"taskrail_db_{name}", text, labels=(label,))
    for key, value in values.items():
        family.add_metric((str(key),), value)
    return family
