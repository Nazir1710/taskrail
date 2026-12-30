# Deployment

TaskRail runs as a Docker Compose stack on one computer. There are three configurations, which build
on each other:

| | Files | Reachable from |
|---|---|---|
| [Local](#local-stack) | `compose.yaml` | This computer, over plain HTTP |
| [With monitoring](observability.md) | The same, with the `monitoring` profile | This computer |
| [Public](#public-stack) | `compose.yaml` and `compose.public.yaml` | Other computers, over HTTPS |

Read the [threat model](access.md#threat-model) before others use it. TaskRail has one PostgreSQL
server and no failover: while the database is down, no job is accepted, started or completed.
[Benchmarks](../benchmarks.md) show what one computer carries. Nobody has reported running it in
production.

## Requirements

- Linux with Docker Engine 25 or newer and Docker Compose 2.24.4 or newer
- 2 GB of free memory, plus what your handlers need; 1 GB more for monitoring
- Disk space for the database. [History](runbooks.md#delete-old-history) is never removed on its own;
  300,000 finished jobs with small inputs take about 400 MB

Check `docker compose version` before starting. Use the Docker CLI plugin with the space in the
command. The legacy `docker-compose` 1.29.2 executable fails on current Python because it imports
the removed `pipes` module. If the plugin is missing or older than 2.24.4, install a supported
[Compose plugin](https://docs.docker.com/compose/install/linux/) for your user.

## Commands

[`deploy/taskrail.sh`](../../deploy/taskrail.sh) runs the stack with the settings in `deploy/.env`:

```bash
cp deploy/.env.example deploy/.env       # then choose passwords in it
deploy/taskrail.sh start                 # build, prepare the database, start, wait until healthy
deploy/taskrail.sh admin create-key --name me --role administrator
deploy/taskrail.sh status
deploy/taskrail.sh backup                # writes taskrail-DATE.dump
deploy/taskrail.sh restore FILE
deploy/taskrail.sh upgrade               # after updating the checkout; backs up first
deploy/taskrail.sh stop                  # the data stays
```

It only calls `docker compose`, so the usual commands work too, in the `deploy` directory. Read
[Restore](runbooks.md#restore) and [Upgrade](runbooks.md#upgrade) before you need them.

## Local stack

Every published port is bound to `127.0.0.1`: the dashboard on 8080, the API on 8000 and PostgreSQL
on 55432. Without passwords of their own, the [database roles](access.md#database-roles) share
`POSTGRES_PASSWORD`.

## Public stack

`compose.public.yaml` adds an nginx **ingress**, the only service with a public port. The API, the
dashboard and PostgreSQL then publish no port at all and sit on networks without a route out, so
nobody can go around the ingress.

```text
             :443 HTTPS        ingress-api (internal)       database (internal)
  clients ───────────► ingress ───────────────────► API ───────────────► PostgreSQL
             :80 redirect  │                                              ▲      ▲
                           └──► dashboard (static files)          workers ┘      └ maintenance
                              ingress-dashboard (internal)
```

### Set it up

1. Point a host name at the computer and obtain a certificate for it, for example with
   [Certbot](https://certbot.eff.org/).
2. Set in `deploy/.env`. Each password needs at least 24 characters and has to be different;
   `openssl rand -hex 24` makes a good one:

   ```bash
   COMPOSE_FILE=compose.yaml:compose.public.yaml
   TASKRAIL_PUBLIC_HOST=taskrail.example.com
   TASKRAIL_PUBLIC_ADDRESS=0.0.0.0          # without it, only this computer can connect
   TASKRAIL_TLS_CERTIFICATE=/etc/taskrail/tls/fullchain.pem
   TASKRAIL_TLS_KEY=/etc/taskrail/tls/privkey.pem
   POSTGRES_PASSWORD=...
   TASKRAIL_DB_OWNER_PASSWORD=...
   TASKRAIL_DB_API_PASSWORD=...
   TASKRAIL_DB_WORKER_PASSWORD=...
   TASKRAIL_DB_MAINTENANCE_PASSWORD=...
   ```

3. Let the ingress read the key. It runs as user 101, not as root:

   ```bash
   install -d -m 750 -o root -g 101 /etc/taskrail/tls
   install -m 640 -o root -g 101 fullchain.pem privkey.pem /etc/taskrail/tls/
   ```

4. `deploy/taskrail.sh start`, then create an administrator key.
5. Check the running stack from outside its containers:

   ```bash
   TASKRAIL_API_KEY=trk_... python3 deploy/verify_public.py taskrail.example.com --project taskrail
   ```

   It tries what an attacker would: plain HTTP, old TLS versions, foreign host names, forged client
   addresses, floods and guessed keys, and what each database role may do. It fills the limits for
   the address that it runs from, for about a minute.

To renew the certificate, install the new files as in step 3 and run
`docker compose exec ingress nginx -s reload` in `deploy`. If the files were replaced instead of
rewritten, restart the ingress. An ACME client can answer HTTP challenges by writing to
`TASKRAIL_ACME_DIRECTORY`, which the ingress serves under `/.well-known/acme-challenge/`.

### What the ingress does

- Redirects pages from HTTP to HTTPS, and refuses API calls over HTTP with 403, because a client
  that sent its key in clear must notice.
- Accepts TLS 1.2 and 1.3 only, and only the configured host name. HSTS is on for one year.
- **Replaces** `X-Forwarded-For` and `X-Forwarded-Proto`. The API believes these headers only from
  the network that it shares with the ingress, `TASKRAIL_INGRESS_SUBNET`.
- Closes connections that send or read too slowly, and limits the size of requests.
- Does not serve `/docs`, `/openapi.json` or any metrics.
- Records upstream status and timing in the structured access log. Request URLs and headers are
  omitted, including during upstream outages.

### Limits for strangers

| Limit | Default | Counted |
|---|---|---|
| Requests of one address (`INGRESS_REQUESTS_PER_SECOND`, `INGRESS_REQUEST_BURST`) | 200/s, burst 400 | In the ingress, for all API replicas together |
| Requests without a credential (`INGRESS_ANONYMOUS_PER_SECOND`, `INGRESS_ANONYMOUS_BURST`) | 20/s, burst 100 | The same |
| Sign-in attempts of one address (`INGRESS_SIGN_IN_PER_MINUTE`, `INGRESS_SIGN_IN_BURST`) | 20/min, burst 20 | The same |
| Connections (`INGRESS_CONNECTIONS_PER_ADDRESS`, `INGRESS_CONNECTIONS`) | 100, 1000 in total | The same |
| Wrong keys and sessions of one address, and lookups for unknown keys from everywhere | 60/min; 50/s | In each API process, see [Limits](configuration.md#limits) |

Each zone of the ingress holds about 160,000 IPv4 addresses in 10 MB, so many forged addresses cannot
exhaust memory. The API counts IPv6 clients by /64 network. A key that worked within the last ten
minutes is exempt from the limits for wrong keys, so guessing from the same address does not lock out
a client at work. Users behind one shared address share the ingress limits; raise them if needed.

**This does not stop a distributed or volumetric attack.** Many addresses together can still fill
the 1000 connections or the network link. That needs a provider or a CDN in front. Such a proxy hides
the clients' addresses from the ingress, which would then limit everybody together: configure nginx's
`real_ip` module for exactly the provider's addresses.

### Hosting a demonstration that others can use

A public instance needs a computer that is always on, a domain, a certificate and somebody who applies
updates. Anybody with a `submitter` key can fill the queue and the disk. Give visitors at most a
`viewer` key, remember that a viewer reads **all** job inputs and results, use a database without real
data, and restore it regularly. There is no anonymous access, and no read-only mode for the whole
service.

### Your own proxy

If the computer already has a proxy with TLS, keep the local stack and forward to the dashboard's
port, whose nginx passes `/api` on. Then you provide the limits for strangers yourself. The proxy must
set `Host` to the public name, *replace* `X-Forwarded-For` with the client's address, set
`X-Forwarded-Proto: https` and not buffer responses. In `deploy/.env`:

```bash
DASHBOARD_HOSTS=taskrail.example.com localhost 127.0.0.1
TASKRAIL_API_ALLOWED_HOSTS=["taskrail.example.com","127.0.0.1","localhost"]
# docker network inspect taskrail_default --format '{{(index .IPAM.Config 0).Subnet}}'
TASKRAIL_TRUSTED_PROXIES=["172.20.0.0/16"]
```

Without `TASKRAIL_TRUSTED_PROXIES`, signing in fails with `https_required`, because the API cannot know
that the connection was encrypted.

## Before others depend on it

1. Create one key for each person and program, with the [smallest role](access.md#permissions) that
   does.
2. Schedule [backups](runbooks.md#back-up), store them on another computer and try restoring one.
3. Start [monitoring](observability.md) and connect the alerts to something that reaches you.
4. Check the [connection budget](configuration.md#database-connections) and the disk space.
5. Leave `TASKRAIL_API_DOCS` off.

## Scaling

```bash
cd deploy && docker compose up --detach --wait --scale worker=3 --scale maintenance=2
```

Workers and maintenance processes can run in any number; they coordinate through PostgreSQL. Two
maintenance processes keep recovery and schedules going when one dies. The API keeps no state either.
Behind the ingress it can be scaled too (`--scale api=2`); the ingress finds new replicas within
seconds. In the local stack it publishes a fixed port, so there can be only one. Limits and event
streams of the API are counted in each process.

## What the containers may do

The images run as unprivileged users. The API, worker, maintenance, dashboard and ingress containers
have a read-only root file system, no Linux capabilities and cannot gain privileges. A handler that
writes files has `/tmp`, which is in memory. Memory and the number of processes are
[bounded](configuration.md#compose-stack). Restart policies bring all services back after a crash or a
reboot, unless you stopped them.

Images are referenced by version tag, not by digest. Pin digests if your process requires it.

## Health

| Check | Says | Use for |
|---|---|---|
| `GET /health/live` | The API process answers | Restarting it |
| `GET /health/ready` | It also reaches PostgreSQL, and the schema is the right one | Sending it requests |
| `GET /healthz` on the metrics port | The main loop of a worker or maintenance process is moving | Restarting it |

`/healthz` stays healthy while PostgreSQL is away, because restarting the process would not help.
Docker Compose only marks a container as unhealthy; it does not restart it.

## Stopping

On `SIGTERM` the API ends event streams and finishes open requests for up to 15 seconds. A worker
stops claiming and lets jobs finish for `TASKRAIL_WORKER_SHUTDOWN_GRACE_SECONDS` (30); what is left is
killed and runs again after its lease expires. Give workers more time than that before the container
runtime kills them; Compose allows 60 seconds.
