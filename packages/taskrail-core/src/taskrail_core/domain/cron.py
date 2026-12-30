"""Standard five-field cron expressions, evaluated in UTC."""

import re
from datetime import UTC, datetime

from cronsim import CronSim, CronSimError

from taskrail_core.domain.errors import InvalidCronError

CRON_MAX_LENGTH = 200
MISFIRE_GRACE_SECONDS_MAX = 604_800.0
MISFIRE_GRACE_SECONDS_DEFAULT = 300.0

# cronsim also understands seconds, "L", "LW" and "#". Accept only the portable syntax: lists
# of "*", values and ranges, each with an optional step. cronsim checks names and bounds.
_VALUE = r"(?:\d{1,2}|[A-Za-z]{3})"
_TERM = rf"(?:\*|{_VALUE}(?:-{_VALUE})?)(?:/\d{{1,2}})?"
_FIELD = re.compile(rf"{_TERM}(?:,{_TERM})*", re.ASCII)


class CronExpression:
    """A validated expression. As in classic cron, if both the day of the month and the day of
    the week are restricted, a day that matches either one matches.
    """

    def __init__(self, text: str) -> None:
        parts = text.split()
        if (
            len(text) > CRON_MAX_LENGTH
            or len(parts) != 5
            or not all(_FIELD.fullmatch(part) for part in parts)
        ):
            raise InvalidCronError("must be a standard cron expression with five fields")
        self.text = " ".join(parts)
        self.next_after(datetime.now(UTC))

    def __str__(self) -> str:
        return self.text

    def next_after(self, moment: datetime) -> datetime:
        """Return the first occurrence strictly after ``moment``."""
        try:
            return next(CronSim(self.text, moment.astimezone(UTC)))
        except CronSimError as exc:
            raise InvalidCronError(str(exc)) from exc
        except (StopIteration, OverflowError) as exc:
            raise InvalidCronError("has no future occurrence") from exc
