"""Helpers shared by the test suites."""

import asyncio
import os
import socket
import sys
from collections.abc import AsyncIterator, Callable, Sequence
from contextlib import asynccontextmanager, suppress
from datetime import datetime, timedelta
from pathlib import Path
from uuid import UUID, uuid4

from pydantic import JsonValue, SecretStr
from sqlalchemy import make_url, text
from sqlalchemy.ext.asyncio import AsyncSession

from benchmarks.invariants import INVARIANTS
from taskrail_core.domain.cron import CronExpression
from taskrail_core.domain.jobs import ClaimedJob, Completion
from taskrail_core.domain.policy import DEFAULT_POLICY, ExecutionPolicy
from taskrail_core.domain.submission import JobSubmission, prepare_submission
from taskrail_core.domain.tasks import TaskRef
from taskrail_core.manifest import ECHO_V1, MANIFEST
from taskrail_core.persistence.cancellations import cancel_job
from taskrail_core.persistence.claims import claim_jobs
from taskrail_core.persistence.completions import RecordedCompletion, complete_attempt
from taskrail_core.persistence.engine import SessionFactory
from taskrail_core.persistence.models import Job
from taskrail_core.persistence.recovery import RecoveredJob, recover_expired_jobs
from taskrail_core.persistence.schedules import (
    ProcessedSchedule,
    ScheduleDefinition,
    create_schedule,
    lock_schedule,
    process_due_schedules,
    update_schedule,
)
from taskrail_core.persistence.submissions import submit_job
from taskrail_worker.settings import WorkerSettings

REPO_ROOT = Path(__file__).resolve().parent.parent
ALL_TASKS = frozenset(spec.ref for spec in MANIFEST)
LEASE = timedelta(seconds=30)


async def submit(
    sessions: SessionFactory,
    ref: TaskRef = ECHO_V1,
    task_input: JsonValue = None,
    *,
    queue: str = "default",
    policy: ExecutionPolicy = DEFAULT_POLICY,
    run_at: datetime | None = None,
) -> UUID:
    submission = prepare_submission(
        MANIFEST,
        task_name=ref.name,
        task_version=ref.version,
        queue=queue,
        task_input={"message": "hi"} if task_input is None else task_input,
        max_input_bytes=256 * 1024,
        policy=policy,
        run_at=run_at,
    )
    async with sessions.begin() as session:
        return (await submit_job(session, submission)).job.id


async def claim(
    sessions: SessionFactory,
    *,
    limit: int = 1,
    worker_id: UUID | None = None,
    queues: Sequence[str] = ("default",),
    tasks: frozenset[TaskRef] = ALL_TASKS,
    lease: timedelta = LEASE,
) -> Sequence[ClaimedJob]:
    async with sessions.begin() as session:
        return await claim_in(
            session, limit=limit, worker_id=worker_id, queues=queues, tasks=tasks, lease=lease
        )


async def claim_in(
    session: AsyncSession,
    *,
    limit: int = 1,
    worker_id: UUID | None = None,
    queues: Sequence[str] = ("default",),
    tasks: frozenset[TaskRef] = ALL_TASKS,
    lease: timedelta = LEASE,
) -> Sequence[ClaimedJob]:
    """Claim in a transaction that the caller keeps open."""
    return await claim_jobs(
        session,
        worker_id=worker_id or uuid4(),
        queues=queues,
        tasks=tasks,
        limit=limit,
        lease_duration=lease,
    )


async def complete(
    sessions: SessionFactory,
    claimed: ClaimedJob,
    completion: Completion,
    *,
    draw: Callable[[], float] = lambda: 0.0,
) -> RecordedCompletion:
    """Record an outcome. By default the jitter is zero, so a retry is due at once."""
    async with sessions.begin() as session:
        return await complete_attempt(session, claimed, completion, draw=draw)


async def cancel(sessions: SessionFactory, job_id: UUID) -> Job | None:
    async with sessions.begin() as session:
        return await cancel_job(session, job_id)


