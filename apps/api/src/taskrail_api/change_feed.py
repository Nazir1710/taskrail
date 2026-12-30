"""Tells connected dashboards which data changed, so that they read it again.

The messages are hints. They carry no data, can be late or repeated, and say nothing about
order. One poller serves every connection and runs only while somebody listens. Each
connection holds at most one pending set of topics, so a slow reader costs no memory.
"""

import asyncio
import logging

from taskrail_core.persistence.engine import STORAGE_UNAVAILABLE_ERRORS, SessionFactory
from taskrail_core.persistence.overview import read_change_counters

logger = logging.getLogger(__name__)


class Subscription:
    def __init__(self) -> None:
        self._topics: set[str] = set()
        self._wake = asyncio.Event()
        self.closed = False

    def publish(self, topics: set[str]) -> None:
        self._topics |= topics
        self._wake.set()

    def close(self) -> None:
        self.closed = True
        self._wake.set()

    async def next(self, *, seconds: float) -> set[str]:
        """Wait for changes, at most ``seconds``. An empty set means that there were none."""
        try:
            async with asyncio.timeout(seconds):
                await self._wake.wait()
        except TimeoutError:
            return set()
        self._wake.clear()
        topics, self._topics = self._topics, set()
        return topics


class ChangeFeed:
    def __init__(
        self, sessions: SessionFactory, *, poll_seconds: float, max_listeners: int
    ) -> None:
        self._sessions = sessions
        self._poll_seconds = poll_seconds
        self._max_listeners = max_listeners
        self._listeners: set[Subscription] = set()
        self._poller: asyncio.Task[None] | None = None
        self._closing = False
        self._primed = asyncio.Event()

    @property
    def listeners(self) -> int:
        return len(self._listeners)

    def subscribe(self) -> Subscription | None:
        """Return a new subscription, or ``None`` if there is no room for one."""
        if self._closing or len(self._listeners) >= self._max_listeners:
            return None
        subscription = Subscription()
        self._listeners.add(subscription)
        if self._poller is None or self._poller.done():
            self._primed.clear()
            self._poller = asyncio.create_task(self._poll())
        return subscription

    async def primed(self) -> None:
        """Wait until the poller has counted once, so that later changes are noticed."""
        await self._primed.wait()

    def unsubscribe(self, subscription: Subscription) -> None:
        self._listeners.discard(subscription)
        if not self._listeners and self._poller is not None:
            self._poller.cancel()
            self._poller = None

    def close(self) -> None:
        """End every stream, so that they do not hold up a shutdown."""
        self._closing = True
        for subscription in self._listeners:
            subscription.close()

    async def _poll(self) -> None:
        seen: dict[str, int] | None = None
        while True:
            try:
                async with self._sessions() as session:
                    counters = await read_change_counters(session)
            except STORAGE_UNAVAILABLE_ERRORS as exc:
                # The dashboard notices the outage through the readiness check.
                logger.warning("change feed cannot read", extra={"error_type": type(exc).__name__})
            else:
                if seen is not None:
                    changed = {topic for topic, count in counters.items() if count != seen[topic]}
                    if changed:
                        for subscription in self._listeners:
                            subscription.publish(changed)
                seen = counters
            self._primed.set()
            await asyncio.sleep(self._poll_seconds)
