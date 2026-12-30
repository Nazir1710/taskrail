"""The services work with their own database roles, and those can do nothing else."""

import asyncio
import json
import os
import subprocess
import sys
from collections.abc import Iterator
from dataclasses import dataclass, field
from uuid import uuid4

import httpx
import psycopg
import pytest
from psycopg import sql
from psycopg.errors import InsufficientPrivilege
from sqlalchemy import make_url

from api_support import bearer
from conftest import migrate
from support import REPO_ROOT, assert_database_invariants, free_port, service
from taskrail_core.persistence.engine import create_engine, create_session_factory
from taskrail_core.persistence.roles import PRIVILEGES, DatabaseRole
from taskrail_core.settings import DatabaseSettings

RUNTIME = (DatabaseRole.API, DatabaseRole.WORKER, DatabaseRole.MAINTENANCE)
SCHEMA_CHANGES = (
    "CREATE TABLE intruder (id int)",
    "ALTER TABLE jobs ADD COLUMN intruder int",
    "ALTER TABLE jobs DISABLE TRIGGER ALL",
    "DROP TRIGGER jobs_terminal_immutable ON jobs",
    "DROP TABLE job_attempts",
    "TRUNCATE execution_events",
    "CREATE OR REPLACE FUNCTION taskrail_reject_update() RETURNS trigger"
    " LANGUAGE plpgsql AS 'BEGIN RETURN NEW; END'",
    "DELETE FROM jobs",
    "DELETE FROM execution_events",
    "UPDATE execution_events SET event_type = 'job.dead'",
    "UPDATE alembic_version SET version_num = '0001'",
    "SET session_replication_role = replica",
    "CREATE ROLE intruder SUPERUSER",
)


@dataclass(frozen=True)
class Cluster:
    """A database and the roles made for it. The prefix keeps other roles of the server safe."""

    admin_url: str = field(repr=False)
    prefix: str

    def url(self, role: DatabaseRole) -> str:
        url = make_url(self.admin_url).set(
            username=role.named(self.prefix), password=self.password(role)
        )
        return url.render_as_string(hide_password=False)

    def password(self, role: DatabaseRole) -> str:
        return f"{role.value}-{self.prefix}-0123456789"

    def connect(self, role: DatabaseRole | None = None) -> psycopg.Connection[tuple[object, ...]]:
        url = self.admin_url if role is None else self.url(role)
        return psycopg.connect(url.replace("+psycopg", ""), autocommit=True)

    def set_up(self, *arguments: str, **env: str) -> subprocess.CompletedProcess[str]:
        passwords = {
            f"TASKRAIL_DB_{role.upper()}_PASSWORD": self.password(role) for role in PRIVILEGES
        }
        passwords["TASKRAIL_DB_OWNER_PASSWORD"] = self.password(DatabaseRole.OWNER)
        return subprocess.run(
            [
                sys.executable,
                "-m",
                "taskrail_api.admin",
                "setup-database",
                *("--prefix", self.prefix),
                *arguments,
            ],
            cwd=REPO_ROOT,
            env={**os.environ, "TASKRAIL_DATABASE_URL": self.admin_url, **passwords, **env},
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )


@pytest.fixture
def cluster(empty_database_url: str) -> Iterator[Cluster]:
    cluster = Cluster(empty_database_url, f"test_{uuid4().hex[:12]}")
    try:
        yield cluster
    finally:
        with cluster.connect() as connection:
            for role in DatabaseRole:
                name = role.named(cluster.prefix)
                if connection.execute(
                    "SELECT 1 FROM pg_roles WHERE rolname = %s", [name]
                ).fetchone():
                    identifier = sql.Identifier(name)
                    connection.execute(
                        sql.SQL("REASSIGN OWNED BY {} TO CURRENT_USER").format(identifier)
                    )
                    connection.execute(sql.SQL("DROP OWNED BY {} CASCADE").format(identifier))
                    connection.execute(sql.SQL("DROP ROLE {}").format(identifier))


def prepare(cluster: Cluster) -> None:
    done = cluster.set_up()
    assert done.returncode == 0, done.stderr
    migrate(cluster.url(DatabaseRole.OWNER), "head")


