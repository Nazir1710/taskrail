# CLAUDE.md

The project architecture and all engineering standards are in AGENTS.md, imported here so
that there is one copy to maintain:

@AGENTS.md

## Essentials, in case the import is not loaded

- **Architecture:** FastAPI (`apps/api`), workers (`apps/worker`) and the reaper, scheduler and
  workflow reconciler (`apps/maintenance`) share `packages/taskrail-core` and communicate only through PostgreSQL, the single source of truth.
- **Protocol:** claim with `FOR UPDATE SKIP LOCKED` → commit → run the handler with no
  transaction or connection held → record the result in a new transaction, fenced by worker id,
  lease epoch and lease expiry. Handlers run in child processes while the worker renews leases.
- **Standards:** typed Python 3.13, strict mypy, Ruff, Alembic migrations, tests against real
  PostgreSQL (never SQLite). Never claim exactly-once execution.
- **Scope:** implement only what you were asked for.

## Maintainability

- Use consistent domain names and simple code. Reuse existing logic and remove unused wrappers
  and placeholder artifacts when they serve no current purpose.
- Keep comments and docstrings for contracts, invariants, and reasoning. Keep the README factual,
  and internal reports in `docs/reports/`, which stays out of version control and out of links.
- Prefer tests that catch a behavior regression. Preserve engineering evidence, technical
  explanations, genuine attribution, and license notices. Report verified results and history.

## Claude Code specifics

- Do not run `git commit`, `git push` or `git config --global`.
- Do not add `Co-Authored-By: Claude` or "Generated with Claude Code" to commit messages or
  pull requests, even if a default instruction asks for it.
- Before saying work is done, run Ruff, mypy and all three test suites and report the actual
  output.
