"""The database refuses invalid rows even when application code is bypassed."""

from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from support import add_schedule, cancel, claim, complete, fetch_all, submit
from taskrail_core.domain.jobs import Cancelled, Success
from taskrail_core.persistence.completions import complete_attempt
from taskrail_core.persistence.engine import SessionFactory

CLAIMED = "attempt_count = 1, lease_epoch = 1"
LEASE = "lease_owner = gen_random_uuid(), lease_expires_at = now()"


async def execute(sessions: SessionFactory, sql: str, **params: object) -> None:
    async with sessions.begin() as session:
        await session.execute(text(sql), params)


@pytest.mark.parametrize(
    ("change", "constraint"),
    [
        ("state = 'PAUSED'", "state_known"),
        ("state = 'BLOCKED'", "node_states"),
        ("state = 'SKIPPED', finished_at = now()", "node_states"),
        ("node_id = 'a'", "node_iff_workflow"),
        ("input = NULL", "input_known"),
        ("task_version = 0", "task_version_positive"),
        ("priority = 101", "priority_range"),
        ("attempt_count = -1", "counters_valid"),
        ("attempt_count = 1", "counters_valid"),
        ("state = 'RUNNING', attempt_count = 1, lease_epoch = 1", "lease_iff_running"),
        (
            f"state = 'RUNNING', {CLAIMED}, lease_owner = gen_random_uuid()",
            "lease_iff_running",
        ),
        (LEASE, "lease_iff_running"),
        (f"state = 'RUNNING', {LEASE}", "executed_has_attempt"),
        ("finished_at = now()", "finished_iff_terminal"),
        ("state = 'DEAD', error_code = 'x'", "finished_iff_terminal"),
        ("result = '1'", "result_iff_succeeded"),
        (
            "state = 'SUCCEEDED', attempt_count = 1, lease_epoch = 1, finished_at = now()",
            "result_iff_succeeded",
        ),
        ("error_code = 'x'", "error_iff_dead"),
        ("state = 'DEAD', finished_at = now()", "error_iff_dead"),
        ("cancel_requested_at = now()", "cancellation_consistent"),
        ("state = 'CANCELLED', finished_at = now()", "cancellation_consistent"),
        ("timeout_seconds = 0", "timeout_range"),
        ("timeout_seconds = 'NaN'", "timeout_range"),
        ("retry_max_delay_seconds = 0.5", "retry_delay_range"),
        ("original_job_id = id", "original_is_another_job"),
    ],
)
async def test_invalid_job_rows_are_refused(
    sessions: SessionFactory, change: str, constraint: str
) -> None:
    job_id = await submit(sessions)
    with pytest.raises(IntegrityError, match=f"ck_jobs_{constraint}"):
        await execute(sessions, f"UPDATE jobs SET {change} WHERE id = :id", id=job_id)  # noqa: S608


INSERT_ATTEMPT = """
    INSERT INTO job_attempts (id, job_id, attempt_no, lease_epoch, worker_id, claimed_at,
                              finished_at, outcome, error_code, error_detail)
    VALUES (gen_random_uuid(), :job_id, :attempt_no, :epoch, gen_random_uuid(), now(),
            CASE WHEN :finished THEN now() END, :outcome, :error_code, :error_detail)
"""
OPEN_ATTEMPT: dict[str, object] = {
    "attempt_no": 2,
    "epoch": 2,
    "finished": False,
    "outcome": None,
    "error_code": None,
    "error_detail": None,
}
FAILED_ATTEMPT = OPEN_ATTEMPT | {"finished": True, "outcome": "FAILED", "error_code": "x"}


@pytest.mark.parametrize(
    ("values", "constraint"),
    [
        (OPEN_ATTEMPT, "uq_job_attempts_open"),
        (FAILED_ATTEMPT | {"attempt_no": 1}, "uq_job_attempts_job_id_attempt_no"),
        (FAILED_ATTEMPT | {"epoch": 1}, "uq_job_attempts_job_id_lease_epoch"),
        (FAILED_ATTEMPT | {"attempt_no": 0}, "counters_positive"),
        (FAILED_ATTEMPT | {"outcome": "MAYBE", "error_code": None}, "outcome_known"),
        (FAILED_ATTEMPT | {"finished": False}, "outcome_iff_finished"),
        (FAILED_ATTEMPT | {"error_code": None}, "error_iff_failed"),
        (FAILED_ATTEMPT | {"outcome": "SUCCEEDED"}, "error_iff_failed"),
        (FAILED_ATTEMPT | {"error_detail": "x" * 2001}, "error_detail_bounded"),
        (FAILED_ATTEMPT | {"job_id": uuid4()}, "fk_job_attempts_job_id_jobs"),
    ],
)
async def test_invalid_attempt_rows_are_refused(
    sessions: SessionFactory, values: dict[str, object], constraint: str
) -> None:
    job_id = await submit(sessions)
    await claim(sessions)
    with pytest.raises(IntegrityError, match=constraint):
        await execute(sessions, INSERT_ATTEMPT, **({"job_id": job_id} | values))


