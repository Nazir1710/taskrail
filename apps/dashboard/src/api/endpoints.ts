/** One function for each API operation the dashboard uses. */
import { request, type Query } from './client'
import type * as T from './types'

const page = ['items'] as const
const job = ['id', 'state', 'task_name'] as const
const run = ['id', 'state', 'nodes'] as const
const principal = ['credential_id', 'role', 'permissions'] as const
const issued = ['id', 'api_key'] as const
const segment = encodeURIComponent

export const ready = (signal?: AbortSignal) =>
  request<{ status: string }>('/health/ready', ['status'], { signal })

export const getSession = (signal?: AbortSignal) =>
  request<T.Principal>('/api/v1/session', principal, { signal })

/** The browser keeps the answer's cookie, which scripts cannot read. The key is not kept. */
export const signIn = (apiKey: string) =>
  request<T.Principal>('/api/v1/session', principal, {
    method: 'POST',
    body: { api_key: apiKey },
  })
export const signOut = () => request<void>('/api/v1/session', [], { method: 'DELETE' })

export const getOverview = (signal?: AbortSignal) =>
  request<T.Overview>('/api/v1/overview', ['jobs', 'queues', 'workers'], { signal })

export type StatisticsWindow = '1h' | '6h' | '24h'
export const getStatistics = (window: StatisticsWindow, signal?: AbortSignal) =>
  request<T.Statistics>(
    '/api/v1/statistics',
    ['buckets', 'attempts', 'execution', 'waiting', 'workflow_runs', 'workflow_duration'],
    { query: { window }, signal },
  )

export const listTasks = (signal?: AbortSignal) =>
  request<{ items: T.Task[] }>('/api/v1/tasks', page, { signal })

export const listJobs = (query: Query, signal?: AbortSignal) =>
  request<T.Page<T.JobSummary>>('/api/v1/jobs', page, { query, signal })

export const getJob = (id: string, signal?: AbortSignal) =>
  request<T.Job>(`/api/v1/jobs/${segment(id)}`, job, { signal })

export const listAttempts = (id: string, after: number, signal?: AbortSignal) =>
  request<T.SequencePage<T.Attempt>>(`/api/v1/jobs/${segment(id)}/attempts`, page, {
    query: { after },
    signal,
  })

export const listJobEvents = (id: string, after: number, signal?: AbortSignal) =>
  request<T.SequencePage<T.JobEvent>>(`/api/v1/jobs/${segment(id)}/events`, page, {
    query: { after },
    signal,
  })

export const submitJob = (body: T.SubmitJob, idempotencyKey: string) =>
  request<T.Job>('/api/v1/jobs', job, { method: 'POST', body, idempotencyKey })

export const cancelJob = (id: string) =>
  request<T.Job>(`/api/v1/jobs/${segment(id)}/cancel`, job, { method: 'POST' })

export const redriveJob = (id: string, idempotencyKey: string) =>
  request<T.Job>(`/api/v1/jobs/${segment(id)}/redrive`, job, { method: 'POST', idempotencyKey })

export const listDeadLetters = (query: Query, signal?: AbortSignal) =>
  request<T.Page<T.DeadLetter>>('/api/v1/dead-letters', page, { query, signal })

export const listWorkers = (query: Query, signal?: AbortSignal) =>
  request<T.Page<T.Worker>>('/api/v1/workers', page, { query, signal })

export const listSchedules = (query: Query, signal?: AbortSignal) =>
  request<T.Page<T.Schedule>>('/api/v1/schedules', page, { query, signal })

export const getSchedule = (id: string, signal?: AbortSignal) =>
  request<T.Schedule>(`/api/v1/schedules/${segment(id)}`, ['id', 'cron_expression'], { signal })

export const createSchedule = (body: T.CreateSchedule, idempotencyKey: string) =>
  request<T.Schedule>('/api/v1/schedules', ['id'], { method: 'POST', body, idempotencyKey })

export const updateSchedule = (id: string, body: T.UpdateSchedule) =>
  request<T.Schedule>(`/api/v1/schedules/${segment(id)}`, ['id'], { method: 'PATCH', body })

export const listOccurrences = (id: string, query: Query, signal?: AbortSignal) =>
  request<T.Page<T.Occurrence>>(`/api/v1/schedules/${segment(id)}/occurrences`, page, {
    query,
    signal,
  })

export const listDefinitions = (query: Query, signal?: AbortSignal) =>
  request<T.Page<T.DefinitionSummary>>('/api/v1/workflow-definitions', page, { query, signal })

export const getDefinition = (id: string, signal?: AbortSignal) =>
  request<T.Definition>(`/api/v1/workflow-definitions/${segment(id)}`, ['id', 'nodes'], { signal })

export const publishDefinition = (body: T.PublishWorkflow) =>
  request<T.Definition>('/api/v1/workflow-definitions', ['id', 'nodes'], {
    method: 'POST',
    body,
  })

export const listRuns = (query: Query, signal?: AbortSignal) =>
  request<T.Page<T.RunSummary>>('/api/v1/workflow-runs', page, { query, signal })

export const getRun = (id: string, signal?: AbortSignal) =>
  request<T.Run>(`/api/v1/workflow-runs/${segment(id)}`, run, { signal })

export const submitRun = (body: T.SubmitRun, idempotencyKey: string) =>
  request<T.Run>('/api/v1/workflow-runs', run, { method: 'POST', body, idempotencyKey })

export const cancelRun = (id: string) =>
  request<T.Run>(`/api/v1/workflow-runs/${segment(id)}/cancel`, run, { method: 'POST' })

export const rerunRun = (id: string, idempotencyKey: string) =>
  request<T.Run>(`/api/v1/workflow-runs/${segment(id)}/rerun`, run, {
    method: 'POST',
    idempotencyKey,
  })

export const listRunEvents = (id: string, cursor: string | null, signal?: AbortSignal) =>
  request<T.Page<T.RunEvent>>(`/api/v1/workflow-runs/${segment(id)}/events`, page, {
    query: { cursor, limit: 100 },
    signal,
  })

export const listCredentials = (query: Query, signal?: AbortSignal) =>
  request<T.Page<T.Credential>>('/api/v1/credentials', page, { query, signal })
export const createCredential = (body: T.CreateCredential) =>
  request<T.IssuedCredential>('/api/v1/credentials', issued, { method: 'POST', body })
export const rotateCredential = (id: string, graceSeconds: number) =>
  request<T.IssuedCredential>(`/api/v1/credentials/${segment(id)}/rotate`, issued, {
    method: 'POST',
    body: { grace_seconds: graceSeconds },
  })
export const revokeCredential = (id: string) =>
  request<T.Credential>(`/api/v1/credentials/${segment(id)}/revoke`, ['id'], { method: 'POST' })
