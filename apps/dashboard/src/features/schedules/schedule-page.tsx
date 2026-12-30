import { useState } from 'react'
import { Link, useParams } from 'react-router'

import { useOccurrences, useSchedule } from '../../api/queries'
import type { Schedule } from '../../api/types'
import {
  DataTable,
  Details,
  Empty,
  Identifier,
  Mono,
  PageHeader,
  Panel,
  Time,
} from '../../components/display'
import { Resource } from '../../components/feedback'
import { Pagination, useListParams } from '../../components/list-controls'
import { DetailNavigation } from '../../components/navigation'
import { StateBadge } from '../../components/state-badge'
import { Button } from '../../components/ui'
import { formatSeconds, shortId } from '../../lib/format'
import { useCan } from '../../session/context'
import { ScheduleDialog } from './schedule-dialog'
import { ScheduleToggle } from './schedule-toggle'

export function SchedulePage() {
  const { scheduleId = '' } = useParams()
  const schedule = useSchedule(scheduleId)
  return (
    <>
      <DetailNavigation parent="/schedules" current="Schedule details" />
      <Resource query={schedule}>
        {(data) => <ScheduleView key={data.id} schedule={data} />}
      </Resource>
    </>
  )
}

function ScheduleView({ schedule }: { schedule: Schedule }) {
  const can = useCan()
  const [editing, setEditing] = useState(false)
  const list = useListParams()
  const occurrences = useOccurrences(schedule.id, { limit: 25, cursor: list.cursor })
  return (
    <>
      <PageHeader
        title={
          <>
            Schedule <Mono className="text-lg">{shortId(schedule.id)}</Mono>
          </>
        }
        actions={
          can('schedules:manage') && (
            <>
              <Button onClick={() => setEditing(true)}>Edit</Button>
              <ScheduleToggle schedule={schedule} />
            </>
          )
        }
      >
        <StateBadge state={schedule.enabled ? 'ENABLED' : 'DISABLED'} />
      </PageHeader>
      <div className="grid gap-4 xl:grid-cols-2">
        <Panel title="Definition">
          <Details
            items={[
              ['ID', <Identifier id={schedule.id} full />],
              [
                'Task',
                <Mono>
                  {schedule.task_name} v{schedule.task_version}
                </Mono>,
              ],
              ['Cron (UTC)', <Mono>{schedule.cron_expression}</Mono>],
              ['Next run (UTC)', <Time value={schedule.next_due_at} />],
              ['Misfire grace', formatSeconds(schedule.misfire_grace_seconds)],
              ['Queue', <Mono>{schedule.queue}</Mono>],
              ['Priority', schedule.priority],
              ['Attempts', schedule.max_attempts],
              ['Timeout', formatSeconds(schedule.timeout_seconds)],
              ['Created', <Time value={schedule.created_at} />],
              ['Updated', <Time value={schedule.updated_at} />],
            ]}
          />
          <p className="mt-3 text-muted">
            Disabling this schedule stops new jobs. It does not cancel jobs already created.
          </p>
        </Panel>
        <Panel title="Jobs created">
          <Resource query={occurrences}>
            {(page) =>
              page.items.length ? (
                <>
                  <DataTable
                    label="Occurrences"
                    rows={page.items}
                    rowKey={(occurrence) => occurrence.job_id}
                    columns={[
                      {
                        header: 'Scheduled for',
                        cell: (occurrence) => <Time value={occurrence.scheduled_for} />,
                      },
                      {
                        header: 'Job',
                        cell: (occurrence) => (
                          <Link className="link" to={`/jobs/${occurrence.job_id}`}>
                            <Mono>{shortId(occurrence.job_id)}</Mono>
                          </Link>
                        ),
                      },
                    ]}
                  />
                  <Pagination
                    list={list}
                    nextCursor={page.next_cursor}
                    busy={occurrences.isPlaceholderData}
                  />
                </>
              ) : (
                <Empty title="No job was created yet." />
              )
            }
          </Resource>
        </Panel>
      </div>
      {editing && (
        <ScheduleDialog
          schedule={schedule}
          onClose={() => setEditing(false)}
          onSaved={() => setEditing(false)}
        />
      )}
    </>
  )
}
