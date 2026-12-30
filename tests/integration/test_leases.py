"""Lease renewal, fencing, recovery and worker registration as transactions on PostgreSQL."""

import asyncio
from collections.abc import Collection
from dataclasses import replace
from datetime import datetime, timedelta
from typing import cast
from uuid import UUID, uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from support import (
    LEASE,
    assert_database_invariants,
    claim,
    expire_leases,
    fetch_all,
    recover,
    submit,
)
from taskrail_core.domain.errors import StaleAttemptError
from taskrail_core.domain.jobs import ClaimedJob, Completion, Failure, JobState, LeaseKey, Success
from taskrail_core.manifest import ECHO_V1, SUM_V2
from taskrail_core.persistence.completions import complete_attempt
from taskrail_core.persistence.engine import SessionFactory
from taskrail_core.persistence.leases import LeaseRenewal, renew_leases
from taskrail_core.persistence.recovery import _LOCK_EXPIRED, recover_expired_jobs
from taskrail_core.persistence.workers import (
    list_workers,
    record_worker_heartbeat,
    record_worker_shutdown,
    register_worker,
)


async def complete(sessions: SessionFactory, claimed: ClaimedJob, completion: Completion) -> None:
    async with sessions.begin() as session:
        await complete_attempt(session, claimed, completion)


async def renew(
    sessions: SessionFactory, worker_id: UUID, leases: Collection[LeaseKey]
) -> LeaseRenewal:
    async with sessions.begin() as session:
        return await renew_leases(
            session, worker_id=worker_id, leases=leases, lease_duration=LEASE * 2
        )


async def reclaimed(sessions: SessionFactory) -> tuple[ClaimedJob, ClaimedJob]:
    """One job, claimed by a worker that went silent and then by another worker."""
    await submit(sessions)
    [old] = await claim(sessions)
    await expire_leases(sessions)
    await recover(sessions)
    [new] = await claim(sessions)
    return old, new


# --- renewal ------------------------------------------------------------------------------


async def test_renewal_extends_a_current_lease_from_the_database_clock(
    sessions: SessionFactory,
) -> None:
    await submit(sessions)
    [claimed] = await claim(sessions)
    renewal = await renew(sessions, claimed.worker_id, [claimed.lease])
    assert renewal == LeaseRenewal(renewed=frozenset([claimed.lease]), lost=frozenset())
    remaining = "SELECT lease_expires_at - now() BETWEEN :low AND :high FROM jobs"
    assert await fetch_all(sessions, remaining, low=LEASE * 1.8, high=LEASE * 2) == [(True,)]
    # Renewal is not a state change: it leaves no event.
    await assert_database_invariants(sessions)


async def test_expired_lease_is_never_resurrected(sessions: SessionFactory) -> None:
    await submit(sessions)
    [claimed] = await claim(sessions)
    await expire_leases(sessions)
    renewal = await renew(sessions, claimed.worker_id, [claimed.lease])
    assert renewal == LeaseRenewal(renewed=frozenset(), lost=frozenset([claimed.lease]))
    assert await fetch_all(sessions, "SELECT lease_expires_at < now() FROM jobs") == [(True,)]


async def test_stale_heartbeat_cannot_touch_the_new_lease(sessions: SessionFactory) -> None:
    old, new = await reclaimed(sessions)
    before = await fetch_all(sessions, "SELECT * FROM jobs")
    # The old lease, the old worker guessing the new epoch, and the new worker with the old one.
    for worker_id, lease in (
        (old.worker_id, old.lease),
        (old.worker_id, new.lease),
        (new.worker_id, old.lease),
    ):
        assert (await renew(sessions, worker_id, [lease])).lost == {lease}
    assert await fetch_all(sessions, "SELECT * FROM jobs") == before


