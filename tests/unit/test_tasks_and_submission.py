from datetime import UTC, datetime

import pytest

from taskrail_core.domain.errors import InvalidTaskInputError, UnknownTaskError
from taskrail_core.domain.json_values import canonical_hash
from taskrail_core.domain.policy import ExecutionPolicy
from taskrail_core.domain.submission import JobSubmission, prepare_submission
from taskrail_core.domain.tasks import TaskManifest, TaskRef, TaskSpec
from taskrail_core.manifest import ECHO_V1, MANIFEST, SUM_V1, SUM_V2, EchoInput


def prepare(name: str, version: int, task_input: object, max_bytes: int = 1000) -> JobSubmission:
    return prepare_submission(
        MANIFEST,
        task_name=name,
        task_version=version,
        queue="default",
        task_input=task_input,
        max_input_bytes=max_bytes,
    )


@pytest.mark.parametrize("name", ["", "Demo.echo", "demo..echo", "demo.echo\n", "os;rm", "a" * 101])
def test_malformed_task_names_are_rejected(name: str) -> None:
    with pytest.raises(ValueError, match="invalid task name"):
        TaskRef(name, 1)


@pytest.mark.parametrize("version", [0, -1, 32768])
def test_task_version_must_be_in_range(version: int) -> None:
    with pytest.raises(ValueError, match="task version"):
        TaskRef("demo.echo", version)


def test_manifest_rejects_duplicate_declarations() -> None:
    spec = TaskSpec(ECHO_V1, EchoInput, "")
    with pytest.raises(ValueError, match="declared twice"):
        TaskManifest([spec, spec])


@pytest.mark.parametrize(
    ("name", "version"), [("demo.echo", 2), ("demo.missing", 1), ("os.system", 1)]
)
def test_only_exact_declared_versions_resolve(name: str, version: int) -> None:
    with pytest.raises(UnknownTaskError):
        prepare(name, version, {})


def test_each_version_applies_its_own_contract() -> None:
    assert prepare("demo.sum", 1, {"a": 1, "b": 2}).task == SUM_V1
    assert prepare("demo.sum", 2, {"values": [1, 2]}).task == SUM_V2
    with pytest.raises(InvalidTaskInputError):
        prepare("demo.sum", 2, {"a": 1, "b": 2})


def test_validation_details_locate_the_problem_without_echoing_input() -> None:
    with pytest.raises(InvalidTaskInputError) as caught:
        prepare("demo.echo", 1, {"message": 5, "extra": "hunter2"})
    locations = [detail["loc"] for detail in caught.value.details]
    assert locations == [["input", "message"], ["input"]]
    assert "hunter2" not in repr(caught.value.details)


def test_oversized_input_is_rejected() -> None:
    with pytest.raises(InvalidTaskInputError, match="limit of 50 bytes"):
        prepare("demo.echo", 1, {"message": "x" * 50}, max_bytes=50)


def test_request_hash_covers_every_part_of_the_request() -> None:
    base = JobSubmission(SUM_V1, "default", {"a": 1, "b": 2})
    assert base.request_hash() == JobSubmission(SUM_V1, "default", {"b": 2, "a": 1}).request_hash()
    different = [
        JobSubmission(SUM_V2, "default", {"a": 1, "b": 2}),
        JobSubmission(SUM_V1, "other", {"a": 1, "b": 2}),
        JobSubmission(SUM_V1, "default", {"a": 1, "b": 3}),
        JobSubmission(SUM_V1, "default", {"a": 1, "b": 2}, ExecutionPolicy(priority=1)),
        JobSubmission(SUM_V1, "default", {"a": 1, "b": 2}, run_at=datetime(2030, 1, 1, tzinfo=UTC)),
    ]
    assert len({item.request_hash() for item in [base, *different]}) == 6


def test_request_hash_of_a_plain_request_matches_keys_from_before_execution_policies() -> None:
    stored_by_revision_0004 = canonical_hash(
        {"task_name": "demo.sum", "task_version": 1, "queue": "default", "input": {"a": 1, "b": 2}}
    )
    plain = JobSubmission(SUM_V1, "default", {"a": 1, "b": 2})
    assert plain.request_hash() == stored_by_revision_0004
