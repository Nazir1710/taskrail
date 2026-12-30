# Access and security

How TaskRail decides who may do what, what it protects against, and what it does not.
Commands for creating and replacing keys are in the [runbooks](runbooks.md#keys).

## Identities

The only identity is an **API credential**: a name, a role and a key. A credential can belong to a
person or a program. Give each its own, with the smallest role that does the job, so that one can be
revoked without disturbing the others. There are no user accounts, passwords, single sign-on or
tenants: every credential sees all jobs, workflows and schedules.

| | |
|---|---|
| Key | `trk_` and 43 random characters (32 bytes). Shown once, when it is created or rotated |
| Stored | A SHA-256 hash, and the first 12 characters to recognize the key. A key has 256 random bits, so a slow password hash would add nothing |
| Expiry | Optional, at a fixed time |
| Rotation | Issues a new key. The old one can keep working for up to 7 days; the default is not at all |
| Revocation | Permanent. It also ends the credential's browser sessions |
| Name and role | Fixed. For another role, create another credential |

Programs send the key with every request: `Authorization: Bearer trk_...`. The API looks it up in
PostgreSQL each time and caches nothing, so a revocation applies to the next request on every API
process. When PostgreSQL cannot be reached, requests get `503`, never access.

## Permissions

The API checks these for each route. The dashboard hides what a role cannot do, as a convenience
only.

| Permission | Allows | Viewer | Submitter | Operator | Administrator |
|---|---|:-:|:-:|:-:|:-:|
| `read` | All reads: jobs with their results, runs, schedules, workers, statistics, event stream | ✓ | ✓ | ✓ | ✓ |
| `jobs:submit` | Submit jobs | | ✓ | ✓ | ✓ |
| `workflows:start` | Start a run of a published workflow | | ✓ | ✓ | ✓ |
| `jobs:cancel` | Cancel jobs and workflow nodes | | | ✓ | ✓ |
| `jobs:redrive` | Run a dead job again | | | ✓ | ✓ |
| `workflows:publish` | Publish workflow versions | | | ✓ | ✓ |
| `workflows:cancel` | Cancel runs | | | ✓ | ✓ |
| `workflows:rerun` | Run a workflow again | | | ✓ | ✓ |
| `schedules:manage` | Create, change, enable and disable schedules | | | ✓ | ✓ |
| `credentials:manage` | List, create, rotate and revoke credentials | | | | ✓ |

Roles are defined in
[`domain/auth.py`](../../packages/taskrail-core/src/taskrail_core/domain/auth.py). A test compares
every route with the permission it must ask for, so a new route cannot be added without a decision.

These paths need no credential: `GET /health/live`, `GET /health/ready`, signing in and out
(`POST` and `DELETE /api/v1/session`) and, only with `TASKRAIL_API_DOCS=true`, `/docs` and
`/openapi.json`. Everything else is refused before its body is read.

## Browser sessions

The dashboard's sign-in page exchanges a key for a session. The key is not kept.

- The cookie holds a random token, which the database stores as a hash. Scripts cannot read it
  (`HttpOnly`), other sites cannot cause it to be sent (`SameSite=Strict`), and over HTTPS it is
  `Secure` and bound to one host (`__Host-`).
- A session ends after 12 hours, after one hour without a request, when its credential expires or is
  revoked, or on signing out. An open, visible dashboard tab keeps making requests, so it counts as
  activity.
- Every sign-in creates a new token and ends the session that the browser had before.
- Rotating a key ends the credential's sessions, except the one that asked for the rotation.
- Signing in over plain HTTP works on the server's own computer only, and is otherwise refused with
  `https_required`.
- A signed-in browser must send its own `Origin` with every change. No CORS headers are sent.
- Open event streams are checked every 5 seconds and closed when access has ended.

If a request carries both a key and a cookie, only the key counts, also when it is wrong.

## Database roles

Each service connects to PostgreSQL as a role that can do no more than it needs:

| Role | Used by | May |
|---|---|---|
| `taskrail` | `database-roles`, once at every start; you, for backups | Everything: it administers the server |
| `taskrail_owner` | `migrate` | Change the schema of this database |
| `taskrail_api` | API, `taskrail-admin` | Read everything; add jobs, runs, schedules and credentials and change their state; delete browser sessions only |
| `taskrail_worker` | Workers, and therefore handlers | Read and change the state of jobs, attempts and its own registration; add events. It cannot read credentials or sessions, or create jobs |
| `taskrail_maintenance` | Maintenance | Move jobs, runs and schedules forward. It cannot read credentials |
| `taskrail_readonly` | Nobody, until you set a password for it | Read, except hashes of keys and sessions |

No service can change the schema, switch off a trigger, create a role or delete history. The
privileges are in one table in
[`persistence/roles.py`](../../packages/taskrail-core/src/taskrail_core/persistence/roles.py), and a
migration grants them again in the same transaction in which it changes the schema.

`taskrail-admin setup-database` creates the roles, also for a database of an earlier version, whose
tables it hands over to `taskrail_owner`. The stack runs it at every start. Without the stack, run it
as a superuser before `alembic upgrade head`, or leave it out and use one role for everything, which
still works.

## Answers to refused requests

| Status and code | Meaning |
|---|---|
| 401 `authentication_required` | No credential was sent |
| 401 `invalid_credentials` | The key is unknown, expired, revoked or replaced; the answer does not say which |
| 401 `session_expired` | The browser session is over |
| 403 `permission_denied` | The role does not include the permission, which the message names |
| 403 `cross_site_request` | A browser request without the dashboard's own origin |
| 403 `https_required` | Signing in over an unencrypted connection |
| 409 `credential_in_use` | Revoking the credential that makes the request |
| 429 `rate_limited`, `queue_full` | A [limit](configuration.md#limits) was reached. `Retry-After` says when to try again |

## Audit trail

The API logs `signed in`, `sign-in refused`, `permission denied`, `credential created`,
`credential rotated` and `credential revoked`, with the credential id and request id. Ordinary changes
to jobs are not attributed to a credential in the database. Keep the logs if you need this record.

## Threat model

| Threat | Protection |
|---|---|
| Stolen database backup or read access | Holds hashes of keys and session tokens only. It does hold job inputs and results in clear |
| Key in a log, URL or browser storage | Keys are accepted in a header or the sign-in body only, removed from log lines by pattern, and never written to browser storage |
| Another website acts through a signed-in browser | `SameSite=Strict`, exact `Origin` check, no CORS |
| A site rebinds its name to the server's address | `Host` allow-lists in the API and in the dashboard's nginx |
| Session fixation | The server never accepts a token it did not issue, and changes it on every sign-in |
| Redirect after sign-in to a foreign page | The sign-in page takes no target; it appears in place of the page that was asked for |
| Script injection in the dashboard | React escaping and a Content Security Policy that allows scripts from the dashboard only |
| A client claims an address or HTTPS by header | `X-Forwarded-*` is believed from `TASKRAIL_TRUSTED_PROXIES` only |
| Flooding by a valid key | Rate limit for each credential, limits on body size, open requests and waiting jobs |
| Flooding or guessing without a valid key | [Limits](deployment.md#limits-for-strangers) in the ingress for all replicas, and in each API process for wrong keys, before the database is asked |
| Going around the ingress | Only the ingress publishes a port; the other services are on internal networks |
| A defect in one service gives access to the database | [Separate roles](#database-roles) |
| Code execution through a job | Jobs select registered handlers by name and version. Nothing they contain is imported, evaluated or unpickled |

What TaskRail assumes, and does not protect against:

- The local stack speaks plain HTTP. TLS comes from the ingress of the
  [public stack](deployment.md#public-stack), with your certificate, or from your own proxy.
- Large distributed attacks are beyond a single computer. The limits bound what each address and all
  strangers together can cost, not what arrives on the network link.
- PostgreSQL, the metrics ports, Prometheus and Grafana are on a private network. The metrics ports
  have no authentication.
- Handlers are trusted code with the worker's privileges, including its database role, which can
  change the state and result of any job. Handler processes are not a sandbox.
- Everybody with `read` can see every job result and dead-letter detail. Do not put secrets in them.
- An administrator can create further administrators. Access to the server's shell or its database
  URL is equal to an administrator's.
- The API counts failures for each address in each process. Behind a proxy that is not in
  `TASKRAIL_TRUSTED_PROXIES` all users share one address. The limits start again when a process does.
- In the local stack the database roles share one password, and the connections between the
  containers are not encrypted.
