"""A workflow with two parallel branches that join again.

    python examples/sdk/fan_in_workflow.py        # needs TASKRAIL_API_KEY

``load`` adds the numbers of the run input. ``double`` and ``pause`` then run at the same time,
and ``combine`` adds what both of them returned.
"""

import os
from uuid import uuid4

from taskrail_sdk import (
    TaskRailClient,
    WorkflowDefinition,
    WorkflowNode,
    node_output,
    run_input,
)

BASE_URL = os.environ.get("TASKRAIL_BASE_URL", "http://127.0.0.1:8000")

# A published version never changes. To change the graph, raise the version.
DEFINITION = WorkflowDefinition(
    name="example.sdk_fan_in",
    version=1,
    nodes=[
        WorkflowNode(
            id="load",
            task_name="demo.sum",
            task_version=2,
            input={"values": run_input("values")},
        ),
        WorkflowNode(
            id="double",
            task_name="demo.sum",
            task_version=2,
            depends_on=["load"],
            input={"values": [node_output("load", "total"), node_output("load", "total")]},
        ),
        WorkflowNode(
            id="pause",
            task_name="demo.sleep",
            task_version=1,
            depends_on=["load"],
            input={"seconds": run_input("pause_seconds")},
        ),
        WorkflowNode(
            id="combine",
            task_name="demo.sum",
            task_version=2,
            depends_on=["double", "pause"],
            input={
                "values": [
                    node_output("double", "total"),
                    node_output("pause", "slept_seconds"),
                ]
            },
        ),
    ],
)


def main() -> None:
    with TaskRailClient(BASE_URL) as client:
        published = client.workflows.publish(DEFINITION)
        print(f"published {published.name}@{published.version}")

        run = client.workflows.submit(
            published.name,
            published.version,
            {"values": [1, 2, 3], "pause_seconds": 1},
            idempotency_key=uuid4().hex,
        )
        run = client.workflows.wait(run.id, timeout=90)
        print(f"run {run.id}: {run.state}")
        for node in run.nodes:
            result = client.jobs.get(node.id).result
            print(f"  {node.node_id:<8} {node.state:<10} {result}")

        # A rerun repeats every node in a new run, also those that had succeeded.
        rerun = client.workflows.rerun(run.id, idempotency_key=uuid4().hex)
        rerun = client.workflows.wait(rerun.id, timeout=90)
        print(f"rerun {rerun.id}: {rerun.state}, of {rerun.original_run_id}")


if __name__ == "__main__":
    main()
