"""API credentials and the browser sessions that were opened with them.

Every check reads the database, so revoking a credential, ending a session or an expiry takes
effect with the next request. Nothing caches a decision.
"""

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from uuid import UUID, uuid4

from sqlalchemy import delete, func, or_, select, tuple_, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from taskrail_core.domain.auth import (
    Principal,
    Role,
    hash_secret,
    key_hint,
    new_api_key,
    new_session_token,
)
from taskrail_core.domain.errors import CredentialConflictError
from taskrail_core.persistence.models import ApiCredential, BrowserSession

# Usage times are for people; writing one per request would be a waste.
_USAGE_RESOLUTION = timedelta(minutes=1)

_USABLE = (
    ApiCredential.revoked_at.is_(None),
    or_(ApiCredential.expires_at.is_(None), ApiCredential.expires_at > func.now()),
)

# Read together with the credential, so that most requests need no second statement.
_USE_IS_DUE = or_(
    ApiCredential.last_used_at.is_(None),
    ApiCredential.last_used_at < func.now() - _USAGE_RESOLUTION,
)


@dataclass(frozen=True, slots=True)
class IssuedKey:
    """The only time that a key is available in clear text."""

    credential: ApiCredential
    key: str = field(repr=False)


async def create_credential(
    session: AsyncSession, *, name: str, role: Role, expires_at: datetime | None = None
) -> IssuedKey:
    """Raises ``CredentialConflictError`` if a credential that is not revoked has the name."""
    key = new_api_key()
    credential = await session.scalar(
        insert(ApiCredential)
        .values(
            id=uuid4(),
            name=name,
            role=role.value,
            key_hint=key_hint(key),
            secret_hash=hash_secret(key),
            expires_at=expires_at,
        )
        .on_conflict_do_nothing(
            index_elements=[ApiCredential.name], index_where=ApiCredential.revoked_at.is_(None)
        )
        .returning(ApiCredential)
    )
    if credential is None:
        raise CredentialConflictError("another credential in use has this name")
    return IssuedKey(credential, key)


async def rotate_credential(
    session: AsyncSession,
    credential_id: UUID,
    *,
    grace: timedelta,
    keep_session: UUID | None = None,
) -> IssuedKey | None:
    """Replace the key. Returns ``None`` if the credential does not exist.

    The previous key works for ``grace`` longer, so that clients can be changed without an
    interruption. Sessions opened with the credential end, except ``keep_session``. The
    identity stays the same, and with it the scope of idempotency keys.
    """
    credential = await _lock(session, credential_id)
    if credential is None:
        return None
    key = new_api_key()
    values: dict[str, object] = {
        "secret_hash": hash_secret(key),
        "key_hint": key_hint(key),
        "rotated_at": func.clock_timestamp(),
        "previous_secret_hash": credential.secret_hash if grace else None,
        "previous_valid_until": func.clock_timestamp() + grace if grace else None,
    }
    await session.execute(
        update(ApiCredential).where(ApiCredential.id == credential_id).values(values)
    )
    ended = delete(BrowserSession).where(BrowserSession.credential_id == credential_id)
    if keep_session is not None:
        ended = ended.where(BrowserSession.id != keep_session)
    await session.execute(ended)
    await session.refresh(credential)
    return IssuedKey(credential, key)


async def revoke_credential(session: AsyncSession, credential_id: UUID) -> ApiCredential | None:
    """End a credential and its sessions for good. Repeating it changes nothing."""
    credential = await session.get(ApiCredential, credential_id, with_for_update=True)
    if credential is None or credential.revoked_at is not None:
        return credential
    await session.execute(
        update(ApiCredential)
        .where(ApiCredential.id == credential_id)
        .values(revoked_at=func.clock_timestamp())
    )
    await session.execute(
        delete(BrowserSession).where(BrowserSession.credential_id == credential_id)
    )
    await session.refresh(credential)
    return credential


async def list_credentials(
    session: AsyncSession, *, limit: int, before: tuple[datetime, UUID] | None = None
) -> Sequence[ApiCredential]:
    query = (
        select(ApiCredential)
        .order_by(ApiCredential.created_at.desc(), ApiCredential.id.desc())
        .limit(limit)
    )
    if before is not None:
        query = query.where(tuple_(ApiCredential.created_at, ApiCredential.id) < before)
    return (await session.scalars(query)).all()


