"""Add workflow definitions, runs and dependency edges, and job states for workflow nodes.

Stop every service before upgrading. Existing jobs are not changed.
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None

TIMESTAMP = sa.DateTime(timezone=True)


def upgrade() -> None:
    _create_workflow_tables()

    op.add_column("jobs", sa.Column("workflow_run_id", sa.Uuid(), nullable=True))
    op.add_column("jobs", sa.Column("node_id", sa.String(63), nullable=True))
    op.create_foreign_key(
        op.f("fk_jobs_workflow_run_id_workflow_runs"),
        "jobs",
        "workflow_runs",
        ["workflow_run_id"],
        ["id"],
        ondelete="RESTRICT",
    )
    op.create_unique_constraint(
        op.f("uq_jobs_workflow_run_id_node_id"), "jobs", ["workflow_run_id", "node_id"]
    )
    op.alter_column("jobs", "input", nullable=True)
    _replace_check(
        "jobs",
        "state_known",
        "state IN ('BLOCKED', 'READY', 'RUNNING', 'SUCCEEDED', 'DEAD', 'SKIPPED', 'CANCELLED')",
    )
    _replace_check(
        "jobs",
        "finished_iff_terminal",
        "(state IN ('SUCCEEDED', 'DEAD', 'SKIPPED', 'CANCELLED')) = (finished_at IS NOT NULL)",
    )
    op.create_check_constraint(
        op.f("ck_jobs_node_iff_workflow"), "jobs", "(workflow_run_id IS NULL) = (node_id IS NULL)"
    )
    op.create_check_constraint(
        op.f("ck_jobs_node_states"),
        "jobs",
        "state NOT IN ('BLOCKED', 'SKIPPED')"
        " OR (workflow_run_id IS NOT NULL AND attempt_count = 0)",
    )
    op.create_check_constraint(
        op.f("ck_jobs_input_known"),
        "jobs",
        "input IS NOT NULL OR (workflow_run_id IS NOT NULL AND attempt_count = 0"
        " AND state NOT IN ('READY', 'RUNNING', 'SUCCEEDED'))",
    )
    _replace_transition_function(
        initial="('READY', 'BLOCKED')",
        extra="""OR (OLD.state = 'BLOCKED'
                    AND NEW.state IN ('READY', 'DEAD', 'SKIPPED', 'CANCELLED'))""",
    )
    _replace_terminal_trigger("('SUCCEEDED', 'DEAD', 'SKIPPED', 'CANCELLED')")
    _create_edges()
    _create_guards()

    _replace_check(
        "execution_events", "entity_type_known", "entity_type IN ('job', 'workflow_run')"
    )


def _create_workflow_tables() -> None:
    op.create_table(
        "workflow_definitions",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(100), nullable=False),
        sa.Column("version", sa.SmallInteger(), nullable=False),
        sa.Column("nodes", postgresql.JSONB(), nullable=False),
        sa.Column("content_hash", sa.String(64), nullable=False),
        sa.Column("created_at", TIMESTAMP, server_default=sa.func.now(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_workflow_definitions")),
        sa.UniqueConstraint("name", "version", name=op.f("uq_workflow_definitions_name_version")),
        sa.CheckConstraint("version >= 1", name=op.f("ck_workflow_definitions_version_positive")),
        sa.CheckConstraint(
            "jsonb_typeof(nodes) = 'array' AND nodes <> '[]'",
            name=op.f("ck_workflow_definitions_nodes_present"),
        ),
        sa.CheckConstraint(
            "content_hash ~ '^[0-9a-f]{64}$'",
            name=op.f("ck_workflow_definitions_content_hash_sha256"),
        ),
    )
    op.create_index(
        "ix_workflow_definitions_created_at_id", "workflow_definitions", ["created_at", "id"]
    )
    op.execute("""
        CREATE TRIGGER workflow_definitions_immutable BEFORE UPDATE ON workflow_definitions
        FOR EACH ROW EXECUTE FUNCTION taskrail_reject_update()
    """)

    op.create_table(
        "workflow_runs",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("definition_id", sa.Uuid(), nullable=False),
        sa.Column("state", sa.String(16), server_default=sa.text("'RUNNING'"), nullable=False),
        sa.Column("input", postgresql.JSONB(), nullable=False),
        sa.Column("cancel_requested_at", TIMESTAMP, nullable=True),
        sa.Column("original_run_id", sa.Uuid(), nullable=True),
        sa.Column("last_reconciled_at", TIMESTAMP, server_default=sa.func.now(), nullable=False),
        sa.Column("created_at", TIMESTAMP, server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", TIMESTAMP, server_default=sa.func.now(), nullable=False),
        sa.Column("finished_at", TIMESTAMP, nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_workflow_runs")),
        sa.ForeignKeyConstraint(
            ["definition_id"],
            ["workflow_definitions.id"],
            name=op.f("fk_workflow_runs_definition_id_workflow_definitions"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["original_run_id"],
            ["workflow_runs.id"],
            name=op.f("fk_workflow_runs_original_run_id_workflow_runs"),
            ondelete="RESTRICT",
        ),
        sa.CheckConstraint(
            "state IN ('RUNNING', 'SUCCEEDED', 'FAILED', 'CANCELLED')",
            name=op.f("ck_workflow_runs_state_known"),
        ),
        sa.CheckConstraint(
            "(state <> 'RUNNING') = (finished_at IS NOT NULL)",
            name=op.f("ck_workflow_runs_finished_iff_terminal"),
        ),
        sa.CheckConstraint(
            "CASE WHEN cancel_requested_at IS NULL THEN state <> 'CANCELLED'"
            " ELSE state IN ('RUNNING', 'CANCELLED') END",
            name=op.f("ck_workflow_runs_cancellation_consistent"),
        ),
        sa.CheckConstraint(
            "original_run_id <> id", name=op.f("ck_workflow_runs_original_is_another_run")
        ),
    )
    op.create_index(
        "ix_workflow_runs_active",
        "workflow_runs",
        ["last_reconciled_at", "id"],
        postgresql_where=sa.text("state = 'RUNNING'"),
    )
    op.create_index("ix_workflow_runs_created_at_id", "workflow_runs", ["created_at", "id"])
    op.create_index(
        "ix_workflow_runs_definition_id_created_at_id",
        "workflow_runs",
        ["definition_id", "created_at", "id"],
    )
    op.create_index(
        "ix_workflow_runs_original_run_id",
        "workflow_runs",
        ["original_run_id"],
        postgresql_where=sa.text("original_run_id IS NOT NULL"),
    )


def _create_edges() -> None:
    op.create_table(
        "workflow_edges",
        sa.Column("workflow_run_id", sa.Uuid(), nullable=False),
        sa.Column("child_node_id", sa.String(63), nullable=False),
        sa.Column("parent_node_id", sa.String(63), nullable=False),
        sa.PrimaryKeyConstraint(
            "workflow_run_id", "child_node_id", "parent_node_id", name=op.f("pk_workflow_edges")
        ),
        sa.ForeignKeyConstraint(
            ["workflow_run_id", "child_node_id"],
            ["jobs.workflow_run_id", "jobs.node_id"],
            name=op.f("fk_workflow_edges_child_jobs"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["workflow_run_id", "parent_node_id"],
            ["jobs.workflow_run_id", "jobs.node_id"],
            name=op.f("fk_workflow_edges_parent_jobs"),
            ondelete="RESTRICT",
        ),
        sa.CheckConstraint(
            "child_node_id <> parent_node_id", name=op.f("ck_workflow_edges_not_to_itself")
        ),
    )
    op.execute("""
        CREATE TRIGGER workflow_edges_immutable BEFORE UPDATE ON workflow_edges
        FOR EACH ROW EXECUTE FUNCTION taskrail_reject_update()
    """)


def _create_guards() -> None:
    """Rules between rows. All of them read only states that can no longer change, or rows that
    the writer has to lock first, so they hold under READ COMMITTED."""
    op.execute("""
        CREATE FUNCTION taskrail_check_new_edge() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            IF NOT EXISTS (
                SELECT 1 FROM jobs
                WHERE workflow_run_id = NEW.workflow_run_id AND node_id = NEW.child_node_id
                  AND state = 'BLOCKED'
            ) THEN
                RAISE EXCEPTION 'only a blocked node can get a dependency'
                    USING ERRCODE = 'check_violation';
            END IF;
            RETURN NULL;
        END
        $$
    """)
    op.execute("""
        CREATE TRIGGER workflow_edges_validate AFTER INSERT ON workflow_edges
        FOR EACH ROW EXECUTE FUNCTION taskrail_check_new_edge()
    """)
    op.execute("""
        CREATE FUNCTION taskrail_check_blocked_node() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            IF NEW.state = 'SKIPPED' THEN
                IF NOT EXISTS (
                    SELECT 1 FROM workflow_edges e
                    JOIN jobs p ON p.workflow_run_id = e.workflow_run_id
                        AND p.node_id = e.parent_node_id
                    WHERE e.workflow_run_id = NEW.workflow_run_id AND e.child_node_id = NEW.node_id
                      AND p.state IN ('DEAD', 'SKIPPED', 'CANCELLED')
                ) THEN
                    RAISE EXCEPTION 'a node without a failed dependency cannot be skipped'
                        USING ERRCODE = 'check_violation';
                END IF;
            ELSIF EXISTS (
                SELECT 1 FROM workflow_edges e
                JOIN jobs p ON p.workflow_run_id = e.workflow_run_id
                    AND p.node_id = e.parent_node_id
                WHERE e.workflow_run_id = NEW.workflow_run_id AND e.child_node_id = NEW.node_id
                  AND p.state <> 'SUCCEEDED'
            ) THEN
                RAISE EXCEPTION 'a node cannot be released before its dependencies succeed'
                    USING ERRCODE = 'check_violation';
            ELSIF EXISTS (
                SELECT 1 FROM workflow_runs
                WHERE id = NEW.workflow_run_id AND cancel_requested_at IS NOT NULL
            ) THEN
                RAISE EXCEPTION 'a node of a cancelled workflow run cannot be released'
                    USING ERRCODE = 'check_violation';
            END IF;
            RETURN NULL;
        END
        $$
    """)
    op.execute("""
        CREATE TRIGGER jobs_validate_blocked_node AFTER UPDATE OF state ON jobs
        FOR EACH ROW WHEN (OLD.state = 'BLOCKED' AND NEW.state IN ('READY', 'SKIPPED'))
        EXECUTE FUNCTION taskrail_check_blocked_node()
    """)
    op.execute("""
        CREATE FUNCTION taskrail_check_run_transition() RETURNS trigger
        LANGUAGE plpgsql AS $$
        DECLARE
            total bigint;
            finished bigint;
            succeeded bigint;
        BEGIN
            IF TG_OP = 'INSERT' THEN
                IF NEW.state <> 'RUNNING' THEN
                    RAISE EXCEPTION 'invalid workflow run state transition'
                        USING ERRCODE = 'check_violation';
                END IF;
                RETURN NULL;
            END IF;
            IF NEW.state = OLD.state THEN
                RETURN NULL;
            END IF;
            SELECT count(*), count(finished_at), count(*) FILTER (WHERE state = 'SUCCEEDED')
            INTO total, finished, succeeded
            FROM jobs WHERE workflow_run_id = NEW.id;
            IF finished < total
                OR (NEW.state = 'SUCCEEDED' AND succeeded < total)
                OR (NEW.state = 'FAILED' AND succeeded = total) THEN
                RAISE EXCEPTION 'workflow run state does not match its nodes'
                    USING ERRCODE = 'check_violation';
            END IF;
            RETURN NULL;
        END
        $$
    """)
    op.execute("""
        CREATE TRIGGER workflow_runs_validate_transition
        AFTER INSERT OR UPDATE OF state ON workflow_runs
        FOR EACH ROW EXECUTE FUNCTION taskrail_check_run_transition()
    """)
    op.execute("""
        CREATE TRIGGER workflow_runs_terminal_immutable BEFORE UPDATE ON workflow_runs
        FOR EACH ROW WHEN (OLD.state <> 'RUNNING')
        EXECUTE FUNCTION taskrail_reject_update()
    """)
    op.execute("""
        CREATE TRIGGER workflow_runs_request_immutable BEFORE UPDATE ON workflow_runs
        FOR EACH ROW WHEN (
            (NEW.definition_id, NEW.input, NEW.original_run_id, NEW.created_at)
            IS DISTINCT FROM (OLD.definition_id, OLD.input, OLD.original_run_id, OLD.created_at)
        )
        EXECUTE FUNCTION taskrail_reject_update()
    """)
    op.execute("""
        CREATE TRIGGER workflow_runs_cancellation_immutable
        BEFORE UPDATE OF cancel_requested_at ON workflow_runs
        FOR EACH ROW WHEN (
            OLD.cancel_requested_at IS NOT NULL
            AND NEW.cancel_requested_at IS DISTINCT FROM OLD.cancel_requested_at
        )
        EXECUTE FUNCTION taskrail_reject_cancellation_change()
    """)


def downgrade() -> None:
    # Fails, changing nothing, if revision 0006 cannot represent what is stored.
    op.execute("LOCK TABLE workflow_definitions, workflow_runs, jobs IN SHARE ROW EXCLUSIVE MODE")
    op.execute("""
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM workflow_definitions) THEN
                RAISE EXCEPTION 'workflow definitions exist' USING ERRCODE = 'check_violation';
            END IF;
        END
        $$
    """)
    _replace_check("execution_events", "entity_type_known", "entity_type IN ('job')")
    op.execute("DROP TRIGGER jobs_validate_blocked_node ON jobs")
    op.drop_table("workflow_edges")
    _replace_terminal_trigger("('SUCCEEDED', 'DEAD', 'CANCELLED')")
    _replace_transition_function(initial="('READY')", extra="")
    for name in ("input_known", "node_states", "node_iff_workflow"):
        op.drop_constraint(op.f(f"ck_jobs_{name}"), "jobs")
    _replace_check(
        "jobs",
        "finished_iff_terminal",
        "(state IN ('SUCCEEDED', 'DEAD', 'CANCELLED')) = (finished_at IS NOT NULL)",
    )
    _replace_check(
        "jobs", "state_known", "state IN ('READY', 'RUNNING', 'SUCCEEDED', 'DEAD', 'CANCELLED')"
    )
    op.alter_column("jobs", "input", nullable=False)
    op.drop_constraint(op.f("uq_jobs_workflow_run_id_node_id"), "jobs")
    op.drop_constraint(op.f("fk_jobs_workflow_run_id_workflow_runs"), "jobs")
    op.drop_column("jobs", "node_id")
    op.drop_column("jobs", "workflow_run_id")
    op.drop_table("workflow_runs")
    op.drop_table("workflow_definitions")
    for function in ("run_transition", "blocked_node", "new_edge"):
        op.execute(f"DROP FUNCTION taskrail_check_{function}()")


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


def _replace_transition_function(*, initial: str, extra: str) -> None:
    op.execute(f"""
        CREATE OR REPLACE FUNCTION taskrail_check_job_transition() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            IF TG_OP = 'INSERT' THEN
                IF NEW.state IN {initial} THEN
                    RETURN NULL;
                END IF;
            ELSIF OLD.state = NEW.state
                {extra}
                OR (OLD.state = 'READY' AND NEW.state IN ('RUNNING', 'CANCELLED'))
                OR (OLD.state = 'RUNNING'
                    AND NEW.state IN ('READY', 'SUCCEEDED', 'DEAD', 'CANCELLED')) THEN
                RETURN NULL;
            END IF;
            RAISE EXCEPTION 'invalid job state transition'
                USING ERRCODE = 'check_violation';
        END
        $$
    """)
