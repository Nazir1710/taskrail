"""The dashboards and alerts must ask for metrics that the processes really export."""

import re
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

from prometheus_client import CollectorRegistry
from prometheus_client.registry import Collector
from sqlalchemy.ext.asyncio import create_async_engine

from taskrail_api.metrics import ApiMetrics
from taskrail_core.domain.jobs import JobState
from taskrail_core.domain.workers import WorkerState
from taskrail_core.domain.workflows import WorkflowRunState
from taskrail_core.persistence.overview import Overview
from taskrail_core.telemetry.pool import PoolCollector
from taskrail_maintenance import metrics as maintenance
from taskrail_maintenance.snapshot import SnapshotCollector
from taskrail_worker import metrics as worker

MONITORING = Path(__file__).resolve().parents[2] / "deploy" / "monitoring"
_SUFFIXES = {"counter": ("_total",), "histogram": ("_bucket", "_count", "_sum"), "gauge": ("",)}


def _snapshot() -> SnapshotCollector:
    now = datetime.now(UTC)
    collector = SnapshotCollector()
    collector.overview = Overview(
        generated_at=now,
        jobs=dict.fromkeys(JobState, 0),
        workflow_runs=dict.fromkeys(WorkflowRunState, 0),
        queues=[],
        queue_workers={"default": 1},
        unserved=[],
        unclaimable_jobs=0,
        workers=dict.fromkeys(WorkerState, 0),
        live_slots=0,
        live_active_jobs=0,
        enabled_schedules=1,
        disabled_schedules=0,
        next_due_at=now,
    )
    return collector


def _exported() -> Iterator[str]:
    api = CollectorRegistry()
    ApiMetrics(api, open_streams=lambda: 0)
    pool = PoolCollector(create_async_engine("postgresql+psycopg://nobody@127.0.0.1:1/none"))
    sources: list[Collector] = [api, worker.REGISTRY, maintenance.REGISTRY, _snapshot(), pool]
    for source in sources:
        for family in source.collect():
            for suffix in _SUFFIXES[family.type]:
                yield family.name + suffix


def test_dashboards_and_alerts_use_exported_metrics() -> None:
    exported = set(_exported())
    files = [MONITORING / "alerts.yml", *(MONITORING / "grafana" / "dashboards").glob("*.json")]
    assert len(files) == 7
    for path in files:
        # A label value such as job="taskrail-api" has a hyphen, a metric never does.
        used = set(re.findall(r"\btaskrail_[a-z_]*[a-z]\b", path.read_text()))
        assert used, path.name
        assert used <= exported, path.name
