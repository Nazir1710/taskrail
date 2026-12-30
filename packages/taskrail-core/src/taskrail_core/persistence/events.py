"""Append-only event history."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from uuid import UUID, uuid4

from pydantic import JsonValue
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from taskrail_core.domain.jobs import JobEventType
from taskrail_core.domain.json_values import canonical_json
from taskrail_core.domain.workflows import WorkflowEventType


@dataclass(frozen=True, slots=True)
class JobEvent:
    job_id: UUID
    event_type: JobEventType
    metadata: Mapping[str, JsonValue] = field(default_factory=dict)


# max() + 1 is safe because the caller holds the entity's row lock, and because this runs as
# its own statement: under READ COMMITTED it sees everything the previous holder committed.
_APPEND = text("""
    INSERT INTO execution_events
        (id, entity_type, entity_id, entity_sequence, event_type, metadata, occurred_at)
    SELECT :id, CAST(:entity_type AS varchar), CAST(:entity_id AS uuid),
           coalesce(max(entity_sequence), 0) + 1, :event_type,
           CAST(:metadata AS jsonb), clock_timestamp()
    FROM execution_events
    WHERE entity_type = CAST(:entity_type AS varchar) AND entity_id = CAST(:entity_id AS uuid)
""")


async def append_job_events(session: AsyncSession, events: Sequence[JobEvent]) -> None:
    """Append events, at most one per job, for jobs created or locked in this transaction."""
    if events:
        await session.execute(
            _APPEND,
            [_row("job", event.job_id, event.event_type, event.metadata) for event in events],
        )


async def append_run_event(
    session: AsyncSession,
    run_id: UUID,
    event_type: WorkflowEventType,
    metadata: Mapping[str, JsonValue],
) -> None:
    """Append an event for a workflow run created or locked in this transaction."""
    await session.execute(_APPEND, _row("workflow_run", run_id, event_type, metadata))


def _row(
    entity_type: str, entity_id: UUID, event_type: StrEnum, metadata: Mapping[str, JsonValue]
) -> dict[str, object]:
    return {
        "id": uuid4(),
        "entity_type": entity_type,
        "entity_id": entity_id,
        "event_type": event_type.value,
        "metadata": canonical_json(metadata),
    }