async def add_schedule(
    sessions: SessionFactory,
    cron: str = "0 0 * * *",
    *,
    grace_seconds: float = 604_800,
    days_overdue: int | None = None,
    task_input: JsonValue = None,
    policy: ExecutionPolicy = DEFAULT_POLICY,
) -> UUID:
    """Add a schedule, by default for midnight UTC.

    ``days_overdue=0`` makes today's midnight the next occurrence, 1 yesterday's, and so on, as
    if no scheduler had run since.
    """
    submission = JobSubmission(
        ECHO_V1, "default", {"message": "hi"} if task_input is None else task_input, policy
    )
    definition = ScheduleDefinition(submission, CronExpression(cron), grace_seconds)
    async with sessions.begin() as session:
        schedule = (await create_schedule(session, definition)).schedule
        if days_overdue is not None:
            await session.execute(
                text(
                    "UPDATE schedules SET next_due_at ="
                    " date_trunc('day', now(), 'UTC') - :age * interval '1 day' WHERE id = :id"
                ),
                {"age": days_overdue, "id": schedule.id},
            )
    return schedule.id


async def change_schedule(
    sessions: SessionFactory,
    schedule_id: UUID,
    *,
    cron: str = "0 0 * * *",
    message: str = "hi",
    enabled: bool = True,
) -> None:
    submission = JobSubmission(ECHO_V1, "default", {"message": message})
    definition = ScheduleDefinition(submission, CronExpression(cron), 604_800)
    async with sessions.begin() as session:
        schedule = await lock_schedule(session, schedule_id)
        assert schedule is not None
        await update_schedule(session, schedule, definition, enabled=enabled)


async def process_schedules(
    sessions: SessionFactory, *, limit: int = 100
) -> Sequence[ProcessedSchedule]:
    async with sessions.begin() as session:
        return await process_due_schedules(session, limit=limit)


async def recover(
    sessions: SessionFactory, *, limit: int = 100, draw: Callable[[], float] = lambda: 0.0
) -> Sequence[RecoveredJob]:
    async with sessions.begin() as session:
        return await recover_expired_jobs(session, limit=limit, draw=draw)


async def expire_leases(sessions: SessionFactory) -> None:
    """Move all current leases into the past, as if their workers had gone silent."""
    async with sessions.begin() as session:
        await session.execute(
            text(
                "UPDATE jobs SET lease_expires_at = now() - interval '1 second'"
                " WHERE state = 'RUNNING'"
            )
        )


async def fetch_all(
    sessions: SessionFactory, sql: str, **params: object
) -> list[tuple[object, ...]]:
    async with sessions.begin() as session:
        return [tuple(row) for row in await session.execute(text(sql), params)]


async def assert_database_invariants(sessions: SessionFactory) -> None:
    """Cross-table invariants that no single CHECK constraint can express."""
    for name, query in INVARIANTS.items():
        assert await fetch_all(sessions, query) == [], f"violated: {name}"


async def wait_until_blocked(sessions: SessionFactory) -> None:
    """Wait until some session of the test database waits for a lock."""
    async with asyncio.timeout(10):
        while not await fetch_all(
            sessions,
            "SELECT 1 FROM pg_stat_activity"
            " WHERE wait_event_type = 'Lock' AND datname = current_database()",
        ):
            await asyncio.sleep(0.005)


def worker_settings(database_url: str, **overrides: object) -> WorkerSettings:
    values: dict[str, object] = {
        "database_url": SecretStr(database_url),
        "worker_poll_seconds": 0.01,
        "worker_max_idle_seconds": 0.05,
        "worker_shutdown_grace_seconds": 10.0,
        **overrides,
    }
    return WorkerSettings.model_validate(values)


async def wait_until(condition: Callable[[], bool], *, timeout: float = 10.0) -> None:  # noqa: ASYNC109
    async with asyncio.timeout(timeout):
        while not condition():
            await asyncio.sleep(0.005)


async def wait_for_states(sessions: SessionFactory, expected: dict[str, int]) -> None:
    current: dict[str, object] = {}
    try:
        async with asyncio.timeout(20):
            while current != expected:
                await asyncio.sleep(0.01)
                rows = await fetch_all(sessions, "SELECT state, count(*) FROM jobs GROUP BY state")
                current = {str(state): count for state, count in rows}
    except TimeoutError:
        raise AssertionError(f"expected {expected}, last seen {current}") from None


class Gate:
    """Controls the ``wait_for_release`` handler, see ``process_handlers``."""

    def __init__(self, directory: Path) -> None:
        self._directory = directory

    @property
    def job_input(self) -> JsonValue:
        return {"message": str(self._directory)}

    @property
    def started(self) -> dict[tuple[UUID, int], int]:
        """Process id of every handler that started, by job and attempt number."""
        return {
            (UUID(job_id), int(attempt_no)): int(path.read_text())
            for path in self._directory.glob("started.*")
            for _, job_id, attempt_no in [path.name.split(".")]
        }

    def release(self) -> None:
        (self._directory / "release").touch()


