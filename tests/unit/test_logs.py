import json
import logging
import sys

from taskrail_core.logs import JsonFormatter


def test_log_lines_are_json_and_omit_exception_messages() -> None:
    payload = "hunter2"
    try:
        raise ValueError(payload)
    except ValueError:
        record = logging.getLogger("taskrail").makeRecord(
            "taskrail", logging.ERROR, __file__, 1, "job %s", ("failed",), sys.exc_info(),
            extra={"job_id": "42"},
        )  # fmt: skip
    line = JsonFormatter().format(record)
    entry = json.loads(line)
    assert (entry["message"], entry["job_id"], entry["error_type"]) == (
        "job failed",
        "42",
        "ValueError",
    )
    assert payload not in line
