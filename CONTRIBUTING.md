# Contributing

Bug reports, questions and pull requests are welcome. For a security problem, use the
[private way](SECURITY.md) instead of an issue.

## Before you start

- For anything larger than a fix, open an issue first and describe the problem. TaskRail has a small
  scope on purpose; [System architecture](docs/architecture/system-architecture.md) says what it is
  and what it is not.
- [AGENTS.md](AGENTS.md) contains the engineering rules, for people and for coding agents. The section
  *Rules that protect correctness* is binding. A change that breaks one of them needs a very good
  reason, in the issue.

## Set up

You need [uv](https://docs.astral.sh/uv/) 0.13 or newer, Docker, and Node.js 24 for the dashboard.

```bash
uv sync --frozen
uv run pre-commit install
```

To run the services on the host, see [Develop TaskRail](README.md#develop-taskrail).

## Make a change

1. Change the code. Types are checked strictly, and comments explain why, not what.
2. Add a test that fails without your change. For a race, check that it does fail; see
   [Testing](docs/testing.md).
3. A schema change needs a new Alembic migration. Applied migrations are never edited, and neither are
   published task versions.
4. A change to a request or response needs the matching change in the SDK and in the dashboard's
   generated types. Tests fail until both agree.
5. A claim about speed needs a [measurement](docs/benchmarks.md) before and after.
6. Update the documentation and add a line under *Unreleased* in [CHANGELOG.md](CHANGELOG.md) if users
   notice the change.

Run what CI runs:

```bash
uv run ruff check . && uv run ruff format --check . && uv run mypy
uv run pytest tests/unit
uv run pytest tests/integration tests/concurrency     # starts PostgreSQL in Docker
cd apps/dashboard && npm ci && npm run lint && npm run typecheck && npm test && npm run build
```

## Pull requests

- One topic for each pull request, with a description of the problem, the solution and how you tested
  it. Say what you did not test.
- By contributing you agree that your work is licensed under [Apache-2.0](LICENSE).
- A new dependency needs a reason, a license that is compatible with Apache-2.0 and support for
  Python 3.13.
