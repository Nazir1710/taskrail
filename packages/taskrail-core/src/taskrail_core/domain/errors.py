"""Domain errors shared by every TaskRail process."""

from uuid import UUID


class TaskRailError(Exception):
    """Base class for expected TaskRail errors."""


class IllegalTransitionError(TaskRailError):
    """A job state change that the state machine does not allow."""


class UnknownTaskError(TaskRailError):
    """The task name/version pair is not declared in the task manifest."""


class InvalidJsonValueError(TaskRailError):
    """A value cannot be stored as bounded PostgreSQL JSONB.

    The message describes the problem without echoing any of the offending data.
    """


class InvalidTaskInputError(TaskRailError):
    """Submitted input does not satisfy the declared task input model."""

    def __init__(self, message: str, details: list[dict[str, object]] | None = None) -> None:
        super().__init__(message)
        self.details = details or []


class InvalidPolicyError(TaskRailError, ValueError):
    """An execution policy is out of bounds."""


class InvalidCronError(TaskRailError, ValueError):
    """A cron expression is malformed or never due. The message does not echo it."""


class JobStateConflictError(TaskRailError):
    """The requested operation is not possible in the job's current state."""


class InvalidWorkflowError(TaskRailError):
    """A workflow definition or the input of a run was refused.

    ``details`` locate each problem. Like the message, they do not echo submitted values.
    """

    def __init__(self, message: str, details: list[dict[str, object]] | None = None) -> None:
        super().__init__(message)
        self.details = details or []


class UnknownWorkflowError(TaskRailError):
    """No workflow definition has the requested name and version."""


class WorkflowVersionConflictError(TaskRailError):
    """The workflow version is already published with another definition."""


class WorkflowStateConflictError(TaskRailError):
    """The requested operation is not possible in the workflow run's current state."""


class IdempotencyConflictError(TaskRailError):
    """An idempotency key was reused with a different request."""


class CredentialConflictError(TaskRailError):
    """The credential is revoked, or its name is taken by one that is in use."""


class QueueFullError(TaskRailError):
    """Too many jobs are waiting already. Nothing was stored."""


class StaleAttemptError(TaskRailError):
    """A completion report came from an attempt that no longer owns its job."""

    def __init__(self, job_id: UUID, lease_epoch: int) -> None:
        super().__init__(f"attempt with epoch {lease_epoch} does not own job {job_id}")
        self.job_id = job_id
        self.lease_epoch = lease_epoch
