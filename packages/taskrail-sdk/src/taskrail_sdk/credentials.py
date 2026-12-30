"""API credentials. Every operation needs the administrator role."""

from datetime import datetime
from uuid import UUID

from taskrail_sdk._transport import Transport, resource_id
from taskrail_sdk.models import Credential, IssuedCredential, Page, Role

_CREDENTIALS = "/api/v1/credentials"


class Credentials:
    def __init__(self, transport: Transport) -> None:
        self._transport = transport

    def create(
        self, name: str, role: Role | str, *, expires_at: datetime | None = None
    ) -> IssuedCredential:
        """Create a credential. The result holds its key, which cannot be read again.

        If the outcome is unknown, look for the name with ``list`` and rotate or revoke it: its
        key is lost.
        """
        body: dict[str, object] = {"name": name, "role": role}
        if expires_at is not None:
            body["expires_at"] = expires_at.isoformat()
        return self._transport.post(_CREDENTIALS, IssuedCredential, body=body)

    def list(self, *, limit: int | None = None, cursor: str | None = None) -> Page[Credential]:
        """List credentials, newest first, including revoked ones."""
        return self._transport.get(
            _CREDENTIALS, Page[Credential], params={"limit": limit, "cursor": cursor}
        )

    def rotate(self, credential_id: UUID | str, *, grace_seconds: int = 0) -> IssuedCredential:
        """Replace the key. The old one keeps working for ``grace_seconds``.

        This client goes on with the key it was created with, also if that is the one replaced.
        """
        return self._transport.post(
            f"{_CREDENTIALS}/{resource_id(credential_id)}/rotate",
            IssuedCredential,
            body={"grace_seconds": grace_seconds},
        )

    def revoke(self, credential_id: UUID | str) -> Credential:
        """End a credential and its browser sessions for good."""
        return self._transport.post(
            f"{_CREDENTIALS}/{resource_id(credential_id)}/revoke", Credential
        )
