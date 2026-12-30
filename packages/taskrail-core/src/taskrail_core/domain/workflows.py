"""Workflow definitions, their validation, and the rules that move a run forward.

A workflow is a static directed acyclic graph of tasks. A run has one job per node. Everything
here is a pure function of the definition and of job states, so it can be tested without a
database. ``persistence.reconciliation`` applies the decisions.
"""

from collections import defaultdict, deque
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field, replace
from enum import StrEnum
from graphlib import CycleError, TopologicalSorter
from types import MappingProxyType
from typing import Self

from pydantic import JsonValue, TypeAdapter

from taskrail_core.domain.errors import (
    IllegalTransitionError,
    InvalidJsonValueError,
    InvalidTaskInputError,
    InvalidWorkflowError,
    UnknownTaskError,
)
from taskrail_core.domain.jobs import TERMINAL_STATES, JobState
from taskrail_core.domain.json_values import canonical_hash, ensure_storable_json
from taskrail_core.domain.policy import DEFAULT_POLICY, ExecutionPolicy
from taskrail_core.domain.references import (
    ReferenceNotFoundError,
    Step,
    find_references,
    follow,
    resolve,
)
from taskrail_core.domain.submission import input_problems
from taskrail_core.domain.tasks import TaskManifest, TaskRef, TaskSpec

NODE_ID_PATTERN = r"^[a-z][a-z0-9_-]*$"
NODE_ID_MAX_LENGTH = 63


class WorkflowRunState(StrEnum):
    RUNNING = "RUNNING"
    SUCCEEDED = "SUCCEEDED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"


class WorkflowEventType(StrEnum):
    SUBMITTED = "workflow.submitted"
    CANCEL_REQUESTED = "workflow.cancel_requested"
    SUCCEEDED = "workflow.succeeded"
    FAILED = "workflow.failed"
    CANCELLED = "workflow.cancelled"


ALLOWED_RUN_TRANSITIONS: Mapping[WorkflowRunState, frozenset[WorkflowRunState]] = MappingProxyType(
    {
        WorkflowRunState.RUNNING: frozenset(
            {WorkflowRunState.SUCCEEDED, WorkflowRunState.FAILED, WorkflowRunState.CANCELLED}
        ),
        WorkflowRunState.SUCCEEDED: frozenset(),
        WorkflowRunState.FAILED: frozenset(),
        WorkflowRunState.CANCELLED: frozenset(),
    }
)

# A node can never run once one of its predecessors has ended in one of these states.
FAILED_NODE_STATES = TERMINAL_STATES - {JobState.SUCCEEDED}


def ensure_run_transition(current: WorkflowRunState, target: WorkflowRunState) -> None:
    if target not in ALLOWED_RUN_TRANSITIONS[current]:
        raise IllegalTransitionError(f"workflow run cannot move from {current} to {target}")


@dataclass(frozen=True, slots=True)
class GraphLimits:
    """``max_depth`` counts the nodes on the longest path."""

    max_nodes: int = 100
    max_edges: int = 500
    max_depth: int = 50


@dataclass(frozen=True, slots=True)
class WorkflowNode:
    """``input`` is a template that can contain references, see ``domain.references``."""

    node_id: str
    task: TaskRef
    input: JsonValue = field(repr=False)
    depends_on: tuple[str, ...] = ()
    queue: str = "default"
    policy: ExecutionPolicy = DEFAULT_POLICY


@dataclass(frozen=True, slots=True)
class WorkflowDefinition:
    """A validated graph. Build it with ``prepare_definition`` or from stored content.

    ``nodes`` are in canonical order: by depth, then by id. Predecessors come first, and two
    definitions that differ only in the order of their parts are equal.
    """

    name: str
    version: int
    nodes: tuple[WorkflowNode, ...]

    def content(self) -> list[JsonValue]:
        """The stored form. It spells out every option, so later defaults cannot change it."""
        content: list[JsonValue] = _NODES.dump_python(self.nodes, mode="json")
        return content

    def content_hash(self) -> str:
        return canonical_hash(self.content())

    @classmethod
    def from_content(cls, name: str, version: int, content: object) -> Self:
        return cls(name, version, _NODES.validate_python(content))


_NODES: TypeAdapter[tuple[WorkflowNode, ...]] = TypeAdapter(tuple[WorkflowNode, ...])


