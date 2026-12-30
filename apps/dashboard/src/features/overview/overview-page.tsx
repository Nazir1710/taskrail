/** Totals counted by the server, and the newest jobs and workflow runs. */
import { lazy, Suspense } from 'react'
import { Link } from 'react-router'

import { useJobs, useOverview, useRuns } from '../../api/queries'
import type { Overview } from '../../api/types'
import {
  Age,
  DataTable,
  Details,
  Empty,
  Loading,
  Mono,
  Notice,
  PageHeader,
  Panel,
  Time,
} from '../../components/display'
import { Resource } from '../../components/feedback'
import { JOB_STATES, JobBadge, StateBadge, stateStatus } from '../../components/state-badge'
import { formatRelative, shortId } from '../../lib/format'
import { Capacity } from './capacity'

const QueueChart = lazy(() => import('./queue-chart'))

export function OverviewPage() {
  const overview = useOverview()
  const jobs = useJobs({ limit: 6 })
  const runs = useRuns({ limit: 6 })
  return (
    <>
      <PageHeader title="Overview">
        {overview.data && (
          <>
            Counted by the server at <Time value={overview.data.generated_at} />
          </>
        )}
      </PageHeader>
      <Resource query={overview}>{(data) => <Totals data={data} />}</Resource>

      <div className="mt-4 grid gap-4 xl:grid-cols-2">
        <Panel
          title="Recent jobs"
          actions={
            <Link to="/jobs" className="link">
              All jobs
            </Link>
          }
        >
          <Resource query={jobs}>
            {(page) =>
              page.items.length ? (
                <DataTable
                  label="Recent jobs"
                  rows={page.items}
                  rowKey={(job) => job.id}
                  columns={[
                    {
                      header: 'Job',
                      cell: (job) => (
                        <Link className="link" to={`/jobs/${job.id}`}>
                          <Mono>{shortId(job.id)}</Mono>
                        </Link>
                      ),
                    },
                    {
                      header: 'Task',
                      cell: (job) => <Mono className="wrap-anywhere">{job.task_name}</Mono>,
                    },
                    { header: 'State', cell: (job) => <JobBadge job={job} /> },
                    {
                      header: 'Created',
                      cell: (job) => <Age value={job.created_at} />,
                      from: 'sm',
                    },
                  ]}
                />
              ) : (
                <Empty title="No jobs yet." />
              )
            }
          </Resource>
        </Panel>
        <Panel
          title="Recent workflow runs"
          actions={
            <Link to="/workflows" className="link">
              All runs
            </Link>
          }
        >
          <Resource query={runs}>
            {(page) =>
              page.items.length ? (
                <DataTable
                  label="Recent workflow runs"
                  rows={page.items}
                  rowKey={(run) => run.id}
                  columns={[
                    {
                      header: 'Run',
                      cell: (run) => (
                        <Link className="link" to={`/workflows/runs/${run.id}`}>
                          <Mono>{shortId(run.id)}</Mono>
                        </Link>
                      ),
                    },
                    {
                      header: 'Workflow',
                      cell: (run) => (
                        <Mono className="wrap-anywhere">
                          {run.workflow_name} v{run.workflow_version}
                        </Mono>
                      ),
                    },
                    { header: 'State', cell: (run) => <StateBadge state={run.state} /> },
                    {
                      header: 'Created',
                      cell: (run) => <Age value={run.created_at} />,
                      from: 'sm',
                    },
                  ]}
                />
              ) : (
                <Empty title="No workflow runs yet." />
              )
            }
          </Resource>
        </Panel>
      </div>
    </>
  )
}

function Totals({ data }: { data: Overview }) {
  const { workers, schedules, queues, unserved } = data
  return (
    <div className="flex flex-col gap-4">
      {unserved.length > 0 && (
        <Notice tone="warn">
          <p className="font-medium">Due jobs that no live worker can run:</p>
          <ul className="list-disc pl-5">
            {unserved.map((task) => (
              <li key={`${task.queue}/${task.task_name}/${task.task_version}`}>
                {task.due_jobs} of <Mono>{task.task_name}</Mono> version {task.task_version} in
                queue <Mono>{task.queue}</Mono>
              </li>
            ))}
          </ul>
        </Notice>
      )}
      <section aria-label="Jobs by state">
        <ul className="grid grid-cols-2 gap-px overflow-hidden rounded-lg border border-line bg-line sm:grid-cols-4 lg:grid-cols-7">
          {JOB_STATES.map((state) => {
            const { label, icon: Icon, tone } = stateStatus(state)
            return (
              <li key={state} className="bg-surface last:col-span-2 lg:last:col-span-1">
                <Link to={`/jobs?state=${state}`} className="block px-3 py-2 hover:bg-raised">
                  <span className="flex items-center gap-1.5 text-xs text-muted">
                    <Icon size={13} className={tone} aria-hidden />
                    {label}
                  </span>
                  <span className="text-2xl font-semibold">
                    {(data.jobs[state] ?? 0).toLocaleString()}
                  </span>
                </Link>
              </li>
            )
          })}
        </ul>
      </section>

      <div className="grid items-start gap-4 xl:grid-cols-[minmax(0,5fr)_minmax(0,4fr)]">
        <Panel title="Queues with unfinished jobs">
          {queues.length ? (
            <>
              <Suspense fallback={<Loading label="Drawing the chart" />}>
                <QueueChart queues={queues} />
              </Suspense>
              <DataTable
                label="Queues"
                rows={queues}
                rowKey={(queue) => queue.queue}
                columns={[
                  { header: 'Queue', cell: (queue) => <Mono>{queue.queue}</Mono> },
                  { header: 'Running', cell: (queue) => queue.running },
                  { header: 'Due', cell: (queue) => queue.due },
                  { header: 'Waiting', cell: (queue) => queue.waiting },
                  { header: 'Blocked', cell: (queue) => queue.blocked, from: 'sm' },
                  {
                    header: 'Oldest due',
                    cell: (queue) =>
                      queue.oldest_due_at ? formatRelative(queue.oldest_due_at) : '—',
                    from: 'md',
                  },
                  { header: 'Live workers', cell: (queue) => queue.live_workers },
                ]}
              />
            </>
          ) : (
            <Empty title="No unfinished jobs." />
          )}
        </Panel>
        <div className="grid min-w-0 items-start gap-4 sm:grid-cols-2">
          <Panel
            title="Workers"
            actions={
              <Link to="/workers" className="link">
                All workers
              </Link>
            }
          >
            <Capacity active={workers.active_jobs} slots={workers.slots} />
            <Details
              items={[
                ['Alive', workers.alive],
                ['Lost', workers.lost],
                ['Stopped', workers.stopped],
              ]}
            />
          </Panel>
          <Panel
            title="Schedules"
            actions={
              <Link to="/schedules" className="link">
                All schedules
              </Link>
            }
          >
            <Details
              items={[
                ['Enabled', schedules.enabled],
                ['Disabled', schedules.disabled],
                ['Next run', <Time value={schedules.next_due_at} />],
              ]}
            />
          </Panel>
        </div>
      </div>
    </div>
  )
}
