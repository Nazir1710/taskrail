"""Request and response models for sessions and credentials."""

from datetime import datetime
from typing import Annotated, Self
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, SecretStr

from taskrail_core.domain.auth import (
    CREDENTIAL_NAME_MAX_LENGTH,
    CREDENTIAL_NAME_PATTERN,
    Permission,
    Principal,
    Role,
)
from taskrail_core.persistence.models import ApiCredential

ROTATION_GRACE_SECONDS_MAX = 7 * 24 * 3600


class SignInRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    api_key: Annotated[SecretStr, Field(min_length=1, max_length=200)]


class PrincipalResponse(BaseModel):
    """Who the caller is and what the role allows."""

    credential_id: UUID
    name: str
    role: Role
    permissions: list[Permission]
    expires_at: datetime | None

    @classmethod
    def from_principal(cls, principal: Principal) -> Self:
        return cls(
            credential_id=principal.credential_id,
            name=principal.name,
            role=principal.role,
            permissions=sorted(principal.permissions),
            expires_at=principal.expires_at,
        )


class CreateCredentialRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: Annotated[
        str, Field(max_length=CREDENTIAL_NAME_MAX_LENGTH, pattern=CREDENTIAL_NAME_PATTERN)
    ]
    role: Role
    expires_at: AwareDatetime | None = None


class RotateCredentialRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # How long the replaced key keeps working.
    grace_seconds: Annotated[int, Field(ge=0, le=ROTATION_GRACE_SECONDS_MAX, strict=True)] = 0


class CredentialResponse(BaseModel):
    """A credential without its key, of which only ``key_hint``, the beginning, is known."""

    id: UUID
    name: str
    role: Role
    key_hint: str
    created_at: datetime
    expires_at: datetime | None
    rotated_at: datetime | None
    previous_key_valid_until: datetime | None
    last_used_at: datetime | None
    revoked_at: datetime | None

    @classmethod
    def from_model(cls, credential: ApiCredential) -> Self:
        return cls(
            id=credential.id,
            name=credential.name,
            role=Role(credential.role),
            key_hint=credential.key_hint,
            created_at=credential.created_at,
            expires_at=credential.expires_at,
            rotated_at=credential.rotated_at,
            previous_key_valid_until=credential.previous_valid_until,
            last_used_at=credential.last_used_at,
            revoked_at=credential.revoked_at,
        )


class IssuedCredentialResponse(CredentialResponse):
    """The only response that contains ``api_key``. It cannot be shown again."""

    api_key: str = Field(repr=False)

    @classmethod
    def issue(cls, credential: ApiCredential, key: str) -> Self:
        return cls(**CredentialResponse.from_model(credential).model_dump(), api_key=key)


class CredentialPage(BaseModel):
    items: list[CredentialResponse]
    next_cursor: str | None
