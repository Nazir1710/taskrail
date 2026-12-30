"""Command line: ``uv run python -m benchmarks list``."""

import argparse
import json
import sys
import time
from collections.abc import Iterable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from benchmarks.environment import REPOSITORY, Database, describe
from benchmarks.reliability import EXPERIMENTS
from benchmarks.scenarios import SCENARIOS, Scenario, condense, parameters
from benchmarks.summary import spread

RESULTS = REPOSITORY / "benchmarks" / "results"


def _say(text: str) -> None:
    sys.stdout.write(text + "\n")
    sys.stdout.flush()


def _pool(repeats: list[dict[str, Any]]) -> dict[str, Any]:
    """The samples of all repetitions together, which support higher percentiles."""
    pooled: dict[str, Any] = {}
    for name in repeats[0]:
        if name.endswith("_ms") and isinstance(repeats[0][name], list):
            pooled[name] = [sample for repeat in repeats for sample in repeat[name]]
        elif name.endswith("_ms") and isinstance(repeats[0][name], dict):
            pooled[name] = {
                key: [sample for repeat in repeats for sample in repeat[name].get(key, [])]
                for key in repeats[0][name]
            }
    condensed = condense(pooled)
    assert isinstance(condensed, dict)  # noqa: S101
    return condensed


def _measure(server: Database, name: str, scenario: Scenario, repeats: int) -> dict[str, Any]:
    measured = []
    for number in range(1, repeats + 1):
        started = time.monotonic()
        result = scenario.run(server)
        measured.append(result)
        _say(
            f"{name} {number}/{repeats}: {result[scenario.headline]:.4g} {scenario.unit}"
            f"  {result.get('machine', '')}  ({time.monotonic() - started:.0f} s)"
        )
    return {
        "summary": scenario.summary,
        "parameters": parameters(scenario),
        "headline": {
            "name": scenario.headline,
            "unit": scenario.unit,
            **spread([float(result[scenario.headline]) for result in measured], digits=2),
        },
        "pooled": _pool(measured),
        "repeats": [condense(result) for result in measured],
    }


def _chosen(names: list[str], known: Iterable[str]) -> list[str]:
    known = list(known)
    if unknown := set(names) - set(known):
        raise SystemExit(f"unknown: {', '.join(sorted(unknown))}")
    return [name for name in known if not names or name in names]


def _document(server: Database) -> dict[str, Any]:
    return {
        "format": 1,
        "started_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "command": " ".join(["python -m benchmarks", *sys.argv[1:]]),
        "environment": describe(server),
        "results": {},
    }


def _save(path: Path, document: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(document, indent=2) + "\n")


def _run(arguments: argparse.Namespace) -> None:
    names = _chosen(arguments.name, SCENARIOS)
    with Database() as server:
        document = _document(server)
        for name in names:
            scenario = SCENARIOS[name]
            repeats = arguments.repeats or scenario.repeats
            document["results"][name] = _measure(server, name, scenario, repeats)
            # After every scenario, so that an interrupted run keeps what it measured.
            _save(arguments.output, document)
    _say(f"wrote {arguments.output}")


def _reliability(arguments: argparse.Namespace) -> None:
    failed = []
    document: dict[str, Any] = {}
    for name in _chosen(arguments.name, EXPERIMENTS):
        summary, experiment = EXPERIMENTS[name]
        # A server of its own for each, because one of them kills it.
        with Database() as server:
            document = document or _document(server)
            started = time.monotonic()
            outcome = experiment(server)
        document["results"][name] = {"summary": summary, **outcome}
        _save(arguments.output, document)
        word = "correct" if outcome["correct"] else "WRONG"
        _say(f"{name}: {word}  ({time.monotonic() - started:.0f} s)")
        if not outcome["correct"]:
            failed.append(name)
    _say(f"wrote {arguments.output}")
    if failed:
        raise SystemExit(f"failed reliability checks in: {', '.join(failed)}")


def _list(_arguments: argparse.Namespace) -> None:
    for name, scenario in SCENARIOS.items():
        _say(f"run          {name:30} {scenario.summary}")
    for name, (summary, _) in EXPERIMENTS.items():
        _say(f"reliability  {name:30} {summary}")


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m benchmarks", description=__doc__)
    commands = parser.add_subparsers(required=True)
    run = commands.add_parser("run", help="measure speed")
    run.add_argument("name", nargs="*", help="scenarios; default: all of them")
    run.add_argument("--repeats", type=int, help="default: three for most scenarios")
    run.add_argument("--output", type=Path, default=RESULTS / "performance.json")
    run.set_defaults(action=_run)
    reliability = commands.add_parser("reliability", help="break things under load")
    reliability.add_argument("name", nargs="*", help="experiments; default: all of them")
    reliability.add_argument("--output", type=Path, default=RESULTS / "reliability.json")
    reliability.set_defaults(action=_reliability)
    commands.add_parser("list", help="show what can be measured").set_defaults(action=_list)
    arguments = parser.parse_args()
    arguments.action(arguments)


if __name__ == "__main__":
    main()
