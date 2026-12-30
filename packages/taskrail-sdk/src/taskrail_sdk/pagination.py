"""Following the pages of a list."""

from collections.abc import Callable, Iterator
from typing import Any, cast

from taskrail_sdk.errors import TaskRailError
from taskrail_sdk.models import Page, SequencePage


def paginate[**P, T](
    fetch: Callable[P, Page[T]] | Callable[P, SequencePage[T]],
    *args: P.args,
    **kwargs: P.kwargs,
) -> Iterator[T]:
    """Yield the items of every page, requesting each page as it is needed.

    Pass a list method and its arguments: ``paginate(client.jobs.list, state="DEAD")``.
    ``limit`` sets the page size.
    """
    request = cast("Callable[..., Page[T] | SequencePage[T]]", fetch)
    arguments: dict[str, Any] = dict(kwargs)
    seen = {arguments.get("cursor"), arguments.get("after")}
    while True:
        page = request(*args, **arguments)
        continuation: str | int | None
        if isinstance(page, Page):
            parameter, continuation = "cursor", page.next_cursor
        else:
            parameter, continuation = "after", page.next_after
        if continuation is not None:
            if continuation in seen:
                raise TaskRailError("the server returned a repeated pagination position")
            seen.add(continuation)
        yield from page.items
        if continuation is None:
            return
        arguments[parameter] = continuation
