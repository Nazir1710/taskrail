import json
from datetime import datetime

import pytest
from hypothesis import given
from hypothesis import strategies as st

from taskrail_core.domain.errors import InvalidJsonValueError
from taskrail_core.domain.json_values import MAX_JSON_DEPTH, canonical_hash, ensure_storable_json

LIMIT = 1024 * 1024
json_text = st.text(st.characters(exclude_categories=["Cs"], exclude_characters="\x00"))
json_values = st.recursive(
    st.none()
    | st.booleans()
    | st.integers()
    | st.floats(allow_nan=False, allow_infinity=False)
    | json_text,
    lambda children: (
        st.lists(children, max_size=5) | st.dictionaries(json_text, children, max_size=5)
    ),
    max_leaves=20,
)


def nested(depth: int) -> object:
    value: object = []
    for _ in range(depth - 1):
        value = [value]
    return value


@given(json_values)
def test_valid_json_is_returned_unchanged(value: object) -> None:
    assert ensure_storable_json(value, max_bytes=LIMIT) == value


@given(st.dictionaries(json_text, json_values, max_size=6))
def test_hash_ignores_key_order(value: dict[str, object]) -> None:
    assert canonical_hash(value) == canonical_hash(dict(reversed(value.items())))


@pytest.mark.parametrize(
    ("value", "reason"),
    [
        (float("nan"), "non-finite"),
        ([float("inf")], "non-finite"),
        ("a\x00b", "NUL"),
        ({"a\x00": 1}, "NUL"),
        ("\ud800", "surrogate"),
        ({1: "a"}, "keys"),
        (datetime(2026, 1, 1), "datetime"),  # noqa: DTZ001
        ({1, 2}, "set"),
        (b"bytes", "bytes"),
        (10**5000, "number"),
        (nested(MAX_JSON_DEPTH + 1), "nested"),
        (nested(100_000), "nested"),
    ],
    ids=lambda value: value if isinstance(value, str) and value.isalpha() else "case",
)
def test_values_postgresql_would_reject_or_corrupt_are_refused(value: object, reason: str) -> None:
    with pytest.raises(InvalidJsonValueError, match=reason):
        ensure_storable_json(value, max_bytes=LIMIT)


def test_deepest_allowed_nesting_is_accepted() -> None:
    ensure_storable_json(nested(MAX_JSON_DEPTH), max_bytes=LIMIT)


def test_size_limit_counts_encoded_utf8_bytes() -> None:
    value = "é" * 10
    size = len(json.dumps(value, ensure_ascii=False).encode())
    assert size == 22
    ensure_storable_json(value, max_bytes=size)
    with pytest.raises(InvalidJsonValueError, match="limit of 21 bytes"):
        ensure_storable_json(value, max_bytes=size - 1)


def test_result_is_detached_from_the_original() -> None:
    original: dict[str, list[int]] = {"items": [1]}
    copy = ensure_storable_json(original, max_bytes=LIMIT)
    original["items"].append(2)
    assert copy == {"items": [1]}
