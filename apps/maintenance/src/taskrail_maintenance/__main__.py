"""Entry point: ``taskrail-maintenance``."""

import asyncio
import sys

from taskrail_core.logs import configure_logging
from taskrail_core.persistence.engine import SessionFactory
from taskrail_core.service import run_service
from taskrail_core.telemetry.server import operations_server
from taskrail_maintenance import metrics
from taskrail_maintenance.reaper import run_reaper
from taskrail_maintenance.reconciler import run_reconciler
from taskrail_maintenance.scheduler import run_scheduler
from taskrail_maintenance.settings import MaintenanceSettings
from taskrail_maintenance.snapshot import SnapshotCollector, run_snapshots

SERVICE = "taskrail-maintenance"


def main() -> None:
    settings = MaintenanceSettings()
    configure_logging(SERVICE, level=settings.log_level)

    async def serve(sessions: SessionFactory, stop: asyncio.Event) -> int:
        # The loops are independent. If a bug ends one of them, the process ends too, so that
        # the service manager notices.
        with operations_server(
            settings,
            metrics.REGISTRY,
            healthy=lambda: metrics.is_healthy(settings.longest_interval_seconds),
        ) as port:
            async with asyncio.TaskGroup() as loops:
                loops.create_task(run_reaper(sessions, settings, stop))
                loops.create_task(run_scheduler(sessions, settings, stop))
                loops.create_task(run_reconciler(sessions, settings, stop))
                if port is not None:
                    snapshot = SnapshotCollector()
                    metrics.REGISTRY.register(snapshot)
                    loops.create_task(run_snapshots(sessions, settings, stop, snapshot))
        return 0

    sys.exit(asyncio.run(run_service(settings, serve, application_name=SERVICE)))


if __name__ == "__main__":
    main()
