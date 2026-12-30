"""Recurring schedules against real PostgreSQL. All of them are due at midnight UTC."""

from datetime import datetime, timedelta

import pytest
from sqlalchemy import text

from support import (
    add_schedule,
    assert_database_invariants,
    change_schedule,
    claim,
    fetch_all,
    process_schedules,
)
from taskrail_core.domain.policy import ExecutionPolicy
from taskrail_core.persistence.engine import SessionFactory
from taskrail_core.persistence.schedules import (
    _LOCK_DUE,
    process_due_schedules,
)

DAY = timedelta(days=1)


async def midnight(sessions: SessionFactory) -> datetime:
    [(today,)] = await fetch_all(sessions, "SELECT date_trunc('day', now(), 'UTC')")
    assert isinstance(today, datetime)
    return today


async def occurrences(sessions: SessionFactory) -> list[object]:
    rows = await fetch_all(
        sessions,
        "SELECT o.scheduled_for FROM schedule_occurrences o JOIN jobs j ON j.id = o.job_id"
        " ORDER BY 1",
    )
    return [row[0] for row in rows]


async def test_new_schedule_starts_with_its_next_occurrence(sessions: SessionFactory) -> None:
    await add_schedule(sessions)
    today = await midnight(sessions)
    assert await fetch_all(sessions, "SELECT enabled, next_due_at FROM schedules") == [
        (True, today + DAY)
    ]
    assert await process_schedules(sessions) == []


async def test_due_occurrence_creates_its_job_once(sessions: SessionFactory) -> None:
    policy = ExecutionPolicy(priority=3, max_attempts=2, timeout_seconds=9)
    schedule_id = await add_schedule(
        sessions, days_overdue=0, task_input={"message": "nightly"}, policy=policy
    )
    today = await midnight(sessions)
    [processed] = await process_schedules(sessions)
    assert processed.scheduled_for == today
    assert processed.next_due_at == today + DAY
    assert await process_schedules(sessions) == []

    assert await fetch_all(
        sessions, "SELECT schedule_id, scheduled_for, job_id FROM schedule_occurrences"
    ) == [(schedule_id, today, processed.job_id)]
    assert await fetch_all(sessions, "SELECT metadata FROM execution_events") == [
        (
            {
                "task": "demo.echo@v1",
                "queue": "default",
                "schedule_id": str(schedule_id),
                "scheduled_for": today.isoformat(),
            },
        )
    ]
    [claimed] = await claim(sessions)
    assert (claimed.job_id, claimed.input) == (processed.job_id, {"message": "nightly"})
    assert await fetch_all(
        sessions, "SELECT priority, max_attempts, timeout_seconds FROM jobs"
    ) == [(3, 2, 9)]
    await assert_database_invariants(sessions)


async def test_rolled_back_dispatch_leaves_the_schedule_due(sessions: SessionFactory) -> None:
    await add_schedule(sessions, days_overdue=0)
    with pytest.raises(RuntimeError):
        async with sessions.begin() as session:
            assert len(await process_due_schedules(session, limit=1)) == 1
            raise RuntimeError("crash before commit")
    for table in ("jobs", "schedule_occurrences", "execution_events"):
        assert await fetch_all(sessions, f"SELECT 1 FROM {table}") == []  # noqa: S608
    assert len(await process_schedules(sessions)) == 1


async def test_occurrences_within_the_grace_window_are_caught_up(sessions: SessionFactory) -> None:
    await add_schedule(sessions, days_overdue=3)
    today = await midnight(sessions)
    passes = 0
    while await process_schedules(sessions):
        passes += 1
    assert passes == 4
    assert await occurrences(sessions) == [today - n * DAY for n in (3, 2, 1, 0)]


