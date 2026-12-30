"""The built SDK installed into clean environments, the way a user gets it.

Needs ``uv`` and the dependencies in its cache or a network connection.
"""

import json
import os
import shutil
import subprocess
import sys
import tarfile
import zipfile
from email.parser import BytesParser
from pathlib import Path

import pytest

from support import REPO_ROOT

# Nothing of the server may come with the client.
SERVER_ONLY = {
    "alembic",
    "cronsim",
    "fastapi",
    "psycopg",
    "sqlalchemy",
    "starlette",
    "taskrail-api",
    "taskrail-core",
    "taskrail-maintenance",
    "taskrail-worker",
    "uvicorn",
}
PROGRAM = """
from collections.abc import Iterator
from typing import TypedDict
from taskrail_sdk import JobSummary, TaskRailClient, WorkflowNode, paginate

class StructuredTask(TypedDict):
    message: str
    labels: list[str]
    options: dict[str, dict[str, int | None]]

text: dict[str, str] = {"message": "hello"}
numbers: list[int] = [1, 2]
labels: list[str] = ["a", "b"]
nested: dict[str, dict[str, int | None]] = {"outer": {"inner": None}}
structured: StructuredTask = {"message": "hello", "labels": labels, "options": nested}
with TaskRailClient("http://127.0.0.1:1") as client:
    job = client.jobs.submit("demo.echo", 1, text)
    client.jobs.submit("demo.sum", 2, {"values": numbers})
    client.workflows.submit("test.flow", 1, structured)
    client.workflows.submit("test.flow", 1, None)
    client.schedules.create("demo.echo", 1, text, cron_expression="0 6 * * *")
    WorkflowNode(id="node", task_name="demo.echo", task_version=1, input=text)
    WorkflowNode(id="structured", task_name="demo.echo", task_version=1, input=structured)
    jobs: Iterator[JobSummary] = paginate(client.jobs.list, limit=1)
"""


def run(*command: str | Path, **options: object) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # type: ignore[call-overload, no-any-return]
        [str(part) for part in command],
        capture_output=True,
        text=True,
        timeout=300,
        **options,
    )


def check(*command: str | Path, **options: object) -> str:
    done = run(*command, **options)
    assert done.returncode == 0, done.stdout + done.stderr
    return done.stdout


@pytest.fixture(scope="module")
def uv() -> str:
    found = shutil.which("uv")
    assert found, "uv is required to build and install the package"
    return found


@pytest.fixture(scope="module")
def dist(uv: str, tmp_path_factory: pytest.TempPathFactory) -> Path:
    """The source distribution, and the wheel that is built from it."""
    out = tmp_path_factory.mktemp("dist")
    check(uv, "build", "--package", "taskrail-sdk", "--out-dir", out, cwd=REPO_ROOT)
    return out


def install(uv: str, directory: Path, requirement: str) -> Path:
    """Return the interpreter of a new environment with only ``requirement`` in it."""
    check(uv, "venv", "--quiet", "--python", sys.executable, directory)
    python = directory / "bin" / "python"
    check(uv, "pip", "install", "--quiet", "--python", python, requirement)
    return python


def installed(uv: str, python: Path) -> set[str]:
    listing = check(uv, "pip", "list", "--format", "json", "--python", python)
    return {package["name"] for package in json.loads(listing)}


def test_distributions_contain_the_typed_package_and_its_license(dist: Path) -> None:
    [wheel] = dist.glob("taskrail_sdk-*.whl")
    [sdist] = dist.glob("taskrail_sdk-*.tar.gz")
    with zipfile.ZipFile(wheel) as archive:
        names = archive.namelist()
        [metadata_path] = [name for name in names if name.endswith("/METADATA")]
        metadata = BytesParser().parsebytes(archive.read(metadata_path))
    assert metadata["Requires-Python"] == ">=3.13"
    assert metadata["License-Expression"] == "Apache-2.0"
    assert metadata["Provides-Extra"] == "cli"
    for part in ("taskrail_sdk/py.typed", "taskrail_sdk/cli/app.py", "licenses/LICENSE"):
        assert any(name.endswith(part) for name in names), part
    assert not any("test" in name or "__pycache__" in name for name in names)
    with tarfile.open(sdist) as archive:
        members = archive.getnames()
    assert any(name.endswith("/LICENSE") for name in members)
    assert any(name.endswith("/README.md") for name in members)


def test_client_alone_needs_no_server_and_no_cli(uv: str, dist: Path, tmp_path: Path) -> None:
    [wheel] = dist.glob("*.whl")
    python = install(uv, tmp_path / "venv", str(wheel))
    packages = installed(uv, python)
    assert not packages & (SERVER_ONLY | {"typer"}), packages
    check(
        python,
        "-I",
        "-c",
        "import sys, taskrail_sdk; from pathlib import Path; "
        "assert Path(taskrail_sdk.__file__).is_relative_to(Path(sys.prefix))",
        cwd=tmp_path,
    )
    # The command is installed with the package and says what is missing.
    done = run(python.parent / "taskrail", "--help")
    assert (done.returncode, done.stdout) == (2, "")
    assert "taskrail-sdk[cli]" in done.stderr
    # A user's type checker sees the annotations of the installed package.
    program = tmp_path / "program.py"
    program.write_text(PROGRAM)
    typecheck = (
        sys.executable,
        "-m",
        "mypy",
        "--strict",
        "--no-incremental",
        "--python-executable",
        python,
        program,
    )
    check(*typecheck, cwd=tmp_path)
    program.write_text(PROGRAM + "    count: str = job.attempt_count\n")
    typed = run(*typecheck, cwd=tmp_path)
    assert typed.returncode == 1, typed.stdout + typed.stderr
    [problem, _summary] = typed.stdout.strip().splitlines()
    assert 'expression has type "int", variable has type "str"' in problem


def test_command_line_from_the_wheel(uv: str, dist: Path, tmp_path: Path) -> None:
    [wheel] = dist.glob("*.whl")
    python = install(uv, tmp_path / "venv", f"taskrail-sdk[cli] @ {wheel.as_uri()}")
    assert not installed(uv, python) & SERVER_ONLY
    command = python.parent / "taskrail"
    assert check(command, "--version").startswith("taskrail-sdk ")
    assert "workflows" in check(command, "--help")
    done = run(command, "--base-url", "http://127.0.0.1:1", "health", env={**os.environ})
    assert done.returncode == 6, done.stderr
