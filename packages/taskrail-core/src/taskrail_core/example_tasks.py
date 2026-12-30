"""Contracts of the example tasks, which show how real work maps to jobs.

They are deterministic, cost nothing and reach nothing outside the worker: the mail provider is
a mock and the orders are generated. ``examples/README.md`` shows how to use them, and they are
a pattern to copy for tasks of your own.
"""

from datetime import date
from typing import Annotated, Literal

from pydantic import Field

from taskrail_core.domain.tasks import TaskInput, TaskRef, TaskSpec

MAX_ORDERS = 500

type Region = Literal["north", "south", "east", "west"]
type Cents = Annotated[int, Field(ge=-100_000_000, le=100_000_000)]


class SendEmailInput(TaskInput):
    # Domains reserved for documentation, so that a copy with a real provider harms nobody.
    to: str = Field(max_length=200, pattern=r"^[A-Za-z0-9._+-]+@example\.(com|net|org)$")
    subject: str = Field(min_length=1, max_length=200)
    body: str = Field(max_length=10_000)
    # The mock provider is unavailable during this many first attempts.
    outages: int = Field(default=0, ge=0, le=20)


class ExtractOrdersInput(TaskInput):
    day: date
    region: Region
    count: int = Field(default=50, ge=1, le=MAX_ORDERS)


class Order(TaskInput):
    order_id: str = Field(max_length=100)
    product: str = Field(max_length=100)
    quantity: int
    unit_price_cents: Cents


class TransformOrdersInput(TaskInput):
    region: Region
    orders: list[Order] = Field(max_length=MAX_ORDERS)


class RegionSummary(TaskInput):
    region: Region
    accepted: int = Field(ge=0)
    rejected: int = Field(ge=0)
    revenue_cents: int = Field(ge=0)
    revenue_by_product: dict[str, Annotated[int, Field(ge=0)]]


class LoadSalesReportInput(TaskInput):
    title: str = Field(min_length=1, max_length=200)
    summaries: list[RegionSummary] = Field(min_length=1, max_length=20)


class CountWordsInput(TaskInput):
    text: str = Field(max_length=100_000)


class MergeCountsInput(TaskInput):
    counts: list[dict[str, Annotated[int, Field(ge=0)]]] = Field(min_length=1, max_length=100)
    top: int = Field(default=10, ge=1, le=100)


class CleanWorkspaceInput(TaskInput):
    older_than_seconds: int = Field(default=86_400, ge=0, le=31_536_000)


SEND_EMAIL_V1 = TaskRef("example.send_email", 1)
EXTRACT_ORDERS_V1 = TaskRef("example.extract_orders", 1)
TRANSFORM_ORDERS_V1 = TaskRef("example.transform_orders", 1)
LOAD_SALES_REPORT_V1 = TaskRef("example.load_sales_report", 1)
COUNT_WORDS_V1 = TaskRef("example.count_words", 1)
MERGE_COUNTS_V1 = TaskRef("example.merge_counts", 1)
CLEAN_WORKSPACE_V1 = TaskRef("example.clean_workspace", 1)

EXAMPLE_TASKS = (
    TaskSpec(SEND_EMAIL_V1, SendEmailInput, "Send an email through a mock provider."),
    TaskSpec(EXTRACT_ORDERS_V1, ExtractOrdersInput, "Generate the orders of a day and region."),
    TaskSpec(TRANSFORM_ORDERS_V1, TransformOrdersInput, "Reject bad orders and add up the rest."),
    TaskSpec(LOAD_SALES_REPORT_V1, LoadSalesReportInput, "Write a sales report in Markdown."),
    TaskSpec(COUNT_WORDS_V1, CountWordsInput, "Count the words of a text."),
    TaskSpec(MERGE_COUNTS_V1, MergeCountsInput, "Add up word counts from several texts."),
    TaskSpec(CLEAN_WORKSPACE_V1, CleanWorkspaceInput, "Delete old report files of this worker."),
)
