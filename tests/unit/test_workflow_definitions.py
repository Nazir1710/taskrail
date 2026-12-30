"""Graph validation, canonical form and the rules that move a run forward."""

import json
from collections.abc import Sequence
from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import strategies as st
from pydantic import JsonValue

from taskrail_api.workflow_schemas import PublishWorkflowRequest
from taskrail_core.domain.errors import InvalidWorkflowError, UnknownTaskError
from taskrail_core.domain.jobs import TERMINAL_STATES, JobState
from taskrail_core.domain.policy import ExecutionPolicy
from taskrail_core.domain.tasks import TaskManifest, TaskRef
from taskrail_core.domain.workflows import (
    FAILED_NODE_STATES,
    GraphLimits,
    WorkflowDefinition,
    WorkflowNode,
    WorkflowRunState,
    initial_inputs,
    releasable_nodes,
    run_state,
    unreachable_nodes,
)
from taskrail_core.manifest import MANIFEST
from workflow_support import DIAMOND, define, graph, node, output, run_input, total

type Edges = dict[str, list[str]]


def problems(nodes: Sequence[WorkflowNode]) -> list[tuple[object, object]]:
    with pytest.raises(InvalidWorkflowError) as caught:
        define(nodes)
    return [(item["type"], item["loc"]) for item in caught.value.details]


@st.composite
def dags(draw: st.DrawFn) -> Edges:
    """Any graph whose nodes depend only on earlier ones is acyclic, and every DAG is one."""
    size = draw(st.integers(1, 12))
    names = [f"n{index}" for index in range(size)]
    return {
        name: sorted(draw(st.sets(st.sampled_from(names[:index]), max_size=4))) if index else []
        for index, name in enumerate(names)
    }


@given(edges=dags(), data=st.data())
def test_every_dag_is_accepted_in_one_canonical_order(edges: Edges, data: st.DataObject) -> None:
    shuffled = data.draw(st.permutations(list(edges)))
    nodes = [node(name, data.draw(st.permutations(edges[name]))) for name in shuffled]
    definition = define(nodes)
    assert definition == define(graph(edges))
    assert definition.content_hash() == define(graph(edges)).content_hash()
    seen: set[str] = set()
    for item in definition.nodes:
        assert set(item.depends_on) <= seen
        seen.add(item.node_id)
    assert seen == set(edges)
    assert WorkflowDefinition.from_content("test.workflow", 1, definition.content()) == definition


@given(edges=dags(), data=st.data())
def test_every_cycle_is_rejected(edges: Edges, data: st.DataObject) -> None:
    # Close a path of the graph: its first node now also depends on its last one.
    end = data.draw(st.sampled_from([name for name in edges if edges[name]] or ["n0"]))
    start = end
    while edges[start]:
        start = data.draw(st.sampled_from(edges[start]))
    if start == end:
        return
    edges = edges | {start: [end]}
    found = problems(graph(edges))
    assert {kind for kind, _ in found} == {"cycle"}
    assert len(found) >= 2


def test_dependency_mistakes_are_located() -> None:
    assert problems(
        [node("a", ["a", "missing"]), node("b", ["a", "a"]), node("b"), node("c", ["b"])]
    ) == [
        ("self_dependency", ["nodes", 0, "depends_on", 0]),
        ("unknown_dependency", ["nodes", 0, "depends_on", 1]),
        ("duplicate_dependency", ["nodes", 1, "depends_on", 1]),
        ("duplicate_node", ["nodes", 2]),
    ]
    # Nodes behind the cycle are not part of it.
    assert problems(graph({"a": ["c"], "b": ["a"], "c": ["b"], "d": ["c"]})) == [
        ("cycle", ["nodes", 0]),
        ("cycle", ["nodes", 1]),
        ("cycle", ["nodes", 2]),
    ]


def test_graph_limits_are_inclusive() -> None:
    limits = GraphLimits(max_nodes=4, max_edges=4, max_depth=3)
    assert len(define(graph(DIAMOND), limits=limits).nodes) == 4
    for tighter in (
        GraphLimits(max_nodes=3),
        GraphLimits(max_edges=3),
        GraphLimits(max_depth=2),
    ):
        with pytest.raises(InvalidWorkflowError, match="at most"):
            define(graph(DIAMOND), limits=tighter)
    with pytest.raises(InvalidWorkflowError, match="at least one node"):
        define([])
    assert GraphLimits() == GraphLimits(max_nodes=100, max_edges=500, max_depth=50)


def test_independent_components_are_allowed() -> None:
    assert [item.node_id for item in define(graph({"b": ["a"], "a": [], "x": []})).nodes] == [
        "a",
        "x",
        "b",
    ]


