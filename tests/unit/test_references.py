"""References are plain lookups in JSON, bounded in every direction."""

import pytest
from hypothesis import given
from hypothesis import strategies as st
from pydantic import JsonValue

from taskrail_core.domain.errors import InvalidJsonValueError, InvalidWorkflowError
from taskrail_core.domain.references import (
    Reference,
    ReferenceNotFoundError,
    find_references,
    resolve,
)
from workflow_support import output, run_input

json_values: st.SearchStrategy[JsonValue] = st.recursive(
    st.none() | st.booleans() | st.integers() | st.text(max_size=5),
    lambda inner: (
        st.lists(inner, max_size=3) | st.dictionaries(st.text(max_size=3), inner, max_size=3)
    ),
    max_leaves=10,
)


def fill(template: JsonValue, source: JsonValue, *, max_bytes: int = 10_000) -> JsonValue:
    return resolve(template, run_input=source, outputs={"a": source}, max_bytes=max_bytes)


@given(value=json_values, data=st.data())
def test_a_path_leads_to_the_value_at_that_place(value: JsonValue, data: st.DataObject) -> None:
    target = value
    path: list[str | int] = []
    while isinstance(target, list | dict) and target and data.draw(st.booleans()):
        steps: list[str | int] = [*(target if isinstance(target, dict) else range(len(target)))]
        step = data.draw(st.sampled_from(steps))
        path.append(step)
        target = target[step]  # type: ignore[index]
    assert fill({"x": [run_input(*path), 1]}, value) == {"x": [target, 1]}
    assert fill(output("a", *path), value) == target


@pytest.mark.parametrize(
    "path",
    [("missing",), ("list", 2), ("list", "0"), ("map", 0), ("text", 0), ("null", "x"), (0,)],
)
def test_a_path_to_nothing_is_an_error(path: tuple[str | int, ...]) -> None:
    source: JsonValue = {"list": [1, 2], "map": {"0": 1}, "text": "abc", "null": None}
    with pytest.raises(ReferenceNotFoundError) as caught:
        fill([output("a", *path)], source)
    assert caught.value.reference == Reference("a", path)


def test_null_is_a_value() -> None:
    assert fill([run_input("x")], {"x": None}) == [None]
    assert fill(output("a"), None) is None
    with pytest.raises(ReferenceNotFoundError) as caught:
        resolve(output("a"), run_input=None, outputs={}, max_bytes=100)
    assert caught.value.reference == Reference("a", ())


@pytest.mark.parametrize(
    "malformed",
    [
        {"$ref": "node.output"},
        {"$ref": {"source": "environment", "path": []}},
        {"$ref": {"source": "run_input"}},
        {"$ref": {"source": "run_input", "path": "a.b"}},
        {"$ref": {"source": "run_input", "path": [-1]}},
        {"$ref": {"source": "run_input", "path": [True]}},
        {"$ref": {"source": "run_input", "path": [1.0]}},
        {"$ref": {"source": "run_input", "path": ["x"] * 17}},
        {"$ref": {"source": "run_input", "node": "a", "path": []}},
        {"$ref": {"source": "node_output", "path": []}},
        {"$ref": {"source": "run_input", "path": []}, "default": 1},
        {"$eval": "1 + 1"},
    ],
)
def test_anything_else_with_a_dollar_key_is_refused(malformed: JsonValue) -> None:
    with pytest.raises(InvalidWorkflowError):
        find_references({"field": [malformed]})


def test_values_are_inserted_as_data() -> None:
    """A result that looks like a reference is not followed."""
    trap = run_input("secret")
    assert fill([output("a", "text")], {"text": trap, "secret": 1}) == [trap]


def test_inserted_values_are_bounded_together() -> None:
    source: JsonValue = {"big": "x" * 98}  # 100 bytes as JSON
    assert fill([run_input("big")] * 10, source, max_bytes=1000)
    with pytest.raises(InvalidJsonValueError):
        fill([run_input("big")] * 11, source, max_bytes=1000)
