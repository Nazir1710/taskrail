import os
from datetime import date
from pathlib import Path
from uuid import uuid4

import pytest

from taskrail_core.example_tasks import (
    CleanWorkspaceInput,
    CountWordsInput,
    ExtractOrdersInput,
    LoadSalesReportInput,
    MergeCountsInput,
    SendEmailInput,
    TransformOrdersInput,
)
from taskrail_worker import example_handlers
from taskrail_worker.registry import TaskContext, TaskError


def context(attempt_no: int = 1) -> TaskContext:
    return TaskContext(job_id=uuid4(), attempt_no=attempt_no)


def test_a_repeated_email_has_the_same_message_id() -> None:
    message = SendEmailInput(to="a@example.com", subject="s", body="b", outages=1)
    first, other = context(), context(2)
    with pytest.raises(TaskError):
        example_handlers.send_email(message, first)

    def message_id(attempt: TaskContext) -> object:
        result = example_handlers.send_email(message, attempt)
        assert isinstance(result, dict)
        return result["message_id"]

    second, third = (TaskContext(job_id=first.job_id, attempt_no=number) for number in (2, 3))
    assert message_id(second) == message_id(third) != message_id(other)


def test_orders_become_a_report(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(example_handlers, "WORKSPACE", tmp_path / "reports")
    request = ExtractOrdersInput(day=date(2026, 1, 31), region="north", count=200)
    extracted = example_handlers.extract_orders(request, context())
    assert extracted == example_handlers.extract_orders(request, context())
    assert isinstance(extracted, dict)

    transform = TransformOrdersInput(region="north", orders=extracted["orders"])
    summary = example_handlers.transform_orders(transform, context())
    assert isinstance(summary, dict)
    valid = [order for order in extracted["orders"] if order["quantity"]]
    assert 0 < summary["rejected"] == 200 - len(valid)
    assert summary["revenue_cents"] == sum(
        order["quantity"] * order["unit_price_cents"] for order in valid
    )

    load = LoadSalesReportInput.model_validate({"title": "January", "summaries": [summary]})
    attempt = context()
    for _ in range(2):  # A second attempt replaces the file.
        report = example_handlers.load_sales_report(load, attempt)
    assert isinstance(report, dict)
    assert report["total_revenue_cents"] == summary["revenue_cents"]
    assert [path.read_text() for path in (tmp_path / "reports").iterdir()] == [report["report"]]


def test_merged_counts_do_not_depend_on_the_order_of_the_parts() -> None:
    parts = [
        example_handlers.count_words(CountWordsInput(text=text), context())
        for text in ("The cat, the dog", "a cat and a bird")
    ]
    counts = [part["counts"] for part in parts if isinstance(part, dict)]
    merged = example_handlers.merge_counts(MergeCountsInput(counts=counts, top=2), context())
    assert merged == example_handlers.merge_counts(
        MergeCountsInput(counts=counts[::-1], top=2), context()
    )
    assert merged == {
        "words": 9,
        "distinct": 6,
        "top": [{"word": "a", "count": 2}, {"word": "cat", "count": 2}],
    }


def test_clean_up_removes_only_old_reports(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(example_handlers, "WORKSPACE", tmp_path)
    for name in ("report-old.md", "report-new.md", "keep.md"):
        (tmp_path / name).touch()
    os.utime(tmp_path / "report-old.md", (0, 0))
    os.utime(tmp_path / "keep.md", (0, 0))
    (tmp_path / "report-link.md").symlink_to(tmp_path / "keep.md")
    result = example_handlers.clean_workspace(CleanWorkspaceInput(older_than_seconds=60), context())
    assert result == {"removed": 1, "kept": 2}
    assert {path.name for path in tmp_path.iterdir()} == {
        "report-new.md",
        "report-link.md",
        "keep.md",
    }