async def test_occurrences_before_the_grace_window_are_skipped(sessions: SessionFactory) -> None:
    # Exactly one midnight lies within the last 24 hours, however long the outage was.
    await add_schedule(sessions, grace_seconds=DAY.total_seconds(), days_overdue=4000)
    today = await midnight(sessions)
    [processed] = await process_schedules(sessions)
    assert processed.missed_since == today - 4000 * DAY
    assert processed.scheduled_for == today
    assert await process_schedules(sessions) == []
    assert await occurrences(sessions) == [today]


async def test_missed_occurrence_without_a_successor_in_the_window_creates_nothing(
    sessions: SessionFactory,
) -> None:
    await add_schedule(sessions, grace_seconds=0, days_overdue=0)
    today = await midnight(sessions)
    [processed] = await process_schedules(sessions)
    assert (processed.job_id, processed.missed_since) == (None, today)
    assert processed.next_due_at == today + DAY
    assert await fetch_all(sessions, "SELECT 1 FROM jobs") == []


async def test_disabling_stops_new_jobs_and_keeps_the_existing_ones(
    sessions: SessionFactory,
) -> None:
    schedule_id = await add_schedule(sessions, days_overdue=1)
    today = await midnight(sessions)
    await process_schedules(sessions)
    await change_schedule(sessions, schedule_id, enabled=False)
    assert await process_schedules(sessions) == []
    assert await fetch_all(sessions, "SELECT state FROM jobs") == [("READY",)]
    # Enabling it again does not make up for the time in between.
    await change_schedule(sessions, schedule_id, enabled=True)
    assert await fetch_all(sessions, "SELECT next_due_at FROM schedules") == [(today + DAY,)]


async def test_update_affects_only_occurrences_without_a_job(sessions: SessionFactory) -> None:
    schedule_id = await add_schedule(sessions, days_overdue=1)
    await process_schedules(sessions)
    await change_schedule(sessions, schedule_id, message="changed")
    await process_schedules(sessions)
    assert await fetch_all(sessions, "SELECT input->>'message' FROM jobs ORDER BY created_at") == [
        ("hi",),
        ("changed",),
    ]


async def test_new_expression_replaces_what_was_due(sessions: SessionFactory) -> None:
    schedule_id = await add_schedule(sessions, days_overdue=0)
    await change_schedule(sessions, schedule_id, cron="0 0 1 1 *")
    assert await process_schedules(sessions) == []
    today = await midnight(sessions)
    assert await fetch_all(sessions, "SELECT next_due_at FROM schedules") == [
        (today.replace(year=today.year + 1, month=1, day=1),)
    ]


async def test_clock_set_back_does_not_repeat_an_occurrence(sessions: SessionFactory) -> None:
    schedule_id = await add_schedule(sessions, days_overdue=0)
    await process_schedules(sessions)
    today = await midnight(sessions)
    await fetch_all(sessions, "UPDATE schedules SET next_due_at = :due RETURNING id", due=today)
    healthy = await add_schedule(sessions, days_overdue=0)
    results = {item.schedule_id: item for item in await process_schedules(sessions)}
    assert results[schedule_id].job_id is None
    assert results[schedule_id].next_due_at == today + DAY
    assert results[healthy].job_id is not None


async def test_unusable_schedule_does_not_block_the_others(sessions: SessionFactory) -> None:
    broken = await add_schedule(sessions, days_overdue=1)
    await fetch_all(sessions, "UPDATE schedules SET cron_expression = 'nonsense' RETURNING id")
    healthy = await add_schedule(sessions, days_overdue=0)
    assert {
        item.schedule_id: item.job_id is None for item in await process_schedules(sessions)
    } == {
        broken: True,
        healthy: False,
    }
    assert await fetch_all(
        sessions, "SELECT enabled, next_due_at FROM schedules WHERE id = :id", id=broken
    ) == [(False, None)]


async def test_due_scan_can_use_its_index(sessions: SessionFactory) -> None:
    async with sessions.begin() as session:
        await session.execute(text("SET LOCAL enable_seqscan = off"))
        plan = await session.scalars(text(f"EXPLAIN {_LOCK_DUE.text}"), {"limit": 1})
        assert "ix_schedules_due" in "\n".join(plan)