async def test_locked_job_neither_delays_nor_loses_other_renewals(
    sessions: SessionFactory,
) -> None:
    worker_id = uuid4()
    for _ in range(3):
        await submit(sessions)
    locked, finished, active = await claim(sessions, limit=3, worker_id=worker_id)
    await complete(sessions, finished, Success(None))
    async with sessions.begin() as holder:
        await holder.execute(
            text("SELECT 1 FROM jobs WHERE id = :id FOR UPDATE"), {"id": locked.job_id}
        )
        async with asyncio.timeout(5):
            renewal = await renew(sessions, worker_id, [locked.lease, finished.lease, active.lease])
    assert renewal == LeaseRenewal(
        renewed=frozenset([active.lease]), lost=frozenset([finished.lease])
    )


# --- fencing of completions ---------------------------------------------------------------


async def test_lease_that_expires_during_its_renewal_does_not_affect_the_others(
    sessions: SessionFactory,
) -> None:
    worker_id = uuid4()
    await submit(sessions)
    [healthy] = await claim(sessions, worker_id=worker_id)
    await submit(sessions)
    # This trigger runs before the one that checks the expiry, whose name sorts after it.
    statements = (
        "CREATE FUNCTION test_outlast_lease() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN"
        " IF OLD.lease_expires_at < clock_timestamp() + interval '5 s' THEN PERFORM pg_sleep_until("
        "OLD.lease_expires_at + interval '10 ms'); END IF; RETURN NEW; END $$",
        "CREATE TRIGGER a_test_outlast_lease BEFORE UPDATE OF lease_expires_at ON jobs"
        " FOR EACH ROW WHEN (NEW.lease_expires_at > OLD.lease_expires_at)"
        " EXECUTE FUNCTION test_outlast_lease()",
    )
    async with sessions.begin() as session:
        for statement in statements:
            await session.execute(text(statement))
    try:
        [expiring] = await claim(sessions, worker_id=worker_id, lease=timedelta(seconds=1))
        rows = await fetch_all(sessions, "SELECT id, lease_expires_at FROM jobs")
        expiries = dict(cast(list[tuple[UUID, datetime]], rows))
        async with sessions.begin() as session:
            renewal = await renew_leases(
                session,
                worker_id=worker_id,
                leases=[expiring.lease, healthy.lease],
                lease_duration=LEASE,
            )
    finally:
        async with sessions.begin() as session:
            await session.execute(text("DROP FUNCTION test_outlast_lease() CASCADE"))
    assert renewal == LeaseRenewal(frozenset({healthy.lease}), frozenset({expiring.lease}))
    assert await fetch_all(
        sessions,
        "SELECT lease_expires_at > :previous FROM jobs WHERE id = :id",
        previous=expiries[healthy.job_id],
        id=healthy.job_id,
    ) == [(True,)]
    assert await fetch_all(
        sessions,
        "SELECT lease_expires_at = :previous FROM jobs WHERE id = :id",
        previous=expiries[expiring.job_id],
        id=expiring.job_id,
    ) == [(True,)]
    await assert_database_invariants(sessions)


async def test_renewal_propagates_unrelated_check_violation(sessions: SessionFactory) -> None:
    await submit(sessions)
    [claimed] = await claim(sessions)
    statements = (
        "CREATE FUNCTION test_reject_renewal() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN"
        " RAISE EXCEPTION 'unrelated renewal guard'"
        " USING ERRCODE = 'check_violation', CONSTRAINT = 'test_guard'; END $$",
        "CREATE TRIGGER test_reject_renewal BEFORE UPDATE OF lease_expires_at ON jobs"
        " FOR EACH ROW EXECUTE FUNCTION test_reject_renewal()",
    )
    async with sessions.begin() as session:
        for statement in statements:
            await session.execute(text(statement))
    try:
        async with asyncio.timeout(2):
            with pytest.raises(IntegrityError, match="unrelated renewal guard"):
                await renew(sessions, claimed.worker_id, [claimed.lease])
    finally:
        async with sessions.begin() as session:
            await session.execute(text("DROP FUNCTION test_reject_renewal() CASCADE"))
    await assert_database_invariants(sessions)


