import { useState } from 'react'

import { useAction } from '../../api/actions'
import { updateSchedule } from '../../api/endpoints'
import type { Schedule } from '../../api/types'
import { Mono } from '../../components/display'
import { ConfirmDialog } from '../../components/feedback'
import { Button } from '../../components/ui'
import { shortId } from '../../lib/format'

export function ScheduleToggle({ schedule }: { schedule: Schedule }) {
  const [open, setOpen] = useState<boolean | null>(null)
  const action = useAction(
    (enabled: boolean) => updateSchedule(schedule.id, { enabled }),
    () => setOpen(null),
  )
  // The choice is kept while the dialog is open, even if a refresh changes the schedule.
  const enable = open ?? !schedule.enabled
  const verb = enable ? 'Enable' : 'Disable'
  return (
    <>
      <Button
        onClick={() => setOpen(!schedule.enabled)}
        aria-label={`${schedule.enabled ? 'Disable' : 'Enable'} schedule ${shortId(schedule.id)}`}
      >
        {schedule.enabled ? 'Disable' : 'Enable'}
      </Button>
      <ConfirmDialog
        open={open !== null}
        title={`${verb} this schedule?`}
        confirm={`${verb} schedule`}
        action={action}
        onConfirm={() => action.submit(enable)}
        onClose={() => setOpen(null)}
      >
        {enable ? (
          <>
            <Mono>{schedule.task_name}</Mono> will be submitted again from the next time that
            matches <Mono>{schedule.cron_expression}</Mono> (UTC). Times that passed while it was
            disabled are not made up.
          </>
        ) : (
          <>
            No further jobs will be created.{' '}
            <strong>Jobs that already exist are not cancelled</strong>; cancel them on the Jobs page
            if they should not run.
          </>
        )}
      </ConfirmDialog>
    </>
  )
}
