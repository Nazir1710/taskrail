"""Worker processes."""

from taskrail_sdk._transport import Transport
from taskrail_sdk.models import Page, Worker


class Workers:
    def __init__(self, transport: Transport) -> None:
        self._transport = transport

    def list(self, *, limit: int | None = None, cursor: str | None = None) -> Page[Worker]:
        """List worker processes, most recently started first, with their state."""
        return self._transport.get(
            "/api/v1/workers", Page[Worker], params={"limit": limit, "cursor": cursor}
        )
