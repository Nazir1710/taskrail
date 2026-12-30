import { useState } from 'react'
import { Link, useNavigate, useParams, useSearchParams } from 'react-router'

import { useAction } from '../../api/actions'
import { cancelRun, rerunRun } from '../../api/endpoints'
import { useDefinition, useRun, useRunEvents, useRuns } from '../../api/queries'
import type { Run } from '../../api/types'
import {
  DataTable,
  Details,
  Identifier,
  Loading,
  Mono,
  Notice,
  PageHeader,
  Panel,
  Time,
} from '../../components/display'
import { ConfirmDialog, LoadError, Resource } from '../../components/feedback'
import { DetailNavigation } from '../../components/navigation'
import { JobBadge, jobStatus, StateBadge } from '../../components/state-badge'
import { Button, cn } from '../../components/ui'
import { shortId } from '../../lib/format'
import { useCan } from '../../session/context'
import { EventMetadata } from '../jobs/history'
import { WorkflowGraph, type GraphItem } from './graph'
import { NodeCounts } from './node-counts'
import { NodePanel } from './node-panel'

export function RunPage() {
  const { runId = '' } = useParams()
  const run = useRun(runId)
  return (
    <>
      <DetailNavigation parent="/workflows" current="Run details" />
      <Resource query={run}>{(data) => <RunView key={data.id} run={data} />}</Resource>
    </>
  )
}

function graphItems(run: Run): GraphItem[] {
  return run.nodes.map((node) => ({
    id: node.node_id ?? node.id,
    depends_on: node.depends_on,
    task: `${node.task_name} v${node.task_version}`,
    status: jobStatus(node),
    note: node.attempt_count > 1 ? `attempt ${node.attempt_count}` : (node.error_code ?? ''),
    satisfied: node.state === 'SUCCEEDED',
  }))
}

function RunView({ run }: { run: Run }) {
  const [params, setParams] = useSearchParams()
  const definition = useDefinition(run.definition_id)
  const reruns = useRuns({ original_run_id: run.id, limit: 10 })
  const history = params.get('history') === '1'
  // In the address, so that a link can point at one node.
  const selected = params.get('node')
  const node = run.nodes.find((other) => other.node_id === selected)
  const setView = (key: 'node' | 'history', value: string | null) =>
    setParams(
      (current) => {
        const next = new URLSearchParams(current)
        if (value) next.set(key, value)
        else next.delete(key)
        return next
      },
      { replace: true },
    )
  const select = (id: string | null) => setView('node', id)

  return (
    <>
      <PageHeader
        title={
          <>
            <Mono className="text-lg">{run.workflow_name}</Mono> run{' '}
            <Mono className="text-lg">{shortId(run.id)}</Mono>
          </>
        }
        actions={<RunActions run={run} />}
      >
        <span className="flex flex-wrap items-center gap-x-3">
          <StateBadge state={run.state} />
          <NodeCounts counts={run.node_counts} />
        </span>
      </PageHeader>
      {run.cancel_requested_at && run.state === 'RUNNING' && (
        <Notice tone="warn" className="mb-4">
          Cancellation was requested. The run ends when the nodes that are running have stopped.
        </Notice>
      )}
      <Panel title="Run" className="mb-4">
        <Details
          items={[
            ['ID', <Identifier id={run.id} full />],
            [
              'Workflow',
              <Link className="link" to={`/workflows/definitions/${run.definition_id}`}>
                <Mono>
                  {run.workflow_name} version {run.workflow_version}
                </Mono>
              </Link>,
            ],
            ['Created', <Time value={run.created_at} />],
            ['Finished', <Time value={run.finished_at} />],
            [
              'Rerun of',
              run.original_run_id ? (
                <Link className="link" to={`/workflows/runs/${run.original_run_id}`}>
                  <Mono>{shortId(run.original_run_id)}</Mono>
                </Link>
              ) : (
                '—'
              ),
            ],
            [
              'Run again as',
              reruns.data?.items.length ? (
                <span className="flex flex-wrap gap-2">
                  {reruns.data.items.map((other) => (
                    <Link key={other.id} className="link" to={`/workflows/runs/${other.id}`}>
                      <Mono>{shortId(other.id)}</Mono>
                    </Link>
                  ))}
                </span>
              ) : (
                '—'
              ),
            ],
          ]}
        />
      </Panel>
      <div className={cn('grid gap-4', node && 'xl:grid-cols-[minmax(0,1fr)_26rem]')}>
        <div className="flex min-w-0 flex-col gap-4">
          <Panel title="Execution graph">
            <WorkflowGraph
              label={`Nodes and dependencies of run ${shortId(run.id)}`}
              items={graphItems(run)}
              selected={selected}
              onSelect={select}
            />
          </Panel>
          <Panel title="Nodes">
            <DataTable
              label="Nodes"
              rows={run.nodes}
              rowKey={(item) => item.id}
              columns={[
                {
                  header: 'Node',
                  cell: (item) => (
                    <button
                      type="button"
                      className="link cursor-pointer"
                      aria-pressed={item.node_id === selected}
                      onClick={() => select(item.node_id)}
                    >
                      <Mono>{item.node_id}</Mono>
                    </button>
                  ),
                },
                { header: 'State', cell: (item) => <JobBadge job={item} /> },
                {
                  header: 'Task',
                  cell: (item) => <Mono>{item.task_name}</Mono>,
                  from: 'sm',
                },
                {
                  header: 'Depends on',
                  cell: (item) => <Mono>{item.depends_on.join(', ') || '—'}</Mono>,
                  from: 'md',
                },
                { header: 'Attempts', cell: (item) => item.attempt_count, from: 'sm' },
                {
                  header: 'Error',
                  cell: (item) => <Mono>{item.error_code ?? '—'}</Mono>,
                  from: 'lg',
                },
              ]}
            />
          </Panel>
        </div>
        {node && (
          <div className="min-w-0">
            <NodePanel
              key={node.id}
              run={run}
              node={node}
              definition={definition.data}
              onSelect={select}
              onClose={() => select(null)}
            />
          </div>
        )}
      </div>
      <Panel
        title="Run history"
        className="mt-4"
        actions={
          <Button
            variant="ghost"
            aria-expanded={history}
            onClick={() => setView('history', history ? null : '1')}
          >
            {history ? 'Hide events' : 'Show events'}
          </Button>
        }
      >
        {history ? (
          <RunHistory runId={run.id} />
        ) : (
          <p className="text-muted">Events of the run and of all its nodes, oldest first.</p>
        )}
      </Panel>
    </>
  )
}

