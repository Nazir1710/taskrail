"""Schedulers and schedule updates in separate sessions."""

import asyncio
from collections.abc import Sequence

import pytest
from sqlalchemy import text

from support import (
    add_schedule,
    assert_database_invariants,
    change_schedule,
    fetch_all,
    process_schedules,
    wait_until_blocked,
)
from taskrail_core.persistence.engine import SessionFactory
from taskrail_core.persistence.schedules import (
    ProcessedSchedule,
    lock_schedule,
    process_due_schedules,
)


async def compete(
    sessions: SessionFactory, schedulers: int, *, limit: int
) -> list[Sequence[ProcessedSchedule]]:
    """Let all schedulers scan before the first of them commits."""
    ready, scanned = asyncio.Barrier(schedulers), asyncio.Barrier(schedulers)

    async def scan() -> Sequence[ProcessedSchedule]:
        async with sessions.begin() as session:
            await session.execute(text("SELECT 1"))
            await ready.wait()
            processed = await process_due_schedules(session, limit=limit)
            await scanned.wait()
            return processed

    async with asyncio.timeout(15):
        return await asyncio.gather(*(scan() for _ in range(schedulers)))


async def test_one_of_many_schedulers_creates_the_job(sessions: SessionFactory) -> None:
    await add_schedule(sessions, days_overdue=0)
    results = await compete(sessions, 8, limit=10)
    assert sorted(len(result) for result in results) == [0] * 7 + [1]
    assert await process_schedules(sessions) == []
    assert await fetch_all(sessions, "SELECT count(*) FROM jobs") == [(1,)]


async def test_schedulers_divide_the_work(sessions: SessionFactory) -> None:
    schedule_ids = {await add_schedule(sessions, days_overdue=0) for _ in range(12)}
    results = await compete(sessions, 4, limit=3)
    processed = [item.schedule_id for result in results for item in result]
    assert len(processed) == len(set(processed))
    processed += [item.schedule_id for item in await process_schedules(sessions)]
    assert sorted(processed) == sorted(schedule_ids)
    await assert_database_invariants(sessions)


async def test_free_running_schedulers_catch_up_without_duplicates(
    sessions: SessionFactory,
) -> None:
    for _ in range(5):
        await add_schedule(sessions, days_overdue=5)

    async def run() -> None:
        # An empty pass can also mean that others hold the locks, so ask the table.
        while await fetch_all(sessions, "SELECT 1 FROM schedules WHERE next_due_at <= now()"):
            await process_schedules(sessions, limit=2)

    async with asyncio.timeout(20):
        await asyncio.gather(*(run() for _ in range(6)))
    assert await fetch_all(
        sessions,
        "SELECT count(*), count(DISTINCT (schedule_id, scheduled_for)),"
        " (SELECT count(*) FROM jobs) FROM schedule_occurrences",
    ) == [(30, 30, 30)]
    await assert_database_invariants(sessions)


async def test_disabling_first_prevents_the_job(sessions: SessionFactory) -> None:
    schedule_id = await add_schedule(sessions, days_overdue=0)
    async with sessions.begin() as blocking:
        # Updates and schedulers contend for the same row lock.
        assert await lock_schedule(blocking, schedule_id) is not None
        disabling = asyncio.create_task(change_schedule(sessions, schedule_id, enabled=False))
        await wait_until_blocked(sessions)
        assert await process_schedules(sessions) == []
    await disabling
    assert await process_schedules(sessions) == []
    assert await fetch_all(sessions, "SELECT 1 FROM jobs") == []


@pytest.mark.parametrize("enabled", [False, True])
async def test_update_waits_for_a_dispatch_and_keeps_its_job(
    sessions: SessionFactory, enabled: bool
) -> None:
    schedule_id = await add_schedule(sessions, days_overdue=0)
    async with sessions.begin() as dispatching:
        [processed] = await process_due_schedules(dispatching, limit=1)
        updating = asyncio.create_task(
            change_schedule(sessions, schedule_id, message="new", enabled=enabled)
        )
        await wait_until_blocked(sessions)
    await updating
    assert await process_schedules(sessions) == []
    assert await fetch_all(sessions, "SELECT state, input->>'message' FROM jobs") == [
        ("READY", "hi")
    ]
    assert await fetch_all(sessions, "SELECT enabled, next_due_at FROM schedules") == [
        (enabled, processed.next_due_at if enabled else None)
    ]