def owners(cluster: Cluster) -> set[object]:
    with cluster.connect() as connection:
        return {
            owner
            for (owner,) in connection.execute(
                "SELECT relowner::regrole::text FROM pg_class"
                " WHERE relnamespace = 'public'::regnamespace"
                " UNION SELECT proowner::regrole::text FROM pg_proc"
                " WHERE pronamespace = 'public'::regnamespace"
            )
        }


def test_each_role_has_exactly_the_listed_privileges(cluster: Cluster) -> None:
    prepare(cluster)
    with cluster.connect() as connection:
        tables = [
            str(name)
            for (name,) in connection.execute(
                "SELECT relname FROM pg_class"
                " WHERE relnamespace = 'public'::regnamespace AND relkind = 'r'"
            )
        ]
        for role, expected in PRIVILEGES.items():
            granted: dict[str, set[object]] = {table: set() for table in tables}
            for table, privilege in connection.execute(
                "SELECT relname, privilege_type FROM pg_class, aclexplode(relacl)"
                " WHERE relnamespace = 'public'::regnamespace AND grantee = %s::regrole",
                [role.named(cluster.prefix)],
            ):
                granted[str(table)].add(privilege)
            wanted = {
                table: set()
                if "(" in expected.get(table, "")  # columns only
                else set(expected.get(table, "").split(", ")) - {""}
                for table in tables
            }
            assert granted == wanted, role


@pytest.mark.parametrize("role", [*RUNTIME, DatabaseRole.READONLY])
def test_no_service_can_change_the_schema_or_erase_history(
    cluster: Cluster, role: DatabaseRole
) -> None:
    prepare(cluster)
    with cluster.connect(role) as connection:
        for statement in SCHEMA_CHANGES:
            with pytest.raises(InsufficientPrivilege):
                connection.execute(statement)


@pytest.mark.parametrize("role", [DatabaseRole.WORKER, DatabaseRole.MAINTENANCE])
def test_credentials_are_closed_to_everything_but_the_api(
    cluster: Cluster, role: DatabaseRole
) -> None:
    """A handler runs with the worker's role. It must not be able to make itself a key."""
    prepare(cluster)
    with cluster.connect(role) as connection:
        for statement in (
            "SELECT * FROM api_credentials",
            "INSERT INTO api_credentials DEFAULT VALUES",
            "UPDATE api_credentials SET revoked_at = NULL",
            "SELECT * FROM browser_sessions",
        ):
            with pytest.raises(InsufficientPrivilege):
                connection.execute(statement)


def test_the_read_only_role_sees_no_hashes(cluster: Cluster) -> None:
    prepare(cluster)
    with cluster.connect(DatabaseRole.READONLY) as connection:
        connection.execute("SELECT id, name, role, revoked_at FROM api_credentials")
        for statement in (
            "SELECT secret_hash FROM api_credentials",
            "SELECT previous_secret_hash FROM api_credentials",
            "SELECT token_hash FROM browser_sessions",
            "UPDATE jobs SET priority = 1",
        ):
            with pytest.raises(InsufficientPrivilege):
                connection.execute(statement)


