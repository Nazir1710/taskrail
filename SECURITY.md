# Security policy

## Supported versions

TaskRail is alpha software. Only the latest release gets security fixes.

## Report a vulnerability

Please do **not** open a public issue. Use *Security → Report a vulnerability* in this repository on
GitHub, which starts a private conversation with the maintainer.

Include what you did, what happened, what you expected and the version or commit. A small script or
request that shows the problem helps most. Do not include real keys, dumps or job contents.

This is a project of one person without a guaranteed response time. You will get an answer that says
whether the problem is confirmed, and the fix will name you if you like.

## What counts

[Access and security](docs/operations/access.md#threat-model) describes what TaskRail protects
against. Reports about any gap in that are welcome, for example:

- access without a credential, or beyond a role
- a service that can do more in the database than [its role](docs/operations/access.md#database-roles)
  should allow
- a job that makes a worker run something other than its registered handler
- keys, tokens, job inputs or connection strings in logs, metrics, traces or error answers
- a stale worker whose report is accepted

These are known limits and documented there: handlers are trusted code and not sandboxed, everybody
with `read` sees all job results, the metrics ports have no authentication and belong on a private
network, and a single computer cannot absorb a large distributed attack.
