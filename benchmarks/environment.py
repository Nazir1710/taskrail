"""A disposable PostgreSQL and the real services, started as processes of their own."""

import json
import os
import platform
import secrets
import signal
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from importlib.metadata import version
from pathlib import Path
from types import TracebackType
from typing import Any, Self

import psycopg
from psycopg import sql
from psycopg.rows import TupleRow

from benchmarks.sampling import ContainerUsage

REPOSITORY = Path(__file__).resolve().parents[1]
POSTGRES_IMAGE = "postgres:17-alpine"
# Two settings differ from the image: the extension only counts, and timing costs little.
POSTGRES_OPTIONS = ("shared_preload_libraries=pg_stat_statements", "track_io_timing=on")
_ROLES = ("OWNER", "API", "WORKER", "MAINTENANCE")

# A load test sends as one credential what many clients would send in production.
API_SETTINGS = {"TASKRAIL_RATE_LIMIT_PER_SECOND": "0", "TASKRAIL_MAX_WAITING_JOBS": "0"}

type Connection = psycopg.Connection[TupleRow]


def wait_for(condition: Callable[[], bool], what: str, seconds: float = 60) -> None:
    deadline = time.monotonic() + seconds
    while not condition():
        if time.monotonic() > deadline:
            raise TimeoutError(f"gave up waiting for {what} after {seconds:g} s")
        time.sleep(0.05)


def run(*command: str, env: dict[str, str] | None = None) -> str:
    result = subprocess.run(  # noqa: S603
        command, check=False, capture_output=True, text=True, cwd=REPOSITORY, env=env
    )
    if result.returncode:
        raise SystemExit(f"{' '.join(command[:4])} failed:\n{result.stderr or result.stdout}")
    return result.stdout.strip()


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port: int = probe.getsockname()[1]
    return port


class Service:
    def __init__(self, name: str, module: str, env: dict[str, str], directory: Path) -> None:
        self.name = name
        self.log = directory / f"{name}-{secrets.token_hex(3)}.log"
        with self.log.open("wb") as output:
            self.process = subprocess.Popen(  # noqa: S603
                [sys.executable, "-m", module],
                cwd=directory,
                env=env,
                stdout=output,
                stderr=subprocess.STDOUT,
            )

    def stop(self, signum: int = signal.SIGTERM) -> None:
        if self.process.poll() is None:
            self.process.send_signal(signum)
        try:
            self.process.wait(45)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.wait()


class Database:
    """The PostgreSQL container, with a migrated database that is copied for each measurement."""

    def __init__(self) -> None:
        self.container = f"taskrail-bench-{secrets.token_hex(4)}"
        self._password = secrets.token_hex(16)
        self.port = 0

    def __enter__(self) -> Self:
        # A fixed port: Docker would choose another one when the container is restarted.
        self.port = free_port()
        run(
            *("docker", "run", "--detach", "--rm", "--name", self.container),
            *("--publish", f"127.0.0.1:{self.port}:5432", "--shm-size", "256m"),
            *("--env", "POSTGRES_USER=taskrail", "--env", f"POSTGRES_PASSWORD={self._password}"),
            POSTGRES_IMAGE,
            *(part for option in POSTGRES_OPTIONS for part in ("-c", option)),
        )
        try:
            wait_for(self.is_ready, "PostgreSQL")
            passwords = {f"TASKRAIL_DB_{role}_PASSWORD": self._password for role in _ROLES}
            run(
                *(sys.executable, "-m", "taskrail_api.admin", "setup-database"),
                env=os.environ | passwords | {"TASKRAIL_DATABASE_URL": self.url("taskrail")},
            )
            run(
                *(sys.executable, "-m", "alembic", "upgrade", "head"),
                env=os.environ
                | {"TASKRAIL_DATABASE_URL": self.url("taskrail", user="taskrail_owner")},
            )
        except BaseException:
            self.__exit__(None, None, None)
            raise
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        subprocess.run(  # noqa: S603
            ["docker", "rm", "--force", "--volumes", self.container],  # noqa: S607
            check=False,
            capture_output=True,
        )

    def is_ready(self) -> bool:
        try:
            with self.connect("taskrail"):
                return True
        except psycopg.OperationalError:
            return False

    def url(self, database: str, *, user: str = "taskrail") -> str:
        return f"postgresql+psycopg://{user}:{self._password}@127.0.0.1:{self.port}/{database}"

    def connect(self, database: str) -> Connection:
        dsn = self.url(database).replace("+psycopg", "")
        return psycopg.connect(dsn, autocommit=True, connect_timeout=3)

    @contextmanager
    def copy(self) -> Iterator[str]:
        """A new, empty, migrated database."""
        name = f"bench_{secrets.token_hex(4)}"
        with self.connect("postgres") as connection:
            connection.execute(
                sql.SQL("CREATE DATABASE {} TEMPLATE taskrail").format(sql.Identifier(name))
            )
        try:
            yield name
        finally:
            with self.connect("postgres") as connection:
                connection.execute(
                    sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(name))
                )


