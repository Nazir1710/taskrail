/** Every state has a word and an icon, so that colour is never the only difference. */
import {
  Ban,
  CircleCheck,
  CircleDashed,
  CircleX,
  Clock,
  Hourglass,
  LoaderCircle,
  PauseCircle,
  PowerOff,
  RotateCcw,
  SkipForward,
  TriangleAlert,
  type LucideIcon,
} from 'lucide-react'

import { cn } from './ui'

export interface Status {
  label: string
  icon: LucideIcon
  tone: string
}

const status = (label: string, icon: LucideIcon, tone: string): Status => ({ label, icon, tone })

const queued = 'text-state-queued'
const running = 'text-state-running'
const done = 'text-state-done'
const failed = 'text-state-failed'
const cancelled = 'text-state-cancelled'
const idle = 'text-state-idle'
const blocked = 'text-state-blocked'
const scheduled = 'text-state-scheduled'
const retry = 'text-state-retry'
const skipped = 'text-state-skipped'

export const JOB_STATES = [
  'BLOCKED',
  'READY',
  'RUNNING',
  'SUCCEEDED',
  'DEAD',
  'SKIPPED',
  'CANCELLED',
] as const

const STATUSES: Record<string, Status> = {
  BLOCKED: status('Blocked', PauseCircle, blocked),
  READY: status('Ready', CircleDashed, queued),
  RUNNING: status('Running', LoaderCircle, running),
  SUCCEEDED: status('Succeeded', CircleCheck, done),
  DEAD: status('Dead', CircleX, failed),
  SKIPPED: status('Skipped', SkipForward, skipped),
  CANCELLED: status('Cancelled', Ban, cancelled),
  FAILED: status('Failed', CircleX, failed),
  EXPIRED: status('Expired', Hourglass, retry),
  ALIVE: status('Alive', CircleCheck, done),
  LOST: status('Lost', TriangleAlert, failed),
  STOPPED: status('Stopped', PowerOff, idle),
  ENABLED: status('Enabled', CircleCheck, done),
  DISABLED: status('Disabled', PauseCircle, idle),
  ACTIVE: status('Active', CircleCheck, done),
  REVOKED: status('Revoked', Ban, idle),
}

interface JobLike {
  state: string
  available_at: string
  attempt_count: number
  cancel_requested_at?: string | null
}

/**
 * READY and RUNNING cover situations that an operator needs to tell apart. Which one applies
 * follows from the job's other fields; the browser's clock decides whether it is due.
 */
export function jobStatus(job: JobLike, now: number = Date.now()): Status {
  if (job.state === 'READY') {
    if (new Date(job.available_at).getTime() <= now) return status('Queued', CircleDashed, queued)
    return job.attempt_count
      ? status('Retry wait', RotateCcw, retry)
      : status('Scheduled', Clock, scheduled)
  }
  if (job.state === 'RUNNING' && job.cancel_requested_at) {
    return status('Cancelling', LoaderCircle, cancelled)
  }
  return stateStatus(job.state)
}

export const stateStatus = (state: string): Status =>
  STATUSES[state] ?? status(state, CircleDashed, idle)

export function Badge({ status: { label, icon: Icon, tone } }: { status: Status }) {
  return (
    <span className={cn('inline-flex items-center gap-1 font-medium whitespace-nowrap', tone)}>
      <Icon size={14} aria-hidden />
      {label}
    </span>
  )
}

export const StateBadge = ({ state }: { state: string }) => <Badge status={stateStatus(state)} />
export const JobBadge = ({ job }: { job: JobLike }) => <Badge status={jobStatus(job)} />
