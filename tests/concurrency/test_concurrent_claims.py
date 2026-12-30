"""Races between independent PostgreSQL sessions and between real worker processes."""

import asyncio
import signal
from collections import Counter
from collections.abc import Sequence
from uuid import UUID, uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from support import (
    ALL_TASKS,
    LEASE,
    assert_database_invariants,
    claim,
    fetch_all,
    service,
    submit,
    wait_for_states,
)
from taskrail_core.domain.errors import IdempotencyConflictError, StaleAttemptError
from taskrail_core.domain.jobs import ClaimedJob, Failure, Success
from taskrail_core.domain.policy import ExecutionPolicy
from taskrail_core.domain.submission import JobSubmission
from taskrail_core.manifest import ECHO_V1, MANIFEST
from taskrail_core.persistence.claims import claim_jobs
from taskrail_core.persistence.completions import complete_attempt
from taskrail_core.persistence.engine import SessionFactory
from taskrail_core.persistence.submissions import IdempotencyScope, redrive_job, submit_job


async def claim_together(
    sessions: SessionFactory, *, claimers: int, limit: int
) -> list[Sequence[ClaimedJob]]:
    """Claim from many sessions that are all connected before any of them starts, and that
    all keep their transaction open until every one of them has its rows."""
    ready = asyncio.Barrier(claimers)
    claimed = asyncio.Barrier(claimers)
    pids: set[int] = set()

    async def one() -> Sequence[ClaimedJob]:
        async with sessions.begin() as session:
            pids.add(await session.scalar(text("SELECT pg_backend_pid()")))
            await ready.wait()
            result = await claim_jobs(
                session,
                worker_id=uuid4(),
                queues=["default"],
                tasks=ALL_TASKS,
                limit=limit,
                lease_duration=LEASE,
            )
            await claimed.wait()
            return result

    async with asyncio.timeout(15):
        results = await asyncio.gather(*(one() for _ in range(claimers)))
    assert len(pids) == claimers, "each claimer must use its own PostgreSQL session"
    return results


@pytest.mark.parametrize("claimers", [2, 8, 16])
async def test_simultaneous_claimers_get_disjoint_jobs(
    sessions: SessionFactory, claimers: int
) -> None:
    expected = {await submit(sessions) for _ in range(claimers * 3)}
    results = await claim_together(sessions, claimers=claimers, limit=3)
    ids = [item.job_id for result in results for item in result]
    # Every transaction was open at once, so these are truly overlapping claims.
    assert len(ids) == len(set(ids))
    assert set(ids) <= expected
    await assert_database_invariants(sessions)


async def test_one_job_has_exactly_one_winner(sessions: SessionFactory) -> None:
    for _ in range(20):
        job_id = await submit(sessions)
        results = await claim_together(sessions, claimers=8, limit=1)
        assert [item.job_id for result in results for item in result] == [job_id]
    assert await fetch_all(sessions, "SELECT max(attempt_count) FROM jobs") == [(1,)]
    await assert_database_invariants(sessions)


async def test_locked_jobs_are_skipped_without_waiting(sessions: SessionFactory) -> None:
    first, second = await submit(sessions), await submit(sessions)
    async with sessions() as holder:
        held = await claim_jobs(
            holder,
            worker_id=uuid4(),
            queues=["default"],
            tasks=ALL_TASKS,
            limit=1,
            lease_duration=LEASE,
        )
        assert [item.job_id for item in held] == [first]
        async with sessions.begin() as other:
            # Any wait on the held row would hit this timeout and fail the test.
            await other.execute(text("SET LOCAL lock_timeout = '100ms'"))
            result = await claim_jobs(
                other,
                worker_id=uuid4(),
                queues=["default"],
                tasks=ALL_TASKS,
                limit=10,
                lease_duration=LEASE,
            )
        assert [item.job_id for item in result] == [second]
        await holder.rollback()  # the first claimer "crashes" before commit
    [recovered] = await claim(sessions, limit=10)
    assert recovered.job_id == first
    assert recovered.attempt_no == 1, "an uncommitted claim must not consume an attempt"
    await assert_database_invariants(sessions)


async def test_killed_backend_releases_its_uncommitted_claim(
    engine: AsyncEngine, sessions: SessionFactory
) -> None:
    job_id = await submit(sessions)
    connection = await engine.connect()
    try:
        pid = await connection.scalar(text("SELECT pg_backend_pid()"))
        await connection.execute(text("SELECT id FROM jobs FOR UPDATE"))
        assert await claim(sessions) == []
        await fetch_all(sessions, "SELECT pg_terminate_backend(:pid, 5000)", pid=pid)
        [claimed] = await claim(sessions)
        assert claimed.job_id == job_id
    finally:
        await connection.invalidate()
        await connection.close()


async def test_claimers_drain_a_queue_exactly_once(sessions: SessionFactory) -> None:
    expected = {await submit(sessions) for _ in range(200)}
    start = asyncio.Barrier(10)

    async def drain() -> list[UUID]:
        mine: list[UUID] = []
        await start.wait()
        while batch := await claim(sessions, limit=4):
            mine += [item.job_id for item in batch]
        return mine

    async with asyncio.timeout(30):
        results = await asyncio.gather(*(drain() for _ in range(10)))
    counts = Counter(job_id for result in results for job_id in result)
    # A claimer may see an empty queue while others hold the last rows, so it can stop
    # early, but nothing may be claimed twice and nothing may be lost.
    assert set(counts) == expected
    assert set(counts.values()) == {1}
    await assert_database_invariants(sessions)


