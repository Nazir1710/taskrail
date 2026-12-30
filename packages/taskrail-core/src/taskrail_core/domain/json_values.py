"""Validation and canonical encoding of JSON values.

Python's ``json`` module accepts values that PostgreSQL JSONB rejects (NaN, infinities,
NUL characters, lone surrogates). Checking up front turns what would be a database error
in the middle of a transaction into an ordinary validation failure.
"""

import hashlib
import json
import math

from pydantic import JsonValue

from taskrail_core.domain.errors import InvalidJsonValueError

MAX_JSON_DEPTH = 64


def canonical_json(value: object) -> str:
    """Encode with sorted keys and no insignificant whitespace, so equal values match."""
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    )


def canonical_hash(value: object) -> str:
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


def ensure_storable_json(value: object, *, max_bytes: int) -> JsonValue:
    """Return a detached plain-JSON copy of ``value`` or raise ``InvalidJsonValueError``."""
    _check_structure(value)
    try:
        encoded = canonical_json(value)
    except ValueError as exc:  # e.g. an integer above Python's int-to-str digit limit
        raise InvalidJsonValueError("value contains a number that cannot be encoded") from exc
    if len(encoded.encode("utf-8")) > max_bytes:
        raise InvalidJsonValueError(f"value exceeds the limit of {max_bytes} bytes")
    copy: JsonValue = json.loads(encoded)
    return copy


def _check_structure(root: object) -> None:
    # Iterative so that hostile nesting cannot exhaust the interpreter stack.
    pending: list[tuple[object, int]] = [(root, 1)]
    while pending:
        value, depth = pending.pop()
        if depth > MAX_JSON_DEPTH:
            raise InvalidJsonValueError(f"value is nested deeper than {MAX_JSON_DEPTH} levels")
        match value:
            case None | bool() | int():
                pass
            case float():
                if not math.isfinite(value):
                    raise InvalidJsonValueError("value contains a non-finite number")
            case str():
                _check_text(value)
            case list() | tuple():
                pending.extend((item, depth + 1) for item in value)
            case dict():
                for key, item in value.items():
                    if not isinstance(key, str):
                        raise InvalidJsonValueError("object keys must be strings")
                    _check_text(key)
                    pending.append((item, depth + 1))
            case _:
                raise InvalidJsonValueError(
                    f"value of type {type(value).__name__} is not JSON-compatible"
                )


def _check_text(text: str) -> None:
    if "\x00" in text:
        raise InvalidJsonValueError("text contains a NUL character")
    try:
        text.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise InvalidJsonValueError("text contains an invalid Unicode surrogate") from exc
