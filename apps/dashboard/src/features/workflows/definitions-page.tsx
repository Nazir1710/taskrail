import { Upload } from 'lucide-react'
import { useState } from 'react'
import { Link, useNavigate } from 'react-router'

import { useDefinitions } from '../../api/queries'
import { DataTable, Empty, Mono, PageHeader, Panel, Time } from '../../components/display'
import { Resource } from '../../components/feedback'
import { ClearFilters, Pagination, useListParams } from '../../components/list-controls'
import { Button, TextField } from '../../components/ui'
import { NAME_PATTERN } from '../../lib/input'
import { useCan } from '../../session/context'
import { PublishDialog } from './publish-dialog'
import { WorkflowTabs } from './workflow-tabs'

export function DefinitionsPage() {
  const can = useCan()
  const list = useListParams()
  const navigate = useNavigate()
  const [publishing, setPublishing] = useState(false)
  const [name, setName] = useState(list.get('name'))
  const nameError = name && !NAME_PATTERN.test(name) ? 'That is not a workflow name.' : null
  const definitions = useDefinitions({ name: list.get('name'), limit: 25, cursor: list.cursor })
  return (
    <>
      <PageHeader
        title="Workflows"
        actions={
          can('workflows:publish') && (
            <Button variant="primary" onClick={() => setPublishing(true)}>
              <Upload size={15} aria-hidden /> Publish definition
            </Button>
          )
        }
      >
        Published versions, newest first.
      </PageHeader>
      <WorkflowTabs />
      <Panel title="Filters" className="mb-4">
        <form
          className="grid items-start gap-3 sm:grid-cols-[18rem_auto]"
          onSubmit={(event) => {
            event.preventDefault()
            if (!nameError) list.set({ name })
          }}
        >
          <TextField
            label="Workflow name"
            value={name}
            error={nameError}
            onChange={(event) => setName(event.target.value.trim())}
          />
          <div className="flex flex-wrap gap-1 sm:mt-5">
            <Button type="submit">Filter by name</Button>
            <ClearFilters
              disabled={!list.get('name') && !name && list.page === 1}
              onClear={() => {
                setName('')
                list.set({ name: '' })
              }}
            />
          </div>
        </form>
      </Panel>
      <Panel title="Definitions">
        <Resource query={definitions}>
          {(page) =>
            page.items.length ? (
              <>
                <DataTable
                  label="Workflow definitions"
                  rows={page.items}
                  rowKey={(definition) => definition.id}
                  columns={[
                    {
                      header: 'Workflow',
                      cell: (definition) => (
                        <Link className="link" to={`/workflows/definitions/${definition.id}`}>
                          <Mono>{definition.name}</Mono>
                        </Link>
                      ),
                    },
                    { header: 'Version', cell: (definition) => definition.version },
                    { header: 'Nodes', cell: (definition) => definition.node_count },
                    {
                      header: 'Published',
                      cell: (definition) => <Time value={definition.created_at} />,
                      from: 'sm',
                    },
                  ]}
                />
                <Pagination
                  list={list}
                  nextCursor={page.next_cursor}
                  busy={definitions.isPlaceholderData}
                />
              </>
            ) : (
              <Empty
                title={
                  list.get('name') ? 'No workflow has that name.' : 'No workflow is published yet.'
                }
              />
            )
          }
        </Resource>
      </Panel>
      {publishing && (
        <PublishDialog
          onClose={() => setPublishing(false)}
          onPublished={(definition) => void navigate(`/workflows/definitions/${definition.id}`)}
        />
      )}
    </>
  )
}