class Stack:
    """Services on one database. Everything that was started is stopped at the end."""

    def __init__(self, server: Database, database: str, directory: Path) -> None:
        self.server = server
        self.database = database
        self.directory = directory
        self.api: list[Service] = []
        self.workers: list[Service] = []
        self.maintenance: list[Service] = []
        self.urls: list[str] = []
        self.key = ""
        self.connection = server.connect(database)

    def environment(self, role: str, settings: Mapping[str, str] | None = None) -> dict[str, str]:
        inherited = {k: v for k, v in os.environ.items() if not k.startswith("TASKRAIL_")}
        url = self.server.url(self.database, user=f"taskrail_{role}")
        return inherited | {"TASKRAIL_DATABASE_URL": url, **(settings or {})}

    def start_api(
        self, *, port: int | None = None, settings: Mapping[str, str] | None = None
    ) -> str:
        port = port or free_port()
        url = f"http://127.0.0.1:{port}"
        env = self.environment(
            "api", {"TASKRAIL_API_PORT": str(port), **API_SETTINGS, **(settings or {})}
        )
        self.api.append(Service("api", "taskrail_api", env, self.directory))
        wait_for(lambda: _answers(f"{url}/health/ready"), "the API")
        if url not in self.urls:
            self.urls.append(url)
        if not self.key:
            output = run(
                *(sys.executable, "-m", "taskrail_api.admin", "create-key"),
                *("--name", "benchmark", "--role", "administrator"),
                env=self.environment("api"),
            )
            self.key = next(word for word in output.split() if word.startswith("trk_"))
        return url

    def start_workers(self, count: int, *, concurrency: int = 4) -> None:
        env = self.environment("worker", {"TASKRAIL_WORKER_CONCURRENCY": str(concurrency)})
        expected = self.count("SELECT count(*) FROM workers WHERE shutdown_at IS NULL") + count
        for _ in range(count):
            self.workers.append(Service("worker", "taskrail_worker", env, self.directory))
        wait_for(
            lambda: (
                self.count("SELECT count(*) FROM workers WHERE shutdown_at IS NULL") >= expected
            ),
            "the workers",
        )

    def start_maintenance(self, settings: Mapping[str, str] | None = None) -> None:
        env = self.environment("maintenance", settings)
        self.maintenance.append(Service("maintenance", "taskrail_maintenance", env, self.directory))

    def rows(self, query: str, *parameters: object) -> list[tuple[Any, ...]]:
        return self.connection.execute(query, parameters or None).fetchall()

    def count(self, query: str, *parameters: object) -> int:
        return int(self.rows(query, *parameters)[0][0])

    def process_groups(self) -> dict[str, list[int]]:
        services = {"api": self.api, "workers": self.workers, "maintenance": self.maintenance}
        return {
            name: [item.process.pid for item in items if item.process.poll() is None]
            for name, items in services.items()
            if items
        }

    def container_usage(self) -> ContainerUsage:
        return ContainerUsage(self.server.container)

    def close(self) -> None:
        self.connection.close()
        services = [*self.workers, *self.maintenance, *self.api]
        for service in services:
            if service.process.poll() is None:
                service.process.terminate()
        for service in services:
            service.stop()


def _answers(url: str) -> bool:
    try:
        with urllib.request.urlopen(url, timeout=2) as response:  # noqa: S310
            return bool(response.status == 200)
    except OSError:
        return False


@contextmanager
def stack(server: Database) -> Iterator[Stack]:
    with (
        server.copy() as database,
        tempfile.TemporaryDirectory(prefix="taskrail-bench-") as directory,
    ):
        services = Stack(server, database, Path(directory))
        try:
            yield services
        finally:
            services.close()


def describe(server: Database) -> dict[str, object]:
    """What a reader needs to judge the numbers. Nothing here identifies the computer."""
    cpu = next(
        (
            line.partition(":")[2].strip()
            for line in Path("/proc/cpuinfo").read_text().splitlines()
            if line.startswith("model name")
        ),
        platform.machine(),
    )
    memory = Path("/proc/meminfo").read_text().split()
    settings = [
        "server_version",
        "shared_buffers",
        "work_mem",
        "max_connections",
        "synchronous_commit",
        "fsync",
        "full_page_writes",
        "max_wal_size",
        "effective_cache_size",
        "random_page_cost",
    ]
    with server.connect("taskrail") as connection:
        database: dict[str, str] = dict(
            connection.execute(
                "SELECT name, current_setting(name) FROM pg_settings WHERE name = ANY(%s)",
                [settings],
            ).fetchall()
        )
    return {
        "hardware": {
            "cpu": cpu,
            "logical_cpus": os.cpu_count(),
            "memory_mib": int(memory[memory.index("MemTotal:") + 1]) // 1024,
        },
        "software": {
            "kernel": platform.release(),
            "python": platform.python_version(),
            "docker": json.loads(run("docker", "version", "--format", "{{json .Server.Version}}")),
            "postgres_image": POSTGRES_IMAGE,
            **{
                name: version(name)
                for name in ("taskrail-core", "fastapi", "uvicorn", "SQLAlchemy", "psycopg")
            },
        },
        "database": database,
        "database_options": list(POSTGRES_OPTIONS),
        "api_settings": API_SETTINGS,
        "load_average": round(os.getloadavg()[0], 2),
    }
