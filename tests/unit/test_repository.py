"""The documentation and metadata agree with each other and with the code."""

import json
import re
import tomllib
from collections.abc import Iterator
from pathlib import Path

import pytest
from pydantic_settings import BaseSettings

from support import REPO_ROOT
from taskrail_api.settings import ApiSettings
from taskrail_maintenance.settings import MaintenanceSettings
from taskrail_worker.settings import WorkerSettings

# Generated or installed, or the maintainer's private records.
_SKIPPED = {
    *(".venv", ".git", "node_modules", "dist", "reports", "screenshots", "__pycache__"),
    *(".claude", ".mypy_cache", ".pytest_cache", ".ruff_cache", ".hypothesis", "test-results"),
}


def _files(*suffixes: str) -> Iterator[Path]:
    for directory, names, files in REPO_ROOT.walk():
        names[:] = [name for name in names if name not in _SKIPPED]
        for file in files:
            if file.endswith(suffixes):
                yield directory / file


def _anchors(markdown: str) -> set[str]:
    """The anchors that GitHub gives to headings."""
    prose = re.sub(r"```.*?```", "", markdown, flags=re.DOTALL)
    titles = re.findall(r"^#+ +(.+?) *$", prose, flags=re.MULTILINE)
    plain = [re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", title) for title in titles]
    return {re.sub(r"[^\w\- ]", "", title).lower().replace(" ", "-") for title in plain}


def test_links_in_the_documentation_lead_somewhere() -> None:
    broken = []
    for document in _files(".md"):
        text = re.sub(r"```.*?```", "", document.read_text(), flags=re.DOTALL)
        targets = re.findall(r"\]\(([^)\s]+)\)", text) + re.findall(r'src="([^"]+)"', text)
        for target in targets:
            if re.match(r"[a-z]+:", target):
                continue
            path, _, anchor = target.partition("#")
            linked = (document.parent / path).resolve() if path else document
            if not linked.exists() or (
                anchor and linked.suffix == ".md" and anchor not in _anchors(linked.read_text())
            ):
                broken.append(f"{document.relative_to(REPO_ROOT)}: {target}")
    assert broken == []


def test_only_the_sdk_can_be_uploaded_to_pypi() -> None:
    uploadable = [
        path.parent.name
        for path in REPO_ROOT.glob("*/*/pyproject.toml")
        if "Private :: Do Not Upload"
        not in tomllib.loads(path.read_text())["project"].get("classifiers", [])
    ]
    assert uploadable == ["taskrail-sdk"]


def test_one_version_everywhere() -> None:
    projects = [REPO_ROOT / "pyproject.toml", *REPO_ROOT.glob("*/*/pyproject.toml")]
    versions = {
        str(path.relative_to(REPO_ROOT)): tomllib.loads(path.read_text())["project"]["version"]
        for path in projects
    }
    dashboard = REPO_ROOT / "apps" / "dashboard"
    versions["package.json"] = json.loads((dashboard / "package.json").read_text())["version"]
    versions["openapi.json"] = json.loads((dashboard / "openapi.json").read_text())["info"][
        "version"
    ]
    assert len(projects) == 6
    assert len(set(versions.values())) == 1, versions
    assert f"\n## {versions['pyproject.toml']} " in (REPO_ROOT / "CHANGELOG.md").read_text()


@pytest.mark.parametrize("settings", [ApiSettings, WorkerSettings, MaintenanceSettings])
def test_every_setting_is_documented(settings: type[BaseSettings]) -> None:
    documented = (REPO_ROOT / "docs" / "operations" / "configuration.md").read_text()
    names = {f"TASKRAIL_{name.upper()}" for name in settings.model_fields}
    assert {name for name in names if f"`{name}`" not in documented} == set()


def test_nothing_names_the_computer_of_a_developer() -> None:
    text = (".md", ".py", ".toml", ".yaml", ".yml", ".json", ".sh", ".ts", ".tsx", ".template")
    home = re.compile(r"/(?:home|Users)/(?!app\b|taskrail\b|runner\b)\w+/")
    assert [
        str(path.relative_to(REPO_ROOT)) for path in _files(*text) if home.search(path.read_text())
    ] == []
