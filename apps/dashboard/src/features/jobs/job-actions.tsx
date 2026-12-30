/** Cancelling and redriving a job, each after confirmation. */
import { useState } from 'react'
import { useNavigate } from 'react-router'

import { useAction } from '../../api/actions'
import { cancelJob, redriveJob } from '../../api/endpoints'
import type { Job } from '../../api/types'
import { Mono } from '../../components/display'
import { ConfirmDialog } from '../../components/feedback'
import { Button } from '../../components/ui'
import { shortId } from '../../lib/format'
import { useCan } from '../../session/context'

export function CancelJobButton({ job }: { job: { id: string; state: string } }) {
  const can = useCan()
  const [open, setOpen] = useState(false)
  const action = useAction(
    (id: string) => cancelJob(id),
    () => setOpen(false),
  )
  if (!can('jobs:cancel')) return null
  return (
    <>
      <Button variant="danger" onClick={() => setOpen(true)}>
        Cancel job
      </Button>
      <ConfirmDialog
        open={open}
        title="Cancel this job?"
        confirm="Cancel job"
        action={action}
        onConfirm={() => action.submit(job.id)}
        onClose={() => setOpen(false)}
      >
        Job <Mono>{shortId(job.id)}</Mono> cannot be resumed.{' '}
        {job.state === 'RUNNING'
          ? 'It is running: the handler stops when its worker notices the request, and effects it already had remain.'
          : 'It has not started and will not run.'}
      </ConfirmDialog>
    </>
  )
}

export function RedriveButton({ jobId, compact }: { jobId: string; compact?: boolean }) {
  const can = useCan()
  const [open, setOpen] = useState(false)
  const navigate = useNavigate()
  const action = useAction<string, Job>(redriveJob, (job) => {
    setOpen(false)
    void navigate(`/jobs/${job.id}`)
  })
  if (!can('jobs:redrive')) return null
  return (
    <>
      <Button
        onClick={() => setOpen(true)}
        aria-label={compact ? `Redrive job ${shortId(jobId)}` : undefined}
      >
        Redrive
      </Button>
      <ConfirmDialog
        open={open}
        title="Run this job again?"
        confirm="Redrive job"
        action={action}
        replayable="Sending the same request again cannot create a second job: it carries the same idempotency key."
        onConfirm={() => action.submit(jobId)}
        onClose={() => setOpen(false)}
      >
        A new job is created with the same task and input and a fresh attempt budget. Effects the
        failed job already had can happen again. <Mono>{shortId(jobId)}</Mono> stays as it is.
      </ConfirmDialog>
    </>
  )
}