@pytest.mark.parametrize("completion", [Success("late"), Failure("x", "late")])
async def test_expired_acknowledgment_is_refused_before_any_reaper_runs(
    sessions: SessionFactory, completion: Completion
) -> None:
    await submit(sessions)
    [claimed] = await claim(sessions)
    await expire_leases(sessions)
    with pytest.raises(StaleAttemptError):
        await complete(sessions, claimed, completion)
    assert await fetch_all(sessions, "SELECT state, result FROM jobs") == [("RUNNING", None)]
    await assert_database_invariants(sessions)


async def test_lease_that_expires_while_waiting_for_the_row_lock_is_refused(
    sessions: SessionFactory,
) -> None:
    await submit(sessions)
    [claimed] = await claim(sessions)
    async with sessions.begin() as holder:
        await holder.execute(text("SELECT 1 FROM jobs FOR UPDATE"))
        blocker = await holder.scalar(text("SELECT pg_backend_pid()"))
        report = asyncio.create_task(complete(sessions, claimed, Success("late")))
        try:
            waiting = (
                "SELECT 1 FROM pg_stat_activity WHERE :blocker = ANY(pg_blocking_pids(pid))"
                " AND query LIKE '%FOR UPDATE%'"
            )
            async with asyncio.timeout(5):
                while not await fetch_all(sessions, waiting, blocker=blocker):
                    await asyncio.sleep(0.005)
            await holder.execute(text("UPDATE jobs SET lease_expires_at = clock_timestamp()"))
            await holder.commit()
            with pytest.raises(StaleAttemptError):
                await report
        finally:
            if not report.done():
                report.cancel()
                await asyncio.gather(report, return_exceptions=True)
    assert await fetch_all(sessions, "SELECT state, result FROM jobs") == [("RUNNING", None)]


@pytest.mark.parametrize("stale", [Success("old"), Failure("x", "old")])
async def test_stale_acknowledgment_cannot_affect_the_newer_attempt(
    sessions: SessionFactory, stale: Completion
) -> None:
    old, new = await reclaimed(sessions)
    assert (new.job_id, new.attempt_no) == (old.job_id, old.attempt_no + 1)
    assert new.lease_epoch > old.lease_epoch
    with pytest.raises(StaleAttemptError):
        await complete(sessions, old, stale)
    await complete(sessions, new, Success("new"))
    with pytest.raises(StaleAttemptError):
        await complete(sessions, old, stale)
    assert await fetch_all(sessions, "SELECT state, result FROM jobs") == [("SUCCEEDED", "new")]
    assert await fetch_all(
        sessions, "SELECT attempt_no, outcome, worker_id FROM job_attempts ORDER BY attempt_no"
    ) == [(1, "EXPIRED", old.worker_id), (2, "SUCCEEDED", new.worker_id)]
    await assert_database_invariants(sessions)


async def test_epoch_fences_a_worker_that_reclaims_its_own_job(sessions: SessionFactory) -> None:
    worker_id = uuid4()
    await submit(sessions)
    [old] = await claim(sessions, worker_id=worker_id)
    await expire_leases(sessions)
    await recover(sessions)
    [new] = await claim(sessions, worker_id=worker_id)
    with pytest.raises(StaleAttemptError):
        await complete(sessions, old, Success("old"))
    await complete(sessions, new, Success("new"))
    assert await fetch_all(sessions, "SELECT result FROM jobs") == [("new",)]


async def test_restarted_worker_cannot_use_its_old_identity(sessions: SessionFactory) -> None:
    await submit(sessions)
    [claimed] = await claim(sessions)
    restarted = replace(claimed, worker_id=uuid4())
    with pytest.raises(StaleAttemptError):
        await complete(sessions, restarted, Success("x"))
    assert (await renew(sessions, restarted.worker_id, [claimed.lease])).lost == {claimed.lease}


