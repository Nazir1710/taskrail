"""Add execution policies, cancellation, redrive lineage and recurring schedules.

Stop every worker before upgrading. Existing jobs get the default policy, which includes a
60 second execution timeout and retries of failed attempts.
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None

TIMESTAMP = sa.DateTime(timezone=True)

# Literal copies: an applied migration must not change when a constant in the code does.
TIMEOUT_RANGE = "timeout_seconds BETWEEN 1 AND 86400"
RETRY_DELAY_RANGE = (
    "retry_initial_delay_seconds BETWEEN 0 AND retry_max_delay_seconds"
    " AND retry_max_delay_seconds <= 86400"
)


def upgrade() -> None:
    op.add_column("jobs", _seconds("timeout_seconds", default="60"))
    op.add_column("jobs", _seconds("retry_initial_delay_seconds", default="1"))
    op.add_column("jobs", _seconds("retry_max_delay_seconds", default="300"))
    op.add_column("jobs", sa.Column("cancel_requested_at", TIMESTAMP, nullable=True))
    op.add_column("jobs", sa.Column("original_job_id", sa.Uuid(), nullable=True))
    op.create_foreign_key(
        op.f("fk_jobs_original_job_id_jobs"),
        "jobs",
        "jobs",
        ["original_job_id"],
        ["id"],
        ondelete="RESTRICT",
    )
    op.create_index(
        "ix_jobs_original_job_id",
        "jobs",
        ["original_job_id"],
        postgresql_where=sa.text("original_job_id IS NOT NULL"),
    )
    _replace_check(
        "jobs", "state_known", "state IN ('READY', 'RUNNING', 'SUCCEEDED', 'DEAD', 'CANCELLED')"
    )
    _replace_check(
        "jobs",
        "finished_iff_terminal",
        "(state IN ('SUCCEEDED', 'DEAD', 'CANCELLED')) = (finished_at IS NOT NULL)",
    )
    op.create_check_constraint(op.f("ck_jobs_timeout_range"), "jobs", TIMEOUT_RANGE)
    op.create_check_constraint(op.f("ck_jobs_retry_delay_range"), "jobs", RETRY_DELAY_RANGE)
    op.create_check_constraint(
        op.f("ck_jobs_cancellation_consistent"),
        "jobs",
        "CASE WHEN cancel_requested_at IS NULL THEN state <> 'CANCELLED'"
        " ELSE state IN ('RUNNING', 'CANCELLED') END",
    )
    op.create_check_constraint(
        op.f("ck_jobs_original_is_another_job"), "jobs", "original_job_id <> id"
    )
    _replace_check(
        "job_attempts",
        "outcome_known",
        "outcome IN ('SUCCEEDED', 'FAILED', 'EXPIRED', 'CANCELLED')",
    )

    _replace_transition_function(
        after_ready="('RUNNING', 'CANCELLED')",
        after_running="('READY', 'SUCCEEDED', 'DEAD', 'CANCELLED')",
    )
    _replace_terminal_trigger("('SUCCEEDED', 'DEAD', 'CANCELLED')")
    op.execute("""
        CREATE FUNCTION taskrail_reject_cancellation_change() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION 'a requested cancellation cannot be changed'
                USING ERRCODE = 'check_violation';
        END
        $$
    """)
    op.execute("""
        CREATE TRIGGER jobs_cancellation_immutable BEFORE UPDATE OF cancel_requested_at ON jobs
        FOR EACH ROW WHEN (
            OLD.cancel_requested_at IS NOT NULL
            AND NEW.cancel_requested_at IS DISTINCT FROM OLD.cancel_requested_at
        )
        EXECUTE FUNCTION taskrail_reject_cancellation_change()
    """)

    op.create_table(
        "schedules",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("task_name", sa.String(100), nullable=False),
        sa.Column("task_version", sa.SmallInteger(), nullable=False),
        sa.Column("queue", sa.String(63), nullable=False),
        sa.Column("input", postgresql.JSONB(), nullable=False),
        sa.Column("priority", sa.SmallInteger(), server_default=sa.text("0"), nullable=False),
        sa.Column("max_attempts", sa.SmallInteger(), server_default=sa.text("5"), nullable=False),
        _seconds("timeout_seconds", default="60"),
        _seconds("retry_initial_delay_seconds", default="1"),
        _seconds("retry_max_delay_seconds", default="300"),
        sa.Column("cron_expression", sa.String(200), nullable=False),
        sa.Column("misfire_grace_seconds", sa.Double(), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("next_due_at", TIMESTAMP, nullable=True),
        sa.Column("created_at", TIMESTAMP, server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", TIMESTAMP, server_default=sa.func.now(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_schedules")),
        sa.CheckConstraint("task_version >= 1", name=op.f("ck_schedules_task_version_positive")),
        sa.CheckConstraint(
            "priority BETWEEN -100 AND 100", name=op.f("ck_schedules_priority_range")
        ),
        sa.CheckConstraint(
            "max_attempts BETWEEN 1 AND 100", name=op.f("ck_schedules_max_attempts_range")
        ),
        sa.CheckConstraint(TIMEOUT_RANGE, name=op.f("ck_schedules_timeout_range")),
        sa.CheckConstraint(RETRY_DELAY_RANGE, name=op.f("ck_schedules_retry_delay_range")),
        sa.CheckConstraint(
            "misfire_grace_seconds BETWEEN 0 AND 604800",
            name=op.f("ck_schedules_misfire_grace_range"),
        ),
        sa.CheckConstraint(
            "enabled = (next_due_at IS NOT NULL)", name=op.f("ck_schedules_due_iff_enabled")
        ),
    )
    op.create_index(
        "ix_schedules_due",
        "schedules",
        ["next_due_at", "id"],
        postgresql_where=sa.text("enabled"),
    )
    op.create_index("ix_schedules_created_at_id", "schedules", ["created_at", "id"])
    op.create_table(
        "schedule_occurrences",
        sa.Column("schedule_id", sa.Uuid(), nullable=False),
        sa.Column("scheduled_for", TIMESTAMP, nullable=False),
        sa.Column("job_id", sa.Uuid(), nullable=False),
        sa.Column("created_at", TIMESTAMP, server_default=sa.func.now(), nullable=False),
        sa.PrimaryKeyConstraint(
            "schedule_id", "scheduled_for", name=op.f("pk_schedule_occurrences")
        ),
        sa.ForeignKeyConstraint(
            ["schedule_id"],
            ["schedules.id"],
            name=op.f("fk_schedule_occurrences_schedule_id_schedules"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["job_id"],
            ["jobs.id"],
            name=op.f("fk_schedule_occurrences_job_id_jobs"),
            ondelete="RESTRICT",
        ),
        sa.UniqueConstraint("job_id", name=op.f("uq_schedule_occurrences_job_id")),
    )
    op.execute("""
        CREATE TRIGGER schedule_occurrences_immutable BEFORE UPDATE ON schedule_occurrences
        FOR EACH ROW EXECUTE FUNCTION taskrail_reject_update()
    """)


def downgrade() -> None:
    # Fails, changing nothing, if revision 0004 cannot represent what is stored.
    op.execute("LOCK TABLE jobs, job_attempts, schedules IN SHARE ROW EXCLUSIVE MODE")
    op.execute("""
        DO $$
        BEGIN
            IF EXISTS (
                SELECT 1 FROM jobs
                WHERE cancel_requested_at IS NOT NULL OR original_job_id IS NOT NULL
            ) OR EXISTS (SELECT 1 FROM job_attempts WHERE outcome = 'CANCELLED')
              OR EXISTS (SELECT 1 FROM schedules) THEN
                RAISE EXCEPTION 'cancelled jobs, redriven jobs or schedules exist'
                    USING ERRCODE = 'check_violation';
            END IF;
        END
        $$
    """)
    op.drop_table("schedule_occurrences")
    op.drop_table("schedules")
    op.execute("DROP TRIGGER jobs_cancellation_immutable ON jobs")
    op.execute("DROP FUNCTION taskrail_reject_cancellation_change()")
    _replace_terminal_trigger("('SUCCEEDED', 'DEAD')")
    _replace_transition_function(
        after_ready="('RUNNING')", after_running="('READY', 'SUCCEEDED', 'DEAD')"
    )
    _replace_check("job_attempts", "outcome_known", "outcome IN ('SUCCEEDED', 'FAILED', 'EXPIRED')")
    op.drop_constraint(op.f("ck_jobs_original_is_another_job"), "jobs")
    op.drop_constraint(op.f("ck_jobs_cancellation_consistent"), "jobs")
    op.drop_constraint(op.f("ck_jobs_retry_delay_range"), "jobs")
    op.drop_constraint(op.f("ck_jobs_timeout_range"), "jobs")
    _replace_check(
        "jobs",
        "finished_iff_terminal",
        "(state IN ('SUCCEEDED', 'DEAD')) = (finished_at IS NOT NULL)",
    )
    _replace_check("jobs", "state_known", "state IN ('READY', 'RUNNING', 'SUCCEEDED', 'DEAD')")
    op.drop_index("ix_jobs_original_job_id", "jobs")
    op.drop_constraint(op.f("fk_jobs_original_job_id_jobs"), "jobs")
    for column in (
        "original_job_id",
        "cancel_requested_at",
        "retry_max_delay_seconds",
        "retry_initial_delay_seconds",
        "timeout_seconds",
    ):
        op.drop_column("jobs", column)


def _seconds(name: str, *, default: str) -> sa.Column[float]:
    return sa.Column(name, sa.Double(), server_default=sa.text(default), nullable=False)


def _replace_check(table: str, name: str, condition: str) -> None:
    constraint = op.f(f"ck_{table}_{name}")
    op.drop_constraint(constraint, table)
    op.create_check_constraint(constraint, table, condition)


def _replace_terminal_trigger(states: str) -> None:
    op.execute("DROP TRIGGER jobs_terminal_immutable ON jobs")
    op.execute(f"""
        CREATE TRIGGER jobs_terminal_immutable BEFORE UPDATE ON jobs
        FOR EACH ROW WHEN (OLD.state IN {states})
        EXECUTE FUNCTION taskrail_reject_update()
    """)


def _replace_transition_function(*, after_ready: str, after_running: str) -> None:
    op.execute(f"""
        CREATE OR REPLACE FUNCTION taskrail_check_job_transition() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            IF TG_OP = 'INSERT' THEN
                IF NEW.state = 'READY' THEN
                    RETURN NULL;
                END IF;
            ELSIF OLD.state = NEW.state
                OR (OLD.state = 'READY' AND NEW.state IN {after_ready})
                OR (OLD.state = 'RUNNING' AND NEW.state IN {after_running}) THEN
                RETURN NULL;
            END IF;
            RAISE EXCEPTION 'invalid job state transition'
                USING ERRCODE = 'check_violation';
        END
        $$
    """)
