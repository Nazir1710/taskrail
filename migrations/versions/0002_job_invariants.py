"""Enforce Phase 1 job transitions and active attempt ownership."""

from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("LOCK TABLE jobs, job_attempts IN SHARE ROW EXCLUSIVE MODE")
    op.execute("""
        DO $$
        BEGIN
            IF EXISTS (
                SELECT 1 FROM jobs j
                LEFT JOIN job_attempts a ON a.job_id = j.id AND a.finished_at IS NULL
                WHERE (j.state = 'RUNNING') <> (a.id IS NOT NULL)
                   OR (a.id IS NOT NULL AND (
                       a.attempt_no IS DISTINCT FROM j.attempt_count
                       OR a.lease_epoch IS DISTINCT FROM j.lease_epoch
                       OR a.worker_id IS DISTINCT FROM j.lease_owner
                   ))
            ) THEN
                RAISE EXCEPTION 'existing open attempt does not match job'
                    USING ERRCODE = 'check_violation';
            END IF;
        END
        $$
    """)
    op.execute("""
        CREATE FUNCTION taskrail_check_job_transition() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            IF TG_OP = 'INSERT' THEN
                IF NEW.state = 'READY' THEN
                    RETURN NULL;
                END IF;
            ELSIF OLD.state = NEW.state
                OR (OLD.state = 'READY' AND NEW.state = 'RUNNING')
                OR (OLD.state = 'RUNNING' AND NEW.state IN ('SUCCEEDED', 'DEAD')) THEN
                RETURN NULL;
            END IF;
            RAISE EXCEPTION 'invalid job state transition'
                USING ERRCODE = 'check_violation';
        END
        $$
    """)
    op.execute("""
        CREATE TRIGGER jobs_validate_transition AFTER INSERT OR UPDATE OF state ON jobs
        FOR EACH ROW EXECUTE FUNCTION taskrail_check_job_transition()
    """)
    # Claims and completions update both tables. Validate their final state at commit.
    # Take the job lock even when a direct write changed only an attempt.
    op.execute("""
        CREATE FUNCTION taskrail_check_open_attempt() RETURNS trigger
        LANGUAGE plpgsql AS $$
        DECLARE
            affected uuid[];
            job_row record;
            attempt_row record;
            has_open_attempt boolean;
        BEGIN
            IF TG_TABLE_NAME = 'jobs' THEN
                affected := ARRAY[NEW.id];
            ELSIF TG_OP = 'INSERT' THEN
                affected := ARRAY[NEW.job_id];
            ELSIF TG_OP = 'DELETE' THEN
                affected := ARRAY[OLD.job_id];
            ELSE
                affected := ARRAY[OLD.job_id, NEW.job_id];
            END IF;

            FOR job_row IN
                SELECT id, state, attempt_count, lease_epoch, lease_owner FROM jobs
                WHERE id = ANY(affected) ORDER BY id FOR NO KEY UPDATE
            LOOP
                SELECT attempt_no, lease_epoch, worker_id INTO attempt_row
                FROM job_attempts WHERE job_id = job_row.id AND finished_at IS NULL;
                has_open_attempt := FOUND;
                IF (job_row.state = 'RUNNING') <> has_open_attempt
                   OR (has_open_attempt AND (
                       attempt_row.attempt_no IS DISTINCT FROM job_row.attempt_count
                       OR attempt_row.lease_epoch IS DISTINCT FROM job_row.lease_epoch
                       OR attempt_row.worker_id IS DISTINCT FROM job_row.lease_owner
                   )) THEN
                    RAISE EXCEPTION 'open attempt does not match job'
                        USING ERRCODE = 'check_violation';
                END IF;
            END LOOP;
            RETURN NULL;
        END
        $$
    """)
    op.execute("""
        CREATE CONSTRAINT TRIGGER jobs_match_open_attempt
        AFTER INSERT OR UPDATE OF state, attempt_count, lease_epoch, lease_owner ON jobs
        DEFERRABLE INITIALLY DEFERRED
        FOR EACH ROW EXECUTE FUNCTION taskrail_check_open_attempt()
    """)
    op.execute("""
        CREATE CONSTRAINT TRIGGER attempts_match_job
        AFTER INSERT OR UPDATE OR DELETE ON job_attempts DEFERRABLE INITIALLY DEFERRED
        FOR EACH ROW EXECUTE FUNCTION taskrail_check_open_attempt()
    """)


def downgrade() -> None:
    op.execute("DROP TRIGGER attempts_match_job ON job_attempts")
    op.execute("DROP TRIGGER jobs_match_open_attempt ON jobs")
    op.execute("DROP TRIGGER jobs_validate_transition ON jobs")
    op.execute("DROP FUNCTION taskrail_check_open_attempt()")
    op.execute("DROP FUNCTION taskrail_check_job_transition()")
