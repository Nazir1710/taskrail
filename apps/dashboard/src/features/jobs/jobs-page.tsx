import { Plus, Search } from 'lucide-react'
import { useState, type FormEvent } from 'react'
import { Link, useNavigate } from 'react-router'

import { useJobs, useTasks } from '../../api/queries'
import { DataTable, Empty, Mono, PageHeader, Panel, Time } from '../../components/display'
import { Resource } from '../../components/feedback'
import { ClearFilters, Pagination, useListParams } from '../../components/list-controls'
import { JOB_STATES, JobBadge, stateStatus } from '../../components/state-badge'
import { Button, SelectField, TextField } from '../../components/ui'
import { shortId, UUID_PATTERN } from '../../lib/format'
import { QUEUE_PATTERN } from '../../lib/input'
import { useCan } from '../../session/context'
import { SubmitJobDialog } from './submit-job-dialog'

const PAGE_SIZE = 25

export function JobsPage() {
  const can = useCan()
  const list = useListParams()
  const navigate = useNavigate()
  const tasks = useTasks()
  const [submitting, setSubmitting] = useState(false)
  const [reset, setReset] = useState(0)
  const filters = {
    state: list.get('state'),
    task_name: list.get('task_name'),
    queue: list.get('queue'),
    original_job_id: list.get('original_job_id'),
  }
  const jobs = useJobs({ ...filters, limit: PAGE_SIZE, cursor: list.cursor })
  const names = [...new Set(tasks.data?.items.map((task) => task.name))]
  const filtered = Object.values(filters).some(Boolean)

  return (
    <>
      <PageHeader
        title="Jobs"
        actions={
          can('jobs:submit') && (
            <Button variant="primary" onClick={() => setSubmitting(true)}>
              <Plus size={15} aria-hidden /> Submit job
            </Button>
          )
        }
      >
        Newest first. Includes the nodes of workflow runs.
      </PageHeader>
      <Panel title="Filters" className="mb-4">
        <div className="grid items-start gap-3 sm:grid-cols-2 lg:grid-cols-4">
          <SelectField
            label="State"
            hint="Ready includes queued, scheduled and retry-wait jobs."
            value={filters.state}
            onChange={(event) => list.set({ state: event.target.value })}
          >
            <option value="">Any state</option>
            {JOB_STATES.map((state) => (
              <option key={state} value={state}>
                {state === 'READY' ? 'Ready (all waiting jobs)' : stateStatus(state).label}
              </option>
            ))}
          </SelectField>
          <SelectField
            label="Task"
            value={filters.task_name}
            onChange={(event) => list.set({ task_name: event.target.value })}
          >
            <option value="">Any task</option>
            {names.map((name) => (
              <option key={name} value={name}>
                {name}
              </option>
            ))}
          </SelectField>
          <ApplyField
            key={`queue:${filters.queue}:${reset}`}
            label="Queue"
            button="Filter by queue"
            initial={filters.queue}
            valid={(value) => value === '' || QUEUE_PATTERN.test(value)}
            problem="That is not a queue name."
            onApply={(queue) => list.set({ queue })}
          />
          <ApplyField
            key={`lookup:${reset}`}
            label="Job ID"
            button="Open job"
            initial=""
            valid={(value) => UUID_PATTERN.test(value)}
            problem="Enter a complete job ID."
            onApply={(id) => void navigate(`/jobs/${id.toLowerCase()}`)}
          />
        </div>
        <div className="mt-3 flex flex-wrap items-center gap-2">
          {filters.original_job_id && (
            <span>
              Jobs redriven from <Mono>{shortId(filters.original_job_id)}</Mono>.
            </span>
          )}
          <ClearFilters
            onClear={() => {
              setReset(reset + 1)
              list.set({ state: '', task_name: '', queue: '', original_job_id: '' })
            }}
          />
        </div>
      </Panel>
      <Panel title="Job list">
        <Resource query={jobs}>
          {(page) => (
            <>
              {page.items.length ? (
                <DataTable
                  label="Jobs"
                  rows={page.items}
                  rowKey={(job) => job.id}
                  columns={[
                    {
                      header: 'Job',
                      cell: (job) => (
                        <Link className="link" to={`/jobs/${job.id}`} title={job.id}>
                          <Mono>{shortId(job.id)}</Mono>
                        </Link>
                      ),
                    },
                    {
                      header: 'Task',
                      cell: (job) => (
                        <Mono>
                          {job.task_name} v{job.task_version}
                        </Mono>
                      ),
                    },
                    { header: 'State', cell: (job) => <JobBadge job={job} /> },
                    { header: 'Queue', cell: (job) => <Mono>{job.queue}</Mono>, from: 'md' },
                    { header: 'Priority', cell: (job) => job.priority, from: 'lg' },
                    {
                      header: 'Attempts',
                      cell: (job) => `${job.attempt_count} of ${job.max_attempts}`,
                      from: 'lg',
                    },
                    {
                      header: 'Created',
                      cell: (job) => <Time value={job.created_at} />,
                      from: 'sm',
                    },
                    {
                      header: 'Finished',
                      cell: (job) => <Time value={job.finished_at} />,
                      from: 'xl',
                    },
                  ]}
                />
              ) : (
                <Empty
                  title={
                    filtered
                      ? 'No job matches these filters.'
                      : list.page === 1
                        ? 'No jobs yet.'
                        : 'No jobs on this page.'
                  }
                />
              )}
              <Pagination list={list} nextCursor={page.next_cursor} busy={jobs.isPlaceholderData} />
            </>
          )}
        </Resource>
      </Panel>
      {submitting && (
        <SubmitJobDialog
          onClose={() => setSubmitting(false)}
          onSubmitted={(job) => void navigate(`/jobs/${job.id}`)}
        />
      )}
    </>
  )
}

/** A text filter that applies on Enter or with its button, not on every keystroke. */
function ApplyField({
  label,
  button,
  initial,
  valid,
  problem,
  onApply,
}: {
  label: string
  button: string
  initial: string
  valid: (value: string) => boolean
  problem: string
  onApply: (value: string) => void
}) {
  const [value, setValue] = useState(initial)
  const [error, setError] = useState<string | null>(null)
  const submit = (event: FormEvent) => {
    event.preventDefault()
    const trimmed = value.trim()
    setError(valid(trimmed) ? null : problem)
    if (valid(trimmed)) onApply(trimmed)
  }
  return (
    <form onSubmit={submit} className="flex items-start gap-2">
      <div className="min-w-0 flex-1">
        <TextField
          label={label}
          value={value}
          error={error}
          onChange={(event) => setValue(event.target.value)}
        />
      </div>
      <Button type="submit" aria-label={button} title={button} className="mt-5">
        <Search size={15} aria-hidden />
      </Button>
    </form>
  )
}
