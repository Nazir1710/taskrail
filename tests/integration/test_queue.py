"""Submission, claiming and completion against real PostgreSQL."""

from uuid import UUID, uuid4

import pytest
from pydantic import JsonValue
from sqlalchemy import text

from support import assert_database_invariants, claim, complete, fetch_all, submit
from taskrail_core.domain.errors import IdempotencyConflictError, StaleAttemptError
from taskrail_core.domain.jobs import ClaimedJob, Failure, JobState, Success
from taskrail_core.domain.submission import JobSubmission
from taskrail_core.manifest import ECHO_V1, SUM_V1, SUM_V2
from taskrail_core.persistence.claims import lock_candidates
from taskrail_core.persistence.completions import RecordedCompletion, complete_attempt
from taskrail_core.persistence.engine import SessionFactory
from taskrail_core.persistence.submissions import IdempotencyScope, submit_job

REQUEST = JobSubmission(ECHO_V1, "default", {"message": "hi"})


async def set_job(sessions: SessionFactory, job_id: UUID, change: str) -> None:
    async with sessions.begin() as session:
        await session.execute(text(f"UPDATE jobs SET {change} WHERE id = :id"), {"id": job_id})  # noqa: S608


# --- submission ---------------------------------------------------------------------------


async def test_submission_stores_job_and_event_together(sessions: SessionFactory) -> None:
    job_id = await submit(sessions, SUM_V2, {"values": [1, 2.5]})
    assert await fetch_all(
        sessions, "SELECT id, task_name, task_version, state, input, attempt_count FROM jobs"
    ) == [(job_id, "demo.sum", 2, "READY", {"values": [1, 2.5]}, 0)]
    assert await fetch_all(
        sessions, "SELECT entity_sequence, event_type, metadata FROM execution_events"
    ) == [(1, "job.submitted", {"task": "demo.sum@v2", "queue": "default"})]


async def test_rolled_back_submission_leaves_nothing(sessions: SessionFactory) -> None:
    with pytest.raises(RuntimeError, match="crash"):
        async with sessions.begin() as session:
            await submit_job(session, REQUEST, idempotency=IdempotencyScope("local", "k"))
            raise RuntimeError("crash before commit")
    for table in ("jobs", "execution_events", "idempotency_keys"):
        assert await fetch_all(sessions, f"SELECT 1 FROM {table}") == []  # noqa: S608


async def test_same_key_and_request_returns_the_original_job(sessions: SessionFactory) -> None:
    scope = IdempotencyScope("local", "k")
    async with sessions.begin() as session:
        first = await submit_job(session, REQUEST, idempotency=scope)
    async with sessions.begin() as session:
        second = await submit_job(session, REQUEST, idempotency=scope)
    assert (first.replayed, second.replayed) == (False, True)
    assert first.job.id == second.job.id
    assert await fetch_all(sessions, "SELECT count(*) FROM jobs") == [(1,)]


async def test_same_key_with_a_different_request_conflicts(sessions: SessionFactory) -> None:
    scope = IdempotencyScope("local", "k")
    async with sessions.begin() as session:
        await submit_job(session, REQUEST, idempotency=scope)
    other = JobSubmission(ECHO_V1, "default", {"message": "different"})
    with pytest.raises(IdempotencyConflictError):
        async with sessions.begin() as session:
            await submit_job(session, other, idempotency=scope)
    assert await fetch_all(sessions, "SELECT count(*) FROM jobs") == [(1,)]


async def test_keys_are_scoped_to_the_principal(sessions: SessionFactory) -> None:
    async with sessions.begin() as session:
        one = await submit_job(session, REQUEST, idempotency=IdempotencyScope("one", "k"))
        two = await submit_job(session, REQUEST, idempotency=IdempotencyScope("two", "k"))
    assert one.job.id != two.job.id


# --- claiming -----------------------------------------------------------------------------


async def test_claim_records_ownership_attempt_and_event(sessions: SessionFactory) -> None:
    job_id = await submit(sessions)
    worker_id = uuid4()
    [claimed] = await claim(sessions, worker_id=worker_id)
    assert claimed == ClaimedJob(job_id, ECHO_V1, "default", {"message": "hi"}, 1, 1, worker_id, 60)
    assert await fetch_all(
        sessions,
        "SELECT state, attempt_count, lease_epoch, lease_owner,"
        " lease_expires_at - updated_at BETWEEN interval '29 s' AND interval '31 s' FROM jobs",
    ) == [("RUNNING", 1, 1, worker_id, True)]
    assert await fetch_all(
        sessions, "SELECT attempt_no, lease_epoch, worker_id, outcome FROM job_attempts"
    ) == [(1, 1, worker_id, None)]
    await assert_database_invariants(sessions)