async def find_credential(session: AsyncSession, name_or_id: str) -> ApiCredential | None:
    """Find a credential that is not revoked. Expired ones are included."""
    try:
        match = ApiCredential.id == UUID(name_or_id)
    except ValueError:
        match = ApiCredential.name == name_or_id
    found: ApiCredential | None = await session.scalar(
        select(ApiCredential).where(match, ApiCredential.revoked_at.is_(None))
    )
    return found


async def authenticate_key(
    session: AsyncSession, key: str, *, hold: bool = False
) -> Principal | None:
    """Return the owner of a key that is neither unknown, expired, replaced nor revoked.

    ``hold=True`` keeps a rotation or revocation waiting until this transaction ends.
    """
    digest = hash_secret(key)
    query = select(ApiCredential, _USE_IS_DUE).where(
        *_USABLE,
        or_(
            ApiCredential.secret_hash == digest,
            (ApiCredential.previous_secret_hash == digest)
            & (ApiCredential.previous_valid_until > func.now()),
        ),
    )
    if hold:
        query = query.with_for_update(read=True, key_share=True)
    row = (await session.execute(query)).one_or_none()
    if row is None:
        return None
    credential, use_is_due = row
    if use_is_due:
        await _note_use(session, credential.id)
    return _principal(credential)


async def open_session(
    session: AsyncSession, principal: Principal, *, lifetime: timedelta
) -> tuple[Principal, str]:
    """Create a browser session. Its token is always new, never one that a client sent."""
    await session.execute(delete(BrowserSession).where(BrowserSession.expires_at <= func.now()))
    token = new_session_token()
    opened = BrowserSession(
        id=uuid4(),
        credential_id=principal.credential_id,
        token_hash=hash_secret(token),
        expires_at=func.now() + lifetime,
    )
    session.add(opened)
    await session.flush()
    return (
        Principal(
            principal.credential_id,
            principal.name,
            principal.role,
            principal.expires_at,
            session_id=opened.id,
        ),
        token,
    )


async def authenticate_session(
    session: AsyncSession, token: str, *, idle: timedelta, touch: bool = True
) -> Principal | None:
    """Return who signed in. ``touch=False`` checks without counting as activity."""
    row = (
        await session.execute(
            select(ApiCredential, BrowserSession.id, _USE_IS_DUE)
            .join(BrowserSession, BrowserSession.credential_id == ApiCredential.id)
            .where(
                *_USABLE,
                BrowserSession.token_hash == hash_secret(token),
                BrowserSession.expires_at > func.now(),
                BrowserSession.last_seen_at > func.now() - idle,
            )
        )
    ).one_or_none()
    if row is None:
        return None
    credential, session_id, use_is_due = row
    if touch:
        # Rotation and revocation also update the credential before changing its sessions.
        if use_is_due:
            await _note_use(session, credential.id)
        # Finer than for credentials if the idle limit is short.
        await session.execute(
            update(BrowserSession)
            .where(
                BrowserSession.id == session_id,
                BrowserSession.last_seen_at < func.now() - min(_USAGE_RESOLUTION, idle / 10),
            )
            .values(last_seen_at=func.now())
        )
    return _principal(credential, session_id)


async def close_session(session: AsyncSession, token: str) -> None:
    await session.execute(
        delete(BrowserSession).where(BrowserSession.token_hash == hash_secret(token))
    )


async def _lock(session: AsyncSession, credential_id: UUID) -> ApiCredential | None:
    credential = await session.get(ApiCredential, credential_id, with_for_update=True)
    if credential is not None and credential.revoked_at is not None:
        raise CredentialConflictError("the credential is revoked")
    return credential


async def _note_use(session: AsyncSession, credential_id: UUID) -> None:
    await session.execute(
        update(ApiCredential)
        .where(
            ApiCredential.id == credential_id,
            ApiCredential.revoked_at.is_(None),
            # Again, because another request may have written it since the read.
            _USE_IS_DUE,
        )
        .values(last_used_at=func.now())
        .execution_options(synchronize_session=False)
    )


def _principal(credential: ApiCredential, session_id: UUID | None = None) -> Principal:
    return Principal(
        credential.id, credential.name, Role(credential.role), credential.expires_at, session_id
    )
