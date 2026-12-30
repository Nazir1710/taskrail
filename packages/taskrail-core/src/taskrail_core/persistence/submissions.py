"""Durable job submission and redrive."""

from collections.abc import Mapping
from dataclasses import asdict, dataclass
from uuid import UUID, uuid4

from pydantic import JsonValue
from sqlalchemy import func
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from taskrail_core.domain.errors import IdempotencyConflictError, JobStateConflictError
from taskrail_core.domain.jobs import JobEventType, JobState
from taskrail_core.domain.json_values import canonical_hash
from taskrail_core.domain.submission import JobSubmission
from taskrail_core.domain.tasks import TaskManifest
from taskrail_core.persistence.events import JobEvent, append_job_events
from taskrail_core.persistence.models import IdempotencyKey, Job
from taskrail_core.telemetry.tracing import current_trace_parent

SUBMIT_JOB_ACTION = "jobs.submit"
REDRIVE_JOB_ACTION = "jobs.redrive"


@dataclass(frozen=True, slots=True)
class IdempotencyScope:
    principal: str
    key: str


@dataclass(frozen=True, slots=True)
class SubmittedJob:
    job: Job
    replayed: bool


async def submit_job(
    session: AsyncSession,
    submission: JobSubmission,
    *,
    idempotency: IdempotencyScope | None = None,
) -> SubmittedJob:
    """Insert the job, its first event and its idempotency key in the caller's transaction.

    The job is durable only once the caller commits; do not acknowledge it before that.
    """
    job_id = uuid4()
    if idempotency is not None:
        existing = await reserve_idempotency_key(
            session,
            idempotency,
            action=SUBMIT_JOB_ACTION,
            request_hash=submission.request_hash(),
            resource_id=job_id,
        )
        if existing is not None:
            return SubmittedJob(await session.get_one(Job, existing), replayed=True)
    return SubmittedJob(await insert_job(session, submission, job_id=job_id), replayed=False)


async def redrive_job(
    session: AsyncSession,
    manifest: TaskManifest,
    job_id: UUID,
    *,
    idempotency: IdempotencyScope | None = None,
) -> SubmittedJob | None:
    """Submit a new job with the task, input and policy of a DEAD one.

    Returns ``None`` if the job does not exist. The original is only read: its outcome and
    history stay as they are, and the new job starts with a full attempt budget. No lock is
    needed because a DEAD job never changes.
    """
    original = await session.get(Job, job_id)
    if original is None:
        return None
    if original.state != JobState.DEAD:
        raise JobStateConflictError(
            f"only a DEAD job can be redriven, this one is {original.state}"
        )
    if original.workflow_run_id is not None:
        raise JobStateConflictError(
            "a workflow node cannot be redriven, rerun its workflow run instead"
        )
    new_id = uuid4()
    if idempotency is not None:
        existing = await reserve_idempotency_key(
            session,
            idempotency,
            action=REDRIVE_JOB_ACTION,
            request_hash=canonical_hash({"job_id": str(job_id)}),
            resource_id=new_id,
        )
        if existing is not None:
            return SubmittedJob(await session.get_one(Job, existing), replayed=True)
    task = manifest.resolve(original.task_name, original.task_version).ref
    submission = JobSubmission(task, original.queue, original.input, original.policy)
    job = await insert_job(
        session,
        submission,
        job_id=new_id,
        original_job_id=job_id,
        metadata={"original_job_id": str(job_id)},
    )
    return SubmittedJob(job, replayed=False)


async def insert_job(
    session: AsyncSession,
    submission: JobSubmission,
    *,
    job_id: UUID,
    original_job_id: UUID | None = None,
    metadata: Mapping[str, JsonValue] | None = None,
) -> Job:
    """Insert a READY job and its first event."""
    job = Job(
        id=job_id,
        task_name=submission.task.name,
        task_version=submission.task.version,
        queue=submission.queue,
        input=submission.input,
        # A time in the past must not put the job ahead of others that are already waiting.
        # PostgreSQL's greatest() ignores NULL.
        available_at=func.greatest(submission.run_at, func.statement_timestamp()),
        original_job_id=original_job_id,
        trace_parent=current_trace_parent(),
        **asdict(submission.policy),
    )
    session.add(job)
    await session.flush()
    await append_job_events(
        session,
        [
            JobEvent(
                job_id,
                JobEventType.SUBMITTED,
                {"task": str(submission.task), "queue": submission.queue, **(metadata or {})},
            )
        ],
    )
    return job


async def reserve_idempotency_key(
    session: AsyncSession,
    scope: IdempotencyScope,
    *,
    action: str,
    request_hash: str,
    resource_id: UUID,
) -> UUID | None:
    """Bind the key to ``resource_id``, or return the resource it is already bound to.

    Raises ``IdempotencyConflictError`` if the key was used for a different request.
    """
    # The primary key is the arbiter. If another transaction holds the same key this insert
    # waits for it: DO NOTHING if it commits, a normal insert if it rolls back.
    inserted = await session.scalar(
        insert(IdempotencyKey)
        .values(
            principal=scope.principal,
            action=action,
            key=scope.key,
            request_hash=request_hash,
            resource_id=resource_id,
        )
        .on_conflict_do_nothing()
        .returning(IdempotencyKey.resource_id)
    )
    if inserted is not None:
        return None
    record = await session.get_one(IdempotencyKey, (scope.principal, action, scope.key))
    if record.request_hash != request_hash:
        raise IdempotencyConflictError("idempotency key was already used for a different request")
    return record.resource_id
