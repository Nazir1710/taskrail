"""Opaque keyset cursors."""

import base64
import binascii
from datetime import datetime
from http import HTTPStatus
from uuid import UUID

from taskrail_api.errors import ApiError


def encode_cursor(created_at: datetime, item_id: UUID) -> str:
    raw = f"{created_at.isoformat()}|{item_id}"
    return base64.urlsafe_b64encode(raw.encode("ascii")).decode("ascii")


def decode_cursor(cursor: str) -> tuple[datetime, UUID]:
    try:
        raw = base64.b64decode(cursor.encode("ascii"), altchars=b"-_", validate=True)
        timestamp, separator, item_id = raw.decode("ascii").partition("|")
        created_at = datetime.fromisoformat(timestamp)
        if not separator or created_at.tzinfo is None:
            raise ValueError("incomplete cursor")
        return created_at, UUID(item_id)
    except (ValueError, binascii.Error) as exc:  # UnicodeError is a ValueError
        raise ApiError(HTTPStatus.BAD_REQUEST, "invalid_cursor", "cursor is not valid") from exc