@pytest.mark.parametrize(
    ("bad", "kind"),
    [
        (node("b", ["a"], task=TaskRef("demo.echo", 99)), "unknown_task"),
        (node("b", ["a"], {"message": 5}), "string_type"),
        (total("b", ["a"], [output("a", "total"), "x"]), None),
        (node("b", ["a"], {"message": output("a"), "extra": 1}), "extra_forbidden"),
        (node("b", ["a"], {"mesage": output("a")}), "missing"),
        (node("b", ["a"], [output("a")]), "model_type"),
        (node("b", [], {"message": output("a")}), "invalid_reference"),
        (node("b", ["a"], {"message": output("missing")}), "invalid_reference"),
        (node("b", ["a"], {"message": {"$reff": 1}}), "invalid_input"),
        (node("b", ["a"], {"message": "x" * 300_000}), "invalid_input"),
    ],
)
def test_tasks_and_inputs_are_checked_as_far_as_they_are_known(
    bad: WorkflowNode, kind: str | None
) -> None:
    if kind is None:
        # A field with a reference in it is only checked once its value is known.
        define([node("a"), bad])
        return
    assert kind in {found for found, _ in problems([node("a"), bad])}


def test_content_records_every_option() -> None:
    changed = define([node("a", policy=ExecutionPolicy(priority=1))])
    assert changed.content_hash() != define([node("a")]).content_hash()
    [stored] = define([node("a")]).content()
    assert isinstance(stored, dict)
    assert stored["policy"] == {
        "priority": 0,
        "max_attempts": 5,
        "timeout_seconds": 60.0,
        "retry_initial_delay_seconds": 1.0,
        "retry_max_delay_seconds": 300.0,
    }


def test_run_input_is_checked_before_the_run_starts() -> None:
    definition = define(
        [
            total("a", values=run_input("values")),
            node("b", ["a"], {"message": run_input("text")}),
            total("c", ["a"], [output("a", "total"), run_input("extra", 0)]),
        ]
    )

    def check(value: JsonValue) -> dict[str, JsonValue]:
        return initial_inputs(MANIFEST, definition, value, max_input_bytes=1000)

    good: dict[str, JsonValue] = {"values": [1, 2], "text": "hi", "extra": [3]}
    # Only the root gets its input now.
    assert check(good) == {"a": {"values": [1, 2]}}
    mistakes: list[tuple[dict[str, JsonValue], str]] = [
        (good | {"extra": []}, "reference_not_found"),
        (good | {"values": "secret"}, "invalid_input"),
        (good | {"text": 5}, "invalid_input"),
    ]
    for bad, kind in mistakes:
        with pytest.raises(InvalidWorkflowError) as caught:
            check(bad)
        assert [item["type"] for item in caught.value.details] == [kind]
        assert "secret" not in repr(caught.value.details)
    with pytest.raises(UnknownTaskError):
        initial_inputs(TaskManifest([]), definition, good, max_input_bytes=1000)


@given(edges=dags(), data=st.data())
def test_simulated_runs_keep_the_dependency_rules(edges: Edges, data: st.DataObject) -> None:
    """Play random outcomes in random order until nothing can happen any more."""
    states = {name: JobState.READY if not edges[name] else JobState.BLOCKED for name in edges}
    while True:
        for name in releasable_nodes(states, edges):
            assert all(states[parent] is JobState.SUCCEEDED for parent in edges[name])
            states[name] = JobState.READY
        for name, blamed in unreachable_nodes(states, edges).items():
            states[name] = JobState.SKIPPED
            assert blamed
        assert all(
            states[parent] in FAILED_NODE_STATES
            for name, blamed in unreachable_nodes(states, edges).items()
            for parent in blamed
        )
        ready = [name for name, state in states.items() if state is JobState.READY]
        finished = run_state(states.values(), cancel_requested=False)
        assert (finished is WorkflowRunState.RUNNING) == bool(ready)
        if not ready:
            break
        name = data.draw(st.sampled_from(ready))
        states[name] = data.draw(
            st.sampled_from([JobState.SUCCEEDED, JobState.SUCCEEDED, JobState.DEAD])
        )
    assert set(states.values()) <= TERMINAL_STATES
    for name, state in states.items():
        failed_parents = [p for p in edges[name] if states[p] in FAILED_NODE_STATES]
        assert (state is JobState.SKIPPED) == bool(failed_parents)
    expected = {JobState.SUCCEEDED} == set(states.values())
    assert (finished is WorkflowRunState.SUCCEEDED) == expected


def test_run_state_waits_for_every_node() -> None:
    done, dead = JobState.SUCCEEDED, JobState.DEAD
    assert run_state([done, dead, JobState.RUNNING], cancel_requested=False) == "RUNNING"
    assert run_state([done, JobState.RUNNING], cancel_requested=True) == "RUNNING"
    assert run_state([done, done], cancel_requested=False) == "SUCCEEDED"
    assert run_state([done, done], cancel_requested=True) == "CANCELLED"
    for state in FAILED_NODE_STATES:
        assert run_state([done, state], cancel_requested=False) == "FAILED"


EXAMPLES = Path(__file__).parents[2] / "examples" / "workflows"


@pytest.mark.parametrize("filename", ["parallel_totals.json", "failing_branch.json"])
def test_published_examples_are_valid(filename: str) -> None:
    request = PublishWorkflowRequest.model_validate(json.loads((EXAMPLES / filename).read_text()))
    definition = define([node.node() for node in request.nodes], name=request.name)
    assert len(definition.nodes) == len(request.nodes) == 4
