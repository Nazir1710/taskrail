"""Require complete workflow graphs and prevent topology changes after materialization."""

import sqlalchemy as sa
from alembic import op

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Existing runs are already materialized. Verify them before installing the guards.
    op.add_column(
        "workflow_runs",
        sa.Column("graph_materialized", sa.Boolean(), server_default=sa.true(), nullable=False),
    )
    op.alter_column("workflow_runs", "graph_materialized", server_default=sa.false())
    op.execute("""
        CREATE FUNCTION taskrail_workflow_graph_matches(run_id uuid, definition_id uuid,
                                                        initial boolean) RETURNS boolean
        LANGUAGE sql STABLE AS $$
            WITH expected_nodes AS (
                SELECT n.value AS node, n.ordinality AS position, n.value->>'node_id' AS node_id
                FROM workflow_definitions d,
                    jsonb_array_elements(d.nodes) WITH ORDINALITY AS n
                WHERE d.id = $2
            ), expected_edges AS (
                SELECT n.node_id AS child_node_id, p.parent_node_id, n.position
                FROM expected_nodes n,
                    jsonb_array_elements_text(n.node->'depends_on') AS p(parent_node_id)
            ), actual_nodes AS (
                SELECT node_id, task_name, task_version, state FROM jobs WHERE workflow_run_id = $1
            ), actual_edges AS (
                SELECT child_node_id, parent_node_id FROM workflow_edges WHERE workflow_run_id = $1
            )
            SELECT EXISTS (SELECT 1 FROM expected_nodes)
                AND NOT EXISTS (
                    SELECT 1 FROM expected_nodes GROUP BY node_id HAVING count(*) > 1
                )
                AND NOT EXISTS (
                    SELECT 1 FROM expected_nodes n FULL JOIN actual_nodes j USING (node_id)
                    WHERE n.node_id IS NULL OR j.node_id IS NULL
                        OR n.node_id !~ '^[a-z][a-z0-9_-]*$'
                        OR jsonb_typeof(n.node->'depends_on') IS DISTINCT FROM 'array'
                        OR j.task_name IS DISTINCT FROM n.node->'task'->>'name'
                        OR j.task_version::text IS DISTINCT FROM n.node->'task'->>'version'
                        OR ($3 AND j.state <> CASE
                            WHEN n.node->'depends_on' = '[]'::jsonb THEN 'READY' ELSE 'BLOCKED' END)
                )
                AND NOT EXISTS (
                    SELECT 1 FROM expected_edges
                    GROUP BY child_node_id, parent_node_id HAVING count(*) > 1
                )
                AND NOT EXISTS (
                    SELECT 1 FROM expected_edges e FULL JOIN actual_edges a
                    USING (child_node_id, parent_node_id)
                    LEFT JOIN expected_nodes p ON p.node_id = e.parent_node_id
                    WHERE e.child_node_id IS NULL OR a.child_node_id IS NULL
                        OR p.position IS NULL OR p.position >= e.position
                )
        $$
    """)
    op.execute("""
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM workflow_runs r
                    WHERE NOT taskrail_workflow_graph_matches(r.id, r.definition_id, false)) THEN
                RAISE EXCEPTION 'existing workflow graph is incomplete or invalid'
                    USING ERRCODE = 'check_violation';
            END IF;
        END
        $$
    """)
    op.execute("""
        CREATE FUNCTION taskrail_check_materialized_workflow() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            IF NOT EXISTS (SELECT 1 FROM workflow_runs
                    WHERE id = NEW.id AND graph_materialized AND state = 'RUNNING')
                OR NOT taskrail_workflow_graph_matches(NEW.id, NEW.definition_id, true) THEN
                RAISE EXCEPTION 'workflow graph is incomplete or invalid'
                    USING ERRCODE = 'check_violation';
            END IF;
            RETURN NULL;
        END
        $$
    """)
    op.execute("""
        CREATE CONSTRAINT TRIGGER workflow_runs_require_graph AFTER INSERT ON workflow_runs
        DEFERRABLE INITIALLY DEFERRED FOR EACH ROW
        EXECUTE FUNCTION taskrail_check_materialized_workflow()
    """)
    _guard_graph_changes()


