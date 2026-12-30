"""Workflow definitions and their runs. The server does all of the orchestration."""

from uuid import UUID

from taskrail_sdk._polling import DEFAULT_POLL_SECONDS, DEFAULT_WAIT_SECONDS, wait_for
from taskrail_sdk._transport import Transport, resource_id
from taskrail_sdk.models import (
    JsonInput,
    Page,
    PublishedWorkflow,
    PublishedWorkflowSummary,
    RunEvent,
    WorkflowDefinition,
    WorkflowRun,
    WorkflowRunState,
    WorkflowRunSummary,
    _InputDefault,
)

_DEFINITIONS = "/api/v1/workflow-definitions"
_RUNS = "/api/v1/workflow-runs"


class Workflows:
    def __init__(self, transport: Transport) -> None:
        self._transport = transport

    def publish(self, definition: WorkflowDefinition) -> PublishedWorkflow:
        """Publish a version, which can never change.

        Publishing the same content again succeeds. Other content under a published name and
        version raises ``ConflictError``: give it a new version.
        """
        body = {
            "name": definition.name,
            "version": definition.version,
            "nodes": [
                {
                    field: value
                    for field, value in node.model_dump(exclude_unset=True).items()
                    if value is not None or field == "input"
                }
                for node in definition.nodes
            ],
        }
        return self._transport.post(_DEFINITIONS, PublishedWorkflow, body=body)

    def list_definitions(
        self,
        *,
        name: str | None = None,
        version: int | None = None,
        limit: int | None = None,
        cursor: str | None = None,
    ) -> Page[PublishedWorkflowSummary]:
        """List published versions, most recently published first."""
        return self._transport.get(
            _DEFINITIONS,
            Page[PublishedWorkflowSummary],
            params={"name": name, "version": version, "limit": limit, "cursor": cursor},
        )

    def get_definition(self, definition_id: UUID | str) -> PublishedWorkflow:
        return self._transport.get(
            f"{_DEFINITIONS}/{resource_id(definition_id)}", PublishedWorkflow
        )

    def submit(
        self,
        name: str,
        version: int,
        input: JsonInput | _InputDefault = _InputDefault.OMITTED,
        *,
        idempotency_key: str | None = None,
    ) -> WorkflowRun:
        """Start a run of an exact published version."""
        body: dict[str, object] = {"workflow_name": name, "workflow_version": version}
        if input is not _InputDefault.OMITTED:
            body["input"] = input
        return self._transport.post(_RUNS, WorkflowRun, body=body, idempotency_key=idempotency_key)

    def list_runs(
        self,
        *,
        state: WorkflowRunState | None = None,
        workflow_name: str | None = None,
        workflow_version: int | None = None,
        original_run_id: UUID | str | None = None,
        limit: int | None = None,
        cursor: str | None = None,
    ) -> Page[WorkflowRunSummary]:
        """List runs, newest first."""
        params = {
            "state": state,
            "workflow_name": workflow_name,
            "workflow_version": workflow_version,
            "original_run_id": original_run_id,
            "limit": limit,
            "cursor": cursor,
        }
        return self._transport.get(_RUNS, Page[WorkflowRunSummary], params=params)

    def get_run(self, run_id: UUID | str) -> WorkflowRun:
        """Return a run with the state of every node."""
        return self._get_run(run_id)

    def cancel_run(self, run_id: UUID | str) -> WorkflowRun:
        """Cancel a run. Running nodes stop later, and then the run ends."""
        return self._transport.post(f"{_RUNS}/{resource_id(run_id)}/cancel", WorkflowRun)

    def rerun(self, run_id: UUID | str, *, idempotency_key: str | None = None) -> WorkflowRun:
        """Run a finished workflow again from the start, as a new run.

        Every node runs again, also those that had succeeded, with the original definition and
        input. The original run does not change.
        """
        return self._transport.post(
            f"{_RUNS}/{resource_id(run_id)}/rerun",
            WorkflowRun,
            idempotency_key=idempotency_key,
        )

    def list_run_events(
        self, run_id: UUID | str, *, limit: int | None = None, cursor: str | None = None
    ) -> Page[RunEvent]:
        """Return the history of a run and of its nodes, oldest first."""
        return self._transport.get(
            f"{_RUNS}/{resource_id(run_id)}/events",
            Page[RunEvent],
            params={"limit": limit, "cursor": cursor},
        )

    def wait(
        self,
        run_id: UUID | str,
        *,
        timeout: float = DEFAULT_WAIT_SECONDS,
        poll_interval: float = DEFAULT_POLL_SECONDS,
    ) -> WorkflowRun:
        """Poll until the run has ended, successfully or not: check ``state``.

        Raises ``WaitTimeoutError`` after ``timeout`` seconds, which does not stop the run.
        """
        return wait_for(
            lambda cap: self._get_run(run_id, timeout_cap=cap),
            kind="workflow run",
            timeout=timeout,
            poll_interval=poll_interval,
        )

    def _get_run(self, run_id: UUID | str, *, timeout_cap: float | None = None) -> WorkflowRun:
        return self._transport.get(
            f"{_RUNS}/{resource_id(run_id)}", WorkflowRun, timeout_cap=timeout_cap
        )