@pytest.mark.parametrize("revision", ["0008", "head"])
def test_an_existing_database_is_converted(cluster: Cluster, revision: str) -> None:
    """Earlier versions ran everything, migrations included, as the superuser."""
    migrate(cluster.admin_url, revision)
    job = uuid4()
    credential = uuid4()
    key_hash = "a" * 64
    with cluster.connect() as connection:
        connection.execute(
            "INSERT INTO jobs (id, task_name, task_version, queue, input)"
            " VALUES (%s, 'demo.echo', 1, 'default', '{\"message\":\"before upgrade\"}')",
            (job,),
        )
        if revision == "head":
            connection.execute(
                "INSERT INTO api_credentials (id, name, role, key_hint, secret_hash)"
                " VALUES (%s, 'existing key', 'viewer', 'trk_legacy', %s)",
                (credential, key_hash),
            )
    owner = DatabaseRole.OWNER.named(cluster.prefix)
    assert owner not in owners(cluster)

    done = cluster.set_up()
    assert done.returncode == 0, done.stderr
    assert ("run the migrations" in done.stdout) is (revision != "head")
    assert owners(cluster) == {owner}
    if revision != "head":
        with cluster.connect(DatabaseRole.API) as connection, pytest.raises(InsufficientPrivilege):
            connection.execute("SELECT 1 FROM jobs")
        migrate(cluster.url(DatabaseRole.OWNER), "head")
    with cluster.connect(DatabaseRole.API) as connection:
        assert connection.execute("SELECT input FROM jobs WHERE id = %s", (job,)).fetchone() == (
            {"message": "before upgrade"},
        )
        if revision == "head":
            assert connection.execute(
                "SELECT id, role FROM api_credentials WHERE secret_hash = %s", (key_hash,)
            ).fetchone() == (credential, "viewer")

    # Repeating it with other passwords replaces them.
    done = cluster.set_up(TASKRAIL_DB_API_PASSWORD=uuid4().hex)
    assert done.returncode == 0, done.stderr
    with pytest.raises(psycopg.OperationalError):
        cluster.connect(DatabaseRole.API)


def test_a_database_without_roles_still_migrates(cluster: Cluster) -> None:
    migrate(cluster.admin_url, "head")
    with cluster.connect() as connection:
        assert connection.execute(
            "SELECT count(*) FROM pg_class, aclexplode(relacl) a"
            " WHERE relnamespace = 'public'::regnamespace AND a.grantee <> relowner"
        ).fetchone() == (0,)


def test_setup_refuses_weak_passwords_missing_ones_and_other_users(cluster: Cluster) -> None:
    short = "short"
    weak = cluster.set_up("--require-strong-passwords", TASKRAIL_DB_WORKER_PASSWORD=short)
    assert weak.returncode == 1
    assert "password of its own" in weak.stderr
    shared = "s" * 40
    same = cluster.set_up(
        "--require-strong-passwords",
        TASKRAIL_DB_API_PASSWORD=shared,
        TASKRAIL_DB_WORKER_PASSWORD=shared,
    )
    assert same.returncode == 1
    assert shared not in same.stderr
    missing = cluster.set_up(TASKRAIL_DB_WORKER_PASSWORD="")
    assert missing.returncode == 1
    assert "TASKRAIL_DB_WORKER_PASSWORD" in missing.stderr
    prepare(cluster)
    other = cluster.set_up(TASKRAIL_DATABASE_URL=cluster.url(DatabaseRole.OWNER))
    assert other.returncode == 1
    assert "administrator" in other.stderr


