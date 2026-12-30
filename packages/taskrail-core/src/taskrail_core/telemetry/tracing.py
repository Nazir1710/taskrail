"""Tracing with OpenTelemetry, from the request that submits a job to the end of its attempts.

PostgreSQL carries the trace context between the processes, in ``trace_parent`` of jobs and
workflow runs. Without a configured collector every function here does nothing, cheaply.

Spans hold identifiers, names, counts and states. They never hold payloads or the messages of
exceptions, which can contain them.
"""

import threading
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager

from opentelemetry import trace
from opentelemetry.context import Context
from opentelemetry.trace import Span, SpanKind, Status, StatusCode
from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator

from taskrail_core.domain.auth import redact_tokens
from taskrail_core.settings import ServiceSettings

__all__ = [
    "SpanKind",
    "configure_tracing",
    "current_trace_parent",
    "describe",
    "mark_failed",
    "traced",
]

_tracer = trace.get_tracer("taskrail")

# How long an exit may wait for the last spans. An unreachable collector then loses them.
_SHUTDOWN_SECONDS = 3.0
_EXPORT_TIMEOUT_SECONDS = 5.0

type Attributes = Mapping[str, object]


def configure_tracing(settings: ServiceSettings, *, service: str) -> Callable[[], None]:
    """Start exporting spans if a collector is configured. Returns what stops it again.

    A background thread sends the spans. If the collector is slow or gone, spans are dropped
    once the queue of the exporter is full; the traced work never waits.
    """
    endpoint = settings.otlp_traces_endpoint
    if endpoint is None:
        return lambda: None
    # Slow to import, and most processes that load this module do not trace.
    from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
    from opentelemetry.sdk.resources import Resource
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import BatchSpanProcessor
    from opentelemetry.sdk.trace.sampling import ParentBased, TraceIdRatioBased

    provider = TracerProvider(
        resource=Resource.create({"service.name": service, "service.namespace": "taskrail"}),
        sampler=ParentBased(TraceIdRatioBased(settings.trace_sample_ratio)),
        shutdown_on_exit=False,
    )
    exporter = OTLPSpanExporter(endpoint=endpoint, timeout=_EXPORT_TIMEOUT_SECONDS)
    provider.add_span_processor(BatchSpanProcessor(exporter))
    trace.set_tracer_provider(provider)

    def stop() -> None:
        # The SDK can wait much longer than this for a collector that does not answer.
        thread = threading.Thread(target=provider.shutdown, name="stop-tracing", daemon=True)
        thread.start()
        thread.join(_SHUTDOWN_SECONDS)

    return stop


@contextmanager
def traced(
    name: str,
    attributes: Attributes | None = None,
    *,
    parent: str | None = None,
    kind: SpanKind = SpanKind.INTERNAL,
) -> Iterator[Span]:
    """Record a span that continues ``parent``, or that starts a new trace without one."""
    context = Context()
    if parent is not None:
        context = TraceContextTextMapPropagator().extract({"traceparent": parent}, context)
    with _tracer.start_as_current_span(
        redact_tokens(name),
        context=context,
        kind=kind,
        attributes=_clean(attributes or {}),
        record_exception=False,
        set_status_on_exception=False,
    ) as span:
        try:
            yield span
        except Exception as exc:
            mark_failed(span, type(exc).__name__)
            raise


def mark_failed(span: Span, error_type: str) -> None:
    span.set_attribute("error.type", error_type)
    span.set_status(Status(StatusCode.ERROR))


def describe(span: Span, attributes: Attributes) -> None:
    span.set_attributes(_clean(attributes))


def current_trace_parent() -> str | None:
    """The W3C ``traceparent`` of the current span, or ``None`` if nothing is traced."""
    span = trace.get_current_span().get_span_context()
    if not span.is_valid:
        return None
    return f"00-{span.trace_id:032x}-{span.span_id:016x}-{span.trace_flags:02x}"


def _clean(attributes: Attributes) -> dict[str, str | int | float | bool]:
    return {
        name: value if isinstance(value, int | float) else redact_tokens(str(value))
        for name, value in attributes.items()
        if value is not None
    }
