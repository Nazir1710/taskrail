"""Renewal of the leases that a worker holds on its running jobs."""

from collections.abc import Collection
from dataclasses import dataclass
from datetime import timedelta
from uuid import UUID

from psycopg.errors import CheckViolation
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from taskrail_core.domain.jobs import LeaseKey

# SKIP LOCKED: one row locked by somebody else must not delay the renewal of all others.
_LOCK_JOBS = text("SELECT id FROM jobs WHERE id = ANY(:job_ids) FOR UPDATE SKIP LOCKED")

_RENEW = text("""
    UPDATE jobs AS j
    SET lease_expires_at = clock_timestamp() + :lease_duration,
        updated_at = clock_timestamp()
    FROM unnest(CAST(:job_ids AS uuid[]), CAST(:epochs AS integer[])) AS held(job_id, epoch)
    WHERE j.id = held.job_id
      AND j.id = ANY(:locked_ids)
      AND j.lease_epoch = held.epoch
      AND j.lease_owner = :worker_id
      AND j.state = 'RUNNING'
      AND j.lease_expires_at > clock_timestamp()
    RETURNING j.id, j.lease_epoch, j.cancel_requested_at IS NOT NULL AS cancel_requested
""")


@dataclass(frozen=True, slots=True)
class LeaseRenewal:
    """``lost`` leases are gone for good. A lease in neither set was locked and is undecided.

    ``cancel_requested`` is the part of ``renewed`` whose jobs somebody wants to cancel. Those
    leases are renewed too, because the worker needs them to report the cancellation.
    """

    renewed: frozenset[LeaseKey]
    lost: frozenset[LeaseKey]
    cancel_requested: frozenset[LeaseKey] = frozenset()


async def renew_leases(
    session: AsyncSession,
    *,
    worker_id: UUID,
    leases: Collection[LeaseKey],
    lease_duration: timedelta,
) -> LeaseRenewal:
    """Extend the unexpired leases among ``leases``. An expired lease is never revived."""
    if not leases:
        return LeaseRenewal(frozenset(), frozenset())
    job_ids = [job_id for job_id, _ in leases]
    locked = set(await session.scalars(_LOCK_JOBS, {"job_ids": job_ids}))
    if not locked:
        return LeaseRenewal(frozenset(), frozenset())
    parameters = {
        "worker_id": worker_id,
        "job_ids": job_ids,
        "epochs": [epoch for _, epoch in leases],
        "locked_ids": list(locked),
        "lease_duration": lease_duration,
    }
    retries_left = len(locked)
    while True:
        try:
            async with session.begin_nested():
                rows = (await session.execute(_RENEW, parameters)).all()
            break
        except IntegrityError as exc:
            # A lease ran out after the WHERE clause had read the clock and before the trigger
            # that guards renewals did. It must not take the other leases with it. The next
            # try no longer selects it, so there are at most as many tries as leases.
            if (
                not retries_left
                or not isinstance(exc.orig, CheckViolation)
                or exc.orig.diag.constraint_name != "jobs_validate_lease_expiry"
            ):
                raise
            retries_left -= 1
    renewed = frozenset((row.id, row.lease_epoch) for row in rows)
    return LeaseRenewal(
        renewed=renewed,
        lost=frozenset(lease for lease in leases if lease[0] in locked) - renewed,
        cancel_requested=frozenset(
            (row.id, row.lease_epoch) for row in rows if row.cancel_requested
        ),
    )
