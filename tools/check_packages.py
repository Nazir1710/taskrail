"""Build every Python package and test the result as its users would get it.

    uv run python tools/check_packages.py [--output dist] [--version 0.2.0]

Checks the contents and metadata of each wheel and source archive, then installs the wheels in
empty environments and runs the commands. Publishes nothing.
"""

import argparse
import email
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import tomllib
import zipfile
from pathlib import Path

REPOSITORY = Path(__file__).resolve().parents[1]
CLIENT = "taskrail-sdk"
UNWANTED = re.compile(
    r"(^|/)(tests?|node_modules|__pycache__|\.env[^/]*|\.venv)(/|$)|\.(pyc|log|dump|pem|key)$"
)


def run(*command: str) -> str:
    result = subprocess.run(  # noqa: S603
        command, check=False, capture_output=True, text=True, cwd=REPOSITORY
    )
    if result.returncode:
        raise SystemExit(f"{' '.join(command)} failed:\n{result.stdout}{result.stderr}")
    return result.stdout


def say(text: str) -> None:
    sys.stdout.write(f"ok  {text}\n")
    sys.stdout.flush()


def require(condition: bool, problem: str) -> None:
    if not condition:
        raise SystemExit(problem)


def contents(archive: Path) -> dict[str, bytes]:
    if archive.suffix == ".whl":
        with zipfile.ZipFile(archive) as wheel:
            return {name: wheel.read(name) for name in wheel.namelist() if name[-1] != "/"}
    with tarfile.open(archive) as source:
        return {
            member.name: file.read()
            for member in source.getmembers()
            if member.isfile() and (file := source.extractfile(member)) is not None
        }


def check_archive(archive: Path, project: dict[str, object]) -> None:
    files = contents(archive)
    name = archive.name
    require(not (bad := [f for f in files if UNWANTED.search(f)]), f"{name} contains {bad}")
    home = str(Path.home()).encode()
    require(
        not (bad := [f for f, data in files.items() if home in data]),
        f"{name} names the home directory of its builder in {bad}",
    )
    metadata_file = "METADATA" if archive.suffix == ".whl" else "PKG-INFO"
    path = min((f for f in files if f.endswith(f"/{metadata_file}")), key=len)
    metadata = email.message_from_bytes(files[path])
    require(metadata["Version"] == project["version"], f"{name}: wrong version in its metadata")
    no_upload = "Private :: Do Not Upload" in metadata.get_all("Classifier", [])
    require(no_upload == (project["name"] != CLIENT), f"{name}: wrong PyPI upload restriction")
    require(metadata["License-Expression"] == "Apache-2.0", f"{name}: license is missing")
    require(bool(metadata.get_all("License-File")), f"{name}: no license file")
    require(any(f.endswith("LICENSE") for f in files), f"{name}: no license text")
    require(any(f.endswith("py.typed") for f in files), f"{name}: no py.typed")


def environment(directory: Path, wheels: Path, constraints: Path, *packages: str) -> Path:
    """An empty virtual environment with these packages, from the wheels just built."""
    run("uv", "venv", "--quiet", "--python", "3.13", str(directory))
    run(
        *("uv", "pip", "install", "--quiet", "--python", str(directory / "bin" / "python")),
        *("--find-links", str(wheels), "--constraints", str(constraints)),
        *packages,
    )
    return directory / "bin"


def main() -> None:
    parser = argparse.ArgumentParser(description="Build and test the Python packages.")
    parser.add_argument("--output", type=Path, help="keep the packages in this directory")
    parser.add_argument("--version", help="fail if the packages have another version")
    arguments = parser.parse_args()
    projects = {
        project["name"]: project
        for path in [
            *REPOSITORY.glob("packages/*/pyproject.toml"),
            *REPOSITORY.glob("apps/*/pyproject.toml"),
        ]
        for project in [tomllib.loads(path.read_text())["project"]]
    }
    versions = {project["version"] for project in projects.values()}
    require(len(versions) == 1, f"the packages have different versions: {versions}")
    version = versions.pop()
    if arguments.version is not None:
        wanted = arguments.version.removeprefix("v")
        require(version == wanted, f"the packages have version {version}, not {wanted}")

    with tempfile.TemporaryDirectory(prefix="taskrail-packages-") as temporary:
        work = Path(temporary)
        dist = work / "dist"
        run("uv", "build", "--quiet", "--all-packages", "--out-dir", str(dist))
        for name, project in projects.items():
            stem = f"{name.replace('-', '_')}-{version}"
            for archive in (dist / f"{stem}-py3-none-any.whl", dist / f"{stem}.tar.gz"):
                require(archive.exists(), f"{archive.name} was not built")
                check_archive(archive, project)
                say(archive.name)

        constraints = work / "constraints.txt"
        constraints.write_text(
            run("uv", "export", "--quiet", "--frozen", "--no-emit-workspace", "--no-hashes")
        )
        client = environment(work / "client", dist, constraints, f"{CLIENT}[cli]=={version}")
        installed = run("uv", "pip", "list", "--quiet", "--python", str(client / "python"))
        require("taskrail-core" not in installed, "the SDK pulls in packages of the server")
        run(str(client / "python"), "-c", "from taskrail_sdk import TaskRailClient")
        shown = run(str(client / "taskrail"), "--version")
        require(version in shown, "taskrail --version is wrong")
        say("SDK and command line in an empty environment")

        servers = [f"{name}=={version}" for name in projects if name != CLIENT]
        server = environment(work / "server", dist, constraints, *servers)
        run(str(server / "taskrail-admin"), "--help")
        run(
            *(str(server / "python"), "-c"),
            "import taskrail_api.app, taskrail_maintenance.reaper;"
            " from taskrail_worker.handlers import registry; assert registry.refs",
        )
        say("server packages in an empty environment")

        if arguments.output is not None:
            arguments.output.mkdir(parents=True, exist_ok=True)
            for archive in dist.glob("taskrail*"):
                shutil.copy2(archive, arguments.output)


if __name__ == "__main__":
    main()