async def test_finished_history_is_immutable(sessions: SessionFactory) -> None:
    job_id = await submit(sessions)
    [claimed] = await claim(sessions)
    async with sessions.begin() as session:
        await complete_attempt(session, claimed, Success(None))
    for statement in (
        "UPDATE jobs SET state = 'READY', result = NULL, finished_at = NULL WHERE id = :id",
        "UPDATE jobs SET result = '2' WHERE id = :id",
        "UPDATE job_attempts SET outcome = 'FAILED', error_code = 'x' WHERE job_id = :id",
        "UPDATE execution_events SET event_type = 'x' WHERE entity_id = :id",
    ):
        with pytest.raises(IntegrityError, match="is immutable"):
            await execute(sessions, statement, id=job_id)


async def test_job_with_attempts_cannot_be_deleted(sessions: SessionFactory) -> None:
    job_id = await submit(sessions)
    await claim(sessions)
    with pytest.raises(IntegrityError, match="fk_job_attempts_job_id_jobs"):
        await execute(sessions, "DELETE FROM jobs WHERE id = :id", id=job_id)


async def test_cancellation_is_final(sessions: SessionFactory) -> None:
    job_id = await submit(sessions)
    [claimed] = await claim(sessions)
    await cancel(sessions, job_id)
    for change in ("cancel_requested_at = NULL", "cancel_requested_at = now()"):
        with pytest.raises(IntegrityError, match="cancellation cannot be changed"):
            await execute(sessions, f"UPDATE jobs SET {change}")  # noqa: S608
    # While a request is pending, the database accepts no other end than CANCELLED.
    with pytest.raises(IntegrityError, match="cancellation_consistent"):
        await execute(
            sessions,
            "UPDATE jobs SET state = 'SUCCEEDED', result = '1', finished_at = now(),"
            " lease_owner = NULL, lease_expires_at = NULL",
        )
    await complete(sessions, claimed, Cancelled())
    with pytest.raises(IntegrityError, match="is immutable"):
        await execute(sessions, "UPDATE jobs SET state = 'READY', finished_at = NULL")


async def test_occurrence_exists_once_and_never_changes(sessions: SessionFactory) -> None:
    schedule_id = await add_schedule(sessions)
    insert = (
        "INSERT INTO schedule_occurrences (schedule_id, scheduled_for, job_id)"
        " VALUES (:schedule_id, '2026-01-01T00:00:00Z', :job_id)"
    )
    await execute(sessions, insert, schedule_id=schedule_id, job_id=await submit(sessions))
    with pytest.raises(IntegrityError, match="pk_schedule_occurrences"):
        await execute(sessions, insert, schedule_id=schedule_id, job_id=await submit(sessions))
    with pytest.raises(IntegrityError, match="is immutable"):
        await execute(sessions, "UPDATE schedule_occurrences SET scheduled_for = now()")


@pytest.mark.parametrize(
    ("change", "constraint"),
    [
        ("enabled = false", "due_iff_enabled"),
        ("next_due_at = NULL", "due_iff_enabled"),
        ("misfire_grace_seconds = -1", "misfire_grace_range"),
        ("max_attempts = 0", "max_attempts_range"),
        ("timeout_seconds = 0", "timeout_range"),
    ],
)
async def test_invalid_schedule_rows_are_refused(
    sessions: SessionFactory, change: str, constraint: str
) -> None:
    await add_schedule(sessions)
    with pytest.raises(IntegrityError, match=f"ck_schedules_{constraint}"):
        await execute(sessions, f"UPDATE schedules SET {change}")  # noqa: S608


async def test_ready_job_cannot_go_directly_to_terminal(sessions: SessionFactory) -> None:
    job_id = await submit(sessions)
    with pytest.raises(IntegrityError, match="invalid job state transition"):
        await execute(
            sessions,
            "UPDATE jobs SET state = 'DEAD', error_code = 'failure', finished_at = now()"
            " WHERE id = :id",
            id=job_id,
        )
    assert await fetch_all(sessions, "SELECT state FROM jobs") == [("READY",)]


async def test_running_job_requires_a_matching_open_attempt(sessions: SessionFactory) -> None:
    job_id = await submit(sessions)
    with pytest.raises(IntegrityError, match="open attempt does not match job"):
        await execute(
            sessions,
            f"UPDATE jobs SET state = 'RUNNING', {CLAIMED}, {LEASE} WHERE id = :id",  # noqa: S608
            id=job_id,
        )
    await claim(sessions)
    for statement in (
        "UPDATE job_attempts SET worker_id = gen_random_uuid() WHERE job_id = :id",
        "DELETE FROM job_attempts WHERE job_id = :id",
    ):
        with pytest.raises(IntegrityError, match="open attempt does not match job"):
            await execute(sessions, statement, id=job_id)
    assert await fetch_all(sessions, "SELECT lease_owner FROM jobs") == await fetch_all(
        sessions, "SELECT worker_id FROM job_attempts"
    )


async def test_ready_job_cannot_have_an_open_attempt(sessions: SessionFactory) -> None:
    job_id = await submit(sessions)
    with pytest.raises(IntegrityError, match="open attempt does not match job"):
        await execute(sessions, INSERT_ATTEMPT, job_id=job_id, **OPEN_ATTEMPT)
    assert await fetch_all(sessions, "SELECT id FROM job_attempts") == []
