"""Races between reapers, completions and renewals in independent PostgreSQL sessions."""

import asyncio
import random
from collections import Counter
from collections.abc import Sequence
from datetime import timedelta

import pytest
from sqlalchemy import text

from support import (
    LEASE,
    assert_database_invariants,
    claim,
    expire_leases,
    fetch_all,
    recover,
    submit,
    wait_until_blocked,
)
from taskrail_core.domain.errors import StaleAttemptError
from taskrail_core.domain.jobs import ClaimedJob, Failure, Success
from taskrail_core.persistence.completions import complete_attempt
from taskrail_core.persistence.engine import SessionFactory
from taskrail_core.persistence.leases import renew_leases
from taskrail_core.persistence.recovery import RecoveredJob, recover_expired_jobs

SHORT_LEASE = timedelta(milliseconds=500)


async def wait_until_expired(sessions: SessionFactory) -> None:
    async with asyncio.timeout(10):
        while await fetch_all(sessions, "SELECT 1 FROM jobs WHERE lease_expires_at > now()"):
            await asyncio.sleep(0.02)


@pytest.mark.parametrize("reapers", [2, 8])
async def test_competing_reapers_recover_each_attempt_once(
    sessions: SessionFactory, reapers: int
) -> None:
    expected = {await submit(sessions) for _ in range(reapers * 3)}
    await claim(sessions, limit=len(expected))
    await expire_leases(sessions)
    ready, scanned = asyncio.Barrier(reapers), asyncio.Barrier(reapers)

    async def reap() -> Sequence[RecoveredJob]:
        async with sessions.begin() as session:
            await session.execute(text("SELECT 1"))
            await ready.wait()
            recovered = await recover_expired_jobs(session, limit=5)
            await scanned.wait()  # nobody commits before everybody has scanned
            return recovered

    async with asyncio.timeout(15):
        results = await asyncio.gather(*(reap() for _ in range(reapers)))
    ids = [job.job_id for result in results for job in result]
    assert len(ids) == len(set(ids))
    while remaining := await recover(sessions):
        ids += [job.job_id for job in remaining]
    assert Counter(ids) == dict.fromkeys(expected, 1)
    await assert_database_invariants(sessions)


async def test_uncommitted_completion_wins_over_the_reaper(sessions: SessionFactory) -> None:
    await submit(sessions)
    [claimed] = await claim(sessions, lease=SHORT_LEASE)
    async with sessions.begin() as completing:
        await complete_attempt(completing, claimed, Success("in time"))
        await wait_until_expired(sessions)
        assert await recover(sessions) == []
    assert await recover(sessions) == []
    assert await fetch_all(sessions, "SELECT state, result FROM jobs") == [("SUCCEEDED", "in time")]
    await assert_database_invariants(sessions)


async def test_uncommitted_renewal_wins_over_the_reaper(sessions: SessionFactory) -> None:
    await submit(sessions)
    [claimed] = await claim(sessions, lease=SHORT_LEASE)
    async with sessions.begin() as renewing:
        await renew_leases(
            renewing, worker_id=claimed.worker_id, leases=[claimed.lease], lease_duration=LEASE
        )
        await wait_until_expired(sessions)
        assert await recover(sessions) == []
    assert await recover(sessions) == []
    assert await fetch_all(sessions, "SELECT state, attempt_count FROM jobs") == [("RUNNING", 1)]


@pytest.mark.parametrize("completion", [Success("late"), Failure("execution_timeout", "late")])
async def test_completion_waiting_for_a_reaper_is_stale(
    sessions: SessionFactory, completion: Success | Failure
) -> None:
    await submit(sessions)
    [claimed] = await claim(sessions)
    await expire_leases(sessions)

    async def report() -> None:
        async with sessions.begin() as session:
            await complete_attempt(session, claimed, completion)

    async with sessions.begin() as reaping:
        assert len(await recover_expired_jobs(reaping, limit=1, draw=lambda: 0.0)) == 1
        reporting = asyncio.create_task(report())
        await wait_until_blocked(sessions)
    with pytest.raises(StaleAttemptError):
        await reporting
    assert await fetch_all(sessions, "SELECT state, result FROM jobs") == [("READY", None)]
    [successor] = await claim(sessions)
    assert successor.lease_epoch > claimed.lease_epoch
    async with sessions.begin() as session:
        await complete_attempt(session, successor, Success("newer result"))
    with pytest.raises(StaleAttemptError):
        async with sessions.begin() as session:
            await complete_attempt(session, claimed, completion)
    assert await fetch_all(sessions, "SELECT state, result FROM jobs") == [
        ("SUCCEEDED", "newer result")
    ]
    await assert_database_invariants(sessions)


async def test_completions_renewals_and_reapers_racing_at_expiry(sessions: SessionFactory) -> None:
    """Every job gets a completion, a renewal and two reapers around the moment it expires."""
    total = 60
    for _ in range(total):
        await submit(sessions)
    claims = await claim(sessions, limit=total, lease=timedelta(seconds=1))
    accepted: set[object] = set()
    [(remaining,)] = await fetch_all(
        sessions, "SELECT extract(epoch FROM min(lease_expires_at) - now())::float FROM jobs"
    )
    assert isinstance(remaining, float)
    expiry = asyncio.get_running_loop().time() + remaining
    limiter = asyncio.Semaphore(15)

    async def around_expiry() -> None:
        moment = expiry + random.uniform(-0.3, 0.05)  # noqa: S311 - test timing
        await asyncio.sleep(moment - asyncio.get_running_loop().time())

    async def renew(job: ClaimedJob) -> None:
        await around_expiry()
        async with limiter, sessions.begin() as session:
            await renew_leases(
                session,
                worker_id=job.worker_id,
                leases=[job.lease],
                lease_duration=timedelta(milliseconds=50),
            )

    async def report(job: ClaimedJob) -> None:
        await around_expiry()
        try:
            async with limiter, sessions.begin() as session:
                await complete_attempt(session, job, Success("done"))
        except StaleAttemptError:
            return
        accepted.add(job.job_id)

    async def reap() -> list[object]:
        mine: list[object] = []
        while await fetch_all(sessions, "SELECT 1 FROM jobs WHERE state = 'RUNNING' LIMIT 1"):
            mine += [job.job_id for job in await recover(sessions, limit=5)]
        return mine

    async with asyncio.timeout(30):
        reapers = asyncio.gather(reap(), reap())
        await asyncio.gather(*(renew(job) for job in claims), *(report(job) for job in claims))
        recovered = [job_id for mine in await reapers for job_id in mine]
    assert len(recovered) == len(set(recovered)), "an attempt was recovered twice"
    assert accepted.isdisjoint(recovered), "a job was both completed and recovered"
    assert len(accepted) + len(recovered) == total
    assert await fetch_all(sessions, "SELECT count(*) FROM jobs WHERE state = 'SUCCEEDED'") == [
        (len(accepted),)
    ]
    await assert_database_invariants(sessions)
