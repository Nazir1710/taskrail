/**
 * How the deployment has been doing lately, measured from the history that PostgreSQL stores.
 * A measurement without data says so: it is never drawn as zero.
 */
import { lazy, Suspense, type ReactNode } from 'react'
import { Link } from 'react-router'

import type { StatisticsWindow } from '../../api/endpoints'
import { useOverview, useStatistics } from '../../api/queries'
import type { LatencySummary, Overview, Statistics } from '../../api/types'
import {
  DataTable,
  Details,
  Empty,
  Loading,
  PageHeader,
  Panel,
  Time,
} from '../../components/display'
import { Resource } from '../../components/feedback'
import { useListParams } from '../../components/list-controls'
import { StateBadge } from '../../components/state-badge'
import { SelectField } from '../../components/ui'
import { formatDuration, formatRelative, formatSeconds, formatShare } from '../../lib/format'
import { Capacity } from '../overview/capacity'

const OutcomeChart = lazy(() => import('./outcome-chart'))

const WINDOWS: Record<StatisticsWindow, string> = {
  '1h': 'Last hour',
  '6h': 'Last 6 hours',
  '24h': 'Last 24 hours',
}
const isWindow = (value: string): value is StatisticsWindow => Object.hasOwn(WINDOWS, value)

export function MonitoringPage() {
  const params = useListParams()
  const chosen = params.get('window')
  const window = isWindow(chosen) ? chosen : '1h'
  const statistics = useStatistics(window)
  const overview = useOverview()
  return (
    <>
      <PageHeader
        title="Monitoring"
        actions={
          <div className="w-40">
            <SelectField
              label="Period"
              value={window}
              onChange={(event) => params.set({ window: event.target.value })}
            >
              {Object.entries(WINDOWS).map(([value, label]) => (
                <option key={value} value={value}>
                  {label}
                </option>
              ))}
            </SelectField>
          </div>
        }
      >
        Measured from the history in PostgreSQL, for all workers and API processes together.
      </PageHeader>

      <div className="flex flex-col gap-4">
        <section aria-label="Now" className="grid items-start gap-4 md:grid-cols-2">
          <Panel
            title="Backlog now"
            actions={
              <Link className="link" to="/">
                Queues
              </Link>
            }
          >
            <Resource query={overview}>{(data) => <Backlog queues={data.queues} />}</Resource>
          </Panel>
          <Panel
            title="Worker utilization now"
            actions={
              <Link className="link" to="/workers">
                All workers
              </Link>
            }
          >
            <Resource query={overview}>
              {({ workers }) => (
                <>
                  <Capacity active={workers.active_jobs} slots={workers.slots} />
                  <Details
                    items={[
                      [
                        'Utilization',
                        workers.slots
                          ? formatShare(Math.min(workers.active_jobs, workers.slots), workers.slots)
                          : 'Not available without a live worker',
                      ],
                      ['Live workers', workers.alive],
                      ['Lost workers', workers.lost],
                    ]}
                  />
                </>
              )}
            </Resource>
          </Panel>
        </section>
        <Resource query={statistics}>{(data) => <Recent data={data} />}</Resource>
      </div>
    </>
  )
}

function Backlog({ queues }: { queues: Overview['queues'] }) {
  const due = queues.reduce((sum, queue) => sum + queue.due, 0)
  const waiting = queues.reduce((sum, queue) => sum + queue.waiting, 0)
  // ISO times in one format and time zone sort like the times they name.
  const oldest = queues
    .flatMap((queue) => queue.oldest_due_at ?? [])
    .sort((a, b) => a.localeCompare(b))[0]
  return (
    <>
      <p className="mb-3">
        <span className="text-2xl font-semibold">{due.toLocaleString()}</span>
        <span className="text-muted"> due and not yet claimed</span>
      </p>
      <Details
        items={[
          ['Oldest due', oldest ? formatRelative(oldest) : 'Nothing is due'],
          ['Waiting for a later time', waiting.toLocaleString()],
        ]}
      />
    </>
  )
}

function Tile({ label, value, note }: { label: string; value: string; note: ReactNode }) {
  return (
    <li className="bg-surface px-4 py-3">
      <span className="block text-xs text-muted">{label}</span>
      <span className="block text-2xl font-semibold">{value}</span>
      <span className="block text-xs text-muted">{note}</span>
    </li>
  )
}