async def test_real_services_work_with_their_own_roles(cluster: Cluster) -> None:
    """Submission, retries, timeouts, cancellation, schedules, sessions and workflows."""
    prepare(cluster)
    port = free_port()
    created = await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        "taskrail_api.admin",
        *("create-key", "--name", "roles", "--role", "administrator"),
        env={**os.environ, "TASKRAIL_DATABASE_URL": cluster.url(DatabaseRole.API)},
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
    )
    key = (await created.communicate())[0].decode().strip()
    fast = {"retry_initial_delay_seconds": 0.05, "retry_max_delay_seconds": 0.05}
    async with (
        service("taskrail_api", cluster.url(DatabaseRole.API), TASKRAIL_API_PORT=str(port)) as api,
        service(
            "taskrail_worker",
            cluster.url(DatabaseRole.WORKER),
            TASKRAIL_HEARTBEAT_SECONDS="0.5",
            TASKRAIL_WORKER_MAX_IDLE_SECONDS="0.3",
        ) as worker,
        service(
            "taskrail_maintenance",
            cluster.url(DatabaseRole.MAINTENANCE),
            TASKRAIL_RECONCILER_INTERVAL_SECONDS="0.2",
            TASKRAIL_REAPER_INTERVAL_SECONDS="0.2",
            TASKRAIL_METRICS_PORT=str(free_port()),
        ) as maintenance,
        httpx.AsyncClient(
            base_url=f"http://127.0.0.1:{port}/api/v1", headers=bearer(key), timeout=10
        ) as client,
    ):
        await worker.wait_for_log("worker started")
        await maintenance.wait_for_log("reconciler started")
        async with asyncio.timeout(10):
            while True:
                try:
                    await client.get("/session")
                    break
                except httpx.ConnectError:
                    await asyncio.sleep(0.05)

        async def submit(task: str, version: int, task_input: object, **options: object) -> str:
            body = {"task_name": task, "task_version": version, "input": task_input, **options}
            reply = await client.post("/jobs", json=body, headers={"Idempotency-Key": str(uuid4())})
            assert reply.status_code == 202, reply.text
            return str(reply.json()["id"])

        async def finished(path: str) -> str:
            async with asyncio.timeout(20):
                while (state := (await client.get(path)).json()["state"]) in ("READY", "RUNNING"):
                    await asyncio.sleep(0.05)
            return str(state)

        retried = await submit("demo.fail", 2, {"succeed_on_attempt": 2}, **fast)
        dead = await submit("demo.fail", 2, {"permanent": True})
        slow = await submit("demo.sleep", 1, {"seconds": 30})
        assert await finished(f"/jobs/{retried}") == "SUCCEEDED"
        assert await finished(f"/jobs/{dead}") == "DEAD"
        assert (await client.post(f"/jobs/{dead}/redrive")).status_code == 202
        async with asyncio.timeout(10):
            while (await client.get(f"/jobs/{slow}")).json()["state"] != "RUNNING":
                await asyncio.sleep(0.05)
        assert (await client.post(f"/jobs/{slow}/cancel")).status_code == 202
        assert await finished(f"/jobs/{slow}") == "CANCELLED"

        definition = json.loads((REPO_ROOT / "examples/workflows/parallel_totals.json").read_text())
        published = await client.post("/workflow-definitions", json=definition)
        assert published.status_code == 201, published.text
        run = {
            "workflow_name": definition["name"],
            "workflow_version": 1,
            "input": {"values": [1, 2], "pause_seconds": 0.1},
        }
        started = await client.post("/workflow-runs", json=run)
        assert started.status_code == 202, started.text
        assert await finished(f"/workflow-runs/{started.json()['id']}") == "SUCCEEDED"
        second = (await client.post("/workflow-runs", json=run)).json()["id"]
        assert (await client.post(f"/workflow-runs/{second}/cancel")).status_code in (202, 409)

        schedule = await client.post(
            "/schedules",
            json={
                "task_name": "demo.echo",
                "task_version": 1,
                "input": {"message": "due"},
                "cron_expression": "* * * * *",
            },
        )
        assert schedule.status_code == 201, schedule.text
        with cluster.connect() as admin:  # As if a minute had passed.
            admin.execute("UPDATE schedules SET next_due_at = date_trunc('minute', now())")
        path = f"/schedules/{schedule.json()['id']}"
        async with asyncio.timeout(10):
            while not (await client.get(f"{path}/occurrences")).json()["items"]:
                await asyncio.sleep(0.05)
        assert (await client.patch(path, json={"enabled": False})).status_code == 200
        for read in ("/overview", "/statistics", "/workers", "/dead-letters", "/credentials"):
            assert (await client.get(read)).status_code == 200, read
        # Let everything end, so that the invariants can be checked at rest.
        async with asyncio.timeout(20):
            while (await client.get("/overview")).json()["jobs"]["RUNNING"] or any(
                queue["due"] for queue in (await client.get("/overview")).json()["queues"]
            ):
                await asyncio.sleep(0.1)
        for process in (worker, maintenance, api):
            process.send_signal(15)
        for process in (worker, maintenance):
            _, output = await process.finish()
            assert "ProgrammingError" not in output
            assert "InsufficientPrivilege" not in output

    engine = create_engine(
        DatabaseSettings.model_validate({"database_url": cluster.admin_url}),
        application_name="taskrail-test",
    )
    try:
        await assert_database_invariants(create_session_factory(engine))
    finally:
        await engine.dispose()
