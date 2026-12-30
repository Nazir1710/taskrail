"""HTTP load, in the closed form (each client waits) and in the open form (a fixed rate)."""

import asyncio
import random
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field

import httpx

type Request = Callable[[httpx.AsyncClient], Awaitable[httpx.Response]]
type Observe = Callable[[httpx.Response, float], None]


@dataclass
class Load:
    seconds: float = 0.0
    latencies: list[float] = field(default_factory=list)
    errors: dict[str, int] = field(default_factory=dict)

    @property
    def per_second(self) -> float:
        return len(self.latencies) / self.seconds

    def fail(self, reason: str) -> None:
        self.errors[reason] = self.errors.get(reason, 0) + 1


def submission(body: dict[str, object]) -> Request:
    return lambda client: client.post("/api/v1/jobs", json=body)


def reading(path: str) -> Request:
    return lambda client: client.get(path)


def client(url: str, key: str) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        base_url=url,
        headers={"Authorization": f"Bearer {key}"},
        limits=httpx.Limits(max_connections=None, max_keepalive_connections=100),
        timeout=30,
        trust_env=False,
    )


async def _send(
    request: Request, http: httpx.AsyncClient, load: Load, observe: Observe | None = None
) -> None:
    started = time.perf_counter()
    sent_at = time.time() if observe is not None else 0.0
    try:
        response = await request(http)
    except httpx.HTTPError as exc:
        load.fail(type(exc).__name__)
        return
    if response.is_success:
        load.latencies.append(time.perf_counter() - started)
        if observe is not None:
            observe(response, sent_at)
    else:
        load.fail(str(response.status_code))


async def closed(
    urls: list[str], key: str, request: Request, *, clients: int, seconds: float
) -> Load:
    """``clients`` senders, each with one request at a time. The first second is discarded."""
    load = Load()
    https = [client(url, key) for url in urls]

    async def send_until(end: float, http: httpx.AsyncClient, target: Load) -> None:
        while time.perf_counter() < end:
            await _send(request, http, target)

    async def everybody(duration: float, target: Load) -> None:
        end = time.perf_counter() + duration
        await asyncio.gather(
            *(send_until(end, https[n % len(https)], target) for n in range(clients))
        )

    try:
        await everybody(1.0, Load())
        started = time.perf_counter()
        await everybody(seconds, load)
        load.seconds = time.perf_counter() - started
    finally:
        await asyncio.gather(*(http.aclose() for http in https))
    return load


async def steady(
    url: str,
    key: str,
    request: Request,
    *,
    rate: float,
    seconds: float,
    observe: Observe | None = None,
) -> Load:
    """Requests at random moments, ``rate`` per second on average, whether or not earlier ones
    were answered. Slow answers therefore do not reduce the load, as they do in ``closed``."""
    load = Load()
    draw = random.Random(1)  # noqa: S311 - the same arrivals in every repetition
    async with client(url, key) as http, asyncio.TaskGroup() as group:
        started = time.perf_counter()
        due = 0.0
        while (due := due + draw.expovariate(rate)) < seconds:
            await asyncio.sleep(max(0, started + due - time.perf_counter()))
            group.create_task(_send(request, http, load, observe))
        load.seconds = time.perf_counter() - started
    return load
