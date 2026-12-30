import json
from uuid import uuid4

import pytest
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from pydantic import SecretStr
from sqlalchemy import CheckConstraint, create_engine, inspect, text
from sqlalchemy.exc import IntegrityError

from api_support import issue_key
from conftest import alembic_config, downgrade, migrate
from support import (
    add_schedule,
    assert_database_invariants,
    cancel,
    claim,
    complete,
    expire_leases,
    fetch_all,
    process_schedules,
    recover,
    submit,
)
from taskrail_core.domain.jobs import Failure
from taskrail_core.domain.policy import ExecutionPolicy
from taskrail_core.manifest import MANIFEST
from taskrail_core.persistence.engine import SCHEMA_REVISION, create_session_factory
from taskrail_core.persistence.engine import create_engine as create_async_engine
from taskrail_core.persistence.models import Base
from taskrail_core.persistence.submissions import redrive_job
from taskrail_core.settings import DatabaseSettings
from workflow_support import DIAMOND, define, graph, node_states, start

TABLES = {
    "jobs",
    "job_attempts",
    "execution_events",
    "idempotency_keys",
    "workers",
    "schedules",
    "schedule_occurrences",
    "workflow_definitions",
    "workflow_runs",
    "workflow_edges",
    "api_credentials",
    "browser_sessions",
}


def test_upgrade_downgrade_upgrade(empty_database_url: str) -> None:
    engine = create_engine(empty_database_url)
    try:
        migrate(empty_database_url, "head")
        assert set(inspect(engine).get_table_names()) == TABLES | {"alembic_version"}
        downgrade(empty_database_url, "base")
        assert set(inspect(engine).get_table_names()) == {"alembic_version"}
        with engine.connect() as connection:
            leftovers = connection.scalar(
                text("SELECT count(*) FROM pg_proc WHERE proname LIKE 'taskrail%'")
            )
        assert leftovers == 0
        migrate(empty_database_url, "head")
        assert set(inspect(engine).get_table_names()) == TABLES | {"alembic_version"}
    finally:
        engine.dispose()


def test_models_match_the_migrated_schema(database_url: str) -> None:
    engine = create_engine(database_url)
    try:
        with engine.connect() as connection:
            context = MigrationContext.configure(
                connection, opts={"compare_type": True, "compare_server_default": True}
            )
            assert compare_metadata(context, Base.metadata) == []
            # Autogenerate ignores CHECK constraints, so compare their names here; what they
            # enforce is covered in test_constraints.py.
            rows = connection.execute(
                text(
                    "SELECT conrelid::regclass::text, conname FROM pg_constraint"
                    " WHERE contype = 'c' AND connamespace = 'public'::regnamespace"
                )
            )
            migrated = {(table, name) for table, name in rows}
    finally:
        engine.dispose()
    declared = {
        (table.name, str(constraint.name))
        for table in Base.metadata.tables.values()
        for constraint in table.constraints
        if isinstance(constraint, CheckConstraint)
    }
    assert migrated == declared