function Recent({ data }: { data: Statistics }) {
  const total = (state: 'succeeded' | 'dead' | 'cancelled') =>
    data.buckets.reduce((sum, bucket) => sum + bucket[state], 0)
  const [succeeded, dead, cancelled] = [total('succeeded'), total('dead'), total('cancelled')]
  const finished = succeeded + dead + cancelled
  const decided = succeeded + dead
  const minutes = (Date.parse(data.until) - Date.parse(data.since)) / 60_000
  const attempts = Object.values(data.attempts).reduce((sum, count) => sum + count, 0)
  const unsuccessful = (data.attempts.FAILED ?? 0) + (data.attempts.EXPIRED ?? 0)
  const runs = Object.values(data.workflow_runs).reduce((sum, count) => sum + count, 0)
  return (
    <div className="flex flex-col gap-4">
      <section aria-label="Totals of the period">
        <ul className="grid gap-px overflow-hidden rounded-lg border border-line bg-line sm:grid-cols-2 xl:grid-cols-4">
          <Tile
            label="Throughput"
            value={`${(finished / minutes).toFixed(finished / minutes < 10 ? 2 : 0)} / min`}
            note={`${finished.toLocaleString()} jobs ended`}
          />
          <Tile
            label="Job success rate"
            value={decided ? formatShare(succeeded, decided) : '—'}
            note={decided ? 'of jobs that succeeded or died' : 'No job succeeded or died'}
          />
          <Tile
            label="Job failure rate"
            value={decided ? formatShare(dead, decided) : '—'}
            note={
              decided
                ? `${dead.toLocaleString()} dead, ${cancelled.toLocaleString()} cancelled`
                : 'No job succeeded or died'
            }
          />
          <Tile
            label="Attempts that failed or expired"
            value={attempts ? formatShare(unsuccessful, attempts) : '—'}
            note={
              attempts
                ? `of ${attempts.toLocaleString()} attempts, retries included`
                : 'No attempts'
            }
          />
        </ul>
      </section>

      <Panel title="Jobs that ended">
        {finished ? (
          <>
            <Suspense fallback={<Loading label="Drawing the chart" />}>
              <OutcomeChart buckets={data.buckets} />
            </Suspense>
            <p className="mt-2 text-xs text-muted">
              One bar for every {formatSeconds(data.bucket_seconds)}, times in UTC. The last period
              is still filling.
            </p>
            <details className="mt-2">
              <summary className="cursor-pointer text-muted">Show the numbers</summary>
              <DataTable
                label="Jobs that ended"
                rows={data.buckets}
                rowKey={(bucket) => bucket.start}
                columns={[
                  { header: 'From', cell: (bucket) => <Time value={bucket.start} /> },
                  { header: 'Succeeded', cell: (bucket) => bucket.succeeded },
                  { header: 'Cancelled', cell: (bucket) => bucket.cancelled },
                  { header: 'Dead', cell: (bucket) => bucket.dead },
                ]}
              />
            </details>
          </>
        ) : (
          <Empty title="No job ended in this period." />
        )}
      </Panel>

      <div className="grid items-start gap-4 xl:grid-cols-2">
        <Panel title="Latency">
          <DataTable
            label="Latency"
            rows={[
              { name: 'Wait before the last attempt', summary: data.waiting },
              { name: 'Attempt duration (claim to finish)', summary: data.execution },
              { name: 'Whole workflow run', summary: data.workflow_duration },
            ]}
            rowKey={(row) => row.name}
            columns={[
              { header: 'Measurement', cell: (row) => row.name },
              { header: 'Median', cell: (row) => <Percentile of={row.summary} which="p50" /> },
              { header: '95 % below', cell: (row) => <Percentile of={row.summary} which="p95" /> },
              { header: 'Samples', cell: (row) => row.summary.samples.toLocaleString() },
            ]}
          />
        </Panel>
        <div className="grid min-w-0 items-start gap-4 sm:grid-cols-2">
          <Outcomes title="Attempt outcomes" counts={data.attempts} total={attempts} />
          <Outcomes title="Workflow outcomes" counts={data.workflow_runs} total={runs} />
        </div>
      </div>
    </div>
  )
}

function Percentile({ of, which }: { of: LatencySummary; which: 'p50' | 'p95' }) {
  const seconds = of[which]
  return seconds === null ? (
    <span className="text-muted">No data</span>
  ) : (
    <span className="tabular-nums">{formatDuration(seconds)}</span>
  )
}

function Outcomes({
  title,
  counts,
  total,
}: {
  title: string
  counts: Record<string, number>
  total: number
}) {
  return (
    <Panel title={title}>
      {total ? (
        <DataTable
          label={title}
          rows={Object.entries(counts)}
          rowKey={([state]) => state}
          columns={[
            { header: 'Outcome', cell: ([state]) => <StateBadge state={state} /> },
            { header: 'Count', cell: ([, count]) => count.toLocaleString() },
            { header: 'Share', cell: ([, count]) => formatShare(count, total) },
          ]}
        />
      ) : (
        <Empty title="Nothing ended in this period." />
      )}
    </Panel>
  )
}
