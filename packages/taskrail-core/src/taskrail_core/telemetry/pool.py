"""Connections of this process to PostgreSQL."""

from collections.abc import Iterator

from prometheus_client.core import GaugeMetricFamily
from prometheus_client.registry import Collector
from sqlalchemy.ext.asyncio import AsyncEngine
from sqlalchemy.pool import QueuePool


class PoolCollector(Collector):
    """Reads the pool when it is scraped. SQLAlchemy does not count callers that wait for a
    connection, so a pool that is in use completely is the sign of a shortage."""

    def __init__(self, engine: AsyncEngine) -> None:
        self._pool = engine.pool

    def collect(self) -> Iterator[GaugeMetricFamily]:
        if not isinstance(self._pool, QueuePool):
            return
        for name, text, value in (
            ("size", "Connections that the pool may open.", self._pool.size()),
            ("in_use", "Connections in use at this moment.", self._pool.checkedout()),
            ("idle", "Open connections that nobody uses.", self._pool.checkedin()),
        ):
            yield GaugeMetricFamily(f"taskrail_db_pool_{name}", text, value)
