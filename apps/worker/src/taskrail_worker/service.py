"""Run a worker for a given set of handlers."""

import asyncio
import logging
import os

from taskrail_core.logs import configure_logging
from taskrail_core.persistence.engine import SessionFactory
from taskrail_core.service import run_service
from taskrail_core.telemetry.server import operations_server
from taskrail_worker.metrics import REGISTRY
from taskrail_worker.registry import HandlerRegistry
from taskrail_worker.settings import WorkerSettings
from taskrail_worker.worker import HandlerShutdownError, Worker

logger = logging.getLogger(__name__)

SERVICE = "taskrail-worker"


def run_worker(registry: HandlerRegistry) -> int:
    """Run until SIGINT or SIGTERM. Returns 1 if running jobs had to be abandoned."""
    settings = WorkerSettings()
    configure_logging(SERVICE, level=settings.log_level)

    async def serve(sessions: SessionFactory, stop: asyncio.Event) -> int:
        worker = Worker(sessions, registry, settings)
        try:
            with operations_server(settings, REGISTRY, healthy=worker.is_responsive):
                return 1 if await worker.run(stop) else 0
        except HandlerShutdownError:
            logger.error("handler supervision did not stop, exiting worker")
            logging.shutdown()
            # A blocked process-launch thread would prevent a regular interpreter exit.
            os._exit(1)

    return asyncio.run(run_service(settings, serve, application_name=SERVICE))
