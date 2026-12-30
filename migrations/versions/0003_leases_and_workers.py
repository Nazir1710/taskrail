"""Enforce lease epochs and expiry, bound attempts, and register workers.

Stop every worker before upgrading. Workers from before this revision do not renew their
leases, so recovery would take their running jobs away.
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None

TIMESTAMP = sa.DateTime(timezone=True)


def upgrade() -> None:
    op.create_table(
        "workers",
        sa.Column("incarnation_id", sa.Uuid(), nullable=False),
        sa.Column("label", sa.String(100), nullable=False),
        sa.Column("queues", postgresql.JSONB(), nullable=False),
        sa.Column("tasks", postgresql.JSONB(), nullable=False),
        sa.Column("slots", sa.SmallInteger(), nullable=False),
        sa.Column("liveness_timeout", sa.Interval(), nullable=False),
        sa.Column("started_at", TIMESTAMP, server_default=sa.func.now(), nullable=False),
        sa.Column("last_heartbeat_at", TIMESTAMP, server_default=sa.func.now(), nullable=False),
        sa.Column("shutdown_at", TIMESTAMP, nullable=True),
        sa.PrimaryKeyConstraint("incarnation_id", name=op.f("pk_workers")),
        sa.CheckConstraint("slots >= 1", name=op.f("ck_workers_slots_positive")),
        sa.CheckConstraint(
            "liveness_timeout > interval '0'", name=op.f("ck_workers_liveness_timeout_positive")
        ),
    )
    op.create_index(
        "ix_workers_started_at_incarnation_id", "workers", ["started_at", "incarnation_id"]
    )

    op.add_column(
        "jobs",
        sa.Column("max_attempts", sa.SmallInteger(), server_default=sa.text("5"), nullable=False),
    )
    op.create_check_constraint(
        op.f("ck_jobs_attempt_budget"),
        "jobs",
        "attempt_count <= max_attempts AND (state <> 'READY' OR attempt_count < max_attempts)",
    )
    op.create_index(
        "ix_jobs_lease_expiry",
        "jobs",
        ["lease_expires_at", "id"],
        postgresql_where=sa.text("state = 'RUNNING'"),
    )

    op.drop_constraint(op.f("ck_job_attempts_outcome_known"), "job_attempts")
    op.create_check_constraint(
        op.f("ck_job_attempts_outcome_known"),
        "job_attempts",
        "outcome IN ('SUCCEEDED', 'FAILED', 'EXPIRED')",
    )

    _replace_transition_function("('READY', 'SUCCEEDED', 'DEAD')")
    # statement_timestamp() is never later than the clock the renewal compared with, so a
    # renewal that was valid when it was checked cannot be refused here.
    op.execute("""
        CREATE FUNCTION taskrail_check_lease() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            IF OLD.state = 'READY' AND NEW.state = 'RUNNING' THEN
                IF NEW.lease_epoch <= OLD.lease_epoch THEN
                    RAISE EXCEPTION 'a claim must increase the lease epoch'
                        USING ERRCODE = 'check_violation';
                END IF;
            ELSIF NEW.lease_epoch <> OLD.lease_epoch THEN
                RAISE EXCEPTION 'only a claim can change the lease epoch'
                    USING ERRCODE = 'check_violation';
            ELSIF OLD.state = 'RUNNING' AND NEW.state = 'RUNNING' THEN
                IF NEW.lease_owner <> OLD.lease_owner THEN
                    RAISE EXCEPTION 'a lease cannot change owner'
                        USING ERRCODE = 'check_violation';
                ELSIF NEW.lease_expires_at > OLD.lease_expires_at
                    AND OLD.lease_expires_at <= statement_timestamp() THEN
                    RAISE EXCEPTION 'an expired lease cannot be renewed'
                        USING ERRCODE = 'check_violation';
                END IF;
            END IF;
            RETURN NULL;
        END
        $$
    """)
    op.execute("""
        CREATE TRIGGER jobs_validate_lease
        AFTER UPDATE OF state, lease_owner, lease_epoch, lease_expires_at ON jobs
        FOR EACH ROW EXECUTE FUNCTION taskrail_check_lease()
    """)


def downgrade() -> None:
    # Fails, changing nothing, if an attempt has expired: revision 0002 cannot represent it
    # and closed attempts are immutable.
    op.drop_constraint(op.f("ck_job_attempts_outcome_known"), "job_attempts")
    op.create_check_constraint(
        op.f("ck_job_attempts_outcome_known"),
        "job_attempts",
        "outcome IN ('SUCCEEDED', 'FAILED')",
    )
    op.execute("DROP TRIGGER jobs_validate_lease ON jobs")
    op.execute("DROP FUNCTION taskrail_check_lease()")
    _replace_transition_function("('SUCCEEDED', 'DEAD')")
    op.drop_index("ix_jobs_lease_expiry", "jobs")
    op.drop_constraint(op.f("ck_jobs_attempt_budget"), "jobs")
    op.drop_column("jobs", "max_attempts")
    op.drop_table("workers")


def _replace_transition_function(states_after_running: str) -> None:
    op.execute(f"""
        CREATE OR REPLACE FUNCTION taskrail_check_job_transition() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            IF TG_OP = 'INSERT' THEN
                IF NEW.state = 'READY' THEN
                    RETURN NULL;
                END IF;
            ELSIF OLD.state = NEW.state
                OR (OLD.state = 'READY' AND NEW.state = 'RUNNING')
                OR (OLD.state = 'RUNNING' AND NEW.state IN {states_after_running}) THEN
                RETURN NULL;
            END IF;
            RAISE EXCEPTION 'invalid job state transition'
                USING ERRCODE = 'check_violation';
        END
        $$
    """)
