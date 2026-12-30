"""Handlers for the example tasks declared in ``taskrail_core.example_tasks``."""

import random
import re
import tempfile
import time
from collections import Counter
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5

from taskrail_core.example_tasks import (
    CleanWorkspaceInput,
    CountWordsInput,
    ExtractOrdersInput,
    LoadSalesReportInput,
    MergeCountsInput,
    SendEmailInput,
    TransformOrdersInput,
)
from taskrail_worker.registry import TaskContext, TaskError

# Reports are written here and cleaned up again. Nothing else is ever touched.
WORKSPACE = Path(tempfile.gettempdir()) / "taskrail-examples"

_PRICES_CENTS = {"keyboard": 4900, "monitor": 18900, "mouse": 1900, "webcam": 5900}


class ProviderUnavailableError(Exception):
    """The mock mail provider did not accept the message."""


class MockMailProvider:
    """Stands in for a provider that accepts an idempotency key, as many real ones do.

    The same key always gets the same message id, which is how such a provider answers a
    repeated request instead of sending the message again.
    """

    def __init__(self, *, available: bool) -> None:
        self._available = available

    def send(self, *, idempotency_key: str, to: str, subject: str, body: str) -> str:
        if not self._available:
            raise ProviderUnavailableError
        return f"mock-{uuid5(NAMESPACE_URL, idempotency_key)}"


def send_email(task_input: SendEmailInput, context: TaskContext) -> object:
    provider = MockMailProvider(available=context.attempt_no > task_input.outages)
    try:
        # The job id, not the attempt: a repeated attempt must not send a second message.
        message_id = provider.send(
            idempotency_key=str(context.job_id),
            to=task_input.to,
            subject=task_input.subject,
            body=task_input.body,
        )
    except ProviderUnavailableError:
        raise TaskError from None  # Temporary, so let TaskRail try again later.
    return {"message_id": message_id, "attempt_no": context.attempt_no}


def extract_orders(task_input: ExtractOrdersInput, _context: TaskContext) -> object:
    """The same day and region always give the same orders, about one in ten of them invalid."""
    draw = random.Random(f"{task_input.day}/{task_input.region}")  # noqa: S311 - made-up data
    orders = []
    for number in range(1, task_input.count + 1):
        product = draw.choice(sorted(_PRICES_CENTS))
        orders.append(
            {
                "order_id": f"{task_input.region}-{task_input.day}-{number:04d}",
                "product": product,
                "quantity": 0 if draw.random() < 0.1 else draw.randint(1, 5),
                "unit_price_cents": _PRICES_CENTS[product],
            }
        )
    return {"orders": orders}


def transform_orders(task_input: TransformOrdersInput, _context: TaskContext) -> object:
    revenue: Counter[str] = Counter()
    rejected = 0
    for order in task_input.orders:
        if order.quantity < 1 or order.unit_price_cents < 0:
            rejected += 1
        else:
            revenue[order.product] += order.quantity * order.unit_price_cents
    return {
        "region": task_input.region,
        "accepted": len(task_input.orders) - rejected,
        "rejected": rejected,
        "revenue_cents": revenue.total(),
        "revenue_by_product": dict(sorted(revenue.items())),
    }


def load_sales_report(task_input: LoadSalesReportInput, context: TaskContext) -> object:
    summaries = sorted(task_input.summaries, key=lambda summary: summary.region)
    lines = [
        f"# {task_input.title}",
        "",
        "| Region | Orders | Rejected | Revenue |",
        "|---|---:|---:|---:|",
        *(
            f"| {item.region} | {item.accepted} | {item.rejected} | {_euros(item.revenue_cents)} |"
            for item in summaries
        ),
    ]
    report = "\n".join(lines) + "\n"
    # Written under another name first: a killed attempt must not leave half a report. The name
    # depends on the job only, so another attempt replaces the file instead of adding one.
    WORKSPACE.mkdir(mode=0o700, exist_ok=True)
    path = WORKSPACE / f"report-{context.job_id}.md"
    partial = path.with_suffix(".partial")
    partial.write_text(report, encoding="utf-8")
    partial.replace(path)
    return {
        "file": path.name,
        "report": report,
        "total_revenue_cents": sum(item.revenue_cents for item in summaries),
    }


def _euros(cents: int) -> str:
    return f"{cents // 100:,}.{cents % 100:02d} EUR"


def count_words(task_input: CountWordsInput, _context: TaskContext) -> object:
    words = Counter(re.findall(r"[a-z']+", task_input.text.lower()))
    return {"counts": dict(sorted(words.items())), "words": words.total()}


def merge_counts(task_input: MergeCountsInput, _context: TaskContext) -> object:
    total: Counter[str] = Counter()
    for counts in task_input.counts:
        total.update(counts)
    # By count, then by word, so that the result does not depend on the order of the branches.
    ranked = sorted(total.items(), key=lambda item: (-item[1], item[0]))
    return {
        "words": total.total(),
        "distinct": len(total),
        "top": [{"word": word, "count": count} for word, count in ranked[: task_input.top]],
    }


def clean_workspace(task_input: CleanWorkspaceInput, _context: TaskContext) -> object:
    """Every worker container has a workspace of its own; this cleans the one it runs in."""
    limit = time.time() - task_input.older_than_seconds
    removed = kept = 0
    for path in WORKSPACE.glob("report-*"):
        if path.is_file() and not path.is_symlink() and path.stat().st_mtime <= limit:
            path.unlink(missing_ok=True)
            removed += 1
        else:
            kept += 1
    return {"removed": removed, "kept": kept}
