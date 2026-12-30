# Testing

The tests are organized by what they need, not by module:

| Suite | Needs | Answers |
|---|---|---|
| `tests/unit` | Nothing | Are the rules right? State machines, retry delays, cron, graph validation, limits, API contract, SDK |
| `tests/integration` | PostgreSQL | Do transactions, constraints, migrations, HTTP routes and whole processes do what they should? |
| `tests/concurrency` | PostgreSQL | Do two of them at once still do what they should? |
| `apps/dashboard`, Vitest | Node.js | Do components, forms and error states behave? |
| `apps/dashboard/e2e`, Playwright | A running stack and a browser | Does the whole product work for a person, including keyboard use and contrast? |
| `deploy/*.py` | A running stack | Does the deployment survive killed workers, and withstand an attacker? |
| `benchmarks` | Docker | How fast is it, and does it stay correct under load? See [Benchmarks](benchmarks.md) |

```bash
uv run pytest tests/unit
uv run pytest tests/integration tests/concurrency
cd apps/dashboard && npm test
cd apps/dashboard && npm run e2e      # TASKRAIL_API_KEY of an administrator; two or more workers
```

## PostgreSQL

Integration tests start a `postgres:17-alpine` container on a random loopback port. To use a server of
your own, set `TASKRAIL_TEST_DATABASE_URL` for a role that may create databases; the tests of the
database roles also need a superuser. Each run creates its own `taskrail_test_*` databases and drops
them. There are no substitutes: SQLite has neither `SKIP LOCKED` nor these triggers, and a mock would
only confirm what the author believed.

## Principles

- **Assert stored state.** A return value says what the code believes. The rows say what happened.
- **Provoke races, do not wait for them.** Tests hold a lock or a barrier at the critical moment and
  then let the other side run. A test that sleeps and hopes proves nothing.
- **A race test must fail without the protection.** When a test is written, the lock, the epoch check
  or the constraint it covers is removed once to see it fail.
- **Test constraints by going around the application**, with direct SQL.
- **Kill real processes.** Recovery tests send `SIGKILL` and `SIGSTOP` to workers and cut connections
  with a proxy between the service and PostgreSQL.
- **Warnings are errors.** A connection or process that a test leaves behind fails it.

## Properties that hold after every reliability test

The queries in [`benchmarks/invariants.py`](../benchmarks/invariants.py) read the whole database. A
job is `RUNNING` exactly when it has one open attempt with the same owner and epoch, the counters
match the attempts, every change has its event and the sequence has no holes, no node started before
its dependencies had succeeded, and no scheduled time was dispatched twice. The concurrency tests and
the reliability experiments both use them.

## Manual experiments

[`deploy/crash_demo.py`](../deploy/crash_demo.py) and
[`deploy/workflow_demo.py`](../deploy/workflow_demo.py) kill a worker container of the local stack and
show the recovery. [`deploy/verify_public.py`](../deploy/verify_public.py) attacks a public stack.
