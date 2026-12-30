"""Binding of trusted handler functions to declared task versions."""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from taskrail_core.domain.tasks import TaskManifest, TaskRef, TaskSpec


@dataclass(frozen=True, slots=True)
class TaskContext:
    """Identity of the running attempt.

    Handlers can use ``job_id`` to deduplicate external side effects.
    """

    job_id: UUID
    attempt_no: int


# The input type is Any because each handler takes its own TaskInput subclass; register()
# is only ever called by trusted code and the executor validates before calling.
type Handler = Callable[[Any, TaskContext], object | Awaitable[object]]


class TaskError(Exception):
    """Signal an expected handler failure. TaskRail discards the exception message.

    The attempt is retried under the job's retry policy, like one that raised any other error.
    """


class PermanentTaskError(TaskError):
    """Signal a failure that another attempt cannot fix. The job goes to DEAD at once."""


@dataclass(frozen=True, slots=True)
class RegisteredTask:
    spec: TaskSpec
    handler: Handler


class HandlerRegistry:
    """The handlers this worker can run. It claims only these exact versions."""

    def __init__(self, manifest: TaskManifest) -> None:
        self._manifest = manifest
        self._tasks: dict[TaskRef, RegisteredTask] = {}

    @property
    def refs(self) -> frozenset[TaskRef]:
        return frozenset(self._tasks)

    @property
    def handler_modules(self) -> frozenset[str]:
        return frozenset(task.handler.__module__ for task in self._tasks.values())

    def register[H: Handler](self, ref: TaskRef) -> Callable[[H], H]:
        """Bind a handler, which must be a module-level function to run in its own process."""
        spec = self._manifest.resolve(ref.name, ref.version)
        if ref in self._tasks:
            raise ValueError(f"handler for {ref} is already registered")

        def decorate(handler: H) -> H:
            self._tasks[ref] = RegisteredTask(spec, handler)
            return handler

        return decorate

    def __getitem__(self, ref: TaskRef) -> RegisteredTask:
        return self._tasks[ref]
