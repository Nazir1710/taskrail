import { Play } from 'lucide-react'
import { useState } from 'react'
import { Link, useNavigate, useParams, useSearchParams } from 'react-router'

import { useDefinition, useDefinitions } from '../../api/queries'
import type { Definition } from '../../api/types'
import { DataTable, Identifier, Mono, PageHeader, Panel, Time } from '../../components/display'
import { Resource } from '../../components/feedback'
import { DetailNavigation } from '../../components/navigation'
import { Button, cn } from '../../components/ui'
import { formatSeconds } from '../../lib/format'
import { useCan } from '../../session/context'
import { WorkflowGraph } from './graph'
import { describeReference } from './references'
import { RunDialog } from './run-dialog'

export function DefinitionPage() {
  const { definitionId = '' } = useParams()
  const definition = useDefinition(definitionId)
  return (
    <>
      <DetailNavigation parent="/workflows/definitions" current="Definition details" />
      <Resource query={definition}>
        {(data) => <DefinitionView key={data.id} definition={data} />}
      </Resource>
    </>
  )
}

function DefinitionView({ definition }: { definition: Definition }) {
  const can = useCan()
  const navigate = useNavigate()
  const versions = useDefinitions({ name: definition.name, limit: 100 })
  const [params, setParams] = useSearchParams()
  const selected = params.get('node')
  const [starting, setStarting] = useState(false)
  return (
    <>
      <PageHeader
        title={
          <>
            <Mono className="text-lg">{definition.name}</Mono> version {definition.version}
          </>
        }
        actions={
          can('workflows:start') && (
            <Button variant="primary" onClick={() => setStarting(true)}>
              <Play size={15} aria-hidden /> Start run
            </Button>
          )
        }
      >
        Published <Time value={definition.created_at} /> · <Identifier id={definition.id} />
      </PageHeader>
      {(versions.data?.items.length ?? 0) > 1 && (
        <nav aria-label="Versions" className="mb-4 flex flex-wrap items-center gap-2">
          <span className="text-muted">Versions</span>
          {versions.data!.items.map((version) => (
            <Link
              key={version.id}
              to={`/workflows/definitions/${version.id}`}
              aria-current={version.id === definition.id ? 'page' : undefined}
              className={cn(
                'rounded-md border px-2 py-0.5',
                version.id === definition.id
                  ? 'border-accent-text font-semibold'
                  : 'border-line-strong hover:bg-raised',
              )}
            >
              {version.version}
            </Link>
          ))}
        </nav>
      )}
      <Panel title="Dependency graph" className="mb-4">
        <WorkflowGraph
          label={`Dependencies of ${definition.name} version ${definition.version}`}
          selected={selected}
          onSelect={(id) => setParams(id ? { node: id } : {}, { replace: true })}
          items={definition.nodes.map((node) => ({
            id: node.id,
            depends_on: node.depends_on,
            task: `${node.task_name} v${node.task_version}`,
          }))}
        />
      </Panel>
      <Panel title="Nodes">
        <DataTable
          label="Nodes"
          rows={definition.nodes}
          rowKey={(node) => node.id}
          columns={[
            {
              header: 'Node',
              cell: (node) => (
                <Mono className={cn(node.id === selected && 'font-semibold text-accent-text')}>
                  {node.id}
                </Mono>
              ),
            },
            {
              header: 'Task',
              cell: (node) => (
                <Mono>
                  {node.task_name} v{node.task_version}
                </Mono>
              ),
            },
            {
              header: 'Depends on',
              cell: (node) => <Mono>{node.depends_on.join(', ') || '—'}</Mono>,
            },
            {
              header: 'Input takes',
              cell: (node) =>
                node.references.length
                  ? node.references.map((reference, index) => (
                      <Mono key={index} className="block">
                        {describeReference(reference)}
                      </Mono>
                    ))
                  : '—',
              from: 'md',
            },
            { header: 'Queue', cell: (node) => <Mono>{node.queue}</Mono>, from: 'lg' },
            {
              header: 'Attempts and timeout',
              cell: (node) => `${node.max_attempts} × ${formatSeconds(node.timeout_seconds)}`,
              from: 'lg',
            },
          ]}
        />
        <p className="mt-2 text-xs text-muted">Constant values in node inputs are not returned.</p>
      </Panel>
      {starting && (
        <RunDialog
          initial={{ name: definition.name, version: definition.version }}
          onClose={() => setStarting(false)}
          onStarted={(run) => void navigate(`/workflows/runs/${run.id}`)}
        />
      )}
    </>
  )
}
