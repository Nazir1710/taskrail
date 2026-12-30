"""SQLAlchemy mappings for the TaskRail schema.

The Alembic migration is what creates the schema; integration tests check that these
mappings and the migrated database agree, including constraint names.
"""

from dataclasses import fields
from datetime import datetime, timedelta
from uuid import UUID, uuid4

from pydantic import JsonValue
from sqlalchemy import (
    CheckConstraint,
    DateTime,
    Double,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    Interval,
    MetaData,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from taskrail_core.domain.auth import CREDENTIAL_NAME_MAX_LENGTH, KEY_HINT_LENGTH
from taskrail_core.domain.cron import CRON_MAX_LENGTH, MISFIRE_GRACE_SECONDS_MAX
from taskrail_core.domain.policy import (
    MAX_ATTEMPTS_LIMIT,
    PRIORITY_MAX,
    PRIORITY_MIN,
    RETRY_DELAY_SECONDS_MAX,
    TIMEOUT_SECONDS_MAX,
    TIMEOUT_SECONDS_MIN,
    ExecutionPolicy,
)
from taskrail_core.domain.tasks import TASK_NAME_MAX_LENGTH
from taskrail_core.domain.workflows import NODE_ID_MAX_LENGTH

NAMING_CONVENTION = {
    "ix": "ix_%(table_name)s_%(column_0_N_name)s",
    "uq": "uq_%(table_name)s_%(column_0_N_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING_CONVENTION)


class PolicyColumns:
    """The fields of ``ExecutionPolicy``, stored on jobs and on the schedules that create them."""

    priority: Mapped[int] = mapped_column(SmallInteger, server_default=text("0"))
    max_attempts: Mapped[int] = mapped_column(SmallInteger, server_default=text("5"))
    timeout_seconds: Mapped[float] = mapped_column(Double, server_default=text("60"))
    retry_initial_delay_seconds: Mapped[float] = mapped_column(Double, server_default=text("1"))
    retry_max_delay_seconds: Mapped[float] = mapped_column(Double, server_default=text("300"))

    @property
    def policy(self) -> ExecutionPolicy:
        return ExecutionPolicy(
            **{field.name: getattr(self, field.name) for field in fields(ExecutionPolicy)}
        )


def _policy_constraints() -> tuple[CheckConstraint, ...]:
    return (
        CheckConstraint(
            f"priority BETWEEN {PRIORITY_MIN} AND {PRIORITY_MAX}", name="priority_range"
        ),
        # BETWEEN also refuses NaN, which PostgreSQL sorts above every other number.
        CheckConstraint(
            f"timeout_seconds BETWEEN {TIMEOUT_SECONDS_MIN:g} AND {TIMEOUT_SECONDS_MAX:g}",
            name="timeout_range",
        ),
        CheckConstraint(
            "retry_initial_delay_seconds BETWEEN 0 AND retry_max_delay_seconds"
            f" AND retry_max_delay_seconds <= {RETRY_DELAY_SECONDS_MAX:g}",
            name="retry_delay_range",
        ),
    )


TRACE_PARENT_LENGTH = 55


def _trace_parent_constraint() -> CheckConstraint:
    return CheckConstraint(
        "trace_parent ~ '^00-[0-9a-f]{32}-[0-9a-f]{16}-[0-9a-f]{2}$'", name="trace_parent_w3c"
    )


class Job(PolicyColumns, Base):
    __tablename__ = "jobs"
    __table_args__ = (
        *_policy_constraints(),
        _trace_parent_constraint(),
        CheckConstraint(
            "state IN ('BLOCKED', 'READY', 'RUNNING', 'SUCCEEDED', 'DEAD', 'SKIPPED', 'CANCELLED')",
            name="state_known",
        ),
        CheckConstraint("task_version >= 1", name="task_version_positive"),
        CheckConstraint(
            "attempt_count >= 0 AND lease_epoch >= attempt_count", name="counters_valid"
        ),
        CheckConstraint(
            "attempt_count <= max_attempts AND (state <> 'READY' OR attempt_count < max_attempts)",
            name="attempt_budget",
        ),
        CheckConstraint(
            "(state = 'RUNNING') = (lease_owner IS NOT NULL)"
            " AND (state = 'RUNNING') = (lease_expires_at IS NOT NULL)",
            name="lease_iff_running",
        ),
        CheckConstraint(
            "state NOT IN ('RUNNING', 'SUCCEEDED') OR attempt_count >= 1",
            name="executed_has_attempt",
        ),
        CheckConstraint(
            "(state IN ('SUCCEEDED', 'DEAD', 'SKIPPED', 'CANCELLED')) = (finished_at IS NOT NULL)",
            name="finished_iff_terminal",
        ),
        CheckConstraint(
            "(state = 'SUCCEEDED') = (result IS NOT NULL)", name="result_iff_succeeded"
        ),
        CheckConstraint("(state = 'DEAD') = (error_code IS NOT NULL)", name="error_iff_dead"),
        # A requested cancellation leaves CANCELLED as the only way for the job to end.
        CheckConstraint(
            "CASE WHEN cancel_requested_at IS NULL THEN state <> 'CANCELLED'"
            " ELSE state IN ('RUNNING', 'CANCELLED') END",
            name="cancellation_consistent",
        ),
        CheckConstraint("original_job_id <> id", name="original_is_another_job"),
        UniqueConstraint("workflow_run_id", "node_id"),
        CheckConstraint("(workflow_run_id IS NULL) = (node_id IS NULL)", name="node_iff_workflow"),
        CheckConstraint(
            "state NOT IN ('BLOCKED', 'SKIPPED')"
            " OR (workflow_run_id IS NOT NULL AND attempt_count = 0)",
            name="node_states",
        ),
        CheckConstraint(
            "input IS NOT NULL OR (workflow_run_id IS NOT NULL AND attempt_count = 0"
            " AND state NOT IN ('READY', 'RUNNING', 'SUCCEEDED'))",
            name="input_known",
        ),
        # Matches the claim query: equality on queue, then its exact ORDER BY.
        Index(
            "ix_jobs_ready",
            "queue",
            text("priority DESC"),
            "available_at",
            "id",
            postgresql_where=text("state = 'READY'"),
        ),
        Index(
            "ix_jobs_lease_expiry",
            "lease_expires_at",
            "id",
            postgresql_where=text("state = 'RUNNING'"),
        ),
        Index("ix_jobs_created_at_id", "created_at", "id"),
        Index("ix_jobs_state_created_at_id", "state", "created_at", "id"),
        Index(
            "ix_jobs_original_job_id",
            "original_job_id",
            postgresql_where=text("original_job_id IS NOT NULL"),
        ),
        # For the statistics of a recent time window.
        Index(
            "ix_jobs_finished_at",
            "finished_at",
            postgresql_where=text("finished_at IS NOT NULL"),
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    task_name: Mapped[str] = mapped_column(String(100))
    task_version: Mapped[int] = mapped_column(SmallInteger)
    queue: Mapped[str] = mapped_column(String(63))
    # SQL NULL while a workflow node waits for the outputs that its input refers to.
    input: Mapped[JsonValue] = mapped_column(JSONB, nullable=True)
    # A handler that returns None is stored as JSON null, which is distinct from SQL NULL.
    result: Mapped[JsonValue] = mapped_column(JSONB, nullable=True)
    state: Mapped[str] = mapped_column(String(16), server_default=text("'READY'"))
    available_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    attempt_count: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    lease_epoch: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    lease_owner: Mapped[UUID | None]
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    error_code: Mapped[str | None] = mapped_column(String(64))
    cancel_requested_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # The DEAD job that this one was redriven from.
    original_job_id: Mapped[UUID | None] = mapped_column(ForeignKey("jobs.id", ondelete="RESTRICT"))
    # Both are set if the job is a node of a workflow run.
    workflow_run_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("workflow_runs.id", ondelete="RESTRICT")
    )
    node_id: Mapped[str | None] = mapped_column(String(NODE_ID_MAX_LENGTH))
    # W3C trace context of the submission. NULL if it was not traced.
    trace_parent: Mapped[str | None] = mapped_column(String(TRACE_PARENT_LENGTH))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class JobAttempt(Base):
    __tablename__ = "job_attempts"
    __table_args__ = (
        UniqueConstraint("job_id", "attempt_no"),
        UniqueConstraint("job_id", "lease_epoch"),
        CheckConstraint("attempt_no >= 1 AND lease_epoch >= 1", name="counters_positive"),
        CheckConstraint(
            "outcome IN ('SUCCEEDED', 'FAILED', 'EXPIRED', 'CANCELLED')", name="outcome_known"
        ),
        CheckConstraint("(outcome IS NULL) = (finished_at IS NULL)", name="outcome_iff_finished"),
        CheckConstraint(
            "(outcome IS NOT DISTINCT FROM 'FAILED') = (error_code IS NOT NULL)",
            name="error_iff_failed",
        ),
        CheckConstraint(
            "error_detail IS NULL"
            " OR (error_code IS NOT NULL AND char_length(error_detail) <= 2000)",
            name="error_detail_bounded",
        ),
        Index(
            "uq_job_attempts_open",
            "job_id",
            unique=True,
            postgresql_where=text("finished_at IS NULL"),
        ),
        Index(
            "ix_job_attempts_finished_at",
            "finished_at",
            postgresql_where=text("finished_at IS NOT NULL"),
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    job_id: Mapped[UUID] = mapped_column(ForeignKey("jobs.id", ondelete="RESTRICT"))
    attempt_no: Mapped[int] = mapped_column(Integer)
    lease_epoch: Mapped[int] = mapped_column(Integer)
    worker_id: Mapped[UUID]
    claimed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    outcome: Mapped[str | None] = mapped_column(String(16))
    error_code: Mapped[str | None] = mapped_column(String(64))
    error_detail: Mapped[str | None] = mapped_column(Text)


class ExecutionEvent(Base):
    __tablename__ = "execution_events"
    __table_args__ = (
        UniqueConstraint("entity_type", "entity_id", "entity_sequence"),
        CheckConstraint("entity_type IN ('job', 'workflow_run')", name="entity_type_known"),
        CheckConstraint("entity_sequence >= 1", name="entity_sequence_positive"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    entity_type: Mapped[str] = mapped_column(String(32))
    entity_id: Mapped[UUID]
    entity_sequence: Mapped[int] = mapped_column(Integer)
    event_type: Mapped[str] = mapped_column(String(64))
    event_metadata: Mapped[dict[str, JsonValue]] = mapped_column("metadata", JSONB)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class Schedule(PolicyColumns, Base):
    """A cron expression in UTC and the job to submit at each of its occurrences."""

    __tablename__ = "schedules"
    __table_args__ = (
        *_policy_constraints(),
        CheckConstraint("task_version >= 1", name="task_version_positive"),
        CheckConstraint(
            f"max_attempts BETWEEN 1 AND {MAX_ATTEMPTS_LIMIT}", name="max_attempts_range"
        ),
        CheckConstraint(
            f"misfire_grace_seconds BETWEEN 0 AND {MISFIRE_GRACE_SECONDS_MAX:g}",
            name="misfire_grace_range",
        ),
        CheckConstraint("enabled = (next_due_at IS NOT NULL)", name="due_iff_enabled"),
        Index("ix_schedules_due", "next_due_at", "id", postgresql_where=text("enabled")),
        Index("ix_schedules_created_at_id", "created_at", "id"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    task_name: Mapped[str] = mapped_column(String(100))
    task_version: Mapped[int] = mapped_column(SmallInteger)
    queue: Mapped[str] = mapped_column(String(63))
    input: Mapped[JsonValue] = mapped_column(JSONB, nullable=False)
    cron_expression: Mapped[str] = mapped_column(String(CRON_MAX_LENGTH))
    misfire_grace_seconds: Mapped[float] = mapped_column(Double)
    enabled: Mapped[bool]
    next_due_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ScheduleOccurrence(Base):
    """Proof that a scheduled time was dispatched. The primary key allows it only once."""

    __tablename__ = "schedule_occurrences"
    __table_args__ = (UniqueConstraint("job_id"),)

    schedule_id: Mapped[UUID] = mapped_column(
        ForeignKey("schedules.id", ondelete="RESTRICT"), primary_key=True
    )
    scheduled_for: Mapped[datetime] = mapped_column(DateTime(timezone=True), primary_key=True)
    job_id: Mapped[UUID] = mapped_column(ForeignKey("jobs.id", ondelete="RESTRICT"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class WorkflowDefinition(Base):
    """One published version of a workflow. It never changes."""

    __tablename__ = "workflow_definitions"
    __table_args__ = (
        UniqueConstraint("name", "version"),
        CheckConstraint("version >= 1", name="version_positive"),
        CheckConstraint("jsonb_typeof(nodes) = 'array' AND nodes <> '[]'", name="nodes_present"),
        CheckConstraint("content_hash ~ '^[0-9a-f]{64}$'", name="content_hash_sha256"),
        Index("ix_workflow_definitions_created_at_id", "created_at", "id"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    name: Mapped[str] = mapped_column(String(TASK_NAME_MAX_LENGTH))
    version: Mapped[int] = mapped_column(SmallInteger)
    # See domain.workflows.WorkflowDefinition.content.
    nodes: Mapped[list[JsonValue]] = mapped_column(JSONB)
    content_hash: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class WorkflowRun(Base):
    """One execution of a workflow definition. Its nodes are rows in ``jobs``."""

    __tablename__ = "workflow_runs"
    __table_args__ = (
        CheckConstraint(
            "state IN ('RUNNING', 'SUCCEEDED', 'FAILED', 'CANCELLED')", name="state_known"
        ),
        CheckConstraint(
            "(state <> 'RUNNING') = (finished_at IS NOT NULL)", name="finished_iff_terminal"
        ),
        CheckConstraint(
            "CASE WHEN cancel_requested_at IS NULL THEN state <> 'CANCELLED'"
            " ELSE state IN ('RUNNING', 'CANCELLED') END",
            name="cancellation_consistent",
        ),
        CheckConstraint("original_run_id <> id", name="original_is_another_run"),
        _trace_parent_constraint(),
        # Matches the reconciler's scan: the run that was visited longest ago comes first.
        Index(
            "ix_workflow_runs_active",
            "last_reconciled_at",
            "id",
            postgresql_where=text("state = 'RUNNING'"),
        ),
        Index("ix_workflow_runs_created_at_id", "created_at", "id"),
        Index("ix_workflow_runs_definition_id_created_at_id", "definition_id", "created_at", "id"),
        Index(
            "ix_workflow_runs_original_run_id",
            "original_run_id",
            postgresql_where=text("original_run_id IS NOT NULL"),
        ),
        Index(
            "ix_workflow_runs_finished_at",
            "finished_at",
            postgresql_where=text("finished_at IS NOT NULL"),
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    definition_id: Mapped[UUID] = mapped_column(
        ForeignKey("workflow_definitions.id", ondelete="RESTRICT")
    )
    state: Mapped[str] = mapped_column(String(16), server_default=text("'RUNNING'"))
    graph_materialized: Mapped[bool] = mapped_column(server_default=text("false"))
    input: Mapped[JsonValue] = mapped_column(JSONB, nullable=False)
    cancel_requested_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # The finished run that this one repeats.
    original_run_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("workflow_runs.id", ondelete="RESTRICT")
    )
    trace_parent: Mapped[str | None] = mapped_column(String(TRACE_PARENT_LENGTH))
    last_reconciled_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class WorkflowEdge(Base):
    """The child node must wait until the parent node has succeeded."""

    __tablename__ = "workflow_edges"
    __table_args__ = (
        ForeignKeyConstraint(
            ["workflow_run_id", "child_node_id"],
            ["jobs.workflow_run_id", "jobs.node_id"],
            name="fk_workflow_edges_child_jobs",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["workflow_run_id", "parent_node_id"],
            ["jobs.workflow_run_id", "jobs.node_id"],
            name="fk_workflow_edges_parent_jobs",
            ondelete="RESTRICT",
        ),
        CheckConstraint("child_node_id <> parent_node_id", name="not_to_itself"),
    )

    workflow_run_id: Mapped[UUID] = mapped_column(primary_key=True)
    child_node_id: Mapped[str] = mapped_column(String(NODE_ID_MAX_LENGTH), primary_key=True)
    parent_node_id: Mapped[str] = mapped_column(String(NODE_ID_MAX_LENGTH), primary_key=True)


class IdempotencyKey(Base):
    __tablename__ = "idempotency_keys"
    __table_args__ = (
        CheckConstraint("char_length(key) BETWEEN 1 AND 255", name="key_length"),
        CheckConstraint("request_hash ~ '^[0-9a-f]{64}$'", name="request_hash_sha256"),
    )

    principal: Mapped[str] = mapped_column(String(100), primary_key=True)
    action: Mapped[str] = mapped_column(String(64), primary_key=True)
    key: Mapped[str] = mapped_column(String(255), primary_key=True)
    request_hash: Mapped[str] = mapped_column(String(64))
    # Not a foreign key: a job, a schedule or a workflow run, depending on the action.
    resource_id: Mapped[UUID]
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Worker(Base):
    """One incarnation of a worker process. A restarted worker is a new row."""

    __tablename__ = "workers"
    __table_args__ = (
        CheckConstraint("slots >= 1", name="slots_positive"),
        CheckConstraint("liveness_timeout > interval '0'", name="liveness_timeout_positive"),
        Index("ix_workers_started_at_incarnation_id", "started_at", "incarnation_id"),
    )

    incarnation_id: Mapped[UUID] = mapped_column(primary_key=True)
    label: Mapped[str] = mapped_column(String(100))
    queues: Mapped[list[str]] = mapped_column(JSONB)
    tasks: Mapped[list[dict[str, JsonValue]]] = mapped_column(JSONB)
    slots: Mapped[int] = mapped_column(SmallInteger)
    # Stored per worker because heartbeat intervals can differ between deployments.
    liveness_timeout: Mapped[timedelta] = mapped_column(Interval)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    last_heartbeat_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    shutdown_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ApiCredential(Base):
    """An identity and its role. Only hashes of its key are stored.

    After a rotation the previous key can stay valid for a while. A revoked credential never
    changes again.
    """

    __tablename__ = "api_credentials"
    __table_args__ = (
        CheckConstraint(
            "role IN ('viewer', 'submitter', 'operator', 'administrator')", name="role_known"
        ),
        CheckConstraint("char_length(name) >= 1", name="name_present"),
        CheckConstraint("secret_hash ~ '^[0-9a-f]{64}$'", name="secret_hash_sha256"),
        CheckConstraint(
            "previous_secret_hash ~ '^[0-9a-f]{64}$'", name="previous_secret_hash_sha256"
        ),
        CheckConstraint(
            "(previous_secret_hash IS NULL) = (previous_valid_until IS NULL)",
            name="previous_secret_expires",
        ),
        CheckConstraint("expires_at > created_at", name="expires_after_creation"),
        UniqueConstraint("secret_hash"),
        UniqueConstraint("previous_secret_hash"),
        Index(
            "uq_api_credentials_active_name",
            "name",
            unique=True,
            postgresql_where=text("revoked_at IS NULL"),
        ),
        Index("ix_api_credentials_created_at_id", "created_at", "id"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    name: Mapped[str] = mapped_column(String(CREDENTIAL_NAME_MAX_LENGTH))
    role: Mapped[str] = mapped_column(String(16))
    key_hint: Mapped[str] = mapped_column(String(4 + KEY_HINT_LENGTH))
    secret_hash: Mapped[str] = mapped_column(String(64))
    previous_secret_hash: Mapped[str | None] = mapped_column(String(64))
    previous_valid_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    rotated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Updated at most once a minute.
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class BrowserSession(Base):
    """A signed-in browser. It has the role of its credential and ends with it at the latest."""

    __tablename__ = "browser_sessions"
    __table_args__ = (
        CheckConstraint("token_hash ~ '^[0-9a-f]{64}$'", name="token_hash_sha256"),
        CheckConstraint("expires_at > created_at", name="expires_after_creation"),
        UniqueConstraint("token_hash"),
        Index("ix_browser_sessions_credential_id", "credential_id"),
        Index("ix_browser_sessions_expires_at", "expires_at"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    credential_id: Mapped[UUID] = mapped_column(
        ForeignKey("api_credentials.id", ondelete="RESTRICT")
    )
    token_hash: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    last_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