async def test_claim_order_is_priority_then_due_time(sessions: SessionFactory) -> None:
    old, new, urgent, low = [await submit(sessions) for _ in range(4)]
    await set_job(sessions, old, "available_at = now() - interval '2 min'")
    await set_job(sessions, new, "available_at = now() - interval '1 min'")
    await set_job(sessions, urgent, "priority = 10")
    await set_job(sessions, low, "priority = -1, available_at = now() - interval '1 day'")
    claims = await claim(sessions, limit=10)
    assert [item.job_id for item in claims] == [urgent, old, new, low]


async def test_only_eligible_jobs_are_claimed(sessions: SessionFactory) -> None:
    future = await submit(sessions)
    await set_job(sessions, future, "available_at = now() + interval '1 hour'")
    await submit(sessions, queue="other")
    await submit(sessions, SUM_V2, {"values": [1]})
    wanted = await submit(sessions, SUM_V1, {"a": 1, "b": 2})
    # This worker knows version 1 of demo.sum only; version 2 must stay untouched.
    claims = await claim(sessions, limit=10, tasks=frozenset({SUM_V1, ECHO_V1}))
    assert [item.job_id for item in claims] == [wanted]
    assert await claim(sessions, limit=10, queues=[]) == []
    assert await claim(sessions, limit=10, tasks=frozenset()) == []


async def test_claim_respects_the_limit(sessions: SessionFactory) -> None:
    for _ in range(3):
        await submit(sessions)
    assert len(await claim(sessions, limit=2)) == 2
    assert len(await claim(sessions, limit=2)) == 1
    assert await claim(sessions, limit=2) == []
    with pytest.raises(ValueError, match="limit"):
        await claim(sessions, limit=0)


async def test_claim_order_spans_all_queues_of_a_worker(sessions: SessionFactory) -> None:
    waiting = {}
    for queue, priority, minutes in [
        ("a", 0, 5),
        ("b", 9, 1),
        ("a", 9, 2),
        ("c", 0, 9),
        ("b", 0, 7),
        ("unserved", 100, 60),
    ]:
        job_id = await submit(sessions, queue=queue)
        waiting[queue, priority] = job_id
        await set_job(
            sessions,
            job_id,
            f"priority = {priority}, available_at = now() - interval '{minutes} min'",
        )
    claims = await claim(sessions, limit=10, queues=["c", "a", "b", "a", "empty"])
    expected = [("a", 9), ("b", 9), ("c", 0), ("b", 0), ("a", 0)]
    assert [item.job_id for item in claims] == [waiting[key] for key in expected]


async def test_claim_keeps_priority_past_a_locked_prefix(sessions: SessionFactory) -> None:
    low = await submit(sessions, queue="default")
    async with sessions.begin() as session:
        await session.execute(
            text("""
                INSERT INTO jobs (id, task_name, task_version, queue, input, priority)
                SELECT gen_random_uuid(), :name, :version, 'urgent', '{}', 10
                FROM generate_series(1, 1001)
            """),
            {"name": ECHO_V1.name, "version": ECHO_V1.version},
        )

    async with sessions.begin() as other_worker:
        locked = await other_worker.scalars(
            text("""
                SELECT id FROM jobs WHERE queue = 'urgent'
                ORDER BY available_at, id LIMIT 1000 FOR UPDATE
            """)
        )
        locked_ids = set(locked)
        assert len(locked_ids) == 1000
        [urgent] = await claim(sessions, limit=1, queues=["default", "urgent"])

    assert urgent.queue == "urgent"
    assert urgent.job_id not in locked_ids
    assert await fetch_all(sessions, "SELECT state FROM jobs WHERE id = :id", id=low) == [
        ("READY",)
    ]


@pytest.mark.parametrize("queues", [["default"], ["default", "second", "empty"]])
async def test_a_claim_does_not_read_the_whole_backlog(
    sessions: SessionFactory, queues: list[str]
) -> None:
    async with sessions.begin() as session:
        await session.execute(
            text("""
                INSERT INTO jobs (id, task_name, task_version, queue, input, priority)
                SELECT gen_random_uuid(), :name, :version,
                       CASE WHEN n % 3 = 0 THEN 'second' ELSE 'default' END, '{}', n % 5
                FROM generate_series(1, 20000) AS n
            """),
            {"name": ECHO_V1.name, "version": ECHO_V1.version},
        )
        # With good statistics the planner knows how long the backlog is and could sort it.
        await session.execute(text("ANALYZE jobs"))
        parameters = {f"queue_{number}": queue for number, queue in enumerate(queues)} | {
            "task_names": [ECHO_V1.name],
            "task_versions": [ECHO_V1.version],
            "limit": 4,
        }
        statement = lock_candidates(len(queues)).text
        plan = await session.scalar(
            text(f"EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) {statement}"), parameters
        )
    root = plan[0]["Plan"]
    assert root["Actual Rows"] == 4
    assert root["Shared Hit Blocks"] + root["Shared Read Blocks"] < 100, plan


