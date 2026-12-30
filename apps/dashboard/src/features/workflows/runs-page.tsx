import { Play } from 'lucide-react'
import { useState } from 'react'
import { Link, useNavigate } from 'react-router'

import { useRuns } from '../../api/queries'
import { DataTable, Empty, Mono, PageHeader, Panel, Time } from '../../components/display'
import { Resource } from '../../components/feedback'
import { ClearFilters, Pagination, useListParams } from '../../components/list-controls'
import { StateBadge, stateStatus } from '../../components/state-badge'
import { Button, SelectField, TextField } from '../../components/ui'
import { shortId } from '../../lib/format'
import { NAME_PATTERN } from '../../lib/input'
import { useCan } from '../../session/context'
import { NodeCounts } from './node-counts'
import { RunDialog } from './run-dialog'
import { WorkflowTabs } from './workflow-tabs'

const RUN_STATES = ['RUNNING', 'SUCCEEDED', 'FAILED', 'CANCELLED']

export function RunsPage() {
  const can = useCan()
  const list = useListParams()
  const navigate = useNavigate()
  const [starting, setStarting] = useState(false)
  const [name, setName] = useState(list.get('workflow_name'))
  const nameError = name && !NAME_PATTERN.test(name) ? 'That is not a workflow name.' : null
  const filters = { state: list.get('state'), workflow_name: list.get('workflow_name') }
  const runs = useRuns({ ...filters, limit: 25, cursor: list.cursor })
  const filtered = Object.values(filters).some(Boolean)
  return (
    <>
      <PageHeader
        title="Workflows"
        actions={
          can('workflows:start') && (
            <Button variant="primary" onClick={() => setStarting(true)}>
              <Play size={15} aria-hidden /> Start run
            </Button>
          )
        }
      >
        Runs, newest first.
      </PageHeader>
      <WorkflowTabs />
      <Panel title="Filters" className="mb-4">
        <form
          className="grid items-start gap-3 sm:grid-cols-2 lg:grid-cols-[minmax(0,14rem)_minmax(0,18rem)_auto]"
          onSubmit={(event) => {
            event.preventDefault()
            if (!nameError) list.set({ workflow_name: name })
          }}
        >
          <SelectField
            label="State"
            value={filters.state}
            onChange={(event) => list.set({ state: event.target.value })}
          >
            <option value="">Any state</option>
            {RUN_STATES.map((state) => (
              <option key={state} value={state}>
                {stateStatus(state).label}
              </option>
            ))}
          </SelectField>
          <TextField
            label="Workflow name"
            value={name}
            error={nameError}
            onChange={(event) => setName(event.target.value.trim())}
          />
          <div className="flex flex-wrap gap-1 sm:mt-5">
            <Button type="submit">Filter by name</Button>
            <ClearFilters
              disabled={!filtered && !name && list.page === 1}
              onClear={() => {
                setName('')
                list.set({ state: '', workflow_name: '' })
              }}
            />
          </div>
        </form>
      </Panel>
      <Panel title="Runs">
        <Resource query={runs}>
          {(page) =>
            page.items.length ? (
              <>
                <DataTable
                  label="Workflow runs"
                  rows={page.items}
                  rowKey={(run) => run.id}
                  columns={[
                    {
                      header: 'Run',
                      cell: (run) => (
                        <Link className="link" to={`/workflows/runs/${run.id}`} title={run.id}>
                          <Mono>{shortId(run.id)}</Mono>
                        </Link>
                      ),
                    },
                    {
                      header: 'Workflow',
                      cell: (run) => (
                        <Mono>
                          {run.workflow_name} v{run.workflow_version}
                        </Mono>
                      ),
                    },
                    { header: 'State', cell: (run) => <StateBadge state={run.state} /> },
                    {
                      header: 'Nodes',
                      cell: (run) => <NodeCounts counts={run.node_counts} />,
                      from: 'md',
                    },
                    {
                      header: 'Created',
                      cell: (run) => <Time value={run.created_at} />,
                      from: 'sm',
                    },
                    {
                      header: 'Finished',
                      cell: (run) => <Time value={run.finished_at} />,
                      from: 'lg',
                    },
                  ]}
                />
                <Pagination
                  list={list}
                  nextCursor={page.next_cursor}
                  busy={runs.isPlaceholderData}
                />
              </>
            ) : (
              <Empty title={filtered ? 'No run matches these filters.' : 'No workflow runs yet.'} />
            )
          }
        </Resource>
      </Panel>
      {starting && (
        <RunDialog
          onClose={() => setStarting(false)}
          onStarted={(run) => void navigate(`/workflows/runs/${run.id}`)}
        />
      )}
    </>
  )
}