def _guard_graph_changes() -> None:
    op.execute("""
        CREATE FUNCTION taskrail_guard_workflow_graph() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            IF TG_OP = 'INSERT' THEN
                -- Serialize membership changes with closing the graph to insertions.
                PERFORM 1 FROM workflow_runs
                    WHERE id = NEW.workflow_run_id AND NOT graph_materialized FOR UPDATE;
                IF FOUND THEN
                    RETURN NULL;
                END IF;
            END IF;
            RAISE EXCEPTION 'workflow graph is immutable' USING ERRCODE = 'check_violation';
        END
        $$
    """)
    op.execute("""
        CREATE TRIGGER workflow_definitions_keep_version BEFORE DELETE ON workflow_definitions
        FOR EACH ROW EXECUTE FUNCTION taskrail_guard_workflow_graph()
    """)
    op.execute("""
        CREATE TRIGGER workflow_runs_keep_graph_materialized
        BEFORE UPDATE OF graph_materialized ON workflow_runs FOR EACH ROW
        WHEN (OLD.graph_materialized AND NOT NEW.graph_materialized)
        EXECUTE FUNCTION taskrail_guard_workflow_graph()
    """)
    op.execute("""
        CREATE TRIGGER jobs_workflow_membership AFTER INSERT ON jobs FOR EACH ROW
        WHEN (NEW.workflow_run_id IS NOT NULL) EXECUTE FUNCTION taskrail_guard_workflow_graph()
    """)
    op.execute("""
        CREATE TRIGGER jobs_keep_workflow_identity
        BEFORE UPDATE OF id, workflow_run_id, node_id, task_name, task_version ON jobs FOR EACH ROW
        WHEN ((OLD.workflow_run_id IS NOT NULL OR NEW.workflow_run_id IS NOT NULL)
            AND (OLD.id, OLD.workflow_run_id, OLD.node_id, OLD.task_name, OLD.task_version)
                IS DISTINCT FROM
                (NEW.id, NEW.workflow_run_id, NEW.node_id, NEW.task_name, NEW.task_version))
        EXECUTE FUNCTION taskrail_guard_workflow_graph()
    """)
    op.execute("""
        CREATE TRIGGER jobs_keep_workflow_nodes BEFORE DELETE ON jobs FOR EACH ROW
        WHEN (OLD.workflow_run_id IS NOT NULL) EXECUTE FUNCTION taskrail_guard_workflow_graph()
    """)
    op.execute("""
        CREATE TRIGGER workflow_edges_workflow_membership AFTER INSERT ON workflow_edges
        FOR EACH ROW EXECUTE FUNCTION taskrail_guard_workflow_graph()
    """)
    op.execute("""
        CREATE TRIGGER workflow_edges_keep_workflow_edges BEFORE DELETE ON workflow_edges
        FOR EACH ROW EXECUTE FUNCTION taskrail_guard_workflow_graph()
    """)


def downgrade() -> None:
    for table, triggers in (
        (
            "workflow_edges",
            ("workflow_edges_keep_workflow_edges", "workflow_edges_workflow_membership"),
        ),
        (
            "jobs",
            ("jobs_keep_workflow_nodes", "jobs_keep_workflow_identity", "jobs_workflow_membership"),
        ),
        ("workflow_runs", ("workflow_runs_keep_graph_materialized", "workflow_runs_require_graph")),
        ("workflow_definitions", ("workflow_definitions_keep_version",)),
    ):
        for trigger in triggers:
            op.execute(f"DROP TRIGGER {trigger} ON {table}")
    op.execute("DROP FUNCTION taskrail_guard_workflow_graph()")
    op.execute("DROP FUNCTION taskrail_check_materialized_workflow()")
    op.execute("DROP FUNCTION taskrail_workflow_graph_matches(uuid, uuid, boolean)")
    op.drop_column("workflow_runs", "graph_materialized")
