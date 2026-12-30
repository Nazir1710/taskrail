"""Limits that protect the service: requests per caller, unproven credentials, waiting jobs.

They are kept in memory, so each API process enforces them on its own. What they remember is
bounded, so callers cannot use up memory by inventing addresses or credentials.
"""

import ipaddress
import math
import time
from collections import OrderedDict

from sqlalchemy.ext.asyncio import AsyncSession

from taskrail_core.domain.errors import QueueFullError
from taskrail_core.persistence.statistics import count_waiting_jobs


class RateLimiter:
    """A token bucket for each key. ``per_second=0`` turns it off."""

    # Beyond this, the bucket that was used longest ago is forgotten.
    _MAX_KEYS = 10_000

    def __init__(self, *, per_second: float, burst: int) -> None:
        self._rate = per_second
        self._burst = float(burst)
        self._buckets: OrderedDict[object, tuple[float, float]] = OrderedDict()

    def acquire(self, key: object) -> int | None:
        """Take one token. Returns ``None``, or the seconds to wait if there was none."""
        if not self._rate:
            return None
        now, tokens = self._level(key)
        allowed = tokens >= 1
        self._buckets.pop(key, None)
        self._buckets[key] = (tokens - 1 if allowed else tokens, now)
        if len(self._buckets) > self._MAX_KEYS:
            self._buckets.popitem(last=False)
        return None if allowed else self._wait(tokens)

    def blocked(self, key: object) -> int | None:
        """Like ``acquire``, but only look."""
        if not self._rate:
            return None
        _, tokens = self._level(key)
        return None if tokens >= 1 else self._wait(tokens)

    def _level(self, key: object) -> tuple[float, float]:
        now = time.monotonic()
        tokens, at = self._buckets.get(key, (self._burst, now))
        return now, min(self._burst, tokens + (now - at) * self._rate)

    def _wait(self, tokens: float) -> int:
        return math.ceil((1 - tokens) / self._rate)


class UnprovenCredentials:
    """Bounds what callers without a valid credential can cost.

    Finding out that a key or a session token is unknown takes a database query. Two limits
    apply before that query: failures of one client address, and queries for unproven
    credentials from all addresses together, which also holds if somebody has many addresses.

    A credential that was valid a short time ago skips both limits. It is still looked up, so a
    revocation takes effect at once, but clients at work are not locked out because somebody
    else guesses, not even from the same address.
    """

    _PROVEN_SECONDS = 600.0
    _MAX_PROVEN = 10_000

    def __init__(self, *, failures_per_minute: int, lookups_per_second: float) -> None:
        self._failures = RateLimiter(
            per_second=failures_per_minute / 60, burst=max(1, failures_per_minute)
        )
        self._lookups = RateLimiter(
            per_second=lookups_per_second, burst=max(1, round(2 * lookups_per_second))
        )
        # Digests, not the credentials themselves.
        self._proven: OrderedDict[str, float] = OrderedDict()

    def admit(self, digest: str, address: str | None) -> int | None:
        """Returns ``None`` if the credential may be looked up, or the seconds to wait."""
        proven_at = self._proven.get(digest)
        if proven_at is not None and time.monotonic() - proven_at < self._PROVEN_SECONDS:
            return None
        retry_after = self._failures.blocked(client_network(address))
        return self._lookups.acquire(None) if retry_after is None else retry_after

    def succeeded(self, digest: str) -> None:
        self._proven.pop(digest, None)
        self._proven[digest] = time.monotonic()
        if len(self._proven) > self._MAX_PROVEN:
            self._proven.popitem(last=False)

    def failed(self, digest: str, address: str | None) -> None:
        self._proven.pop(digest, None)
        self._failures.acquire(client_network(address))


def client_network(address: str | None) -> str | None:
    """What counts as one client: an IPv4 address, or the /64 that IPv6 users usually get."""
    try:
        parsed = ipaddress.ip_address(address or "")
    except ValueError:
        return address
    if isinstance(parsed, ipaddress.IPv4Address):
        return str(parsed)
    if parsed.ipv4_mapped is not None:
        return str(parsed.ipv4_mapped)
    return str(ipaddress.ip_network((parsed.packed, 64), strict=False))


class Admission:
    """Refuses new work while too many jobs are waiting.

    The number is read at most once a second, so the limit is approximate: what is accepted in
    between can go beyond it. Schedules and nodes that a workflow releases are not affected.
    """

    _FRESH_SECONDS = 1.0

    def __init__(self, max_waiting_jobs: int) -> None:
        self._limit = max_waiting_jobs
        self._full = False
        self._checked_at = -math.inf

    async def check(self, session: AsyncSession) -> None:
        """Raise ``QueueFullError`` if nothing more is accepted."""
        if not self._limit:
            return
        now = time.monotonic()
        if now - self._checked_at >= self._FRESH_SECONDS:
            self._full = await count_waiting_jobs(session, limit=self._limit + 1) > self._limit
            self._checked_at = now
        if self._full:
            raise QueueFullError("too many jobs are waiting, try again later")
