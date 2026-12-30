"""Rows as TaskRail itself would have written them, inserted in bulk."""

from dataclasses import dataclass

from benchmarks.environment import Connection

# Statistics of an empty table would mislead the planner until autovacuum arrives.
_ANALYZE = "VACUUM ANALYZE jobs, job_attempts, execution_events"


@dataclass(frozen=True, slots=True)
class Work:
    """One kind of job: a demo task with its input as JSON text."""

    task: str
    version: int
    input: str
    max_attempts: int = 5
    retry_delay_seconds: float = 0.1


MINIMAL = Work("demo.echo", 1, '{"message": "hello"}')


def sleeping(seconds: float) -> Work:
    return Work("demo.sleep", 1, f'{{"seconds": {seconds:g}}}')


def waiting_jobs(
    connection: Connection,
    work: Work,
    count: int,
    *,
    priorities: tuple[int, ...] = (0,),
    due_within_seconds: float = 0,
) -> None:
    """READY jobs. Priorities take turns; due times are spread evenly over the given time."""
    with connection.transaction():
        connection.execute(
            """
            WITH new AS (
                INSERT INTO jobs (id, task_name, task_version, queue, input, priority,
                                  max_attempts, retry_initial_delay_seconds,
                                  retry_max_delay_seconds, available_at)
                SELECT gen_random_uuid(), %(task)s, %(version)s, 'default',
                       CAST(%(input)s AS jsonb),
                       (CAST(%(priorities)s AS int[]))[1 + n %% cardinality(%(priorities)s)],
                       %(max_attempts)s, %(delay)s, 2 * %(delay)s,
                       now() + make_interval(secs => %(within)s * (n::float8 / %(count)s))
                FROM generate_series(0, %(count)s - 1) AS n
                RETURNING id, created_at
            )
            INSERT INTO execution_events
                (id, entity_type, entity_id, entity_sequence, event_type, metadata, occurred_at)
            SELECT gen_random_uuid(), 'job', id, 1, 'job.submitted',
                   jsonb_build_object('task', %(task)s || '@' || %(version)s, 'queue', 'default'),
                   created_at
            FROM new
            """,
            {
                "task": work.task,
                "version": work.version,
                "input": work.input,
                "priorities": list(priorities),
                "max_attempts": work.max_attempts,
                "delay": work.retry_delay_seconds,
                "within": due_within_seconds,
                "count": count,
            },
        )
    connection.execute(_ANALYZE)


def finished_jobs(connection: Connection, count: int, *, days: float = 30) -> None:
    """A history of succeeded jobs, spread evenly over the past, with attempts and events."""
    with connection.transaction():
        # The triggers of the schema allow a job to become SUCCEEDED only step by step.
        connection.execute("SET LOCAL session_replication_role = replica")
        connection.execute(
            """
            CREATE TEMPORARY TABLE history ON COMMIT DROP AS
            SELECT gen_random_uuid() AS id, gen_random_uuid() AS worker_id,
                   now() - make_interval(secs => %s * (n::float8 / %s)) AS at
            FROM generate_series(1, %s) AS n
            """,
            [days * 86400, count, count],
        )
        connection.execute(
            """
            INSERT INTO jobs (id, task_name, task_version, queue, input, result, state,
                              attempt_count, lease_epoch, available_at, created_at, updated_at,
                              finished_at)
            SELECT id, 'demo.echo', 1, 'default', '{"message": "hello"}', '{"message": "hello"}',
                   'SUCCEEDED', 1, 1, at, at, at, at
            FROM history
            """
        )
        connection.execute(
            """
            INSERT INTO job_attempts (id, job_id, attempt_no, lease_epoch, worker_id, claimed_at,
                                      finished_at, outcome)
            SELECT gen_random_uuid(), id, 1, 1, worker_id, at, at, 'SUCCEEDED' FROM history
            """
        )
        connection.execute(
            """
            INSERT INTO execution_events
                (id, entity_type, entity_id, entity_sequence, event_type, metadata, occurred_at)
            SELECT gen_random_uuid(), 'job', id, e.sequence, e.type, '{"attempt_no": 1}', at
            FROM history,
                 (VALUES (1, 'job.submitted'), (2, 'job.claimed'), (3, 'job.succeeded'))
                     AS e(sequence, type)
            """
        )
    connection.execute(_ANALYZE)
