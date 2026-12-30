"""The metric for finished workflow runs, which both the reconciler and the API can finish."""

from prometheus_client import CollectorRegistry, Histogram


def run_duration_histogram(registry: CollectorRegistry) -> Histogram:
    return Histogram(
        "taskrail_workflow_run_duration_seconds",
        "Time from the submission of a run to its end. The count is the number of finished runs.",
        ("state",),
        buckets=(1, 2.5, 5, 10, 30, 60, 300, 900, 3600, 4 * 3600, 24 * 3600),
        registry=registry,
    )