async def test_concurrent_reports_for_one_attempt_record_one_outcome(
    sessions: SessionFactory,
) -> None:
    await submit(sessions)
    [claimed] = await claim(sessions)
    start = asyncio.Barrier(8)

    async def report(number: int) -> str:
        completion = Success(number) if number % 2 else Failure("x", "x")
        await start.wait()
        try:
            async with sessions.begin() as session:
                recorded = await complete_attempt(session, claimed, completion)
                return "replayed" if recorded.replayed else "recorded"
        except StaleAttemptError:
            return "STALE"

    outcomes = Counter(await asyncio.gather(*(report(number) for number in range(8))))
    assert outcomes == {
        "recorded": 1,
        "replayed": 3,
        "STALE": 4,
    }
    await assert_database_invariants(sessions)


async def test_concurrent_submissions_with_one_key_create_one_job(
    sessions: SessionFactory,
) -> None:
    start = asyncio.Barrier(12)
    scope = IdempotencyScope("local", "same-key")

    async def send(message: str) -> UUID | None:
        submission = JobSubmission(ECHO_V1, "default", {"message": message})
        async with sessions() as session, session.begin():
            await session.execute(text("SELECT 1"))
            await start.wait()
            try:
                return (await submit_job(session, submission, idempotency=scope)).job.id
            except IdempotencyConflictError:
                return None

    async with asyncio.timeout(15):
        ids = await asyncio.gather(*(send("a" if n < 6 else "b") for n in range(12)))
    # Whichever request won, its six twins agree on one job and the other six conflict.
    assert Counter(ids).most_common() in ([(ids[0], 6), (None, 6)], [(None, 6), (ids[-1], 6)])
    assert await fetch_all(sessions, "SELECT count(*) FROM jobs") == [(1,)]
    await assert_database_invariants(sessions)


async def test_concurrent_redrives_with_one_key_create_one_successor(
    sessions: SessionFactory,
) -> None:
    job_id = await submit(sessions, policy=ExecutionPolicy(max_attempts=2))
    [original_claim] = await claim(sessions)
    async with sessions.begin() as session:
        await complete_attempt(session, original_claim, Failure("permanent", "", retryable=False))
    scope = IdempotencyScope("local", "redrive")

    async def redo() -> tuple[UUID, bool]:
        async with sessions.begin() as session:
            redriven = await redrive_job(session, MANIFEST, job_id, idempotency=scope)
            assert redriven is not None
            return redriven.job.id, redriven.replayed

    async with sessions.begin() as holder:
        blocker = await holder.scalar(text("SELECT pg_backend_pid()"))
        first = await redrive_job(holder, MANIFEST, job_id, idempotency=scope)
        assert first is not None
        assert not first.replayed
        contender = asyncio.create_task(redo())
        try:
            async with asyncio.timeout(5):
                while not await fetch_all(
                    sessions,
                    "SELECT 1 FROM pg_stat_activity WHERE :pid = ANY(pg_blocking_pids(pid))",
                    pid=blocker,
                ):
                    await asyncio.sleep(0.005)
            await holder.commit()
            assert await contender == (first.job.id, True)
        finally:
            if not contender.done():
                contender.cancel()
                await asyncio.gather(contender, return_exceptions=True)
    assert await fetch_all(
        sessions,
        "SELECT id, original_job_id, state, attempt_count, max_attempts FROM jobs"
        " ORDER BY original_job_id NULLS FIRST",
    ) == [(job_id, None, "DEAD", 1, 2), (first.job.id, job_id, "READY", 0, 2)]
    await assert_database_invariants(sessions)


async def test_worker_processes_share_a_queue_without_duplicates(
    sessions: SessionFactory, database_url: str
) -> None:
    total = 120
    for number in range(total):
        await submit(sessions, task_input={"message": str(number)})
    async with (
        service("taskrail_worker", database_url) as first,
        service("taskrail_worker", database_url) as second,
        service("taskrail_worker", database_url) as third,
    ):
        await wait_for_states(sessions, {"SUCCEEDED": total})
        workers = (first, second, third)
        for worker in workers:
            worker.send_signal(signal.SIGTERM)
        assert [(await worker.finish())[0] for worker in workers] == [0, 0, 0]
    rows = await fetch_all(
        sessions,
        "SELECT count(*), count(DISTINCT job_id), min(outcome), max(outcome) FROM job_attempts",
    )
    assert rows == [(total, total, "SUCCEEDED", "SUCCEEDED")]
    wrong_results = "SELECT 1 FROM jobs WHERE result->>'message' <> input->>'message'"
    assert await fetch_all(sessions, wrong_results) == []
    await assert_database_invariants(sessions)


async def test_concurrent_claims_take_the_highest_priorities(sessions: SessionFactory) -> None:
    low = {await submit(sessions, policy=ExecutionPolicy(priority=-1)) for _ in range(12)}
    high = {await submit(sessions, policy=ExecutionPolicy(priority=1)) for _ in range(12)}
    batches = await claim_together(sessions, claimers=4, limit=3)
    assert sorted(job.job_id for batch in batches for job in batch) == sorted(high)
    assert {job.job_id for job in await claim(sessions, limit=20)} == low
