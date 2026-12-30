"""Split work into parts, process them in parallel and merge the results.

    python examples/use_cases/word_count.py [file] [parts]        # needs TASKRAIL_API_KEY

Counts the words of a text file, by default the license of TaskRail. The number of parts is
fixed when a workflow version is published, so each number gets a workflow name of its own.
"""

import os
import sys
from pathlib import Path
from uuid import uuid4

from taskrail_sdk import (
    TaskRailClient,
    WorkflowDefinition,
    WorkflowNode,
    WorkflowRunState,
    node_output,
    run_input,
)

BASE_URL = os.environ.get("TASKRAIL_BASE_URL", "http://127.0.0.1:8000")
LICENSE = Path(__file__).parents[2] / "LICENSE"


def split(text: str, parts: int) -> list[str]:
    """Parts with about the same number of lines. No word is cut."""
    lines = text.splitlines(keepends=True)
    size = -(-len(lines) // parts)
    return ["".join(lines[start : start + size]) for start in range(0, size * parts, size)]


def definition(parts: int) -> WorkflowDefinition:
    count_nodes = [
        WorkflowNode(
            id=f"count_{part}",
            task_name="example.count_words",
            task_version=1,
            input={"text": run_input("texts", part)},
        )
        for part in range(parts)
    ]
    merge = WorkflowNode(
        id="merge",
        task_name="example.merge_counts",
        task_version=1,
        depends_on=[node.id for node in count_nodes],
        input={"counts": [node_output(node.id, "counts") for node in count_nodes], "top": 5},
    )
    return WorkflowDefinition(
        name=f"example.word_count_{parts}", version=1, nodes=[*count_nodes, merge]
    )


def main() -> None:
    path = Path(sys.argv[1]) if len(sys.argv) > 1 else LICENSE
    parts = int(sys.argv[2]) if len(sys.argv) > 2 else 6
    texts = split(path.read_text(encoding="utf-8"), parts)
    with TaskRailClient(BASE_URL) as client:
        flow = client.workflows.publish(definition(parts))
        run = client.workflows.submit(
            flow.name, flow.version, {"texts": texts}, idempotency_key=uuid4().hex
        )
        run = client.workflows.wait(run.id, timeout=120)
        if run.state is not WorkflowRunState.SUCCEEDED:
            raise SystemExit(f"run ended as {run.state}")
        merge = next(node for node in run.nodes if node.node_id == "merge")
        result = client.jobs.get(merge.id).result
        assert isinstance(result, dict)
        print(f"{result['words']} words, {result['distinct']} different, in {parts} parts")
        print(f"most frequent: {result['top']}")


if __name__ == "__main__":
    main()