function RunHistory({ runId }: { runId: string }) {
  const query = useRunEvents(runId)
  if (!query.data) return query.error ? <LoadError error={query.error} /> : <Loading />
  const events = query.data.pages.flatMap((page) => page.items)
  return (
    <>
      <DataTable
        label="Run events"
        rows={events}
        rowKey={(event) => `${event.job_id ?? 'run'}:${event.sequence}`}
        columns={[
          { header: 'Time', cell: (event) => <Time value={event.occurred_at} /> },
          { header: 'Node', cell: (event) => <Mono>{event.node_id ?? '(run)'}</Mono> },
          { header: 'Event', cell: (event) => <Mono>{event.event_type}</Mono> },
          {
            header: 'Details',
            cell: (event) => <EventMetadata metadata={event.metadata} />,
            from: 'md',
          },
        ]}
      />
      {query.hasNextPage && (
        <Button
          variant="ghost"
          className="mt-2"
          disabled={query.isFetchingNextPage}
          onClick={() => void query.fetchNextPage()}
        >
          Load more
        </Button>
      )}
    </>
  )
}

function RunActions({ run }: { run: Run }) {
  const can = useCan()
  const navigate = useNavigate()
  const [open, setOpen] = useState<'cancel' | 'rerun' | null>(null)
  const cancel = useAction(
    (id: string) => cancelRun(id),
    () => setOpen(null),
  )
  const rerun = useAction<string, Run>(rerunRun, (next) => {
    setOpen(null)
    void navigate(`/workflows/runs/${next.id}`)
  })
  const running = run.state === 'RUNNING'
  return (
    <>
      {running && !run.cancel_requested_at && can('workflows:cancel') && (
        <Button variant="danger" onClick={() => setOpen('cancel')}>
          Cancel run
        </Button>
      )}
      {!running && can('workflows:rerun') && (
        <Button onClick={() => setOpen('rerun')}>Rerun workflow</Button>
      )}
      <ConfirmDialog
        open={open === 'cancel'}
        title="Cancel this workflow run?"
        confirm="Cancel run"
        action={cancel}
        onConfirm={() => cancel.submit(run.id)}
        onClose={() => setOpen(null)}
      >
        Nodes that have not started will not run. Running nodes stop when their workers notice the
        request. Effects that handlers already had remain.
      </ConfirmDialog>
      <ConfirmDialog
        open={open === 'rerun'}
        title="Run the whole workflow again?"
        confirm="Rerun all nodes"
        action={rerun}
        replayable="Sending the same request again cannot start a second run: it carries the same idempotency key."
        onConfirm={() => rerun.submit(run.id)}
        onClose={() => setOpen(null)}
      >
        This is a full rerun. A new run starts from the beginning with the same version and input,
        and every node runs again, <strong>including those that succeeded</strong>. Their effects
        can happen again. This run stays as it is.
      </ConfirmDialog>
    </>
  )
}
