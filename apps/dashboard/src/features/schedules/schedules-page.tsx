import { Plus } from 'lucide-react'
import { useState } from 'react'
import { Link, useNavigate } from 'react-router'

import { useSchedules } from '../../api/queries'
import type { Schedule } from '../../api/types'
import {
  DataTable,
  Empty,
  Mono,
  PageHeader,
  Panel,
  Time,
  type Column,
} from '../../components/display'
import { Resource } from '../../components/feedback'
import { ClearFilters, Pagination, useListParams } from '../../components/list-controls'
import { StateBadge } from '../../components/state-badge'
import { Button, SelectField } from '../../components/ui'
import { shortId } from '../../lib/format'
import { useCan } from '../../session/context'
import { ScheduleDialog } from './schedule-dialog'
import { ScheduleToggle } from './schedule-toggle'

export function SchedulesPage() {
  const can = useCan()
  const list = useListParams()
  const navigate = useNavigate()
  const [creating, setCreating] = useState(false)
  const [editing, setEditing] = useState<Schedule | null>(null)
  const enabled = list.get('enabled')
  const schedules = useSchedules({ enabled, limit: 25, cursor: list.cursor })
  const actions: Column<Schedule> = {
    header: 'Actions',
    cell: (schedule) => (
      <span className="flex flex-wrap gap-1.5">
        <Button
          aria-label={`Edit schedule ${shortId(schedule.id)}`}
          onClick={() => setEditing(schedule)}
        >
          Edit
        </Button>
        <ScheduleToggle schedule={schedule} />
      </span>
    ),
  }
  return (
    <>
      <PageHeader
        title="Schedules"
        actions={
          can('schedules:manage') && (
            <Button variant="primary" onClick={() => setCreating(true)}>
              <Plus size={15} aria-hidden /> Create schedule
            </Button>
          )
        }
      >
        Cron schedules, all times in UTC. Disabling one does not cancel jobs that it already
        created.
      </PageHeader>
      <Panel title="Filters" className="mb-4">
        <div className="flex flex-wrap items-end gap-2">
          <div className="min-w-40">
            <SelectField
              label="Status"
              value={enabled}
              onChange={(event) => list.set({ enabled: event.target.value })}
            >
              <option value="">All schedules</option>
              <option value="true">Enabled</option>
              <option value="false">Disabled</option>
            </SelectField>
          </div>
          <ClearFilters
            disabled={!enabled && list.page === 1}
            onClear={() => list.set({ enabled: '' })}
          />
        </div>
      </Panel>
      <Panel title="Schedule list">
        <Resource query={schedules}>
          {(page) =>
            page.items.length ? (
              <>
                <DataTable
                  label="Schedules"
                  rows={page.items}
                  rowKey={(schedule) => schedule.id}
                  columns={[
                    {
                      header: 'Schedule',
                      cell: (schedule) => (
                        <Link className="link" to={`/schedules/${schedule.id}`} title={schedule.id}>
                          <Mono>{shortId(schedule.id)}</Mono>
                        </Link>
                      ),
                    },
                    {
                      header: 'Task',
                      cell: (schedule) => (
                        <Mono>
                          {schedule.task_name} v{schedule.task_version}
                        </Mono>
                      ),
                    },
                    {
                      header: 'Cron (UTC)',
                      cell: (schedule) => (
                        <Mono className="whitespace-nowrap">{schedule.cron_expression}</Mono>
                      ),
                    },
                    {
                      header: 'Status',
                      cell: (schedule) => (
                        <StateBadge state={schedule.enabled ? 'ENABLED' : 'DISABLED'} />
                      ),
                    },
                    {
                      header: 'Next run (UTC)',
                      cell: (schedule) => <Time value={schedule.next_due_at} />,
                      from: 'md',
                    },
                    {
                      header: 'Queue',
                      cell: (schedule) => <Mono>{schedule.queue}</Mono>,
                      from: 'xl',
                    },
                    ...(can('schedules:manage') ? [actions] : []),
                  ]}
                />
                <Pagination
                  list={list}
                  nextCursor={page.next_cursor}
                  busy={schedules.isPlaceholderData}
                />
              </>
            ) : (
              <Empty title={enabled ? 'No schedule matches this filter.' : 'No schedules yet.'} />
            )
          }
        </Resource>
      </Panel>
      {creating && (
        <ScheduleDialog
          onClose={() => setCreating(false)}
          onSaved={(schedule) => void navigate(`/schedules/${schedule.id}`)}
        />
      )}
      {editing && (
        <ScheduleDialog
          schedule={editing}
          onClose={() => setEditing(null)}
          onSaved={() => setEditing(null)}
        />
      )}
    </>
  )
}