def process_is_running(pid: int) -> bool:
    try:
        # A killed process stays visible as a zombie until its parent collects it.
        return Path(f"/proc/{pid}/stat").read_text().rpartition(")")[2].split()[0] != "Z"
    except (FileNotFoundError, ProcessLookupError):
        return False


class ServiceProcess:
    """A TaskRail service running as a separate operating system process."""

    def __init__(self, process: asyncio.subprocess.Process) -> None:
        self._process = process
        self._read_lines: list[str] = []
        self._output: str | None = None

    @property
    def pid(self) -> int:
        return self._process.pid

    def send_signal(self, signum: int) -> None:
        self._process.send_signal(signum)

    async def wait_for_log(self, message: str) -> None:
        if any(message in line for line in self._read_lines):
            return
        stdout = self._process.stdout
        assert stdout is not None
        try:
            async with asyncio.timeout(10):
                while line := await stdout.readline():
                    decoded = line.decode()
                    self._read_lines.append(decoded)
                    if message in decoded:
                        return
        except TimeoutError:
            pass
        raise AssertionError(f"missing service log {message!r}\n{''.join(self._read_lines)}")

    async def finish(self) -> tuple[int | None, str]:
        if self._output is None:
            output, _ = await asyncio.wait_for(self._process.communicate(), 20)
            self._output = "".join(self._read_lines) + output.decode()
        return self._process.returncode, self._output

    async def kill(self) -> None:
        if self._process.returncode is None:
            self._process.kill()
        await self.finish()


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port: int = probe.getsockname()[1]
    return port


@asynccontextmanager
async def service(
    module: str, database_url: str, *arguments: str, **env: str
) -> AsyncIterator[ServiceProcess]:
    """Run ``python -m module``. It is killed on exit if the test has not stopped it."""
    process = ServiceProcess(
        await asyncio.create_subprocess_exec(
            sys.executable,
            "-m",
            module,
            *arguments,
            cwd=REPO_ROOT / "tests",
            env={**os.environ, "TASKRAIL_DATABASE_URL": database_url, **env},
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
        )
    )
    try:
        yield process
    finally:
        await process.kill()


class DatabaseProxy:
    """A TCP proxy in front of PostgreSQL whose connections can be cut or frozen."""

    def __init__(self, database_url: str) -> None:
        self._upstream = make_url(database_url)
        self._refusing = False
        self._flowing = asyncio.Event()
        self._flowing.set()
        self._writers: set[asyncio.StreamWriter] = set()
        self.holding_data = False
        self._port = 0

    @property
    def url(self) -> str:
        url = self._upstream.set(host="127.0.0.1", port=self._port)
        return url.render_as_string(hide_password=False)

    def cut(self) -> None:
        """Drop every connection and refuse new ones."""
        self._refusing = True
        for writer in self._writers:
            writer.transport.abort()

    def freeze(self) -> None:
        """Keep connections open but stop forwarding data."""
        self._flowing.clear()

    def restore(self) -> None:
        self._refusing = False
        self._flowing.set()

    @asynccontextmanager
    async def serving(self) -> AsyncIterator["DatabaseProxy"]:
        server = await asyncio.start_server(self._accept, "127.0.0.1", 0)
        self._port = server.sockets[0].getsockname()[1]
        try:
            yield self
        finally:
            server.close()
            self.cut()
            self._flowing.set()
            await server.wait_closed()

    async def _accept(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        if self._refusing:
            writer.transport.abort()
            return
        upstream_reader, upstream_writer = await asyncio.open_connection(
            self._upstream.host, self._upstream.port or 5432
        )
        pair = {writer, upstream_writer}
        self._writers |= pair
        try:
            await asyncio.wait(
                [
                    asyncio.create_task(self._forward(reader, upstream_writer)),
                    asyncio.create_task(self._forward(upstream_reader, writer)),
                ]
            )
        finally:
            self._writers -= pair

    async def _forward(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        with suppress(ConnectionError):
            while data := await reader.read(65536):
                self.holding_data = not self._flowing.is_set()
                await self._flowing.wait()
                writer.write(data)
                await writer.drain()
        writer.transport.abort()
