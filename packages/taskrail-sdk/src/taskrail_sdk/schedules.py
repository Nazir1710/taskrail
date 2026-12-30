"""Recurring schedules, evaluated in UTC."""

from typing import Unpack
from uuid import UUID

from taskrail_sdk._transport import Transport, resource_id
from taskrail_sdk.models import (
    ExecutionOptions,
    JsonInput,
    Occurrence,
    Page,
    Schedule,
    _InputDefault,
)

_SCHEDULES = "/api/v1/schedules"


class Schedules:
    def __init__(self, transport: Transport) -> None:
        self._transport = transport

    def create(
        self,
        task_name: str,
        task_version: int,
        input: JsonInput | _InputDefault = _InputDefault.OMITTED,
        *,
        cron_expression: str,
        misfire_grace_seconds: float | None = None,
        enabled: bool = True,
        idempotency_key: str | None = None,
        **options: Unpack[ExecutionOptions],
    ) -> Schedule:
        """Submit a job at every occurrence of a five-field cron expression."""
        body: dict[str, object] = {
            "cron_expression": cron_expression,
            "task_name": task_name,
            "task_version": task_version,
            "enabled": enabled,
            **options,
        }
        if input is not _InputDefault.OMITTED:
            body["input"] = input
        if misfire_grace_seconds is not None:
            body["misfire_grace_seconds"] = misfire_grace_seconds
        return self._transport.post(
            _SCHEDULES, Schedule, body=body, idempotency_key=idempotency_key
        )

    def get(self, schedule_id: UUID | str) -> Schedule:
        return self._transport.get(f"{_SCHEDULES}/{resource_id(schedule_id)}", Schedule)

    def list(
        self, *, enabled: bool | None = None, limit: int | None = None, cursor: str | None = None
    ) -> Page[Schedule]:
        """List schedules, newest first."""
        return self._transport.get(
            _SCHEDULES,
            Page[Schedule],
            params={"enabled": enabled, "limit": limit, "cursor": cursor},
        )

    def update(
        self,
        schedule_id: UUID | str,
        *,
        cron_expression: str | None = None,
        input: JsonInput = None,
        misfire_grace_seconds: float | None = None,
        enabled: bool | None = None,
        **options: Unpack[ExecutionOptions],
    ) -> Schedule:
        """Change what is passed and leave the rest. Jobs already created are not affected.

        The task and its version are fixed: create another schedule for another version.
        """
        changes: dict[str, object] = {
            "cron_expression": cron_expression,
            "input": input,
            "misfire_grace_seconds": misfire_grace_seconds,
            "enabled": enabled,
            **options,
        }
        body = {name: value for name, value in changes.items() if value is not None}
        return self._transport.patch(
            f"{_SCHEDULES}/{resource_id(schedule_id)}", Schedule, body=body
        )

    def enable(self, schedule_id: UUID | str) -> Schedule:
        return self.update(schedule_id, enabled=True)

    def disable(self, schedule_id: UUID | str) -> Schedule:
        return self.update(schedule_id, enabled=False)

    def list_occurrences(
        self, schedule_id: UUID | str, *, limit: int | None = None, cursor: str | None = None
    ) -> Page[Occurrence]:
        """List the jobs that a schedule created, latest scheduled time first."""
        return self._transport.get(
            f"{_SCHEDULES}/{resource_id(schedule_id)}/occurrences",
            Page[Occurrence],
            params={"limit": limit, "cursor": cursor},
        )
