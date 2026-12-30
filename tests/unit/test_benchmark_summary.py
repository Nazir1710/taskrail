"""The published numbers depend on this arithmetic."""

import pytest

from benchmarks.scenarios import condense
from benchmarks.summary import distribution, spread


def test_percentiles_are_samples_and_need_enough_of_them() -> None:
    samples = [float(n) for n in range(1000, 0, -1)]
    assert distribution(samples) == {
        "samples": 1000,
        "p50": 500,
        "p95": 950,
        "p99": 990,
        "max": 1000,
    }
    assert distribution(samples[:999]).keys() == {"samples", "p50", "p95", "max"}
    assert distribution(samples[:199]).keys() == {"samples", "p50", "max"}
    assert distribution([]) == {"samples": 0}


def test_repetitions_keep_their_extremes() -> None:
    assert spread([3, 1, 2]) == {"median": 2, "min": 1, "max": 3, "repeats": [3, 1, 2]}


@pytest.mark.parametrize("value", [[0.001, 0.002], {"first": [0.001, 0.002]}])
def test_only_samples_in_seconds_are_condensed(value: object) -> None:
    result = condense({"latency_ms": value, "median_run_ms": 4.0, "jobs": 3})
    expected = {"samples": 2, "p50": 1.0, "max": 2.0}
    assert result == {
        "latency_ms": expected if isinstance(value, list) else {"first": expected},
        "median_run_ms": 4.0,
        "jobs": 3,
    }
