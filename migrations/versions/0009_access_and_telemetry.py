"""Add API credentials, browser sessions, trace context and indexes for recent statistics."""

import sqlalchemy as sa
from alembic import op

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None

TIMESTAMP = sa.DateTime(timezone=True)
SHA256 = "~ '^[0-9a-f]{64}$'"
TRACED = ("jobs", "workflow_runs")
FINISHED = ("jobs", "job_attempts", "workflow_runs")


def upgrade() -> None:
    op.create_table(
        "api_credentials",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(100), nullable=False),
        sa.Column("role", sa.String(16), nullable=False),
        sa.Column("key_hint", sa.String(12), nullable=False),
        sa.Column("secret_hash", sa.String(64), nullable=False),
        sa.Column("previous_secret_hash", sa.String(64), nullable=True),
        sa.Column("previous_valid_until", TIMESTAMP, nullable=True),
        sa.Column("created_at", TIMESTAMP, server_default=sa.func.now(), nullable=False),
        sa.Column("expires_at", TIMESTAMP, nullable=True),
        sa.Column("rotated_at", TIMESTAMP, nullable=True),
        sa.Column("last_used_at", TIMESTAMP, nullable=True),
        sa.Column("revoked_at", TIMESTAMP, nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_api_credentials")),
        sa.CheckConstraint(
            "role IN ('viewer', 'submitter', 'operator', 'administrator')",
            name=op.f("ck_api_credentials_role_known"),
        ),
        sa.CheckConstraint("char_length(name) >= 1", name=op.f("ck_api_credentials_name_present")),
        sa.CheckConstraint(
            f"secret_hash {SHA256}", name=op.f("ck_api_credentials_secret_hash_sha256")
        ),
        sa.CheckConstraint(
            f"previous_secret_hash {SHA256}",
            name=op.f("ck_api_credentials_previous_secret_hash_sha256"),
        ),
        sa.CheckConstraint(
            "(previous_secret_hash IS NULL) = (previous_valid_until IS NULL)",
            name=op.f("ck_api_credentials_previous_secret_expires"),
        ),
        sa.CheckConstraint(
            "expires_at > created_at", name=op.f("ck_api_credentials_expires_after_creation")
        ),
        sa.UniqueConstraint("secret_hash", name=op.f("uq_api_credentials_secret_hash")),
        sa.UniqueConstraint(
            "previous_secret_hash", name=op.f("uq_api_credentials_previous_secret_hash")
        ),
    )
    op.create_index(
        "uq_api_credentials_active_name",
        "api_credentials",
        ["name"],
        unique=True,
        postgresql_where=sa.text("revoked_at IS NULL"),
    )
    op.create_index("ix_api_credentials_created_at_id", "api_credentials", ["created_at", "id"])
    op.execute("""
        CREATE TRIGGER api_credentials_revoked_immutable BEFORE UPDATE ON api_credentials
        FOR EACH ROW WHEN (OLD.revoked_at IS NOT NULL)
        EXECUTE FUNCTION taskrail_reject_update()
    """)
    # A key must not gain rights that were not decided when it was handed out.
    op.execute("""
        CREATE TRIGGER api_credentials_identity_immutable
        BEFORE UPDATE OF id, name, role, created_at ON api_credentials
        FOR EACH ROW WHEN ((OLD.id, OLD.name, OLD.role, OLD.created_at)
            IS DISTINCT FROM (NEW.id, NEW.name, NEW.role, NEW.created_at))
        EXECUTE FUNCTION taskrail_reject_update()
    """)

    op.create_table(
        "browser_sessions",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("credential_id", sa.Uuid(), nullable=False),
        sa.Column("token_hash", sa.String(64), nullable=False),
        sa.Column("created_at", TIMESTAMP, server_default=sa.func.now(), nullable=False),
        sa.Column("last_seen_at", TIMESTAMP, server_default=sa.func.now(), nullable=False),
        sa.Column("expires_at", TIMESTAMP, nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_browser_sessions")),
        sa.ForeignKeyConstraint(
            ["credential_id"],
            ["api_credentials.id"],
            name=op.f("fk_browser_sessions_credential_id_api_credentials"),
            ondelete="RESTRICT",
        ),
        sa.CheckConstraint(
            f"token_hash {SHA256}", name=op.f("ck_browser_sessions_token_hash_sha256")
        ),
        sa.CheckConstraint(
            "expires_at > created_at", name=op.f("ck_browser_sessions_expires_after_creation")
        ),
        sa.UniqueConstraint("token_hash", name=op.f("uq_browser_sessions_token_hash")),
    )
    op.create_index("ix_browser_sessions_credential_id", "browser_sessions", ["credential_id"])
    op.create_index("ix_browser_sessions_expires_at", "browser_sessions", ["expires_at"])

    for table in TRACED:
        op.add_column(table, sa.Column("trace_parent", sa.String(55), nullable=True))
        op.create_check_constraint(
            op.f(f"ck_{table}_trace_parent_w3c"),
            table,
            "trace_parent ~ '^00-[0-9a-f]{32}-[0-9a-f]{16}-[0-9a-f]{2}$'",
        )
    for table in FINISHED:
        op.create_index(
            f"ix_{table}_finished_at",
            table,
            ["finished_at"],
            postgresql_where=sa.text("finished_at IS NOT NULL"),
        )


def downgrade() -> None:
    # Fails, changing nothing, while credentials exist: revision 0008 lets everybody in.
    op.execute("LOCK TABLE api_credentials IN SHARE ROW EXCLUSIVE MODE")
    op.execute("""
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM api_credentials) THEN
                RAISE EXCEPTION 'API credentials exist, and the earlier version ignores them'
                    USING ERRCODE = 'check_violation';
            END IF;
        END
        $$
    """)
    for table in FINISHED:
        op.drop_index(f"ix_{table}_finished_at", table)
    for table in TRACED:
        op.drop_constraint(op.f(f"ck_{table}_trace_parent_w3c"), table)
        op.drop_column(table, "trace_parent")
    op.drop_table("browser_sessions")
    op.drop_table("api_credentials")
