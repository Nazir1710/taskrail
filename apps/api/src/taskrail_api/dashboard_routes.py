"""Routes for the dashboard: totals, the registered tasks and the stream of change hints."""

import asyncio
import json
from collections.abc import AsyncIterator
from contextlib import suppress
from datetime import timedelta
from http import HTTPStatus
from typing import Literal

from fastapi import Request
from fastapi.responses import StreamingResponse
from starlette.types import Receive, Scope, Send

from taskrail_api.access import Authenticator
from taskrail_api.change_feed import ChangeFeed, Subscription
from taskrail_api.dashboard_schemas import (
    OverviewResponse,
    StatisticsResponse,
    TaskList,
    TaskResponse,
)
from taskrail_api.errors import ApiError, ErrorResponse
from taskrail_api.routes import Manifest, Sessions, api_router
from taskrail_core.persistence.engine import STORAGE_UNAVAILABLE_ERRORS
from taskrail_core.persistence.overview import read_overview
from taskrail_core.persistence.statistics import read_statistics

# A stream sends something this often, so that both ends notice a dead connection.
PING_SECONDS = 15.0
# Streams end after this long and are reopened by the browser.
STREAM_SECONDS = 300.0
# How long ``ready`` waits for the first count. An unreachable database must not delay it more.
PRIME_SECONDS = 5.0
# How long a stream can outlive the credential or the session that opened it.
RECHECK_SECONDS = 5.0

# Width and number of the buckets for each window of the statistics.
WINDOWS = {
    "1h": (timedelta(minutes=2), 30),
    "6h": (timedelta(minutes=15), 24),
    "24h": (timedelta(hours=1), 24),
}

dashboard_router = api_router("", "dashboard")


@dashboard_router.get("/overview", responses={503: {"model": ErrorResponse}})
async def get_overview(sessions: Sessions) -> OverviewResponse:
    """Count jobs, workflow runs, workers and schedules in their current states."""
    async with sessions() as session:
        await session.connection(execution_options={"isolation_level": "REPEATABLE READ"})
        overview = await read_overview(session)
    return OverviewResponse.from_overview(overview)


@dashboard_router.get("/statistics", responses={503: {"model": ErrorResponse}})
async def get_statistics(
    sessions: Sessions, window: Literal["1h", "6h", "24h"] = "1h"
) -> StatisticsResponse:
    """Summarize jobs, attempts and runs that finished recently, from the stored history."""
    width, buckets = WINDOWS[window]
    async with sessions() as session:
        await session.connection(execution_options={"isolation_level": "REPEATABLE READ"})
        statistics = await read_statistics(session, bucket_width=width, buckets=buckets)
    return StatisticsResponse.from_statistics(statistics)


@dashboard_router.get("/tasks")
async def list_tasks(manifest: Manifest) -> TaskList:
    """List the task versions that can be submitted."""
    specs = sorted(manifest, key=lambda spec: spec.ref)
    return TaskList(items=[TaskResponse.from_spec(spec) for spec in specs])


@dashboard_router.get(
    "/events/stream",
    response_class=StreamingResponse,
    responses={
        200: {"content": {"text/event-stream": {}}},
        503: {"model": ErrorResponse},
    },
)
async def stream_changes(request: Request) -> StreamingResponse:
    """Server-sent events that say which data changed. They are hints, not a history.

    ``ready`` opens the stream, ``invalidate`` names changed topics (jobs, workflows,
    schedules, workers) and ``ping`` shows that the stream is alive. Read the current state
    from the other endpoints after connecting and after each hint. The stream ends when the
    credential or the session that opened it does.
    """
    feed: ChangeFeed = request.app.state.feed
    subscription = feed.subscribe()
    if subscription is None:
        raise ApiError(
            HTTPStatus.SERVICE_UNAVAILABLE,
            "too_many_streams",
            "too many event streams are open; poll instead",
        )
    return _EventStream(request, feed, subscription)


class _EventStream(StreamingResponse):
    def __init__(self, request: Request, feed: ChangeFeed, subscription: Subscription) -> None:
        super().__init__(
            _events(request, feed, subscription),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
        )
        self._feed = feed
        self._subscription = subscription

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        # Here rather than in the generator, which never runs if the client is already gone.
        try:
            await super().__call__(scope, receive, send)
        finally:
            self._feed.unsubscribe(self._subscription)


async def _events(
    request: Request, feed: ChangeFeed, subscription: Subscription
) -> AsyncIterator[str]:
    # Clients read the state after ``ready``; changes after that read must produce a hint.
    with suppress(TimeoutError):
        async with asyncio.timeout(PRIME_SECONDS):
            await feed.primed()
    authenticator: Authenticator = request.app.state.authenticator
    loop = asyncio.get_running_loop()
    now = loop.time()
    end = now + STREAM_SECONDS
    ping_at, check_at = now + PING_SECONDS, now + RECHECK_SECONDS
    yield "retry: 3000\nevent: ready\ndata: {}\n\n"
    while (now := loop.time()) < end:
        if now >= check_at:
            # Without an answer the stream ends too; a valid client just connects again.
            try:
                if not await authenticator.still_valid(request.scope):
                    break
            except STORAGE_UNAVAILABLE_ERRORS:
                break
            check_at = loop.time() + RECHECK_SECONDS
        topics = await subscription.next(seconds=max(0, min(ping_at, check_at, end) - now))
        if subscription.closed:
            break
        if topics:
            yield f"event: invalidate\ndata: {json.dumps({'topics': sorted(topics)})}\n\n"
        elif loop.time() >= ping_at:
            yield "event: ping\ndata: {}\n\n"
        else:
            continue
        ping_at = loop.time() + PING_SECONDS
