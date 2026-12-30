# Runbooks

Commands assume the Compose stack and a shell in the repository:

```bash
dc() { (cd deploy && docker compose "$@"); }
```

It uses `deploy/.env`, and with it the files that `COMPOSE_FILE` names there.

On a host installation run `taskrail-admin`, `pg_dump` and `alembic` directly, with
`TASKRAIL_DATABASE_URL` set.

- [Keys](#keys): first key, new key, rotation, leak, lost administrator
- [Back up](#back-up), [Restore](#restore), [Upgrade](#upgrade)
- [Delete old history](#delete-old-history)
- [Alerts](#alerts)
- [Troubleshooting](#troubleshooting)

## Keys

`taskrail-admin` works on the database directly, so it needs a shell on the server and no key. It
prints a new key alone on standard output and everything else on standard error.

### Create the first administrator

```bash
umask 077
dc exec -T api taskrail-admin create-key --name bootstrap --role administrator > admin.key
export TASKRAIL_API_KEY="$(cat admin.key)"
```

Store the key in a password manager and delete the file. The key cannot be shown again.

### Give somebody or something access

In the dashboard under *Access keys*, or:

```bash
taskrail credentials create report-service --role submitter --expires-in-days 90
```

### Rotate a key

```bash
taskrail credentials list
taskrail credentials rotate CREDENTIAL_ID --grace-seconds 3600
```

Both keys work during the grace period; put the new one in place meanwhile. If you rotate again
before the end, the oldest key stops at once.

### A key has leaked

Revoke it, which also ends its browser sessions, and create a new credential:

```bash
dc exec -T api taskrail-admin revoke-key report-service
```

Requests stop at once and open event streams within about 5 seconds. Jobs that the key submitted continue.
Look for its `credential_id` in the API's logs. A rotation without a grace period also shuts the old
key out, if the name must stay.

### No administrator key is left

Create another credential with `taskrail-admin create-key` as above, under a new name.

### The answer to "create key" was lost

The name is taken and the key is gone. Rotate the credential to get a usable key, or revoke it and
use another name.

## Back up

```bash
deploy/taskrail.sh backup            # or: backup FILE
```

This is `pg_dump`: consistent, and safe while TaskRail works. A dump contains job inputs and results
in clear; protect it like the database. Everything after the dump is lost with the database. If that
is too much, use PostgreSQL's continuous archiving. TaskRail keeps nothing outside PostgreSQL, but
back up `deploy/.env` and the certificate too.

## Restore

A dump is an earlier state of the world, so before the workers start, know that:

- Jobs that ended after the dump are waiting or running again in it, and **will run again**. Due
  schedules submit their jobs again within the misfire grace window.
- **Keys revoked after the dump work again**, and keys created after it are unknown.

```bash
deploy/taskrail.sh restore taskrail-DATE.dump
deploy/taskrail.sh admin revoke-key NAME      # again, for each key that was revoked since
deploy/taskrail.sh start                      # reopens the ingress and starts workers and maintenance
```

The restore works on an existing installation and on a new one, and with dumps of earlier versions.
It loads the dump next to the present database and swaps them only when that succeeded. The previous
database is kept under the name that the command prints. The public ingress stays stopped after the
swap. Reapply revocations before reopening it. When you are satisfied:

```bash
dc exec -T db psql -U taskrail -d postgres -c "DROP DATABASE taskrail_before_DATE_PID"
```

Test this on another computer before you need it.

## Upgrade

Old and new versions do not run together: every service checks the schema revision when it starts.

1. Read the [release notes](../../CHANGELOG.md) of every version in between.
2. Update the checkout.
3. `deploy/taskrail.sh upgrade`. It backs up, builds the images, stops the services, migrates the
   schema and starts the new version. Jobs that take longer than 30 seconds to finish are stopped and
   run again. To avoid that, wait until no job is `RUNNING`.
4. Check `curl -s http://127.0.0.1:8000/health/ready` and run a job.

To go back, check out the old version and restore the backup. There is no upgrade without a pause: it
lasts from stopping the services until the new ones are healthy.

### To 0.2.0, which separates the database roles

- The first start creates the [database roles](access.md#database-roles) and hands the tables over to
  `taskrail_owner`. Nothing has to be done for it. Set the `TASKRAIL_DB_*_PASSWORD` variables if the
  services should have passwords of their own.
- Programs of yours that connect to PostgreSQL as `taskrail` keep working. Any other role of your own
  loses its access to the database, unless you grant it `CONNECT` and what it reads.
- Containers have memory limits now. Raise `TASKRAIL_WORKER_MEMORY` if your handlers need more than
  1 GB together.

#### Upgrade an existing local demo to 0.2.0

Use the approved 0.2.0 checkout and retain the prior source, image IDs and Compose settings for
rollback. Run the steps in the same shell and stop if a check fails. Preserve `deploy/.env`, the
PostgreSQL bootstrap password, the Compose project name and any override files. If you originally
used `docker compose -p`, export that same name as `COMPOSE_PROJECT_NAME` for `taskrail.sh`.
[Compose project names](https://docs.docker.com/compose/how-tos/project-name/).

1. From the repository root, confirm that Compose sees the intended demo, its existing database
   volume and PostgreSQL 17. Keep the existing API and dashboard port settings.

   ```bash
   dc() { (cd deploy && docker compose "$@"); }
   demo_volume() {
     docker inspect --format '{{range .Mounts}}{{if eq .Destination "/var/lib/postgresql/data"}}{{.Name}}{{end}}{{end}}' "$(dc ps -q db)"
   }
   docker compose version
   dc ps
   dc images
   original_volume=$(demo_volume)
   test -n "$original_volume"
   printf 'Database volume: %s\n' "$original_volume"
   dc exec -T db psql -U taskrail -d taskrail -Atc 'SHOW server_version'
   ```

2. Pause submitters and let running attempts finish. Stop the application services, then save
   the configuration and a checked database dump in a new private directory. Keep that directory
   outside the checkout. The archive listing checks the header and table of contents. A rehearsal on a
   separate volume verifies restoration. [PostgreSQL backup format](https://www.postgresql.org/docs/17/app-pgdump.html).

   ```bash
   test "$(dc exec -T db psql -U taskrail -d taskrail -Atc \
     "SELECT count(*) FROM jobs WHERE state = 'RUNNING'")" = 0
   dc stop api dashboard maintenance worker
   umask 077
   backup_dir=$(mktemp -d "$HOME/taskrail-v0.2.0-backup.XXXXXXXX")
   install -m 600 deploy/.env "$backup_dir/deploy.env"
   dc images > "$backup_dir/images.txt"
   dc exec -T db psql -U taskrail -d taskrail -Atc \
     'SELECT version_num FROM alembic_version' > "$backup_dir/schema-revision.txt"
   deploy/taskrail.sh backup "$backup_dir/taskrail.dump"
   (cd "$backup_dir" && sha256sum taskrail.dump > SHA256SUMS && sha256sum --check SHA256SUMS)
   printf 'Backup directory: %s\n' "$backup_dir"
   ```

3. Use `start` after the explicit backup to avoid a second dump. It builds 0.2.0, prepares roles
   and runs migrations. Verify the same volume and revision `0009` before resuming submitters.
   Substitute your configured API port if it differs from 8000.

   ```bash
   unset TASKRAIL_SKIP_BUILD
   deploy/taskrail.sh start
   test "$(demo_volume)" = "$original_volume"
   test "$(dc exec -T db psql -U taskrail -d taskrail -Atc \
     'SELECT version_num FROM alembic_version')" = 0009
   api_url=http://127.0.0.1:8000
   curl --fail --silent --show-error "$api_url/health/ready"
   deploy/taskrail.sh admin list-keys
   ```

4. Sign in at <http://127.0.0.1:8080> or your configured dashboard port. Use the existing
   administrator key if you have it. If you need a new administrator, create one with a unique
   name and store it in your password manager. The key is displayed only at creation.

   ```bash
   deploy/taskrail.sh admin create-key --name "upgrade-$(date -u +%Y%m%dT%H%M%SZ)" \
     --role administrator > "$backup_dir/bootstrap.key"
   ```

   Paste the key into the dashboard sign-in form. Submit `demo.echo` version 1 with
   `{"message":"v0.2.0 upgrade check"}` from Jobs and verify that it succeeds. Remove the
   temporary key file after storing the key safely, then resume submitters with their own keys.

If the upgrade fails, keep the backup and the existing volume. Rehearse recovery of that backup
with the prior version on a separate project and volume. Dropping the current volume or downgrading
an authenticated database is unnecessary for that recovery.

### To revision 0009, which introduces authentication

- **Every client needs a key.** Requests without one get 401. Create the first administrator as above,
  then keys for the programs. SDK clients read `TASKRAIL_API_KEY`; other clients send the header.
- Metrics, tracing and `/docs` are off unless you turn them on.
- Idempotency keys now belong to a credential. A client that repeats a request from before the
  upgrade creates a second job, so let clients finish their retries first.
- The migration adds two tables, two nullable columns and indexes on finished jobs, attempts and runs.
  Building the indexes blocks writes to those tables, which is why services must be stopped.
- `alembic downgrade 0008` is refused while credentials exist, because the earlier version would serve
  everybody.

## Delete old history

TaskRail deletes nothing by itself, apart from expired browser sessions. Watch the size:

```bash
dc exec -T db psql -U taskrail -d taskrail -c "SELECT relname, n_live_tup,
  pg_size_pretty(pg_total_relation_size(relid)) FROM pg_stat_user_tables
  ORDER BY pg_total_relation_size(relid) DESC"
```

Standalone jobs that ended long ago can be removed with SQL. Back up first. This removes up to 5000 at
a time; run it until it deletes no jobs:

```sql
BEGIN;
CREATE TEMPORARY TABLE old_jobs ON COMMIT DROP AS
  SELECT id FROM jobs AS job
  WHERE state IN ('SUCCEEDED', 'DEAD', 'CANCELLED')
    AND workflow_run_id IS NULL
    AND finished_at < now() - interval '90 days'
    AND NOT EXISTS (SELECT FROM jobs AS copy WHERE copy.original_job_id = job.id)
  ORDER BY finished_at LIMIT 5000;
DELETE FROM idempotency_keys WHERE resource_id IN (SELECT id FROM old_jobs);
DELETE FROM schedule_occurrences WHERE job_id IN (SELECT id FROM old_jobs);
DELETE FROM execution_events WHERE entity_type = 'job' AND entity_id IN (SELECT id FROM old_jobs);
DELETE FROM job_attempts WHERE job_id IN (SELECT id FROM old_jobs);
DELETE FROM jobs WHERE id IN (SELECT id FROM old_jobs);
COMMIT;
```

- With the job goes its idempotency key: the same request sent again creates a new job. Keep jobs for
  longer than any client repeats requests.
- A job that was redriven is removed after the jobs that refer to it.
- **Workflow runs and their jobs cannot be deleted.** The database protects the graph of a run, and
  there is no supported way around it yet. Plan disk space for them.
- Space is reused after autovacuum; the files do not shrink.

## Alerts

| Alert | Look at | Usual causes |
|---|---|---|
| `TaskRailServiceMissing`, `TaskRailProcessDown` | `dc ps`, `dc logs SERVICE` | Crash, wrong configuration, schema mismatch |
| `TaskRailTotalsMissing` | Maintenance logs, `dc ps db` | PostgreSQL or all maintenance processes are down. Backlog alerts are blind meanwhile |
| `TaskRailMaintenanceLoopFailing` | `taskrail_maintenance_failures_total`, maintenance logs | Database errors or lock waits. Recovery, schedules or workflows stand still |
| `TaskRailJobsWithoutWorker` | Dashboard overview, which names the tasks | No worker serves the queue, or has the task version |
| `TaskRailBacklogOld` | Grafana *Queues* and *Workers* | Too few slots, slow handlers, a dependency that times out |
| `TaskRailJobsDying` | Dashboard, *Dead letters* | A bug or an unavailable dependency. Fix it, then redrive |
| `TaskRailLeasesExpiring` | `dc ps`, worker logs, host memory | Workers killed, out of memory, or cut off from PostgreSQL. The jobs ran again |
| `TaskRailSchedulerBehind` | Maintenance logs | Maintenance is down or slow. Occurrences beyond the grace window are skipped |
| `TaskRailApiErrors` | API logs with `level` `ERROR`, by `request_id` | PostgreSQL unavailable, a defect |
| `TaskRailApiSlow` | Grafana *API*: routes, connections | Large lists, exhausted pool, slow disk |
| `TaskRailDatabasePoolExhausted` | Grafana *API* | More requests than connections. See the [budget](configuration.md#database-connections) |
| `TaskRailSubmissionsRefused` | As for a backlog | `TASKRAIL_MAX_WAITING_JOBS` reached. Add workers before raising it |
| `TaskRailAuthenticationFailures` | API logs: `sign-in refused`; the `reason` label | A client with an old key, or guessing, which the limits slow down. Block the address in the ingress or firewall |

## Troubleshooting

| Symptom | Cause and remedy |
|---|---|
| Every request gets 401 | No key is sent, or a wrong one. `taskrail whoami` shows what the server sees. The SDK reads `TASKRAIL_API_KEY`, then `TASKRAIL_API_KEY_FILE` |
| The SDK refuses to send the key | The address is not HTTPS and not this computer. Use HTTPS, or `--allow-insecure-http` on a trusted network |
| Signing in says `https_required` | The API sees plain HTTP. Behind a proxy, set `TASKRAIL_TRUSTED_PROXIES` and forward `X-Forwarded-Proto` |
| Signing in or changes say `cross_site_request` | The proxy changes `Host`, or does not forward the scheme, so that the browser's origin does not match |
| 421 or 400 for every request | The host name is missing from `DASHBOARD_HOSTS` (421) or `TASKRAIL_API_ALLOWED_HOSTS` (400) |
| 429 `rate_limited` for one client | It polls too fast. Use the SDK's `wait`, which slows down |
| A service stops with "schema revision is ..., expected ..." | Database and code are of different versions. Run the migration, or the matching version |
| `database-roles` fails after a password change | `POSTGRES_PASSWORD` applies to a new volume only. Change it in PostgreSQL with `ALTER ROLE taskrail PASSWORD ...` too. The other roles follow at the next start |
| `database-roles` says that strong passwords are required | The public stack refuses short and repeated passwords |
| The ingress restarts with `cannot load certificate key` | User 101 cannot read the file, see [Set it up](deployment.md#set-it-up) |
| Users behind one address get 429 together | They share the limits of the ingress. Raise `INGRESS_*` |
| Jobs stay in `READY` | No live worker serves the queue or version (dashboard overview), or the start time is later |
| Jobs of a dead worker stay in `RUNNING` | They wait for the lease to expire and for maintenance, by default up to 35 seconds. Check that maintenance runs |
| Grafana does not start | `GRAFANA_ADMIN_PASSWORD` is not set |
| Grafana shows "No data" | Nothing has happened yet, or Prometheus cannot reach the processes: see *Status → Targets* in Prometheus |
| The dashboard says it is polling | The event stream is not available: too many tabs, or a proxy that buffers responses |
