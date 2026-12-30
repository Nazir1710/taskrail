"""The worker loop: claim, commit, execute, record, and keep the leases alive meanwhile."""

import asyncio
import logging
import pickle
import random
import time
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from contextlib import AbstractAsyncContextManager
from datetime import timedelta
from uuid import UUID, uuid4

from sqlalchemy.exc import DataError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from taskrail_core.domain.errors import StaleAttemptError
from taskrail_core.domain.jobs import (
    Cancelled,
    ClaimedJob,
    Completion,
    Failure,
    JobState,
    LeaseKey,
    Success,
)
from taskrail_core.persistence.claims import claim_jobs
from taskrail_core.persistence.completions import complete_attempt
from taskrail_core.persistence.engine import (
    STORAGE_UNAVAILABLE_ERRORS,
    SessionFactory,
    bounded_transaction,
)
from taskrail_core.persistence.leases import LeaseRenewal, renew_leases
from taskrail_core.persistence.workers import (
    record_worker_heartbeat,
    record_worker_shutdown,
    register_worker,
)
from taskrail_core.service import wait_until_set
from taskrail_core.telemetry.tracing import SpanKind, describe, mark_failed, traced
from taskrail_worker import metrics
from taskrail_worker.handler_process import HandlerProcess, preload_handlers
from taskrail_worker.registry import HandlerRegistry
from taskrail_worker.settings import WorkerSettings

logger = logging.getLogger(__name__)

_MAX_TRANSACTION_SECONDS = 10.0
_HANDLER_CLEANUP_SECONDS = 5.0


class HandlerShutdownError(Exception):
    """A handler supervisor could not stop within its cleanup budget."""


class IdleBackoff:
    """Doubling delay between empty polls, with jitter so workers do not poll in step."""

    def __init__(self, base: float, cap: float) -> None:
        self._base = base
        self._cap = cap
        self._current = base

    def reset(self) -> None:
        self._current = self._base

    def next_delay(self) -> float:
        delay = self._current
        self._current = min(self._cap, self._current * 2)
        return delay * random.uniform(0.5, 1.0)  # noqa: S311 - jitter, not cryptography


class Execution:
    """A claimed job and the conservative local deadline for its handler."""

    def __init__(self, claim: ClaimedJob, handler: HandlerProcess) -> None:
        self.claim = claim
        self.handler = handler
        self.abandoned = False
        self.cancelled = False
        self._expiry: asyncio.TimerHandle | None = None

    def trust_lease_until(self, deadline: float) -> None:
        if self.abandoned:
            return
        self.stop_timer()
        self._expiry = asyncio.get_running_loop().call_at(
            deadline,
            self.abandon,
            "lease could not be renewed in time, stopping handler",
            "lease_expired",
        )

    def cancel(self) -> None:
        """Stop the handler but keep the lease, which is needed to report the cancellation."""
        if self.abandoned or self.cancelled:
            return
        self.cancelled = True
        logger.info("cancellation requested, stopping handler", extra=_describe(self.claim))
        self.handler.kill()

    def abandon(self, message: str, reason: str) -> None:
        if self.abandoned:
            return
        self.abandoned = True
        self.stop_timer()
        metrics.ATTEMPTS_LOST.labels(reason).inc()
        logger.warning(message, extra=_describe(self.claim) | {"reason": reason})
        self.handler.kill()

    def stop_timer(self) -> None:
        if self._expiry is not None:
            self._expiry.cancel()