def prepare_definition(
    manifest: TaskManifest,
    *,
    name: str,
    version: int,
    nodes: Sequence[WorkflowNode],
    limits: GraphLimits,
    max_input_bytes: int,
) -> WorkflowDefinition:
    """Validate a definition and bring it into canonical order.

    Raises ``InvalidWorkflowError`` with everything that is wrong at the first stage that finds
    a problem: size, dependencies, cycles, depth, then tasks and inputs.
    """
    if not nodes:
        raise InvalidWorkflowError("a workflow needs at least one node")
    if len(nodes) > limits.max_nodes:
        raise InvalidWorkflowError(f"a workflow can have at most {limits.max_nodes} nodes")
    if sum(len(node.depends_on) for node in nodes) > limits.max_edges:
        raise InvalidWorkflowError(f"a workflow can have at most {limits.max_edges} dependencies")
    _raise_if_any(_dependency_problems(nodes))
    levels = _levels(nodes)
    if len(levels) > limits.max_depth:
        raise InvalidWorkflowError(f"a workflow can be at most {limits.max_depth} nodes deep")
    _raise_if_any(
        [
            {**problem, "loc": ["nodes", index, *_location(problem)]}
            for index, node in enumerate(nodes)
            for problem in _node_problems(manifest, node, max_input_bytes)
        ]
    )
    by_id = {node.node_id: node for node in nodes}
    return WorkflowDefinition(
        name,
        version,
        tuple(
            replace(by_id[node_id], depends_on=tuple(sorted(by_id[node_id].depends_on)))
            for level in levels
            for node_id in level
        ),
    )


def _raise_if_any(problems: list[dict[str, object]]) -> None:
    if problems:
        raise InvalidWorkflowError("workflow definition is not valid", problems)


def _problem(kind: str, message: str, *location: Step) -> dict[str, object]:
    return {"loc": [*location], "message": message, "type": kind}


def _location(problem: Mapping[str, object]) -> list[Step]:
    location = problem["loc"]
    return location if isinstance(location, list) else []


def _dependency_problems(nodes: Sequence[WorkflowNode]) -> list[dict[str, object]]:
    known = {node.node_id for node in nodes}
    problems = []
    seen: set[str] = set()
    for index, node in enumerate(nodes):
        if node.node_id in seen:
            problems.append(_problem("duplicate_node", "node id is not unique", "nodes", index))
        seen.add(node.node_id)
        for position, parent in enumerate(node.depends_on):
            location = ("nodes", index, "depends_on", position)
            if parent == node.node_id:
                problems.append(
                    _problem("self_dependency", "a node cannot depend on itself", *location)
                )
            elif parent not in known:
                problems.append(_problem("unknown_dependency", "no node has this id", *location))
            elif parent in node.depends_on[:position]:
                problems.append(
                    _problem("duplicate_dependency", "dependency is listed twice", *location)
                )
    return problems


def _levels(nodes: Sequence[WorkflowNode]) -> list[list[str]]:
    """Topological sort. A node's level is the length of the longest path that leads to it."""
    sorter = TopologicalSorter({node.node_id: node.depends_on for node in nodes})
    try:
        sorter.prepare()
    except CycleError as exc:
        members = set(exc.args[1])
        _raise_if_any(
            [
                _problem("cycle", "node is part of a dependency cycle", "nodes", index)
                for index, node in enumerate(nodes)
                if node.node_id in members
            ]
        )
    levels = []
    while sorter.is_active():
        level = sorted(sorter.get_ready())
        levels.append(level)
        sorter.done(*level)
    return levels


def _node_problems(
    manifest: TaskManifest, node: WorkflowNode, max_input_bytes: int
) -> list[dict[str, object]]:
    try:
        spec = manifest.resolve(node.task.name, node.task.version)
    except UnknownTaskError:
        return [_problem("unknown_task", "task version is not registered", "task_name")]
    try:
        template = ensure_storable_json(node.input, max_bytes=max_input_bytes)
        references = find_references(template)
    except (InvalidJsonValueError, InvalidWorkflowError) as exc:
        return [_problem("invalid_input", str(exc), "input")]
    if any(ref.node is not None and ref.node not in node.depends_on for _, ref in references):
        message = "a node can only refer to the output of its direct dependencies"
        return [_problem("invalid_reference", message, "input")]
    problems = input_problems(spec, template)
    if not references:
        return problems
    if any(location == () for location, _ in references):
        return []  # The whole input is one reference, so nothing about it is known yet.
    # References are validated as if they were data, so ignore what is said about their fields
    # and about the input as a whole. Unknown and missing fields are certain mistakes.
    unresolved = {location[0] for location, _ in references}
    return [
        problem
        for problem in problems
        if (
            _location(problem)[1] not in unresolved
            if len(_location(problem)) > 1
            else problem["type"] in ("extra_forbidden", "model_type")
        )
    ]


