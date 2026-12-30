"""Startup and shutdown shared by the long-running database processes."""

import asyncio
import logging
import signal
from collections.abc import Awaitable, Callable

from taskrail_core.persistence.engine import (
    SCHEMA_REVISION,
    STORAGE_UNAVAILABLE_ERRORS,
    SessionFactory,
    bounded_transaction,
    create_engine,
    create_session_factory,
    read_schema_revision,
)
from taskrail_core.settings import ServiceSettings
from taskrail_core.telemetry.tracing import configure_tracing

logger = logging.getLogger(__name__)

type Serve = Callable[[SessionFactory, asyncio.Event], Awaitable[int]]


async def run_service(settings: ServiceSettings, serve: Serve, *, application_name: str) -> int:
    """Call ``serve`` with a stop event that SIGINT and SIGTERM set. Returns an exit code."""
    stop_tracing = configure_tracing(settings, service=application_name)
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for signum in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(signum, stop.set)

    engine = create_engine(settings, application_name=application_name)
    sessions = create_session_factory(engine)
    try:
        try:
            async with bounded_transaction(sessions, seconds=10) as session:
                revision = await read_schema_revision(session)
        except STORAGE_UNAVAILABLE_ERRORS as exc:
            logger.error("cannot reach the database", extra={"error_type": type(exc).__name__})
            return 1
        if revision != SCHEMA_REVISION:
            logger.error("schema revision is %s, expected %s", revision, SCHEMA_REVISION)
            return 1
        return await serve(sessions, stop)
    finally:
        await engine.dispose()
        stop_tracing()


async def wait_until_set(event: asyncio.Event, timeout: float) -> None:  # noqa: ASYNC109
    try:
        async with asyncio.timeout(timeout):
            await event.wait()
    except TimeoutError:
        pass
