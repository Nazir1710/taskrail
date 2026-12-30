"""What the API process counts about itself. Counters start at zero with every process.

Labels take their values from the code or the task manifest, never from a request. An
increment follows the commit it stands for, so a crash in between loses it.
"""

from collections.abc import Callable

from prometheus_client import CollectorRegistry, Counter, Gauge, Histogram

from taskrail_core.telemetry.workflows import run_duration_histogram

_METHODS = frozenset({"GET", "HEAD", "POST", "PATCH", "DELETE", "OPTIONS"})
UNMATCHED = "unmatched"


def normalized_method(method: str) -> str:
    return method if method in _METHODS else "other"


class ApiMetrics:
    def __init__(self, registry: CollectorRegistry, *, open_streams: Callable[[], int]) -> None:
        self.registry = registry
        self._requests = Histogram(
            "taskrail_http_request_duration_seconds",
            "Time to answer an API request, without event streams.",
            ("method", "route", "status"),
            registry=registry,
        )
        self.authentication_failures = Counter(
            "taskrail_authentication_failures_total",
            "Refused requests and sign-ins without valid credentials.",
            ("reason",),
            registry=registry,
        )
        self.rejected = Counter(
            "taskrail_requests_rejected_total",
            "Requests refused by a limit.",
            ("limit",),
            registry=registry,
        )
        self.storage_errors = Counter(
            "taskrail_storage_errors_total",
            "Requests that failed because PostgreSQL was unavailable.",
            ("error_type",),
            registry=registry,
        )
        self.jobs_submitted = Counter(
            "taskrail_jobs_submitted_total",
            "Jobs created by requests. Repeated requests that created nothing do not count.",
            ("task", "source"),
            registry=registry,
        )
        self.runs_submitted = Counter(
            "taskrail_workflow_runs_submitted_total",
            "Workflow runs created by requests.",
            ("source",),
            registry=registry,
        )
        # A cancellation can end a run without the reconciler.
        self.run_duration = run_duration_histogram(registry)
        streams = Gauge(
            "taskrail_event_streams_open", "Dashboard event streams.", registry=registry
        )
        streams.set_function(open_streams)
        # So that a rate can be computed from the first refusal on.
        for limit in ("requests", "sign_in", "authentication", "waiting_jobs"):
            self.rejected.labels(limit)

    def observe_request(self, method: str, route: str, status: int, seconds: float) -> None:
        self._requests.labels(normalized_method(method), route, str(status)).observe(seconds)
