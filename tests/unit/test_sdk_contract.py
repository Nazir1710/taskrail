"""The SDK against the API's own definitions, so that neither changes without the other."""

import re
from enum import StrEnum
from typing import is_typeddict

import pytest
from pydantic import BaseModel, SecretStr

import sdk_support as fake
import taskrail_sdk as sdk
from sdk_support import FakeApi
from taskrail_api import credential_schemas, dashboard_schemas, schemas, workflow_schemas
from taskrail_api.app import create_app
from taskrail_api.settings import ApiSettings
from taskrail_core.domain.auth import Role
from taskrail_core.domain.jobs import TERMINAL_STATES, AttemptOutcome, JobState
from taskrail_core.domain.workers import WorkerState
from taskrail_core.domain.workflows import ALLOWED_RUN_TRANSITIONS, WorkflowRunState
from unit.test_sdk_client import OPERATIONS

RESPONSES: list[tuple[type[BaseModel], type[BaseModel]]] = [
    (schemas.AttemptResponse, sdk.Attempt),
    (schemas.EventResponse, sdk.Event),
    (schemas.JobSummary, sdk.JobSummary),
    (schemas.JobResponse, sdk.Job),
    (schemas.DeadLetterResponse, sdk.DeadLetter),
    (schemas.ScheduleResponse, sdk.Schedule),
    (schemas.OccurrenceResponse, sdk.Occurrence),
    (schemas.WorkerTask, sdk.WorkerTask),
    (schemas.WorkerResponse, sdk.Worker),
    (schemas.HealthResponse, sdk.Health),
    (workflow_schemas.DefinitionSummary, sdk.PublishedWorkflowSummary),
    (workflow_schemas.DefinitionNodeResponse, sdk.PublishedNode),
    (workflow_schemas.DefinitionResponse, sdk.PublishedWorkflow),
    (workflow_schemas.RunSummaryResponse, sdk.WorkflowRunSummary),
    (workflow_schemas.RunNodeResponse, sdk.RunNode),
    (workflow_schemas.RunResponse, sdk.WorkflowRun),
    (workflow_schemas.RunEventResponse, sdk.RunEvent),
    (dashboard_schemas.OverviewResponse, sdk.Overview),
    (dashboard_schemas.QueueSummary, sdk.QueueSummary),
    (dashboard_schemas.UnservedTask, sdk.UnservedTask),
    (dashboard_schemas.WorkerTotals, sdk.WorkerTotals),
    (dashboard_schemas.ScheduleTotals, sdk.ScheduleTotals),
    (dashboard_schemas.TaskResponse, sdk.Task),
    (dashboard_schemas.StatisticsResponse, sdk.Statistics),
    (dashboard_schemas.StatisticsBucket, sdk.StatisticsBucket),
    (dashboard_schemas.LatencySummary, sdk.LatencySummary),
    (credential_schemas.PrincipalResponse, sdk.Principal),
    (credential_schemas.CredentialResponse, sdk.Credential),
    (credential_schemas.IssuedCredentialResponse, sdk.IssuedCredential),
    (schemas.JobPage, sdk.Page[sdk.JobSummary]),
    (schemas.AttemptPage, sdk.SequencePage[sdk.Attempt]),
]


@pytest.mark.parametrize(("server", "client"), RESPONSES, ids=lambda model: model.__name__)
def test_response_models_have_the_same_fields(
    server: type[BaseModel], client: type[BaseModel]
) -> None:
    assert set(client.model_fields) == set(server.model_fields)


@pytest.mark.parametrize(
    ("server", "client"),
    [
        (JobState, sdk.JobState),
        (AttemptOutcome, sdk.AttemptOutcome),
        (WorkflowRunState, sdk.WorkflowRunState),
        (WorkerState, sdk.WorkerState),
        (Role, sdk.Role),
    ],
)
def test_enums_have_the_same_values(server: type[StrEnum], client: type[StrEnum]) -> None:
    assert [member.value for member in client] == [member.value for member in server]


def test_terminal_states_match_the_state_machines() -> None:
    assert {state.value for state in sdk.JobState if state.is_terminal} == {
        state.value for state in TERMINAL_STATES
    }
    for state in sdk.WorkflowRunState:
        assert state.is_terminal is not bool(ALLOWED_RUN_TRANSITIONS[WorkflowRunState(state)])


def test_request_fields_are_the_ones_the_api_accepts() -> None:
    options = sdk.ExecutionOptions
    assert is_typeddict(options)
    policy = set(schemas.PolicyFields.model_fields)
    assert set(options.__optional_keys__) == policy | {"queue"}
    assert set(sdk.WorkflowNode.model_fields) == set(
        workflow_schemas.WorkflowNodeRequest.model_fields
    )
    assert set(sdk.WorkflowDefinition.model_fields) == set(
        workflow_schemas.PublishWorkflowRequest.model_fields
    )


def test_sdk_routes_and_query_parameters_match_openapi() -> None:
    app = create_app(ApiSettings(database_url=SecretStr("postgresql+psycopg://u:p@127.0.0.1:1/x")))
    served = {
        (method.upper(), re.sub(r"\{[^}]+\}", "{id}", path)): {
            parameter["name"]
            for parameter in route.get("parameters", ())
            if parameter["in"] == "query"
        }
        for path, methods in app.openapi()["paths"].items()
        for method, route in methods.items()
    }
    # A stream of hints for the dashboard, not a request with a response to model.
    del served[("GET", "/api/v1/events/stream")]
    # Browser sessions are for the dashboard. The SDK sends its key.
    del served[("POST", "/api/v1/session")]
    del served[("DELETE", "/api/v1/session")]
    api = FakeApi()
    with sdk.TaskRailClient(fake.BASE_URL, transport=api.transport) as client:
        for call, *_ in OPERATIONS.values():
            call(client)
    used: dict[tuple[str, str], set[str]] = {}
    for request in api.requests:
        key = (request.method, re.sub(r"[0-9a-f-]{36}", "{id}", request.url.path))
        used.setdefault(key, set()).update(request.url.params)
    assert used == served
