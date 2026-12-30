import { useWorkers } from '../../api/queries'
import type { Worker } from '../../api/types'
import {
  DataTable,
  Empty,
  Identifier,
  Mono,
  PageHeader,
  Panel,
  Time,
} from '../../components/display'
import { Resource } from '../../components/feedback'
import { Pagination, useListParams } from '../../components/list-controls'
import { StateBadge } from '../../components/state-badge'
import { formatRelative } from '../../lib/format'

export function WorkersPage() {
  const list = useListParams()
  const workers = useWorkers({ limit: 25, cursor: list.cursor })
  return (
    <>
      <PageHeader title="Workers">
        Each start of a worker process is a new row, most recently started first.
      </PageHeader>
      <Panel title="Worker processes">
        <Resource query={workers}>
          {(page) =>
            page.items.length ? (
              <>
                <WorkerTable workers={page.items} />
                <Pagination
                  list={list}
                  nextCursor={page.next_cursor}
                  busy={workers.isPlaceholderData}
                />
              </>
            ) : (
              <Empty title="No worker has registered yet.">Start a worker to run jobs.</Empty>
            )
          }
        </Resource>
        <dl className="mt-4 grid gap-1 border-t border-line pt-3 text-xs text-muted">
          <div>
            <dt className="inline font-semibold">Alive: </dt>
            <dd className="inline">its heartbeat is recent.</dd>
          </div>
          <div>
            <dt className="inline font-semibold">Lost: </dt>
            <dd className="inline">
              it stopped sending heartbeats without announcing a shutdown. Its jobs are recovered
              when their leases expire.
            </dd>
          </div>
          <div>
            <dt className="inline font-semibold">Stopped: </dt>
            <dd className="inline">it shut down.</dd>
          </div>
        </dl>
      </Panel>
    </>
  )
}

function WorkerTable({ workers }: { workers: Worker[] }) {
  return (
    <DataTable
      label="Workers"
      rows={workers}
      rowKey={(worker) => worker.id}
      columns={[
        {
          header: 'Worker',
          cell: (worker) => (
            <>
              <Mono className="block font-semibold break-all">{worker.label}</Mono>
              <span className="text-muted">
                <Identifier id={worker.id} />
              </span>
            </>
          ),
        },
        { header: 'State', cell: (worker) => <StateBadge state={worker.state} /> },
        {
          header: 'Last heartbeat',
          cell: (worker) => (
            <>
              <span className="block whitespace-nowrap">
                {formatRelative(worker.last_heartbeat_at)}
              </span>
              <span className="hidden text-xs text-muted lg:block">
                <Time value={worker.last_heartbeat_at} />
              </span>
            </>
          ),
        },
        {
          header: 'Running jobs',
          cell: (worker) => (
            <span className="whitespace-nowrap">
              {worker.active_jobs} of {worker.slots} slots
            </span>
          ),
        },
        { header: 'Queues', cell: (worker) => <Mono>{worker.queues.join(', ')}</Mono>, from: 'md' },
        {
          header: 'Tasks it can run',
          cell: (worker) => (
            <details>
              <summary className="cursor-pointer whitespace-nowrap">
                {worker.tasks.length} task versions
              </summary>
              <ul>
                {worker.tasks.map((task) => (
                  <li key={`${task.name}@${task.version}`}>
                    <Mono>
                      {task.name} v{task.version}
                    </Mono>
                  </li>
                ))}
              </ul>
            </details>
          ),
          from: 'lg',
        },
        {
          header: 'Started',
          cell: (worker) => (
            <>
              <Time value={worker.started_at} />
              {worker.shutdown_at && (
                <span className="block text-muted">
                  stopped <Time value={worker.shutdown_at} />
                </span>
              )}
            </>
          ),
          from: 'xl',
        },
      ]}
    />
  )
}
