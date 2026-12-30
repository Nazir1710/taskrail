"""Task identity, declared task contracts and the approved manifest."""

import re
from collections.abc import Iterable, Iterator
from dataclasses import dataclass

from pydantic import BaseModel, ConfigDict

from taskrail_core.domain.errors import UnknownTaskError

TASK_NAME_PATTERN = r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)*$"
TASK_NAME_MAX_LENGTH = 100
TASK_VERSION_MAX = 32767
QUEUE_PATTERN = r"^[a-z0-9][a-z0-9_.-]*$"
QUEUE_MAX_LENGTH = 63


class TaskInput(BaseModel):
    """Base class for task input models. Unknown fields are rejected, not ignored."""

    model_config = ConfigDict(extra="forbid", frozen=True)


@dataclass(frozen=True, slots=True, order=True)
class TaskRef:
    """An exact task name and version. Versions are never resolved implicitly."""

    name: str
    version: int

    def __post_init__(self) -> None:
        if len(self.name) > TASK_NAME_MAX_LENGTH or not re.fullmatch(TASK_NAME_PATTERN, self.name):
            raise ValueError(f"invalid task name: {self.name!r}")
        if not 1 <= self.version <= TASK_VERSION_MAX:
            raise ValueError(f"task version must be between 1 and {TASK_VERSION_MAX}")

    def __str__(self) -> str:
        return f"{self.name}@v{self.version}"


@dataclass(frozen=True, slots=True)
class TaskSpec:
    """The contract for one task version, shared by the API and the workers."""

    ref: TaskRef
    input_model: type[TaskInput]
    description: str


class TaskManifest:
    """Immutable set of declared tasks: the only tasks the API will accept."""

    def __init__(self, specs: Iterable[TaskSpec]) -> None:
        self._specs: dict[TaskRef, TaskSpec] = {}
        for spec in specs:
            if spec.ref in self._specs:
                raise ValueError(f"task {spec.ref} is declared twice")
            self._specs[spec.ref] = spec

    def __contains__(self, ref: object) -> bool:
        return ref in self._specs

    def __iter__(self) -> Iterator[TaskSpec]:
        return iter(self._specs.values())

    def __len__(self) -> int:
        return len(self._specs)

    def resolve(self, name: str, version: int) -> TaskSpec:
        for ref, spec in self._specs.items():
            if ref.name == name and ref.version == version:
                return spec
        raise UnknownTaskError(f"task {name!r} version {version} is not registered")
