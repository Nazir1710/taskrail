"""Identify the expiry guard so heartbeats retry only an expiry race."""

from alembic import op

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    _replace_function(", CONSTRAINT = 'jobs_validate_lease_expiry'")


def downgrade() -> None:
    _replace_function("")


def _replace_function(diagnostic: str) -> None:
    op.execute(f"""
        CREATE OR REPLACE FUNCTION taskrail_check_lease_expiry() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            IF OLD.lease_expires_at <= clock_timestamp() THEN
                RAISE EXCEPTION 'an expired lease cannot be renewed'
                    USING ERRCODE = 'check_violation'{diagnostic};
            END IF;
            RETURN NEW;
        END
        $$
    """)
