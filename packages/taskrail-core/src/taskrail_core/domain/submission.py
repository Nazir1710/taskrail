"""Validation of job submissions against the task manifest."""

from dataclasses import dataclass, field
from datetime import UTC, datetime

from pydantic import JsonValue, ValidationError

from taskrail_core.domain.errors import InvalidJsonValueError, InvalidTaskInputError
from taskrail_core.domain.json_values import canonical_hash, ensure_storable_json
from taskrail_core.domain.policy import DEFAULT_POLICY, ExecutionPolicy
from taskrail_core.domain.tasks import TaskManifest, TaskRef, TaskSpec


@dataclass(frozen=True, slots=True)
class JobSubmission:
    """A validated request to run one registered task. Build it with ``prepare_submission``."""

    task: TaskRef
    queue: str
    input: JsonValue = field(repr=False)
    policy: ExecutionPolicy = DEFAULT_POLICY
    run_at: datetime | None = None

    def request_hash(self) -> str:
        """Fingerprint used to detect an idempotency key reused for a different request.

        Options left at their default are not part of it, so that keys stored before an option
        existed still match.
        """
        request: dict[str, object] = {
            "task_name": self.task.name,
            "task_version": self.task.version,
            "queue": self.queue,
            "input": self.input,
            **self.policy.changed_fields(),
        }
        if self.run_at is not None:
            request["run_at"] = self.run_at.astimezone(UTC).isoformat()
        return canonical_hash(request)


def prepare_submission(
    manifest: TaskManifest,
    *,
    task_name: str,
    task_version: int,
    queue: str,
    task_input: object,
    max_input_bytes: int,
    policy: ExecutionPolicy = DEFAULT_POLICY,
    run_at: datetime | None = None,
) -> JobSubmission:
    """Validate a submission.

    The input is stored as submitted rather than as re-serialized by the input model, so
    the durable record shows exactly what the caller asked for.
    """
    spec = manifest.resolve(task_name, task_version)
    stored = validate_input(spec, task_input, max_bytes=max_input_bytes)
    return JobSubmission(spec.ref, queue, stored, policy, run_at)


def validate_input(spec: TaskSpec, task_input: object, *, max_bytes: int) -> JsonValue:
    """Return a storable copy of ``task_input`` or raise ``InvalidTaskInputError``."""
    try:
        stored = ensure_storable_json(task_input, max_bytes=max_bytes)
    except InvalidJsonValueError as exc:
        raise InvalidTaskInputError(str(exc)) from exc
    if problems := input_problems(spec, stored):
        raise InvalidTaskInputError(f"input does not match {spec.ref}", problems)
    return stored


def input_problems(spec: TaskSpec, task_input: JsonValue) -> list[dict[str, object]]:
    """Describe how the input breaks the task's contract, without echoing any of it."""
    try:
        spec.input_model.model_validate(task_input)
    except ValidationError as exc:
        return [
            {
                "loc": [
                    "input",
                    *(error["loc"][:-1] if error["type"] == "extra_forbidden" else error["loc"]),
                ],
                "message": error["msg"],
                "type": error["type"],
            }
            for error in exc.errors(include_url=False, include_input=False, include_context=False)
        ]
    return []
