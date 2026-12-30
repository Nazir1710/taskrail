"""Cancellation against claims, completions, retries and recovery in separate sessions."""

import asyncio
import random
from uuid import UUID

import pytest

from support import (
    assert_database_invariants,
    cancel,
    claim,
    claim_in,
    complete,
    expire_leases,
    fetch_all,
    recover,
    submit,
    wait_until_blocked,
)
from taskrail_core.domain.errors import JobStateConflictError, StaleAttemptError
from taskrail_core.domain.jobs import ClaimedJob, Completion, Failure, Success
from taskrail_core.domain.policy import ExecutionPolicy
from taskrail_core.persistence.cancellations import cancel_job
from taskrail_core.persistence.completions import complete_attempt
from taskrail_core.persistence.engine import SessionFactory
from taskrail_core.persistence.recovery import recover_expired_jobs

OUTCOME = """
    SELECT j.state, j.result, a.outcome FROM jobs j JOIN job_attempts a ON a.job_id = j.id
"""


async def test_completion_that_locks_first_beats_the_cancellation(
    sessions: SessionFactory,
) -> None:
    job_id = await submit(sessions)
    [claimed] = await claim(sessions)
    async with sessions.begin() as completing:
        await complete_attempt(completing, claimed, Success("done"))
        cancelling = asyncio.create_task(cancel(sessions, job_id))
        await wait_until_blocked(sessions)
    with pytest.raises(JobStateConflictError):
        await cancelling
    assert await fetch_all(sessions, OUTCOME) == [("SUCCEEDED", "done", "SUCCEEDED")]
    await assert_database_invariants(sessions)


async def test_cancellation_that_locks_first_beats_the_completion(
    sessions: SessionFactory,
) -> None:
    job_id = await submit(sessions)
    [claimed] = await claim(sessions)
    async with sessions.begin() as cancelling:
        await cancel_job(cancelling, job_id)
        reporting = asyncio.create_task(complete(sessions, claimed, Success("done")))
        await wait_until_blocked(sessions)
    await reporting
    assert await fetch_all(sessions, OUTCOME) == [("CANCELLED", None, "SUCCEEDED")]
    await assert_database_invariants(sessions)


async def test_cancellation_and_claim_of_the_same_job(sessions: SessionFactory) -> None:
    first = await submit(sessions)
    async with sessions.begin() as cancelling:
        await cancel_job(cancelling, first)
        assert await claim(sessions) == []
    assert await claim(sessions) == []

    # The other order: the job turns out to be running, so it is not simply cancelled.
    second = await submit(sessions)
    async with sessions.begin() as claiming:
        [claimed] = await claim_in(claiming)
        waiting = asyncio.create_task(cancel(sessions, second))
        await wait_until_blocked(sessions)
    job = await waiting
    assert job is not None
    assert (job.state, job.lease_owner) == ("RUNNING", claimed.worker_id)
    assert job.cancel_requested_at is not None
    await assert_database_invariants(sessions)


async def test_cancellation_and_reaper_on_an_expired_lease(sessions: SessionFactory) -> None:
    first, second = await submit(sessions), await submit(sessions)
    await claim(sessions, limit=2)
    await expire_leases(sessions)
    async with sessions.begin() as cancelling:
        await cancel_job(cancelling, first)
        async with sessions.begin() as reaping:
            # The reaper passes over the locked job and takes the other one.
            [recovered] = await recover_expired_jobs(reaping, limit=5)
            assert recovered.job_id == second
            waiting = asyncio.create_task(cancel(sessions, second))
            await wait_until_blocked(sessions)
    await waiting
    await recover(sessions)
    assert set(await fetch_all(sessions, OUTCOME)) == {("CANCELLED", None, "EXPIRED")}
    await assert_database_invariants(sessions)


async def test_cancellations_completions_and_reapers_racing(sessions: SessionFactory) -> None:
    """Whatever wins, each job ends once, and never as a success after a cancellation."""
    total = 60
    policy = ExecutionPolicy(max_attempts=2)
    ids = [await submit(sessions, policy=policy) for _ in range(total)]
    claims = {job.job_id: job for job in await claim(sessions, limit=total)}
    # A third of the leases is lost, a third fails, a third succeeds.
    await fetch_all(
        sessions,
        "UPDATE jobs SET lease_expires_at = now() WHERE id = ANY(:ids) RETURNING id",
        ids=ids[::3],
    )
    limiter = asyncio.Semaphore(15)
    accepted: set[UUID] = set()
    refused: set[UUID] = set()

    async def report(job: ClaimedJob, completion: Completion) -> None:
        async with limiter:
            await asyncio.sleep(random.uniform(0, 0.05))  # noqa: S311 - test timing
            try:
                await complete(sessions, job, completion)
            except StaleAttemptError:
                return
        accepted.add(job.job_id)

    async def request(job_id: UUID) -> None:
        async with limiter:
            await asyncio.sleep(random.uniform(0, 0.05))  # noqa: S311 - test timing
            try:
                await cancel(sessions, job_id)
            except JobStateConflictError:
                refused.add(job_id)

    async with asyncio.timeout(30):
        await asyncio.gather(
            *(request(job_id) for job_id in ids),
            *(
                report(claims[job_id], Success("done") if n % 3 == 1 else Failure("x", "x"))
                for n, job_id in enumerate(ids)
            ),
            *(recover(sessions, limit=5) for _ in range(8)),
        )
        while await recover(sessions):
            pass
    assert accepted == set(ids) - set(ids[::3])
    states = {row[0]: row[1] for row in await fetch_all(sessions, "SELECT id, state FROM jobs")}
    assert {job_id for job_id, state in states.items() if state == "SUCCEEDED"} == refused
    assert all(states[job_id] == "CANCELLED" for job_id in set(ids) - refused)
    await assert_database_invariants(sessions)