def prepare_run_input(run_input: object, *, max_input_bytes: int) -> JsonValue:
    """Return a storable copy of the input of a run or raise ``InvalidWorkflowError``."""
    try:
        return ensure_storable_json(run_input, max_bytes=max_input_bytes)
    except InvalidJsonValueError as exc:
        raise InvalidWorkflowError(str(exc)) from exc


def initial_inputs(
    manifest: TaskManifest,
    definition: WorkflowDefinition,
    run_input: JsonValue,
    *,
    max_input_bytes: int,
) -> dict[str, JsonValue]:
    """Return the inputs of the nodes without dependencies.

    Checks everything that is known before the run starts: that the tasks still exist, that
    ``run_input`` has every value that a node refers to, and the inputs of all nodes that do
    not use an output. Raises ``UnknownTaskError`` or ``InvalidWorkflowError``.
    """
    inputs = {}
    problems = []
    for node in definition.nodes:
        spec = manifest.resolve(node.task.name, node.task.version)
        references = [reference for _, reference in find_references(node.input)]
        try:
            for reference in references:
                if reference.node is None:
                    follow(reference, run_input)
            if all(reference.node is None for reference in references):
                value = resolve_input(
                    node, spec, run_input=run_input, outputs={}, max_input_bytes=max_input_bytes
                )
                if not node.depends_on:
                    inputs[node.node_id] = value
        except ReferenceNotFoundError as exc:
            message = f"node {node.node_id} refers to a value that the input does not contain"
            problems.append(_problem("reference_not_found", message, "input", *exc.reference.path))
        except InvalidTaskInputError as exc:
            message = f"input of node {node.node_id} would not be valid: {exc}"
            problems.append(_problem("invalid_input", message, "input"))
    if problems:
        raise InvalidWorkflowError("run input does not fit the workflow", problems)
    return inputs


def resolve_input(
    node: WorkflowNode,
    spec: TaskSpec | None,
    *,
    run_input: JsonValue,
    outputs: Mapping[str, JsonValue],
    max_input_bytes: int,
) -> JsonValue:
    """Build and validate the input of a node whose dependencies have all succeeded.

    Without a ``spec``, only the size and form are checked. The worker validates every input
    again. Raises ``ReferenceNotFoundError`` or ``InvalidTaskInputError``.
    """
    try:
        value = ensure_storable_json(
            resolve(node.input, run_input=run_input, outputs=outputs, max_bytes=max_input_bytes),
            max_bytes=max_input_bytes,
        )
    except InvalidJsonValueError as exc:
        raise InvalidTaskInputError(str(exc)) from exc
    if spec is not None and (problems := input_problems(spec, value)):
        raise InvalidTaskInputError(f"input does not match {spec.ref}", problems)
    return value


type NodeStates = Mapping[str, JobState]
type Dependencies = Mapping[str, Collection[str]]


def releasable_nodes(states: NodeStates, dependencies: Dependencies) -> list[str]:
    """Return the blocked nodes whose direct dependencies have all succeeded."""
    return [
        node_id
        for node_id, state in states.items()
        if state is JobState.BLOCKED
        and all(states[parent] is JobState.SUCCEEDED for parent in dependencies.get(node_id, ()))
    ]


def unreachable_nodes(states: NodeStates, dependencies: Dependencies) -> dict[str, list[str]]:
    """Return the blocked nodes that can never run, each with the dependencies to blame.

    Includes indirect descendants: skipping a node makes its own dependents unreachable.
    """
    children = defaultdict(list)
    for node_id, parents in dependencies.items():
        for parent in parents:
            children[parent].append(node_id)
    failed = {node_id for node_id, state in states.items() if state in FAILED_NODE_STATES}
    unreachable = set()
    pending = deque(failed)
    while pending:
        for child in children[pending.popleft()]:
            if states[child] is JobState.BLOCKED and child not in unreachable:
                unreachable.add(child)
                pending.append(child)
    failed |= unreachable
    return {
        node_id: sorted(failed.intersection(dependencies[node_id]))
        for node_id in states
        if node_id in unreachable
    }


def run_state(states: Collection[JobState], *, cancel_requested: bool) -> WorkflowRunState:
    """Return the state of a run whose nodes are in ``states``."""
    if not states:
        raise ValueError("a workflow run must have at least one node")
    if not TERMINAL_STATES.issuperset(states):
        return WorkflowRunState.RUNNING
    if cancel_requested:
        return WorkflowRunState.CANCELLED
    if all(state is JobState.SUCCEEDED for state in states):
        return WorkflowRunState.SUCCEEDED
    return WorkflowRunState.FAILED
