/** Responses in the shapes of the API. The compiler checks them against its OpenAPI types. */
import type * as T from '../api/types'

export const id = (digit: number | string) =>
  `${digit}`.repeat(8).slice(0, 8) + '-0000-4000-8000-000000000000'

const CREATED = '2026-03-01T10:00:00Z'

const policy = {
  priority: 0,
  max_attempts: 5,
  timeout_seconds: 60,
  retry_initial_delay_seconds: 1,
  retry_max_delay_seconds: 300,
}

/** The fields that a job, a dead letter and a node of a run share. */
const record = {
  id: id(1),
  state: 'SUCCEEDED' as T.JobState,
  task_name: 'demo.sum',
  task_version: 2,
  queue: 'default',
  ...policy,
  attempt_count: 1,
  available_at: CREATED,
  created_at: CREATED,
  updated_at: CREATED,
  finished_at: CREATED,
  cancel_requested_at: null,
  error_code: null,
  original_job_id: null,
  workflow_run_id: null,
  node_id: null,
  latest_attempt: null,
} satisfies Omit<T.Job, 'result'>

export const job = (changes: Partial<T.Job> = {}): T.Job => ({
  ...record,
  result: { total: 6 },
  ...changes,
})

export const attempt = (changes: Partial<T.Attempt> = {}): T.Attempt => ({
  attempt_no: 1,
  worker_id: id(9),
  claimed_at: CREATED,
  finished_at: CREATED,
  outcome: 'SUCCEEDED',
  error_code: null,
  error_detail: null,
  ...changes,
})

export const event = (changes: Partial<T.JobEvent> = {}): T.JobEvent => ({
  sequence: 1,
  event_type: 'job.submitted',
  occurred_at: CREATED,
  metadata: { queue: 'default' },
  ...changes,
})

export const task = (changes: Partial<T.Task> = {}): T.Task => ({
  name: 'demo.sum',
  version: 2,
  description: 'Adds numbers.',
  input_schema: {
    type: 'object',
    additionalProperties: false,
    required: ['values'],
    properties: { values: { type: 'array', items: { type: 'integer' } } },
  },
  ...changes,
})

export const worker = (changes: Partial<T.Worker> = {}): T.Worker => ({
  id: id(9),
  label: 'worker-a',
  state: 'ALIVE',
  slots: 4,
  active_jobs: 1,
  queues: ['default'],
  tasks: [{ name: 'demo.sum', version: 2 }],
  started_at: CREATED,
  last_heartbeat_at: CREATED,
  shutdown_at: null,
  ...changes,
})

export const schedule = (changes: Partial<T.Schedule> = {}): T.Schedule => ({
  id: id(5),
  task_name: 'demo.sum',
  task_version: 2,
  queue: 'default',
  ...policy,
  cron_expression: '0 * * * *',
  misfire_grace_seconds: 300,
  enabled: true,
  next_due_at: '2026-03-01T11:00:00Z',
  created_at: CREATED,
  updated_at: CREATED,
  ...changes,
})

export const node = (name: string, changes: Partial<T.RunNode> = {}): T.RunNode => ({
  ...record,
  id: id(name.charCodeAt(0) % 10),
  node_id: name,
  workflow_run_id: id(7),
  depends_on: [],
  ...changes,
})

export const run = (changes: Partial<T.Run> = {}): T.Run => ({
  id: id(7),
  definition_id: id(8),
  workflow_name: 'demo.pipeline',
  workflow_version: 1,
  state: 'RUNNING',
  node_counts: { SUCCEEDED: 1, RUNNING: 1, BLOCKED: 1 },
  original_run_id: null,
  cancel_requested_at: null,
  created_at: CREATED,
  updated_at: CREATED,
  finished_at: null,
  nodes: [
    node('load', { id: id(2) }),
    node('sum', { id: id(3), state: 'RUNNING', depends_on: ['load'], finished_at: null }),
    node('report', { id: id(4), state: 'BLOCKED', depends_on: ['sum'], finished_at: null }),
  ],
  ...changes,
})

export const definition = (): T.Definition => ({
  id: id(8),
  name: 'demo.pipeline',
  version: 1,
  node_count: 3,
  created_at: CREATED,
  nodes: run().nodes.map((item) => ({
    ...policy,
    id: item.node_id!,
    task_name: item.task_name,
    task_version: item.task_version,
    queue: item.queue,
    depends_on: item.depends_on,
    references: [],
  })),
})

export const overview = (changes: Partial<T.Overview> = {}): T.Overview => ({
  generated_at: CREATED,
  jobs: {
    BLOCKED: 0,
    READY: 3,
    RUNNING: 1,
    SUCCEEDED: 12,
    DEAD: 2,
    SKIPPED: 0,
    CANCELLED: 0,
  },
  workflow_runs: { RUNNING: 1, SUCCEEDED: 0, FAILED: 0, CANCELLED: 0 },
  queues: [],
  unserved: [],
  workers: { alive: 2, lost: 1, stopped: 0, slots: 8, active_jobs: 1 },
  schedules: { enabled: 1, disabled: 0, next_due_at: null },
  ...changes,
})

const PERMISSIONS: Record<T.Role, T.Permission[]> = {
  viewer: ['read'],
  submitter: ['read', 'jobs:submit', 'workflows:start'],
  operator: [
    'read',
    'jobs:submit',
    'jobs:cancel',
    'jobs:redrive',
    'workflows:publish',
    'workflows:start',
    'workflows:cancel',
    'workflows:rerun',
    'schedules:manage',
  ],
  administrator: [],
}
PERMISSIONS.administrator = [...PERMISSIONS.operator, 'credentials:manage']

export const principal = (role: T.Role = 'administrator'): T.Principal => ({
  credential_id: id('a'),
  name: `the ${role}`,
  role,
  permissions: PERMISSIONS[role],
  expires_at: null,
})

export const credential = (changes: Partial<T.Credential> = {}): T.Credential => ({
  id: id('b'),
  name: 'ci',
  role: 'submitter',
  key_hint: 'trk_12345678',
  created_at: CREATED,
  expires_at: null,
  rotated_at: null,
  previous_key_valid_until: null,
  last_used_at: null,
  revoked_at: null,
  ...changes,
})

const nothing: T.LatencySummary = { samples: 0, p50: null, p95: null }

/** A quiet deployment: nothing ended in the period. */
export const statistics = (changes: Partial<T.Statistics> = {}): T.Statistics => ({
  since: CREATED,
  until: '2026-03-01T11:00:00Z',
  bucket_seconds: 120,
  buckets: [{ start: CREATED, succeeded: 0, dead: 0, cancelled: 0 }],
  attempts: { SUCCEEDED: 0, FAILED: 0, EXPIRED: 0, CANCELLED: 0 },
  execution: nothing,
  waiting: nothing,
  workflow_runs: { SUCCEEDED: 0, FAILED: 0, CANCELLED: 0 },
  workflow_duration: nothing,
  ...changes,
})

export const page = <I>(items: I[], next_cursor: string | null = null) => ({ items, next_cursor })
export const sequence = <I>(items: I[]) => ({ items, next_after: null })