# --- recovery -----------------------------------------------------------------------------


async def test_recovery_requeues_only_expired_jobs_and_keeps_history(
    sessions: SessionFactory,
) -> None:
    expired_id = await submit(sessions)
    [expired] = await claim(sessions)
    await expire_leases(sessions)
    await submit(sessions, queue="other")
    [current] = await claim(sessions, queues=["other"])

    [recovered] = await recover(sessions)
    assert (recovered.job_id, recovered.state) == (expired_id, JobState.READY)
    assert await fetch_all(
        sessions,
        "SELECT state, lease_owner, lease_expires_at, attempt_count, available_at <= now()"
        " FROM jobs WHERE id = :id",
        id=expired_id,
    ) == [("READY", None, None, 1, True)]
    assert await fetch_all(
        sessions, "SELECT state FROM jobs WHERE id = :id", id=current.job_id
    ) == [("RUNNING",)]
    [event] = await fetch_all(
        sessions, "SELECT metadata FROM execution_events WHERE event_type = 'job.requeued'"
    )
    assert event == (
        {
            "reason": "lease_expired",
            "attempt_no": 1,
            "lease_epoch": expired.lease_epoch,
            "worker_id": str(expired.worker_id),
            "retry_delay_seconds": 0.0,
        },
    )
    assert await recover(sessions) == []
    await assert_database_invariants(sessions)


async def test_exhausted_attempt_budget_ends_in_dead(sessions: SessionFactory) -> None:
    await submit(sessions)
    for attempt_no in range(1, 6):
        [claimed] = await claim(sessions)
        assert claimed.attempt_no == attempt_no
        await expire_leases(sessions)
        [recovered] = await recover(sessions)
        assert recovered.state is (JobState.READY if attempt_no < 5 else JobState.DEAD)
    assert await claim(sessions) == []
    assert await fetch_all(
        sessions, "SELECT state, error_code, attempt_count, max_attempts FROM jobs"
    ) == [("DEAD", "attempts_exhausted", 5, 5)]
    assert await fetch_all(
        sessions, "SELECT outcome, count(*) FROM job_attempts GROUP BY outcome"
    ) == [("EXPIRED", 5)]
    await assert_database_invariants(sessions)


async def test_recovery_is_bounded_and_does_not_block_waiting_work(
    sessions: SessionFactory,
) -> None:
    for _ in range(3):
        await submit(sessions)
    crashed = await claim(sessions, limit=3)
    waiting = await submit(sessions)
    await expire_leases(sessions)
    assert [len(await recover(sessions, limit=2)) for _ in range(3)] == [2, 1, 0]
    order = [job.job_id for job in await claim(sessions, limit=4)]
    assert order[0] == waiting
    assert set(order[1:]) == {job.job_id for job in crashed}


async def test_recovery_scan_can_use_the_lease_index(sessions: SessionFactory) -> None:
    async with sessions.begin() as session:
        await session.execute(text("SET LOCAL enable_seqscan = off"))
        plan = await session.scalars(text(f"EXPLAIN {_LOCK_EXPIRED.text}"), {"limit": 1})
        assert "ix_jobs_lease_expiry" in "\n".join(plan)


async def test_reaper_uses_the_scan_time_in_an_existing_transaction(
    sessions: SessionFactory,
) -> None:
    job_id = await submit(sessions)
    await claim(sessions)
    async with sessions.begin() as scan:
        await scan.execute(text("SELECT transaction_timestamp()"))
        await fetch_all(
            sessions, "UPDATE jobs SET lease_expires_at = clock_timestamp() RETURNING id"
        )
        [job] = await recover_expired_jobs(scan, limit=1)
        assert job.job_id == job_id
    await assert_database_invariants(sessions)


