"""Check lease extensions with the database clock after obtaining the job lock."""

from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    _replace_lease_guard(check_expiry=False)
    op.execute("""
        CREATE FUNCTION taskrail_check_lease_expiry() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            IF OLD.lease_expires_at <= clock_timestamp() THEN
                RAISE EXCEPTION 'an expired lease cannot be renewed'
                    USING ERRCODE = 'check_violation';
            END IF;
            RETURN NEW;
        END
        $$
    """)
    # PostgreSQL calls the BEFORE ROW trigger after the UPDATE has locked the row and
    # rechecked concurrent updates. Keep the epoch and owner checks after row constraints.
    op.execute("""
        CREATE TRIGGER jobs_validate_lease_expiry
        BEFORE UPDATE OF lease_expires_at ON jobs
        FOR EACH ROW WHEN (
            OLD.state = 'RUNNING' AND NEW.state = 'RUNNING'
            AND NEW.lease_expires_at > OLD.lease_expires_at
        )
        EXECUTE FUNCTION taskrail_check_lease_expiry()
    """)


def downgrade() -> None:
    op.execute("DROP TRIGGER jobs_validate_lease_expiry ON jobs")
    op.execute("DROP FUNCTION taskrail_check_lease_expiry()")
    _replace_lease_guard(check_expiry=True)


def _replace_lease_guard(*, check_expiry: bool) -> None:
    expiry_check = (
        """
                ELSIF NEW.lease_expires_at > OLD.lease_expires_at
                    AND OLD.lease_expires_at <= statement_timestamp() THEN
                    RAISE EXCEPTION 'an expired lease cannot be renewed'
                        USING ERRCODE = 'check_violation';
    """
        if check_expiry
        else ""
    )
    op.execute(f"""
        CREATE OR REPLACE FUNCTION taskrail_check_lease() RETURNS trigger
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
                        USING ERRCODE = 'check_violation';{expiry_check}
                END IF;
            END IF;
            RETURN NEW;
        END
        $$
    """)
