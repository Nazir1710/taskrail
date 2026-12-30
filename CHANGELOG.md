# Changelog

All notable changes. Versions follow [Semantic Versioning](https://semver.org/); before 1.0.0 a minor
version can change interfaces. Upgrade steps are in the
[runbook](docs/operations/runbooks.md#upgrade).

## 0.2.0 (2026-12-30)

First alpha release.

### Job queue

- Durable submission over HTTP with idempotency keys; queues, priorities and delayed start
- Claims with `FOR UPDATE SKIP LOCKED`, renewable leases and fencing by lease epoch
- Execution timeouts, retries with exponential backoff and full jitter, cancellation, dead letters and
  redrive
- Recovery of jobs whose worker died, by any number of maintenance processes
- Recurring schedules in UTC with a grace period for missed runs

### Workflows

- Immutable, versioned graphs that are validated before they are published
- Parallel branches, joins, node inputs from the run input and from outputs of other nodes
- Cancellation and rerun of whole runs

### Clients

- Web dashboard with live job, workflow, schedule, worker and monitoring views
- Typed Python SDK and the `taskrail` command
- Example tasks and programs for notifications, ETL, parallel processing and scheduled maintenance

### Security

- API keys with four roles, rotation, expiry and revocation; browser sessions without stored keys
- Limits for each credential, for sign-in attempts, for wrong keys and for waiting jobs
- A PostgreSQL role with least privileges for each service
- `compose.public.yaml`: a hardened HTTPS ingress in front of services that publish no port

### Operation

- Prometheus metrics, six Grafana dashboards, tested alert rules and OpenTelemetry traces
- `deploy/taskrail.sh` for start, stop, backup, restore and upgrade
- Reproducible [benchmarks](docs/benchmarks.md) and reliability experiments

### Known limitations

- One PostgreSQL server with no failover. Submissions and execution pause while it is unavailable.
- Eligible jobs use at-least-once delivery within their attempt limit. Handlers should be idempotent
  because an attempt can repeat after worker loss.
- Workflows are fixed graphs and reruns restart the whole graph. Schedules use UTC with a minimum
  interval of one minute.
- Access roles apply across the deployment. There is no tenant isolation or single sign-on.
- Workers run registered Python handlers as trusted code. See the [complete limitations](README.md#limitations).

### Upgrading from a development version

Read [To 0.2.0](docs/operations/runbooks.md#to-020-which-separates-the-database-roles) and, from a
database without credentials,
[To revision 0009](docs/operations/runbooks.md#to-revision-0009-which-introduces-authentication).
