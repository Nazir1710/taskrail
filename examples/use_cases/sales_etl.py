"""An ETL workflow: extract and transform four regions in parallel, then load one report.

    python examples/use_cases/sales_etl.py [YYYY-MM-DD]        # needs TASKRAIL_API_KEY

    extract_north ─► transform_north ─┐
    extract_south ─► transform_south ─┤
    extract_east  ─► transform_east  ─┼─► load
    extract_west  ─► transform_west  ─┘

The orders are generated from the day and the region, so the same day always gives the same
report. Small data travels as node outputs, as here. For large data, store it elsewhere and pass
its address.
"""

import os
import sys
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
REGIONS = ("north", "south", "east", "west")


def definition() -> WorkflowDefinition:
    nodes = []
    for region in REGIONS:
        nodes.append(
            WorkflowNode(
                id=f"extract_{region}",
                task_name="example.extract_orders",
                task_version=1,
                input={"day": run_input("day"), "region": region, "count": 40},
            )
        )
        nodes.append(
            WorkflowNode(
                id=f"transform_{region}",
                task_name="example.transform_orders",
                task_version=1,
                depends_on=[f"extract_{region}"],
                input={"region": region, "orders": node_output(f"extract_{region}", "orders")},
            )
        )
    transforms = [f"transform_{region}" for region in REGIONS]
    nodes.append(
        WorkflowNode(
            id="load",
            task_name="example.load_sales_report",
            task_version=1,
            depends_on=transforms,
            input={
                "title": run_input("title"),
                "summaries": [node_output(transform) for transform in transforms],
            },
        )
    )
    return WorkflowDefinition(name="example.sales_etl", version=1, nodes=nodes)


def main() -> None:
    day = sys.argv[1] if len(sys.argv) > 1 else "2026-01-31"
    with TaskRailClient(BASE_URL) as client:
        # Publishing the same content again returns the version that exists.
        flow = client.workflows.publish(definition())
        run = client.workflows.submit(
            flow.name,
            flow.version,
            {"day": day, "title": f"Sales on {day}"},
            idempotency_key=uuid4().hex,
        )
        run = client.workflows.wait(run.id, timeout=120)
        for node in run.nodes:
            print(f"{node.node_id:<16} {node.state}")
        if run.state is not WorkflowRunState.SUCCEEDED:
            raise SystemExit(f"run ended as {run.state}")
        load = next(node for node in run.nodes if node.node_id == "load")
        result = client.jobs.get(load.id).result
        assert isinstance(result, dict)
        print(f"\n{result['report']}")


if __name__ == "__main__":
    main()
