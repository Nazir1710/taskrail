import { useState, type FormEvent } from 'react'
import { Link } from 'react-router'

import { useDeadLetters, useJobs, useTasks } from '../../api/queries'
import type { DeadLetter } from '../../api/types'
import { Dialog } from '../../components/dialog'
import { DataTable, Empty, Mono, PageHeader, Panel, Time } from '../../components/display'
import { Resource } from '../../components/feedback'
import { ClearFilters, Pagination, useListParams } from '../../components/list-controls'
import { Button, SelectField, TextField } from '../../components/ui'
import { shortId } from '../../lib/format'
import { QUEUE_PATTERN } from '../../lib/input'
import { Attempts } from '../jobs/history'
import { RedriveButton } from '../jobs/job-actions'

const ERROR_CODE = /^[a-z][a-z0-9_]{0,63}$/

export function DeadLettersPage() {
  const list = useListParams()
  const tasks = useTasks()
  const [history, setHistory] = useState<DeadLetter | null>(null)
  const filters = {
    queue: list.get('queue'),
    task_name: list.get('task_name'),
    error_code: list.get('error_code'),
  }
  const [queue, setQueue] = useState(filters.queue)
  const [errorCode, setErrorCode] = useState(filters.error_code)
  const queueError = queue && !QUEUE_PATTERN.test(queue) ? 'That is not a queue name.' : null
  const codeError =
    errorCode && !ERROR_CODE.test(errorCode) ? 'Error codes look like task_error.' : null
  const letters = useDeadLetters({ ...filters, limit: 25, cursor: list.cursor })
  const names = [...new Set(tasks.data?.items.map((task) => task.name))]
  const filtered = Object.values(filters).some(Boolean)

  const apply = (event: FormEvent) => {
    event.preventDefault()
    if (!queueError && !codeError) list.set({ queue, error_code: errorCode })
  }

  return (
    <>
      <PageHeader title="Dead letters">
        Jobs that failed for good, newest job first. A redrive creates a new job and leaves the
        failed one as it is.
      </PageHeader>
      <Panel title="Filters" className="mb-4">
        <form
          onSubmit={apply}
          className="grid items-start gap-3 sm:grid-cols-2 xl:grid-cols-[1fr_1fr_1fr_auto]"
        >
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
          <TextField
            label="Queue"
            value={queue}
            error={queueError}
            onChange={(event) => setQueue(event.target.value.trim())}
          />
          <TextField
            label="Error code"
            value={errorCode}
            error={codeError}
            onChange={(event) => setErrorCode(event.target.value.trim())}
          />
          <div className="flex flex-wrap gap-1 sm:mt-5">
            <Button type="submit">Apply filters</Button>
            <ClearFilters
              disabled={!filtered && !queue && !errorCode && list.page === 1}
              onClear={() => {
                setQueue('')
                setErrorCode('')
                list.set({ queue: '', task_name: '', error_code: '' })
              }}
            />
          </div>
        </form>
      </Panel>
      <Panel title="Failed jobs">
        <Resource query={letters}>
          {(page) =>
            page.items.length ? (
              <>
                <DataTable
                  label="Dead letters"
                  rows={page.items}
                  rowKey={(job) => job.id}
                  columns={[
                    {
                      header: 'Job',
                      cell: (job) => (
                        <>
                          <Link className="link" to={`/jobs/${job.id}`} title={job.id}>
                            <Mono>{shortId(job.id)}</Mono>
                          </Link>
                          {job.original_job_id && (
                            <span className="block text-xs text-muted">
                              redrive of{' '}
                              <Link className="link" to={`/jobs/${job.original_job_id}`}>
                                <Mono>{shortId(job.original_job_id)}</Mono>
                              </Link>
                            </span>
                          )}
                        </>
                      ),
                    },
                    {
                      header: 'Task',
                      className: 'whitespace-nowrap',
                      cell: (job) => (
                        <Mono>
                          {job.task_name} v{job.task_version}
                        </Mono>
                      ),
                    },
                    {
                      header: 'Failure',
                      cell: (job) => <Reason job={job} />,
                      className: 'min-w-40',
                    },
                    { header: 'Queue', cell: (job) => <Mono>{job.queue}</Mono>, from: 'lg' },
                    {
                      header: 'Attempts',
                      cell: (job) => `${job.attempt_count} of ${job.max_attempts}`,
                      from: 'md',
                    },
                    {
                      header: 'Failed',
                      cell: (job) => <Time value={job.finished_at} />,
                      from: 'xl',
                    },
                    {
                      header: 'Actions',
                      cell: (job) => (
                        <span className="flex flex-wrap items-center gap-1.5">
                          <Button
                            aria-label={`History of job ${shortId(job.id)}`}
                            onClick={() => setHistory(job)}
                          >
                            History
                          </Button>
                          {job.workflow_run_id ? (
                            <Link
                              className="link"
                              to={`/workflows/runs/${job.workflow_run_id}?node=${job.node_id}`}
                            >
                              Workflow node
                            </Link>
                          ) : (
                            <RedriveButton jobId={job.id} compact />
                          )}
                        </span>
                      ),
                    },
                  ]}
                />
                <Pagination
                  list={list}
                  nextCursor={page.next_cursor}
                  busy={letters.isPlaceholderData}
                />
              </>
            ) : (
              <Empty
                title={filtered ? 'No dead letter matches these filters.' : 'No job has failed.'}
              />
            )
          }
        </Resource>
      </Panel>
      {history && <HistoryDialog job={history} onClose={() => setHistory(null)} />}
    </>
  )
}

/** Failure details are those the worker stored for operators; handler messages are not kept. */
function Reason({ job }: { job: DeadLetter }) {
  return (
    <>
      <Mono>{job.error_code}</Mono>
      <p className="text-muted">
        {job.latest_attempt
          ? job.latest_attempt.error_detail
          : 'No attempt: the input of this workflow node could not be resolved.'}
      </p>
    </>
  )
}

function HistoryDialog({ job, onClose }: { job: DeadLetter; onClose: () => void }) {
  const redrives = useJobs({ original_job_id: job.id, limit: 20 })
  return (
    <Dialog open onClose={onClose} title={`Attempt history of job ${shortId(job.id)}`} wide>
      <div className="mb-3 flex flex-wrap items-center gap-2">
        <Button variant="ghost" onClick={onClose}>
          Back to dead letters
        </Button>
        <Link className="link" to={`/jobs/${job.id}/history`}>
          Open full history
        </Link>
      </div>
      <Attempts jobId={job.id} />
      {redrives.data?.items.length ? (
        <p className="mt-3">
          Redriven as{' '}
          {redrives.data.items.map((other) => (
            <Link key={other.id} className="link mr-2" to={`/jobs/${other.id}`}>
              <Mono>{shortId(other.id)}</Mono>
            </Link>
          ))}
        </p>
      ) : null}
    </Dialog>
  )
}
