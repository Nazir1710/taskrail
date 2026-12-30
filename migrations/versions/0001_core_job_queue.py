"""Core job queue: jobs, attempts, events and idempotency keys.

Revision ID: 0001
Revises:
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0001"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TIMESTAMP = sa.DateTime(timezone=True)


def upgrade() -> None:
    # op.f() marks a name as final; otherwise the metadata naming convention is applied to it
    # a second time.
    op.create_table(
        "jobs",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("task_name", sa.String(100), nullable=False),
        sa.Column("task_version", sa.SmallInteger(), nullable=False),
        sa.Column("queue", sa.String(63), nullable=False),
        sa.Column("priority", sa.SmallInteger(), server_default=sa.text("0"), nullable=False),
        sa.Column("input", postgresql.JSONB(), nullable=False),
        sa.Column("result", postgresql.JSONB(), nullable=True),
        sa.Column("state", sa.String(16), server_default=sa.text("'READY'"), nullable=False),
        sa.Column("available_at", TIMESTAMP, server_default=sa.func.now(), nullable=False),
        sa.Column("attempt_count", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("lease_epoch", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("lease_owner", sa.Uuid(), nullable=True),
        sa.Column("lease_expires_at", TIMESTAMP, nullable=True),
        sa.Column("error_code", sa.String(64), nullable=True),
        sa.Column("created_at", TIMESTAMP, server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", TIMESTAMP, server_default=sa.func.now(), nullable=False),
        sa.Column("finished_at", TIMESTAMP, nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_jobs")),
        sa.CheckConstraint(
            "state IN ('READY', 'RUNNING', 'SUCCEEDED', 'DEAD')", name=op.f("ck_jobs_state_known")
        ),
        sa.CheckConstraint("task_version >= 1", name=op.f("ck_jobs_task_version_positive")),
        sa.CheckConstraint("priority BETWEEN -100 AND 100", name=op.f("ck_jobs_priority_range")),
        sa.CheckConstraint(
            "attempt_count >= 0 AND lease_epoch >= attempt_count",
            name=op.f("ck_jobs_counters_valid"),
        ),
        sa.CheckConstraint(
            "(state = 'RUNNING') = (lease_owner IS NOT NULL)"
            " AND (state = 'RUNNING') = (lease_expires_at IS NOT NULL)",
            name=op.f("ck_jobs_lease_iff_running"),
        ),
        sa.CheckConstraint(
            "state NOT IN ('RUNNING', 'SUCCEEDED') OR attempt_count >= 1",
            name=op.f("ck_jobs_executed_has_attempt"),
        ),
        sa.CheckConstraint(
            "(state IN ('SUCCEEDED', 'DEAD')) = (finished_at IS NOT NULL)",
            name=op.f("ck_jobs_finished_iff_terminal"),
        ),
        sa.CheckConstraint(
            "(state = 'SUCCEEDED') = (result IS NOT NULL)",
            name=op.f("ck_jobs_result_iff_succeeded"),
        ),
        sa.CheckConstraint(
            "(state = 'DEAD') = (error_code IS NOT NULL)", name=op.f("ck_jobs_error_iff_dead")
        ),
    )
    op.create_index(
        "ix_jobs_ready",
        "jobs",
        ["queue", sa.text("priority DESC"), "available_at", "id"],
        postgresql_where=sa.text("state = 'READY'"),
    )
    op.create_index("ix_jobs_created_at_id", "jobs", ["created_at", "id"])
    op.create_index("ix_jobs_state_created_at_id", "jobs", ["state", "created_at", "id"])

    op.create_table(
        "job_attempts",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("job_id", sa.Uuid(), nullable=False),
        sa.Column("attempt_no", sa.Integer(), nullable=False),
        sa.Column("lease_epoch", sa.Integer(), nullable=False),
        sa.Column("worker_id", sa.Uuid(), nullable=False),
        sa.Column("claimed_at", TIMESTAMP, nullable=False),
        sa.Column("finished_at", TIMESTAMP, nullable=True),
        sa.Column("outcome", sa.String(16), nullable=True),
        sa.Column("error_code", sa.String(64), nullable=True),
        sa.Column("error_detail", sa.Text(), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_job_attempts")),
        sa.ForeignKeyConstraint(
            ["job_id"], ["jobs.id"], name=op.f("fk_job_attempts_job_id_jobs"), ondelete="RESTRICT"
        ),
        sa.UniqueConstraint("job_id", "attempt_no", name=op.f("uq_job_attempts_job_id_attempt_no")),
        sa.UniqueConstraint(
            "job_id", "lease_epoch", name=op.f("uq_job_attempts_job_id_lease_epoch")
        ),
        sa.CheckConstraint(
            "attempt_no >= 1 AND lease_epoch >= 1", name=op.f("ck_job_attempts_counters_positive")
        ),
        sa.CheckConstraint(
            "outcome IN ('SUCCEEDED', 'FAILED')", name=op.f("ck_job_attempts_outcome_known")
        ),
        sa.CheckConstraint(
            "(outcome IS NULL) = (finished_at IS NULL)",
            name=op.f("ck_job_attempts_outcome_iff_finished"),
        ),
        sa.CheckConstraint(
            "(outcome IS NOT DISTINCT FROM 'FAILED') = (error_code IS NOT NULL)",
            name=op.f("ck_job_attempts_error_iff_failed"),
        ),
        sa.CheckConstraint(
            "error_detail IS NULL"
            " OR (error_code IS NOT NULL AND char_length(error_detail) <= 2000)",
            name=op.f("ck_job_attempts_error_detail_bounded"),
        ),
    )
    op.create_index(
        "uq_job_attempts_open",
        "job_attempts",
        ["job_id"],
        unique=True,
        postgresql_where=sa.text("finished_at IS NULL"),
    )

    op.create_table(
        "execution_events",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("entity_type", sa.String(32), nullable=False),
        sa.Column("entity_id", sa.Uuid(), nullable=False),
        sa.Column("entity_sequence", sa.Integer(), nullable=False),
        sa.Column("event_type", sa.String(64), nullable=False),
        sa.Column("metadata", postgresql.JSONB(), nullable=False),
        sa.Column("occurred_at", TIMESTAMP, nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_execution_events")),
        sa.UniqueConstraint(
            "entity_type",
            "entity_id",
            "entity_sequence",
            name=op.f("uq_execution_events_entity_type_entity_id_entity_sequence"),
        ),
        sa.CheckConstraint(
            "entity_type IN ('job')", name=op.f("ck_execution_events_entity_type_known")
        ),
        sa.CheckConstraint(
            "entity_sequence >= 1", name=op.f("ck_execution_events_entity_sequence_positive")
        ),
    )

    op.create_table(
        "idempotency_keys",
        sa.Column("principal", sa.String(100), nullable=False),
        sa.Column("action", sa.String(64), nullable=False),
        sa.Column("key", sa.String(255), nullable=False),
        sa.Column("request_hash", sa.String(64), nullable=False),
        sa.Column("resource_id", sa.Uuid(), nullable=False),
        sa.Column("created_at", TIMESTAMP, server_default=sa.func.now(), nullable=False),
        sa.PrimaryKeyConstraint("principal", "action", "key", name=op.f("pk_idempotency_keys")),
        sa.CheckConstraint(
            "char_length(key) BETWEEN 1 AND 255", name=op.f("ck_idempotency_keys_key_length")
        ),
        sa.CheckConstraint(
            "request_hash ~ '^[0-9a-f]{64}$'", name=op.f("ck_idempotency_keys_request_hash_sha256")
        ),
    )

    # Finished work is immutable (ADR-010). CHECK constraints cannot compare old and new
    # rows, so triggers enforce it. WHEN keeps the function from running on normal updates.
    op.execute("""
        CREATE FUNCTION taskrail_reject_update() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION 'row in % is immutable', TG_TABLE_NAME
                USING ERRCODE = 'integrity_constraint_violation';
        END
        $$
    """)
    op.execute("""
        CREATE TRIGGER jobs_terminal_immutable BEFORE UPDATE ON jobs
        FOR EACH ROW WHEN (OLD.state IN ('SUCCEEDED', 'DEAD'))
        EXECUTE FUNCTION taskrail_reject_update()
    """)
    op.execute("""
        CREATE TRIGGER job_attempts_closed_immutable BEFORE UPDATE ON job_attempts
        FOR EACH ROW WHEN (OLD.finished_at IS NOT NULL)
        EXECUTE FUNCTION taskrail_reject_update()
    """)
    op.execute("""
        CREATE TRIGGER execution_events_append_only BEFORE UPDATE ON execution_events
        FOR EACH ROW EXECUTE FUNCTION taskrail_reject_update()
    """)


def downgrade() -> None:
    op.drop_table("idempotency_keys")
    op.drop_table("execution_events")
    op.drop_table("job_attempts")
    op.drop_table("jobs")
    op.execute("DROP FUNCTION taskrail_reject_update()")