# --- completion ---------------------------------------------------------------------------


@pytest.mark.parametrize("result", [{"n": 1}, None, [], False, "text", 1.5, 2**70])
async def test_success_persists_the_result(sessions: SessionFactory, result: JsonValue) -> None:
    await submit(sessions)
    [claimed] = await claim(sessions)
    assert await complete(sessions, claimed, Success(result)) == RecordedCompletion(
        JobState.SUCCEEDED
    )
    assert await fetch_all(
        sessions,
        "SELECT state, result, result IS NULL, lease_owner, lease_expires_at, error_code FROM jobs",
    ) == [("SUCCEEDED", result, False, None, None, None)]
    assert await fetch_all(sessions, "SELECT outcome, error_code FROM job_attempts") == [
        ("SUCCEEDED", None)
    ]
    await assert_database_invariants(sessions)


async def test_failure_persists_a_bounded_error(sessions: SessionFactory) -> None:
    await submit(sessions)
    [claimed] = await claim(sessions)
    await complete(
        sessions, claimed, Failure("task_error", "bad\x00" + "x" * 5000, retryable=False)
    )
    assert await fetch_all(sessions, "SELECT state, result, error_code FROM jobs") == [
        ("DEAD", None, "task_error")
    ]
    assert await fetch_all(
        sessions, "SELECT outcome, error_code, char_length(error_detail) FROM job_attempts"
    ) == [("FAILED", "task_error", 2000)]
    await assert_database_invariants(sessions)


async def test_history_is_a_gapless_ordered_sequence(sessions: SessionFactory) -> None:
    await submit(sessions)
    [claimed] = await claim(sessions)
    await complete(sessions, claimed, Success(1))
    assert await fetch_all(
        sessions,
        "SELECT entity_sequence, event_type FROM execution_events ORDER BY entity_sequence",
    ) == [(1, "job.submitted"), (2, "job.claimed"), (3, "job.succeeded")]


async def test_repeated_completion_after_a_lost_response_is_harmless(
    sessions: SessionFactory,
) -> None:
    await submit(sessions)
    [claimed] = await claim(sessions)
    await complete(sessions, claimed, Success(1))
    assert await complete(sessions, claimed, Success(1)) == RecordedCompletion(
        JobState.SUCCEEDED, replayed=True
    )
    with pytest.raises(StaleAttemptError):
        await complete(sessions, claimed, Failure("x", "contradicts the recorded outcome"))
    assert await fetch_all(sessions, "SELECT state, result FROM jobs") == [("SUCCEEDED", 1)]
    await assert_database_invariants(sessions)


@pytest.mark.parametrize("forged", ["worker", "epoch", "job", "attempt"])
async def test_only_the_current_owner_can_complete(sessions: SessionFactory, forged: str) -> None:
    await submit(sessions)
    [real] = await claim(sessions)
    fake = ClaimedJob(
        uuid4() if forged == "job" else real.job_id,
        real.task,
        real.queue,
        real.input,
        real.attempt_no + (forged == "attempt"),
        real.lease_epoch + (forged == "epoch"),
        uuid4() if forged == "worker" else real.worker_id,
        real.timeout_seconds,
    )
    with pytest.raises(StaleAttemptError):
        await complete(sessions, fake, Success("stolen"))
    assert await fetch_all(sessions, "SELECT state, result FROM jobs") == [("RUNNING", None)]
    assert await complete(sessions, real, Success("mine")) == RecordedCompletion(JobState.SUCCEEDED)


async def test_rolled_back_completion_leaves_the_job_running(sessions: SessionFactory) -> None:
    await submit(sessions)
    [claimed] = await claim(sessions)
    with pytest.raises(RuntimeError, match="crash"):
        async with sessions.begin() as session:
            await complete_attempt(session, claimed, Success(1))
            raise RuntimeError("crash before commit")
    assert await fetch_all(sessions, "SELECT state FROM jobs") == [("RUNNING",)]
    await assert_database_invariants(sessions)
