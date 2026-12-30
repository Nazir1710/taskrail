from datetime import UTC, datetime, timedelta, timezone

import pytest

from taskrail_core.domain.cron import CronExpression
from taskrail_core.domain.errors import InvalidCronError


@pytest.mark.parametrize(
    ("expression", "after", "expected"),
    [
        ("*/15 * * * *", "2026-01-01T10:07:30", "2026-01-01T10:15:00"),
        ("0 9 * * MON-FRI", "2026-01-02T09:00:00", "2026-01-05T09:00:00"),
        ("0 0 1,15 * *", "2026-01-01T00:00:00", "2026-01-15T00:00:00"),
        ("30 6 * jan 7", "2026-01-01T00:00:00", "2026-01-04T06:30:00"),
        ("0 0 29 2 *", "2026-03-01T00:00:00", "2028-02-29T00:00:00"),
        # Both day fields restricted: the 13th or a Friday.
        ("0 0 13 * FRI", "2026-01-09T00:00:00", "2026-01-13T00:00:00"),
        ("0 0 13 * FRI", "2026-01-13T00:00:00", "2026-01-16T00:00:00"),
    ],
)
def test_next_occurrence(expression: str, after: str, expected: str) -> None:
    moment = datetime.fromisoformat(after).replace(tzinfo=UTC)
    following = CronExpression(expression).next_after(moment)
    assert following == datetime.fromisoformat(expected).replace(tzinfo=UTC)


def test_next_occurrence_is_strictly_later_and_in_utc() -> None:
    noon = datetime(2026, 7, 1, 12, tzinfo=UTC)
    daily = CronExpression("0 12 * * *")
    assert daily.next_after(noon - timedelta(microseconds=1)) == noon
    assert daily.next_after(noon) == noon + timedelta(days=1)
    assert daily.next_after(noon + timedelta(microseconds=1)) == noon + timedelta(days=1)
    elsewhere = noon.astimezone(timezone(timedelta(hours=9))) - timedelta(hours=1)
    assert daily.next_after(elsewhere) == noon
    assert daily.next_after(elsewhere).tzinfo is UTC


def test_whitespace_is_normalized() -> None:
    assert str(CronExpression(" 0  9 * *\t1 ")) == "0 9 * * 1"


@pytest.mark.parametrize(
    "expression",
    [
        "",
        "* * * *",
        "0 * * * * *",
        "@daily",
        "60 * * * *",
        "* 24 * * *",
        "* * 0 * *",
        "* * * 13 *",
        "* * * * 8",
        "*/0 * * * *",
        "5-1 * * * *",
        "0 0 L * *",
        "0 0 * * 5L",
        "0 0 * * 1#2",
        "0 0 30 2 *",
        "0 0 * * *; rm",
        "٣ * * * *",
        "* * * * " + "1," * 100 + "1",
    ],
)
def test_other_expressions_are_refused(expression: str) -> None:
    with pytest.raises(InvalidCronError):
        CronExpression(expression)


def test_running_out_of_calendar_is_reported() -> None:
    with pytest.raises(InvalidCronError):
        CronExpression("0 0 1 1 *").next_after(datetime(9999, 6, 1, tzinfo=UTC))
