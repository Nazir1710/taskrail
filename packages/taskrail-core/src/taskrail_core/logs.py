"""Structured logging: one JSON object per line.

Context goes in ``extra``: ``logger.info("job claimed", extra={"job_id": job_id})``. Log
identifiers, counts and error types only, never payloads or exception messages. Lines written
inside a traced operation carry its trace id.
"""

import json
import logging
import time
import traceback
from datetime import UTC, datetime

from opentelemetry import trace

from taskrail_core.domain.auth import redact_tokens

_STANDARD_ATTRIBUTES = frozenset(vars(logging.makeLogRecord({}))) | {
    "message",
    "asctime",
    "color_message",  # Uvicorn's copy of the message for terminals
}


class JsonFormatter(logging.Formatter):
    def __init__(self, service: str | None = None) -> None:
        super().__init__()
        self._service = service

    def format(self, record: logging.LogRecord) -> str:
        entry: dict[str, object] = {
            "time": datetime.fromtimestamp(record.created, UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        if self._service is not None:
            entry["service"] = self._service
        span = trace.get_current_span().get_span_context()
        if span.is_valid:
            entry["trace_id"] = trace.format_trace_id(span.trace_id)
            entry["span_id"] = trace.format_span_id(span.span_id)
        entry |= {
            name: value for name, value in vars(record).items() if name not in _STANDARD_ATTRIBUTES
        }
        if record.exc_info and record.exc_info[0] is not None:
            # The exception's own text is left out because it can contain payload data.
            entry["error_type"] = record.exc_info[0].__name__
            entry["traceback"] = traceback.format_tb(record.exc_info[2])
        return redact_tokens(json.dumps(entry, default=str))


class TelemetryNoiseFilter(logging.Filter):
    """Lets each message of the trace exporter through once a minute.

    While a collector is down it would otherwise report every batch that it cannot send.
    """

    _SECONDS = 60.0

    def __init__(self) -> None:
        super().__init__()
        self._last: dict[tuple[str, str], float] = {}

    def filter(self, record: logging.LogRecord) -> bool:
        if not record.name.startswith("opentelemetry"):
            return True
        key = (record.name, str(record.msg))
        now = time.monotonic()
        if now - self._last.get(key, -self._SECONDS) < self._SECONDS:
            return False
        self._last[key] = now
        return True


def configure_logging(service: str | None = None, *, level: str = "INFO") -> None:
    handler = logging.StreamHandler()
    handler.setFormatter(JsonFormatter(service))
    handler.addFilter(TelemetryNoiseFilter())
    logging.basicConfig(level=level, handlers=[handler], force=True)
