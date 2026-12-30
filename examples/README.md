# Examples

All of them run against a [started stack](../README.md#quick-start) with the
[SDK installed](../README.md#python-sdk-and-command-line) and a key in `TASKRAIL_API_KEY`. They need
the role `operator` or higher, because some publish workflows or create schedules. They cost nothing
and reach nothing outside the stack: the mail provider is a mock and the data is generated. The
integration tests run every one of them.

## Use cases

| Example | Shows |
|---|---|
| [`email_notification.py`](use_cases/email_notification.py) | A notification that survives an outage of the provider, sent once by means of an idempotency key |
| [`sales_etl.py`](use_cases/sales_etl.py) | A workflow in stages: extract and transform four regions in parallel, then load a report |
| [`word_count.py`](use_cases/word_count.py) | Splitting work, processing the parts in parallel and merging the results |
| [`scheduled_maintenance.py`](use_cases/scheduled_maintenance.py) | A nightly clean-up with a limit on how late it may start |

The tasks behind them are declared in
[`example_tasks.py`](../packages/taskrail-core/src/taskrail_core/example_tasks.py) and implemented in
[`example_handlers.py`](../apps/worker/src/taskrail_worker/example_handlers.py). Copy them as a
starting point for [tasks of your own](../README.md#add-a-task).

## Features of the SDK

| Example | Shows |
|---|---|
| [`first_job.py`](sdk/first_job.py) | Submit a job and read its result |
| [`delayed_and_retries.py`](sdk/delayed_and_retries.py) | Delayed start, automatic retries, dead letters, redrive |
| [`cancellation.py`](sdk/cancellation.py) | Cancel a waiting and a running job |
| [`recurring_schedule.py`](sdk/recurring_schedule.py) | A schedule that submits a job every minute |
| [`fan_in_workflow.py`](sdk/fan_in_workflow.py) | Publish and run parallel branches that join; rerun |
| [`crash_recovery.py`](sdk/crash_recovery.py) | A job survives its worker. Needs two workers: `docker compose up --detach --wait --scale worker=2` in `deploy` |
| [`error_handling.py`](sdk/error_handling.py) | Errors, idempotency keys, repeating safely |

In the Compose stack a worker's label is its container id, so `docker kill <label>` kills the worker
that `crash_recovery.py` names.

## Command line and HTTP

- [`cli_tour.sh`](cli_tour.sh): sign in, submit a job, publish and run a workflow
- [`workflows/`](workflows): definitions as JSON, for `taskrail workflows publish` or the dashboard
