import type { ReactNode } from 'react'
import { Link, useParams } from 'react-router'

import { useJob, useJobs } from '../../api/queries'
import type { Job } from '../../api/types'
import {
  Details,
  Identifier,
  JsonView,
  Mono,
  Notice,
  PageHeader,
  Panel,
  Time,
} from '../../components/display'
import { Resource } from '../../components/feedback'
import { DetailNavigation } from '../../components/navigation'
import { JobBadge } from '../../components/state-badge'
import { formatSeconds, shortId } from '../../lib/format'
import { Attempts, Events } from './history'
import { CancelJobButton, RedriveButton } from './job-actions'

const ACTIVE = ['BLOCKED', 'READY', 'RUNNING']

export function JobPage() {
  const { jobId = '' } = useParams()
  const job = useJob(jobId)
  // Keyed, so that no dialog or result carries over from another job.
  return (
    <>
      <DetailNavigation parent="/jobs" current="Job details" />
      <Resource query={job}>{(data) => <JobView key={data.id} job={data} />}</Resource>
    </>
  )
}

export function JobHistoryPage() {
  const { jobId = '' } = useParams()
  const job = useJob(jobId)
  return (
    <>
      <DetailNavigation parent={`/jobs/${jobId}`} current="History" />
      <Resource query={job}>
        {(data) => (
          <>
            <PageHeader title="Job history">
              <Identifier id={data.id} />
            </PageHeader>
            <div className="grid gap-4 xl:grid-cols-2">
              <JobHistory jobId={data.id} />
            </div>
          </>
        )}
      </Resource>
    </>
  )
}

function JobHistory({ jobId, link }: { jobId: string; link?: boolean }) {
  return (
    <>
      <Panel
        title="Attempts"
        actions={
          link && (
            <Link className="link" to={`/jobs/${jobId}/history`}>
              Open full history
            </Link>
          )
        }
      >
        <Attempts jobId={jobId} />
      </Panel>
      <Panel title="Events">
        <Events jobId={jobId} />
      </Panel>
    </>
  )
}

function JobView({ job }: { job: Job }) {
  const redrives = useJobs({ original_job_id: job.id, limit: 20 })
  const workflowNode = job.workflow_run_id !== null
  return (
    <>
      <PageHeader
        title={
          <>
            Job <Mono className="text-lg">{shortId(job.id)}</Mono>
          </>
        }
        actions={
          <>
            {ACTIVE.includes(job.state) && !job.cancel_requested_at && (
              <CancelJobButton job={job} />
            )}
            {job.state === 'DEAD' && !workflowNode && <RedriveButton jobId={job.id} />}
          </>
        }
      >
        <span className="flex flex-wrap items-center gap-x-3">
          <JobBadge job={job} />
          <Mono>
            {job.task_name} v{job.task_version}
          </Mono>
        </span>
      </PageHeader>

      {job.cancel_requested_at && job.state === 'RUNNING' && (
        <Notice tone="warn" className="mb-4">
          Cancellation was requested. The job stays running until its worker stops the handler, or
          its lease expires.
        </Notice>
      )}
      {job.state === 'DEAD' && workflowNode && (
        <Notice className="mb-4">
          A node of a workflow run cannot be redriven on its own.{' '}
          <Link className="link" to={`/workflows/runs/${job.workflow_run_id}`}>
            Open the run
          </Link>{' '}
          to run the whole workflow again.
        </Notice>
      )}

      <div className="grid gap-4 xl:grid-cols-2">
        <div className="flex min-w-0 flex-col gap-4">
          <Panel title="Job">
            <Details items={jobDetails(job, redrives.data?.items ?? [])} />
          </Panel>
          <Panel title="Result">
            {job.state === 'SUCCEEDED' ? (
              <JsonView value={job.result} label="Result of the job" />
            ) : (
              <p className="text-muted">A job has a result only after it succeeded.</p>
            )}
            <p className="mt-2 text-xs text-muted">
              The input of a job is never returned by the API.
            </p>
          </Panel>
        </div>
        <div className="flex min-w-0 flex-col gap-4">
          <JobHistory jobId={job.id} link />
        </div>
      </div>
    </>
  )
}

function jobDetails(job: Job, redrives: readonly { id: string }[]) {
  const jobLink = (id: string) => (
    <Link key={id} className="link" to={`/jobs/${id}`}>
      <Mono>{shortId(id)}</Mono>
    </Link>
  )
  const items: [string, ReactNode][] = [
    ['ID', <Identifier id={job.id} full />],
    ['Queue', <Mono>{job.queue}</Mono>],
    ['Priority', job.priority],
    ['Attempts', `${job.attempt_count} of ${job.max_attempts}`],
    ['Timeout', formatSeconds(job.timeout_seconds)],
    [
      'Retry delay',
      `${formatSeconds(job.retry_initial_delay_seconds)}, at most ${formatSeconds(job.retry_max_delay_seconds)}`,
    ],
    ['Created', <Time value={job.created_at} />],
    ['Available', <Time value={job.available_at} />],
    ['Updated', <Time value={job.updated_at} />],
    ['Finished', <Time value={job.finished_at} />],
  ]
  if (job.cancel_requested_at) {
    items.push(['Cancel requested', <Time value={job.cancel_requested_at} />])
  }
  if (job.error_code) items.push(['Error code', <Mono>{job.error_code}</Mono>])
  if (job.workflow_run_id) {
    items.push([
      'Workflow node',
      <Link className="link" to={`/workflows/runs/${job.workflow_run_id}?node=${job.node_id}`}>
        <Mono>{job.node_id}</Mono> in run {shortId(job.workflow_run_id)}
      </Link>,
    ])
  }
  if (job.original_job_id) items.push(['Redriven from', jobLink(job.original_job_id)])
  if (redrives.length) {
    items.push([
      'Redriven as',
      <span className="flex flex-wrap gap-2">{redrives.map((other) => jobLink(other.id))}</span>,
    ])
  }
  return items
}