def test_alembic_check_reports_no_pending_changes(
    database_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("TASKRAIL_DATABASE_URL", database_url)
    command.check(alembic_config())


# Current ORM code cannot write to an older schema, so its rows are written in plain SQL.
INSERT_HISTORY = """
    INSERT INTO jobs (id, task_name, task_version, queue, input) VALUES
        (:ready, 'demo.echo', 1, 'default', '{"message": "hi"}'),
        (:running, 'demo.echo', 1, 'default', '{"message": "hi"}'),
        (:finished, 'demo.echo', 1, 'default', '{"message": "hi"}');
    UPDATE jobs SET state = 'RUNNING', attempt_count = 1, lease_epoch = 1,
        lease_owner = :worker, lease_expires_at = now() - interval '1 hour'
        WHERE id IN (:running, :finished);
    INSERT INTO job_attempts (id, job_id, attempt_no, lease_epoch, worker_id, claimed_at)
        SELECT gen_random_uuid(), id, 1, 1, :worker, now() FROM jobs WHERE state = 'RUNNING';
    UPDATE jobs SET state = 'SUCCEEDED', result = '"done"', lease_owner = NULL,
        lease_expires_at = NULL, finished_at = now() WHERE id = :finished;
    UPDATE job_attempts SET outcome = 'SUCCEEDED', finished_at = now() WHERE job_id = :finished;
    INSERT INTO execution_events (id, entity_type, entity_id, entity_sequence, event_type,
                                  metadata, occurred_at)
        SELECT gen_random_uuid(), 'job', id, 1, 'job.submitted', '{}', now() FROM jobs;
    INSERT INTO execution_events (id, entity_type, entity_id, entity_sequence, event_type,
                                  metadata, occurred_at)
        SELECT gen_random_uuid(), 'job', id, 2, 'job.claimed', '{}', now() FROM jobs
        WHERE attempt_count = 1;
    INSERT INTO execution_events (id, entity_type, entity_id, entity_sequence, event_type,
                                  metadata, occurred_at)
        VALUES (gen_random_uuid(), 'job', :finished, 3, 'job.succeeded', '{}', now())
"""


@pytest.mark.parametrize("revision", ["0001", "0002", "0004", "0006"])
async def test_upgrade_keeps_history_and_makes_old_running_jobs_recoverable(
    empty_database_url: str, revision: str
) -> None:
    migrate(empty_database_url, revision)
    engine = create_async_engine(
        DatabaseSettings(database_url=SecretStr(empty_database_url)),
        application_name="taskrail-migration-test",
    )
    sessions = create_session_factory(engine)
    ids = {name: uuid4() for name in ("ready", "running", "finished", "worker")}
    try:
        async with sessions.begin() as session:
            for statement in INSERT_HISTORY.split(";\n"):
                used = {name: value for name, value in ids.items() if f":{name}" in statement}
                await session.execute(text(statement), used)

        attempts = await fetch_all(sessions, "SELECT * FROM job_attempts ORDER BY id")
        events = await fetch_all(sessions, "SELECT * FROM execution_events ORDER BY id")
        if revision == "0006":
            schedule_id = await add_schedule(sessions, days_overdue=0)
            async with sessions.begin() as session:
                await session.execute(
                    text(
                        "INSERT INTO schedule_occurrences (schedule_id, scheduled_for, job_id)"
                        " SELECT id, next_due_at - interval '1 day', :job FROM schedules"
                    ),
                    {"job": ids["finished"]},
                )
            schedules = await fetch_all(sessions, "SELECT * FROM schedules")
            occurrences = await fetch_all(sessions, "SELECT * FROM schedule_occurrences")

        migrate(empty_database_url, "head")
        if revision == "0006":
            assert await fetch_all(sessions, "SELECT * FROM job_attempts ORDER BY id") == attempts
            assert await fetch_all(sessions, "SELECT * FROM execution_events ORDER BY id") == events
            assert await fetch_all(sessions, "SELECT * FROM schedules") == schedules
            assert await fetch_all(sessions, "SELECT * FROM schedule_occurrences") == occurrences
        assert set(await fetch_all(sessions, "SELECT id, state, max_attempts FROM jobs")) == {
            (ids["ready"], "READY", 5),
            (ids["running"], "RUNNING", 5),
            (ids["finished"], "SUCCEEDED", 5),
        }
        [recovered] = await recover(sessions)
        assert recovered.job_id == ids["running"]
        claims = await claim(sessions, limit=5)
        assert {(job.job_id, job.attempt_no) for job in claims} == {
            (ids["ready"], 1),
            (ids["running"], 2),
        }
        # Existing jobs run under the default policy.
        assert await fetch_all(
            sessions,
            "SELECT DISTINCT timeout_seconds, retry_initial_delay_seconds,"
            " retry_max_delay_seconds, cancel_requested_at, original_job_id FROM jobs",
        ) == [(60, 1, 300, None, None)]
        if revision == "0006":
            [occurrence] = await process_schedules(sessions)
            assert occurrence.schedule_id == schedule_id
            assert await process_schedules(sessions) == []
        await assert_database_invariants(sessions)
    finally:
        await engine.dispose()


async def test_downgrade_refuses_history_it_cannot_represent(empty_database_url: str) -> None:
    migrate(empty_database_url, "head")
    engine = create_async_engine(
        DatabaseSettings(database_url=SecretStr(empty_database_url)),
        application_name="taskrail-migration-test",
    )
    sessions = create_session_factory(engine)
    try:
        await submit(sessions)
        await claim(sessions)
        downgrade(empty_database_url, "0002")
        migrate(empty_database_url, "head")
        await expire_leases(sessions)
        await recover(sessions)
        with pytest.raises(IntegrityError, match="outcome_known"):
            downgrade(empty_database_url, "0002")
        assert await fetch_all(sessions, "SELECT version_num FROM alembic_version") == [
            (SCHEMA_REVISION,)
        ]
        assert len(await claim(sessions)) == 1
    finally:
        await engine.dispose()


@pytest.mark.parametrize("obstacle", ["request", "cancelled", "redriven", "schedule"])
async def test_downgrade_refuses_what_revision_0004_does_not_know(
    empty_database_url: str, obstacle: str
) -> None:
    migrate(empty_database_url, "head")
    engine = create_async_engine(
        DatabaseSettings(database_url=SecretStr(empty_database_url)),
        application_name="taskrail-migration-test",
    )
    sessions = create_session_factory(engine)
    try:
        job_id = await submit(sessions, policy=ExecutionPolicy(timeout_seconds=5))
        downgrade(empty_database_url, "0004")
        migrate(empty_database_url, "head")
        match obstacle:
            case "request":
                await claim(sessions)
                await cancel(sessions, job_id)
            case "cancelled":
                await cancel(sessions, job_id)
            case "redriven":
                [claimed] = await claim(sessions)
                await complete(sessions, claimed, Failure("x", "x", retryable=False))
                async with sessions.begin() as session:
                    await redrive_job(session, MANIFEST, job_id)
            case "schedule":
                await add_schedule(sessions)
        before = await fetch_all(sessions, "SELECT * FROM jobs ORDER BY id")
        with pytest.raises(IntegrityError, match="cancelled jobs, redriven jobs or schedules"):
            downgrade(empty_database_url, "0004")
        assert await fetch_all(sessions, "SELECT * FROM jobs ORDER BY id") == before
        assert await fetch_all(sessions, "SELECT version_num FROM alembic_version") == [
            (SCHEMA_REVISION,)
        ]
    finally:
        await engine.dispose()


def test_upgrade_refuses_existing_running_job_without_attempt(empty_database_url: str) -> None:
    migrate(empty_database_url, "0001")
    engine = create_engine(empty_database_url)
    try:
        with engine.begin() as connection:
            connection.execute(
                text("""
                    INSERT INTO jobs (id, task_name, task_version, queue, input, state,
                                      attempt_count, lease_epoch, lease_owner, lease_expires_at)
                    VALUES (gen_random_uuid(), 'demo.echo', 1, 'default', '{}', 'RUNNING',
                            1, 1, gen_random_uuid(), now())
                """)
            )
        with pytest.raises(IntegrityError, match="existing open attempt does not match job"):
            migrate(empty_database_url, "head")
        with engine.connect() as connection:
            assert connection.scalar(text("SELECT version_num FROM alembic_version")) == "0001"
            assert connection.scalar(text("SELECT state FROM jobs")) == "RUNNING"
    finally:
        engine.dispose()


async def test_downgrade_from_workflows(empty_database_url: str) -> None:
    """Without definitions nothing is lost. With one, the downgrade is refused."""
    migrate(empty_database_url, "head")
    engine = create_async_engine(
        DatabaseSettings(database_url=SecretStr(empty_database_url)),
        application_name="taskrail-migration-test",
    )
    sessions = create_session_factory(engine)
    try:
        await submit(sessions)
        history = await fetch_all(sessions, "SELECT * FROM execution_events")
        downgrade(empty_database_url, "0006")
        assert await fetch_all(
            sessions,
            "SELECT state, workflow.x FROM jobs,"
            " (SELECT to_regclass('workflow_runs') AS x) workflow",
        ) == [("READY", None)]
        migrate(empty_database_url, "head")
        assert await fetch_all(sessions, "SELECT * FROM execution_events") == history
        assert len(await claim(sessions)) == 1

        await start(sessions, graph(DIAMOND))
        with pytest.raises(IntegrityError, match="workflow definitions exist"):
            downgrade(empty_database_url, "0006")
        assert await fetch_all(sessions, "SELECT version_num FROM alembic_version") == [
            (SCHEMA_REVISION,)
        ]
        assert sorted((await node_states(sessions)).values()) == [
            "BLOCKED",
            "BLOCKED",
            "BLOCKED",
            "READY",
        ]
    finally:
        await engine.dispose()


@pytest.mark.parametrize("complete_graph", [True, False])
async def test_upgrade_verifies_existing_workflow_graphs(
    empty_database_url: str, complete_graph: bool
) -> None:
    migrate(empty_database_url, "0007")
    engine = create_async_engine(
        DatabaseSettings(database_url=SecretStr(empty_database_url)),
        application_name="taskrail-migration-test",
    )
    sessions = create_session_factory(engine)
    definition = define(graph({"a": []}))
    try:
        async with sessions.begin() as session:
            await session.execute(
                text(
                    "INSERT INTO workflow_definitions (id, name, version, nodes, content_hash)"
                    " VALUES (gen_random_uuid(), :name, 1, CAST(:nodes AS jsonb), :hash)"
                ),
                {
                    "name": definition.name,
                    "nodes": json.dumps(definition.content()),
                    "hash": definition.content_hash(),
                },
            )
            await session.execute(
                text(
                    "INSERT INTO workflow_runs (id, definition_id, input)"
                    " SELECT gen_random_uuid(), id, '{}' FROM workflow_definitions"
                )
            )
            if complete_graph:
                await session.execute(
                    text(
                        "INSERT INTO jobs"
                        " (id, task_name, task_version, queue, input, workflow_run_id, node_id)"
                        " SELECT gen_random_uuid(), 'demo.echo', 1, 'default', '{}', id, 'a'"
                        " FROM workflow_runs"
                    )
                )
        if complete_graph:
            migrate(empty_database_url, "head")
            assert await fetch_all(sessions, "SELECT graph_materialized FROM workflow_runs") == [
                (True,)
            ]
            assert await node_states(sessions) == {"a": "READY"}
        else:
            with pytest.raises(IntegrityError, match="existing workflow graph is incomplete"):
                migrate(empty_database_url, "head")
            assert await fetch_all(sessions, "SELECT version_num FROM alembic_version") == [
                ("0007",)
            ]
            assert await fetch_all(sessions, "SELECT 1 FROM workflow_runs") == [(1,)]
    finally:
        await engine.dispose()


async def test_access_revision_keeps_jobs_and_is_not_undone_while_credentials_exist(
    empty_database_url: str,
) -> None:
    migrate(empty_database_url, "0008")
    engine = create_async_engine(
        DatabaseSettings(database_url=SecretStr(empty_database_url)),
        application_name="taskrail-migration-test",
    )
    sessions = create_session_factory(engine)
    try:
        async with sessions.begin() as session:
            await session.execute(
                text(
                    "INSERT INTO jobs (id, task_name, task_version, queue, input)"
                    " VALUES (gen_random_uuid(), 'demo.echo', 1, 'default', '{\"message\": \"x\"}')"
                )
            )
        migrate(empty_database_url, "head")
        assert await fetch_all(sessions, "SELECT state, trace_parent FROM jobs") == [
            ("READY", None)
        ]
        assert len(await claim(sessions)) == 1
        downgrade(empty_database_url, "0008")
        migrate(empty_database_url, "head")

        await issue_key(sessions)
        with pytest.raises(IntegrityError, match="API credentials exist"):
            downgrade(empty_database_url, "0008")
        assert await fetch_all(sessions, "SELECT count(*) FROM api_credentials") == [(1,)]
    finally:
        await engine.dispose()


async def test_access_upgrade_preserves_existing_execution_history(empty_database_url: str) -> None:
    migrate(empty_database_url, "head")
    engine = create_async_engine(
        DatabaseSettings(database_url=SecretStr(empty_database_url)),
        application_name="taskrail-migration-test",
    )
    sessions = create_session_factory(engine)
    queries = (
        "SELECT to_jsonb(j) - 'trace_parent' FROM jobs AS j ORDER BY id",
        "SELECT to_jsonb(a) FROM job_attempts AS a ORDER BY job_id, attempt_no",
        "SELECT to_jsonb(e) FROM execution_events AS e ORDER BY id",
        "SELECT to_jsonb(s) FROM schedules AS s ORDER BY id",
        "SELECT to_jsonb(s) FROM schedule_occurrences AS s ORDER BY schedule_id, scheduled_for",
        "SELECT to_jsonb(d) FROM workflow_definitions AS d ORDER BY id",
        "SELECT to_jsonb(r) - 'trace_parent' FROM workflow_runs AS r ORDER BY id",
        "SELECT to_jsonb(e) FROM workflow_edges AS e"
        " ORDER BY workflow_run_id, child_node_id, parent_node_id",
    )
    try:
        dead_id = await submit(sessions)
        [job] = await claim(sessions)
        assert job.job_id == dead_id
        await complete(sessions, job, Failure("test_failure", "example", retryable=False))
        await start(sessions, graph(DIAMOND))
        await add_schedule(sessions, days_overdue=0)
        await process_schedules(sessions)
        await engine.dispose()

        downgrade(empty_database_url, "0008")
        before = [await fetch_all(sessions, query) for query in queries]
        assert all(before)
        assert await fetch_all(sessions, "SELECT state FROM jobs WHERE state = 'DEAD'") == [
            ("DEAD",)
        ]
        await engine.dispose()

        migrate(empty_database_url, "head")
        assert [await fetch_all(sessions, query) for query in queries] == before
        await assert_database_invariants(sessions)
    finally:
        await engine.dispose()
