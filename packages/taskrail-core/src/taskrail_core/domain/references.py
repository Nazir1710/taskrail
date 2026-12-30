"""References in the inputs of workflow nodes.

An input is JSON in which an object of this form stands for a value that is known only later:

    {"$ref": {"source": "run_input", "path": ["customer", "id"]}}
    {"$ref": {"source": "node_output", "node": "load", "path": ["rows", 0]}}

A path is a list of object keys and array indexes. Following it is a lookup and nothing else:
there is no expression language, no default and no conversion.
"""

from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, JsonValue, TypeAdapter, ValidationError

from taskrail_core.domain.errors import (
    InvalidJsonValueError,
    InvalidWorkflowError,
    TaskRailError,
)
from taskrail_core.domain.json_values import canonical_json

REFERENCE_KEY = "$ref"
MAX_PATH_STEPS = 16

type Step = str | int
type Location = tuple[Step, ...]
type _Key = Annotated[str, Field(max_length=200, strict=True)]
type _Index = Annotated[int, Field(ge=0, strict=True)]
type _Path = Annotated[list[_Key | _Index], Field(max_length=MAX_PATH_STEPS)]


class _RunInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source: Literal["run_input"]
    path: _Path


class _NodeOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source: Literal["node_output"]
    node: str
    path: _Path


_REFERENCE: TypeAdapter[_RunInput | _NodeOutput] = TypeAdapter(
    Annotated[_RunInput | _NodeOutput, Field(discriminator="source")]
)


@dataclass(frozen=True, slots=True)
class Reference:
    """``node`` is the predecessor whose output is meant, or ``None`` for the run input."""

    node: str | None
    path: tuple[Step, ...]

    def describe(self) -> dict[str, JsonValue]:
        path: list[JsonValue] = [*self.path]
        if self.node is None:
            return {"source": "run_input", "path": path}
        return {"source": "node_output", "node": self.node, "path": path}


class ReferenceNotFoundError(TaskRailError):
    """A reference points to something that its source does not contain."""

    def __init__(self, reference: Reference) -> None:
        super().__init__("a referenced value does not exist")
        self.reference = reference


def find_references(template: JsonValue) -> list[tuple[Location, Reference]]:
    """Return every reference and where it is. Raises ``InvalidWorkflowError`` if malformed.

    ``template`` must have passed ``ensure_storable_json``, which bounds its depth.
    """
    return list(_walk(template, ()))


def _walk(value: JsonValue, location: Location) -> Iterator[tuple[Location, Reference]]:
    if isinstance(value, list):
        for index, item in enumerate(value):
            yield from _walk(item, (*location, index))
    elif isinstance(value, dict):
        if REFERENCE_KEY in value:
            yield location, _parse(value)
            return
        for key, item in value.items():
            if key.startswith("$"):
                # Reserved, so that a misspelled reference does not pass as plain data.
                raise InvalidWorkflowError("keys that start with $ are reserved for references")
            yield from _walk(item, (*location, key))


def _parse(value: dict[str, JsonValue]) -> Reference:
    if len(value) != 1:
        raise InvalidWorkflowError("a reference cannot have other keys next to it")
    try:
        parsed = _REFERENCE.validate_python(value[REFERENCE_KEY])
    except ValidationError as exc:
        raise InvalidWorkflowError("a reference is malformed") from exc
    return Reference(parsed.node if isinstance(parsed, _NodeOutput) else None, tuple(parsed.path))


def resolve(
    template: JsonValue,
    *,
    run_input: JsonValue,
    outputs: Mapping[str, JsonValue],
    max_bytes: int,
) -> JsonValue:
    """Replace every reference in a validated template by the value it points to.

    Raises ``ReferenceNotFoundError`` for a reference without a value, and
    ``InvalidJsonValueError`` as soon as the inserted values exceed ``max_bytes``. Without that
    check, many references to one large output could build an enormous input.
    """
    remaining = max_bytes

    def insert(reference: Reference) -> JsonValue:
        nonlocal remaining
        if reference.node is not None and reference.node not in outputs:
            raise ReferenceNotFoundError(reference)
        value = follow(reference, run_input if reference.node is None else outputs[reference.node])
        remaining -= len(canonical_json(value).encode("utf-8"))
        if remaining < 0:
            raise InvalidJsonValueError(f"value exceeds the limit of {max_bytes} bytes")
        return value

    def build(value: JsonValue) -> JsonValue:
        if isinstance(value, list):
            return [build(item) for item in value]
        if isinstance(value, dict):
            if REFERENCE_KEY in value:
                return insert(_parse(value))
            return {key: build(item) for key, item in value.items()}
        return value

    return build(template)


def follow(reference: Reference, value: JsonValue) -> JsonValue:
    """Return what ``reference`` points to in ``value``, the content of its source."""
    for step in reference.path:
        match step, value:
            case str(), dict() if step in value:
                value = value[step]
            case int(), list() if step < len(value):
                value = value[step]
            case _:
                raise ReferenceNotFoundError(reference)
    return value