class Worker:
    """One worker process incarnation with a bounded number of execution slots."""

    def __init__(
        self,
        session_factory: SessionFactory,
        registry: HandlerRegistry,
        settings: WorkerSettings,
    ) -> None:
        pickle.dumps(registry)  # fail now, not per job, if a handler cannot be sent to a process
        self.worker_id: UUID = uuid4()
        self._sessions = session_factory
        self._registry = registry
        self._settings = settings
        self._lease_duration = timedelta(seconds=settings.lease_seconds)
        self._heartbeat_succeeded = True
        self._last_beat = time.monotonic()
        self._active: dict[asyncio.Task[None], Execution] = {}
        self._handlers: set[asyncio.Future[Success | Failure | None]] = set()
        # These threads only wait for handler processes.
        self._pool = ThreadPoolExecutor(settings.worker_concurrency, thread_name_prefix="handler")

    def is_responsive(self) -> bool:
        """False if the event loop hangs. An unavailable database does not make it hang."""
        limit = 3 * self._settings.heartbeat_seconds + _MAX_TRANSACTION_SECONDS
        return time.monotonic() - self._last_beat < limit

    async def run(self, stop: asyncio.Event) -> Sequence[UUID]:
        """Process jobs until ``stop`` is set, then drain.

        Returns the ids of jobs whose handlers were killed because the grace period ended.
        Their leases expire and a reaper recovers them.
        """
        async with self._transaction() as session:
            await register_worker(
                session,
                worker_id=self.worker_id,
                label=self._settings.worker_label,
                queues=self._settings.worker_queues,
                tasks=self._registry.refs,
                slots=self._settings.worker_concurrency,
                liveness_timeout=self._lease_duration,
            )
        logger.info(
            "worker started",
            extra={
                "worker_id": self.worker_id,
                "queues": self._settings.worker_queues,
                "tasks": [str(ref) for ref in sorted(self._registry.refs)],
                "concurrency": self._settings.worker_concurrency,
            },
        )
        metrics.SLOTS.set(self._settings.worker_concurrency)
        preload_handlers(self._registry.handler_modules)
        heartbeats = asyncio.create_task(self._send_heartbeats())
        # Without heartbeats every lease is going to expire, so a bug there ends the worker.
        heartbeats.add_done_callback(lambda _: stop.set())
        try:
            await self._poll(stop)
        finally:
            # Also on an unexpected error: let running handlers record their outcome.
            try:
                abandoned = await self._drain()
            finally:
                heartbeats.cancel()
                await asyncio.gather(heartbeats, return_exceptions=True)
            await self._announce_shutdown(abandoned)
        if not heartbeats.cancelled():
            heartbeats.result()
        return abandoned

    async def _poll(self, stop: asyncio.Event) -> None:
        backoff = IdleBackoff(
            self._settings.worker_poll_seconds, self._settings.worker_max_idle_seconds
        )
        while not stop.is_set():
            free_slots = self._settings.worker_concurrency - len(self._active)
            if free_slots == 0:
                await self._wait_for_free_slot(stop)
                continue
            claims: Sequence[ClaimedJob] = []
            # A worker that cannot renew leases must not take on more of them.
            if self._heartbeat_succeeded:
                sent_at = time.monotonic()
                try:
                    claims = await self._claim(free_slots)
                except STORAGE_UNAVAILABLE_ERRORS as exc:
                    self._heartbeat_succeeded = False
                    metrics.STORAGE_FAILURES.labels("claim").inc()
                    logger.error("claim failed, will retry", extra=_error_type(exc))
                for claim in claims:
                    self._start(claim, sent_at)
            if claims:
                backoff.reset()
            if len(claims) < free_slots:
                await wait_until_set(stop, backoff.next_delay())

    async def _claim(self, limit: int) -> Sequence[ClaimedJob]:
        async with self._transaction() as session:
            claims = await claim_jobs(
                session,
                worker_id=self.worker_id,
                queues=self._settings.worker_queues,
                tasks=self._registry.refs,
                limit=limit,
                lease_duration=self._lease_duration,
            )
        # The transaction is committed and its connection is back in the pool.
        return claims

    def _start(self, claim: ClaimedJob, sent_at: float) -> None:
        deadline = sent_at + self._settings.lease_seconds
        if time.monotonic() >= deadline:
            metrics.ATTEMPTS_LOST.labels("late_claim").inc()
            logger.warning("claim arrived too late to start handler", extra=_describe(claim))
            return
        if claim.waited_seconds is not None:
            metrics.WAIT_SECONDS.labels(claim.queue).observe(claim.waited_seconds)
        logger.info("job claimed", extra={"task": str(claim.task), **_describe(claim)})
        handler = HandlerProcess(
            self._registry,
            claim,
            max_result_bytes=self._settings.max_result_bytes,
            start_deadline=deadline,
            log_level=self._settings.log_level,
        )
        execution = Execution(claim, handler)
        execution.trust_lease_until(deadline)
        task = asyncio.create_task(self._process(execution), name=f"job-{claim.job_id}")
        self._active[task] = execution
        metrics.SLOTS_IN_USE.set(len(self._active))
        task.add_done_callback(self._finished)

    def _finished(self, task: asyncio.Task[None]) -> None:
        execution = self._active.pop(task)
        metrics.SLOTS_IN_USE.set(len(self._active))
        execution.stop_timer()
        if not task.cancelled() and (error := task.exception()) is not None:
            logger.error(
                "unexpected error, job stays RUNNING until its lease expires",
                extra=_describe(execution.claim) | _error_type(error),
            )

    async def _process(self, execution: Execution) -> None:
        claim = execution.claim
        # Continues the trace of the submission, however long ago and in whichever process.
        with traced(
            f"job {claim.task}",
            {
                "taskrail.job.id": claim.job_id,
                "taskrail.job.attempt": claim.attempt_no,
                "taskrail.job.queue": claim.queue,
                "taskrail.worker.id": claim.worker_id,
                "taskrail.job.waited_seconds": claim.waited_seconds,
            },
            parent=claim.trace_parent,
            kind=SpanKind.CONSUMER,
        ) as span:
            started = time.monotonic()
            completion = await self._execute(execution)
            if completion is None:
                mark_failed(span, "abandoned")
                return
            metrics.EXECUTION_SECONDS.labels(str(claim.task)).observe(time.monotonic() - started)
            if isinstance(completion, Failure):
                mark_failed(span, completion.code)
            state = await self._record(claim, completion)
            describe(
                span,
                {"taskrail.job.outcome": _outcome(completion), "taskrail.job.state": state},
            )

    async def _execute(self, execution: Execution) -> Completion | None:
        """Wait for the handler. ``None`` means that this worker must not report anything."""
        handler = asyncio.get_running_loop().run_in_executor(self._pool, execution.handler.run)
        self._handlers.add(handler)
        handler.add_done_callback(self._handler_stopped)
        completion: Completion | None = await asyncio.shield(handler)
        if completion is None and execution.cancelled and not execution.abandoned:
            completion = Cancelled()
        return completion

    def _handler_stopped(self, handler: asyncio.Future[Success | Failure | None]) -> None:
        self._handlers.discard(handler)
        if not handler.cancelled():
            handler.exception()  # A cancelled job task may no longer be awaiting this future.

    async def _record(self, claim: ClaimedJob, completion: Completion) -> JobState | None:
        """Persist the outcome, retrying through short outages. Never re-runs the handler.

        Returns the state of the job, or ``None`` if the outcome could not be recorded.
        """
        deadline = time.monotonic() + self._settings.worker_completion_retry_seconds
        delay = 0.1
        while True:
            try:
                async with self._transaction() as session:
                    recorded = await complete_attempt(session, claim, completion)
            except StaleAttemptError:
                metrics.ATTEMPTS_LOST.labels("stale").inc()
                logger.warning("completion rejected as stale", extra=_describe(claim))
                return None
            except DataError:
                if isinstance(completion, Failure):
                    raise
                # PostgreSQL refused a value that passed validation; keep the job finite.
                completion = Failure(
                    "invalid_result", "result was rejected by the database", retryable=False
                )
            except STORAGE_UNAVAILABLE_ERRORS as exc:
                metrics.STORAGE_FAILURES.labels("completion").inc()
                context = _describe(claim) | _error_type(exc)
                if time.monotonic() + delay > deadline:
                    metrics.ATTEMPTS_LOST.labels("storage").inc()
                    logger.error(
                        "giving up on completion, job stays RUNNING until its lease expires",
                        extra=context,
                    )
                    return None
                logger.warning("completion failed, will retry", extra=context)
                await asyncio.sleep(delay)
                delay = min(delay * 2, 5.0)
            else:
                context = {"outcome": _outcome(completion), "job_state": recorded.state}
                if recorded.retry_delay_seconds is not None:
                    context["retry_delay_seconds"] = round(recorded.retry_delay_seconds, 3)
                # A repeat of a commit whose answer was lost still counts once, here.
                metrics.ATTEMPTS.labels(str(claim.task), _outcome(completion), recorded.state).inc()
                logger.info("attempt finished", extra=context | _describe(claim))
                return recorded.state

    async def _send_heartbeats(self) -> None:
        """Report liveness and renew all held leases, independently of handler execution."""
        interval = self._settings.heartbeat_seconds
        delay = interval
        while True:
            await asyncio.sleep(delay)
            sent_at = self._last_beat = time.monotonic()
            executions = {
                item.claim.lease: item for item in self._active.values() if not item.abandoned
            }
            try:
                renewal = await self._heartbeat(executions)
            except (SQLAlchemyError, TimeoutError) as exc:
                self._heartbeat_succeeded = False
                delay = min(interval, 1.0)
                metrics.STORAGE_FAILURES.labels("heartbeat").inc()
                logger.error("heartbeat failed, claiming is paused", extra=_error_type(exc))
                continue
            self._heartbeat_succeeded = True
            delay = interval
            active = {item.claim.lease: item for item in self._active.values()}
            for lease in renewal.renewed & active.keys():
                active[lease].trust_lease_until(sent_at + self._settings.lease_seconds)
            for lease in renewal.lost & active.keys():
                active[lease].abandon("lease lost, stopping handler", "lease_lost")
            for lease in renewal.cancel_requested & active.keys():
                active[lease].cancel()
            if executions:
                logger.info(
                    "leases renewed",
                    extra={"worker_id": self.worker_id, "count": len(renewal.renewed)},
                )

    async def _heartbeat(self, executions: dict[LeaseKey, Execution]) -> LeaseRenewal:
        # Short, to leave time for another try: repeating a renewal is harmless.
        async with bounded_transaction(
            self._sessions, seconds=self._settings.heartbeat_seconds
        ) as session:
            await record_worker_heartbeat(session, self.worker_id)
            return await renew_leases(
                session,
                worker_id=self.worker_id,
                leases=executions.keys(),
                lease_duration=self._lease_duration,
            )

    def _transaction(self) -> AbstractAsyncContextManager[AsyncSession]:
        # Giving up early is costly: a claim that did commit would be stranded until its lease
        # expires. Waiting longer than the lease is pointless.
        seconds = min(self._settings.lease_seconds, _MAX_TRANSACTION_SECONDS)
        return bounded_transaction(self._sessions, seconds=seconds)

    async def _wait_for_free_slot(self, stop: asyncio.Event) -> None:
        stopping = asyncio.create_task(stop.wait())
        try:
            await asyncio.wait({stopping, *self._active}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            stopping.cancel()

    async def _drain(self) -> Sequence[UUID]:
        logger.info(
            "worker stopping",
            extra={"worker_id": self.worker_id, "active_jobs": len(self._active)},
        )
        abandoned: list[UUID] = []
        if self._active:
            _, pending = await asyncio.wait(
                set(self._active), timeout=self._settings.worker_shutdown_grace_seconds
            )
            for task in pending:
                execution = self._active[task]
                abandoned.append(execution.claim.job_id)
                execution.abandon(
                    "grace period ended, job stays RUNNING until its lease expires", "shutdown"
                )
                task.cancel()
            await asyncio.gather(*pending, return_exceptions=True)
        self._pool.shutdown(wait=False, cancel_futures=True)
        if self._handlers:
            _, stuck = await asyncio.wait(self._handlers, timeout=_HANDLER_CLEANUP_SECONDS)
            if stuck:
                raise HandlerShutdownError
        return abandoned

    async def _announce_shutdown(self, abandoned: Sequence[UUID]) -> None:
        context = {"worker_id": self.worker_id, "abandoned_jobs": len(abandoned)}
        try:
            async with self._transaction() as session:
                await record_worker_shutdown(session, self.worker_id)
        except (SQLAlchemyError, TimeoutError) as exc:
            logger.warning("could not record worker shutdown", extra=context | _error_type(exc))
        else:
            logger.info("worker stopped", extra=context)


def _outcome(completion: Completion) -> str:
    match completion:
        case Success():
            return "succeeded"
        case Failure():
            return completion.code
        case Cancelled():
            return "cancelled"


def _describe(claim: ClaimedJob) -> dict[str, object]:
    return {
        "job_id": claim.job_id,
        "attempt_no": claim.attempt_no,
        "lease_epoch": claim.lease_epoch,
        "worker_id": claim.worker_id,
    }


def _error_type(error: BaseException) -> dict[str, object]:
    return {"error_type": type(error).__name__}