# --- database guards ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("change", "error"),
    [
        ("lease_expires_at = now() + interval '1 minute'", "expired lease cannot be renewed"),
        ("lease_epoch = lease_epoch + 1", "only a claim can change the lease epoch"),
        ("lease_owner = gen_random_uuid()", "lease cannot change owner"),
        ("max_attempts = 0", "ck_jobs_attempt_budget"),
        (
            "state = 'READY', lease_owner = NULL, lease_expires_at = NULL, max_attempts = 1",
            "ck_jobs_attempt_budget",
        ),
    ],
)
async def test_database_refuses_invalid_lease_changes(
    sessions: SessionFactory, change: str, error: str
) -> None:
    await submit(sessions)
    await claim(sessions)
    await expire_leases(sessions)
    with pytest.raises(IntegrityError, match=error):
        await fetch_all(sessions, f"UPDATE jobs SET {change} RETURNING id")  # noqa: S608


async def test_database_refuses_a_claim_that_reuses_an_epoch(sessions: SessionFactory) -> None:
    await submit(sessions)
    await claim(sessions)
    await expire_leases(sessions)
    await recover(sessions)
    with pytest.raises(IntegrityError, match="must increase the lease epoch"):
        await fetch_all(
            sessions,
            "UPDATE jobs SET state = 'RUNNING',"
            " lease_owner = gen_random_uuid(), lease_expires_at = now() RETURNING id",
        )


async def test_database_refuses_renewal_that_waited_past_expiration(
    sessions: SessionFactory,
) -> None:
    await submit(sessions)
    await claim(sessions)
    async with sessions.begin() as holder, sessions.begin() as writer:
        await holder.execute(text("SELECT id FROM jobs FOR UPDATE"))
        pid = await writer.scalar(text("SELECT pg_backend_pid()"))
        renewal = asyncio.create_task(
            writer.execute(text("UPDATE jobs SET lease_expires_at = now() + interval '1 minute'"))
        )
        try:
            async with asyncio.timeout(5):
                while (
                    await holder.scalar(
                        text("SELECT cardinality(pg_blocking_pids(:pid))"), {"pid": pid}
                    )
                    == 0
                ):
                    await asyncio.sleep(0.005)
            # The contender's statement timestamp precedes this update. It will see the
            # shortened lease only after acquiring the lock.
            await holder.execute(text("UPDATE jobs SET lease_expires_at = clock_timestamp()"))
            await holder.commit()
            with pytest.raises(IntegrityError, match="expired lease cannot be renewed"):
                await renewal
            await writer.rollback()
        finally:
            if not renewal.done():
                renewal.cancel()
                await asyncio.gather(renewal, return_exceptions=True)
    assert await fetch_all(
        sessions, "SELECT state, lease_expires_at <= clock_timestamp() FROM jobs"
    ) == [("RUNNING", True)]


# --- worker registry ----------------------------------------------------------------------


async def test_worker_liveness_follows_heartbeats_and_shutdown(sessions: SessionFactory) -> None:
    worker_id = uuid4()

    async def state() -> tuple[str, int]:
        async with sessions() as session:
            [status] = await list_workers(session, limit=10)
        return status.state, status.active_jobs

    async with sessions.begin() as session:
        await register_worker(
            session,
            worker_id=worker_id,
            label="host-1",
            queues=["default"],
            tasks=[SUM_V2, ECHO_V1],
            slots=2,
            liveness_timeout=LEASE,
        )
    await submit(sessions)
    await claim(sessions, worker_id=worker_id)
    assert await state() == ("ALIVE", 1)

    silence = "UPDATE workers SET last_heartbeat_at = now() - interval '1 hour' RETURNING 1"
    await fetch_all(sessions, silence)
    assert await state() == ("LOST", 1)
    async with sessions.begin() as session:
        await record_worker_heartbeat(session, worker_id)
    assert await state() == ("ALIVE", 1)
    async with sessions.begin() as session:
        await record_worker_shutdown(session, worker_id)
        await record_worker_heartbeat(session, worker_id)
    assert await state() == ("STOPPED", 1)
