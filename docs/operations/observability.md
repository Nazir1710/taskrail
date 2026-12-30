# Observability

Four sources, all optional except the logs. None of them is needed for jobs to run: a collector or
Prometheus that is down does not delay or fail anything.

| Source | Answers |
|---|---|
| Dashboard, *Monitoring* page | Throughput, outcomes and latency of the last 1, 6 or 24 hours, read from the history in PostgreSQL |
| Prometheus metrics and Grafana | Trends, comparison of processes, alerts |
| Logs | What one process did, by job, run or request id |
| Traces | The path of one job from its submission through its attempts |

The dashboard's attempt duration is measured from claim to the stored completion timestamp
of successful or failed attempts. It includes timeouts and result persistence. Prometheus measures
observed handler processing time in the worker, including subprocess startup.

## Start Prometheus and Grafana

Set `GRAFANA_ADMIN_PASSWORD` and `COMPOSE_PROFILES=monitoring` in `deploy/.env`; Grafana refuses to
start without a password. Then run `deploy/taskrail.sh start`.

Grafana is at <http://127.0.0.1:3000> (user `admin`), Prometheus at <http://127.0.0.1:9090>. Prometheus
has no sign-in. Both listen on loopback; use an SSH tunnel to reach them from elsewhere.

Grafana comes with six dashboards in the folder *TaskRail*: Overview, Queues, Execution, Workers,
Workflows and API. They are files in
[`deploy/monitoring/grafana/dashboards`](../../deploy/monitoring/grafana/dashboards); changes made in
the browser cannot be saved over them. Grafana stores the password at its first start, so later
changes are made in Grafana.

To use your own Prometheus, set `TASKRAIL_METRICS_PORT` for each process and scrape **each process as
a target of its own**. One address that leads to several replicas mixes their counters.

## Reading the metrics

There are two kinds, and they are added up differently:

| | Counted by | Over replicas | After a restart |
|---|---|---|---|
| `taskrail_db_*`, except `taskrail_db_pool_*` | Maintenance, from PostgreSQL, for the whole deployment | Every replica reports the same total: use `max` | Correct at once |
| All others | One process, for what it did itself | Use `sum` | Start at 0, which `rate` and `increase` handle |

- **Missing is not zero.** While PostgreSQL cannot be read, `taskrail_db_*` disappear. Alert on their
  absence, as `TaskRailTotalsMissing` does.
- **Counters can be slightly low.** They are raised after the transaction commits. A process that dies
  between the two leaves an event uncounted. For exact numbers ask the API or the database.
- **The first event of a new label value is invisible to `rate` and `increase`**, because there is no
  earlier sample to compare with.
- Labels never hold ids, credentials or free text. Queues that no live worker serves are counted
  together as `(unserved)`, so that submitted queue names cannot create endless series.

### API

| Metric | Labels |
|---|---|
| `taskrail_http_request_duration_seconds` (histogram) | `method`, `route`, `status` |
| `taskrail_authentication_failures_total` | `reason`: `missing`, `api_key`, `session`, `sign_in` |
| `taskrail_requests_rejected_total` | `limit`: `requests`, `sign_in`, `authentication`, `waiting_jobs` |
| `taskrail_storage_errors_total` | `error_type` |
| `taskrail_jobs_submitted_total` | `task`, `source` |
| `taskrail_workflow_runs_submitted_total` | `source` |
| `taskrail_workflow_run_duration_seconds` (histogram; also in maintenance) | `state` |
| `taskrail_event_streams_open` | |
| `taskrail_db_pool_size`, `_in_use`, `_idle` | |

### Worker

| Metric | Labels |
|---|---|
| `taskrail_attempts_finished_total` | `task`, `outcome`, `job_state` (`READY` means that a retry follows) |
| `taskrail_attempt_execution_seconds` (histogram) | `task` |
| `taskrail_job_wait_seconds` (histogram), from due to claimed | `queue` |
| `taskrail_attempts_abandoned_total` | `reason` |
| `taskrail_worker_storage_failures_total` | `operation` |
| `taskrail_worker_slots`, `taskrail_worker_slots_in_use` | |

### Maintenance

| Metric | Labels |
|---|---|
| `taskrail_leases_recovered_total` | `job_state` |
| `taskrail_scheduled_jobs_created_total`, `taskrail_schedule_gaps_total`, `taskrail_schedules_ended_total` | |
| `taskrail_workflow_nodes_total` | `result` |
| `taskrail_workflow_reconcile_failures_total` | |
| `taskrail_maintenance_failures_total`, `taskrail_maintenance_last_success_timestamp_seconds` | `loop` |
| `taskrail_db_snapshot_timestamp_seconds` | |
| `taskrail_db_jobs`, `taskrail_db_workflow_runs`, `taskrail_db_workers` | `state` |
| `taskrail_db_queue_jobs` | `queue`, `status` |
| `taskrail_db_queue_workers`, `taskrail_db_queue_oldest_due_seconds` | `queue` |
| `taskrail_db_unclaimable_jobs`, `taskrail_db_worker_slots`, `taskrail_db_worker_slots_in_use` | |
| `taskrail_db_schedules_enabled`, `taskrail_db_schedule_next_due_timestamp_seconds` | |

All processes also report their own CPU time, memory and open files (`process_*`). A handler runs in a
child process, whose memory is not included.

## Alerts

[`alerts.yml`](../../deploy/monitoring/alerts.yml) has 14 example rules. They appear in Prometheus
under *Alerts*. **Nothing is sent to anybody** until you connect an Alertmanager. The thresholds are
starting points for a small deployment. What to do for each alert is in the
[runbooks](runbooks.md#alerts).

## Logs

Every process writes one JSON object per line to standard error, with `time`, `level`, `logger`,
`message`, `service` and the ids that apply (`job_id`, `worker_id`, `request_id`, `credential_id`).
API responses carry their request id in `X-Request-ID`; errors repeat it in the body. During a traced
operation a line also has `trace_id` and `span_id`.
API access logs use route templates and omit request URLs. The dashboard proxy disables its
access log. Proxy error logs can quote rejected HTTP requests, so keep credentials out of URLs.

Logs never contain payloads, results, keys, connection strings or the messages of exceptions, which
can quote payloads. An unexpected error is logged with its type and the stack's file names and lines.

```bash
docker compose --env-file deploy/.env -f deploy/compose.yaml logs --no-log-prefix worker | grep "$job_id"
```

The Compose stack keeps at most five files of 10 MB for each container.

## Traces

Set `TASKRAIL_OTLP_TRACES_ENDPOINT` to an OTLP/HTTP collector. To look at traces locally:

```bash
docker run --detach --name taskrail-jaeger --network taskrail_default \
  --publish 127.0.0.1:16686:16686 jaegertracing/jaeger:2.23.0
# in deploy/.env: TASKRAIL_OTLP_TRACES_ENDPOINT=http://taskrail-jaeger:4318/v1/traces
```

Recreate the services with `up --detach` and open <http://127.0.0.1:16686>.

Every API request starts a trace. The job or run that it creates stores the trace context, so the
attempts, the recovery of an expired lease and the steps of a workflow join the same trace, in other
processes and after restarts. A `traceparent` sent by a client is ignored. Jobs of a recurring
schedule start their own trace in the worker.

Spans hold names, ids, counts and states, not payloads or exception messages. When the collector is
unavailable, spans are dropped after a bounded queue fills, and a warning is logged at most once a
minute.
