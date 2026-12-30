"""Roles, permissions and the secrets that prove an identity.

The only identity is an API credential. A person signs in to the dashboard with the key of a
credential, which gives the browser a session of its own.
"""

import hashlib
import re
import secrets
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from types import MappingProxyType
from uuid import UUID

CREDENTIAL_NAME_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9 _.@-]*$"
CREDENTIAL_NAME_MAX_LENGTH = 100
KEY_HINT_LENGTH = 8

# 32 random bytes, URL-safe. The prefixes let secret scanners and the log filter find them.
_KEY_PREFIX = "trk_"
_SESSION_PREFIX = "trs_"
_RANDOM_PART = r"[A-Za-z0-9_-]{43}"
_KEY = re.compile(_KEY_PREFIX + _RANDOM_PART)
_SESSION = re.compile(_SESSION_PREFIX + _RANDOM_PART)
_SECRET_TEXT = re.compile(r"\b(tr[ks]_)[A-Za-z0-9_-]{8,}")


class Permission(StrEnum):
    READ = "read"
    SUBMIT_JOBS = "jobs:submit"
    CANCEL_JOBS = "jobs:cancel"
    REDRIVE_JOBS = "jobs:redrive"
    PUBLISH_WORKFLOWS = "workflows:publish"
    START_WORKFLOWS = "workflows:start"
    CANCEL_WORKFLOWS = "workflows:cancel"
    RERUN_WORKFLOWS = "workflows:rerun"
    MANAGE_SCHEDULES = "schedules:manage"
    MANAGE_CREDENTIALS = "credentials:manage"


class Role(StrEnum):
    VIEWER = "viewer"
    SUBMITTER = "submitter"
    OPERATOR = "operator"
    ADMINISTRATOR = "administrator"


_VIEWER = frozenset({Permission.READ})
_SUBMITTER = _VIEWER | {Permission.SUBMIT_JOBS, Permission.START_WORKFLOWS}
_ADMINISTRATOR = frozenset(Permission)

ROLE_PERMISSIONS: Mapping[Role, frozenset[Permission]] = MappingProxyType(
    {
        Role.VIEWER: _VIEWER,
        Role.SUBMITTER: _SUBMITTER,
        # Everything except deciding who else has access.
        Role.OPERATOR: _ADMINISTRATOR - {Permission.MANAGE_CREDENTIALS},
        Role.ADMINISTRATOR: _ADMINISTRATOR,
    }
)


@dataclass(frozen=True, slots=True)
class Principal:
    """Who makes a request. ``session_id`` is set if a browser session proved it."""

    credential_id: UUID
    name: str
    role: Role
    expires_at: datetime | None
    session_id: UUID | None = None

    @property
    def permissions(self) -> frozenset[Permission]:
        return ROLE_PERMISSIONS[self.role]


def new_api_key() -> str:
    return _KEY_PREFIX + secrets.token_urlsafe(32)


def new_session_token() -> str:
    return _SESSION_PREFIX + secrets.token_urlsafe(32)


def is_api_key(value: str) -> bool:
    """Has the value the form of a key? Anything else is refused without a database query."""
    return _KEY.fullmatch(value) is not None


def is_session_token(value: str) -> bool:
    return _SESSION.fullmatch(value) is not None


def hash_secret(value: str) -> str:
    """Return what is stored. A plain hash is enough: 256 random bits cannot be guessed.

    A slow password hash protects secrets that people choose, and there are none here.
    """
    return hashlib.sha256(value.encode("ascii")).hexdigest()


def key_hint(key: str) -> str:
    """The start of a key, which lets people tell keys apart."""
    return key[: len(_KEY_PREFIX) + KEY_HINT_LENGTH]


def redact_tokens(value: str) -> str:
    """Keep credential-shaped strings out of diagnostics, even in descriptive fields."""
    return _SECRET_TEXT.sub(r"\1[redacted]", value)
