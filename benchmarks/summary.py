"""Summaries of measured values that do not claim more than the samples support."""

import math
from collections.abc import Sequence
from statistics import median

# A percentile rests on the samples beyond it. With fewer than about ten of them, one slow
# request decides the value, so it is left out.
_SAMPLES_BEYOND_A_PERCENTILE = 10


def percentile(ordered: Sequence[float], q: float) -> float:
    """The smallest sample that at least ``q`` percent of the samples do not exceed."""
    return ordered[max(0, math.ceil(q / 100 * len(ordered)) - 1)]


def distribution(samples: Sequence[float], *, scale: float = 1.0) -> dict[str, float | int]:
    """Sample size, median, maximum, and the tail percentiles that the size justifies."""
    if not samples:
        return {"samples": 0}
    ordered = sorted(samples)
    result: dict[str, float | int] = {
        "samples": len(ordered),
        "p50": round(percentile(ordered, 50) * scale, 3),
    }
    for q in (95, 99):
        if len(ordered) * (100 - q) / 100 >= _SAMPLES_BEYOND_A_PERCENTILE:
            result[f"p{q}"] = round(percentile(ordered, q) * scale, 3)
    result["max"] = round(ordered[-1] * scale, 3)
    return result


def milliseconds(samples: Sequence[float]) -> dict[str, float | int]:
    return distribution(samples, scale=1000)


def spread(values: Sequence[float], digits: int = 1) -> dict[str, float | list[float]]:
    """One value per repetition: the median, the extremes and the values themselves."""
    return {
        "median": round(median(values), digits),
        "min": round(min(values), digits),
        "max": round(max(values), digits),
        "repeats": [round(value, digits) for value in values],
    }
