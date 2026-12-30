/** The attempts and events of one job, oldest first. */
import { useAttempts, useJobEvents } from '../../api/queries'
import type { Attempt } from '../../api/types'
import {
  Age,
  DataTable,
  Empty,
  Identifier,
  Loading,
  Mono,
  Time,
  type Column,
} from '../../components/display'
import { LoadError } from '../../components/feedback'
import { StateBadge } from '../../components/state-badge'
import { Button } from '../../components/ui'

interface More {
  hasNextPage: boolean
  isFetchingNextPage: boolean
  fetchNextPage: () => unknown
}

function MoreButton({ query }: { query: More }) {
  if (!query.hasNextPage) return null
  return (
    <Button
      variant="ghost"
      className="mt-2"
      disabled={query.isFetchingNextPage}
      onClick={() => void query.fetchNextPage()}
    >
      {query.isFetchingNextPage ? 'Loading…' : 'Load more'}
    </Button>
  )
}

const times: Column<Attempt> = {
  header: 'Claimed, finished',
  from: 'md',
  cell: (attempt) => (
    <>
      <p>
        <Time value={attempt.claimed_at} />
      </p>
      <p>
        <Time value={attempt.finished_at} />
      </p>
    </>
  ),
}

export function Attempts({ jobId, compact = false }: { jobId: string; compact?: boolean }) {
  const query = useAttempts(jobId)
  if (!query.data) {
    return query.error ? <LoadError error={query.error} /> : <Loading />
  }
  const attempts = query.data.pages.flatMap((page) => page.items)
  if (!attempts.length) return <Empty title="No attempt yet." />
  return (
    <>
      <DataTable
        label="Attempts"
        rows={attempts}
        rowKey={(attempt) => String(attempt.attempt_no)}
        columns={[
          { header: 'No.', cell: (attempt) => attempt.attempt_no },
          {
            header: 'Outcome',
            cell: (attempt) => (
              <>
                <StateBadge state={attempt.outcome ?? 'RUNNING'} />
                {/* A narrow panel has no room for a column of times. */}
                {compact && (
                  <p className="text-xs text-muted">
                    <Age value={attempt.finished_at ?? attempt.claimed_at} />
                  </p>
                )}
              </>
            ),
          },
          {
            header: 'Failure',
            cell: (attempt) =>
              attempt.error_code ? (
                <>
                  <Mono>{attempt.error_code}</Mono>
                  {attempt.error_detail && <p className="text-muted">{attempt.error_detail}</p>}
                </>
              ) : (
                '—'
              ),
          },
          {
            header: 'Worker',
            cell: (attempt) => <Identifier id={attempt.worker_id} />,
            from: compact ? undefined : 'sm',
          },
          ...(compact ? [] : [times]),
        ]}
      />
      <MoreButton query={query} />
    </>
  )
}

/** The safe fields that the API stores with an event. */
export function EventMetadata({ metadata }: { metadata: Record<string, unknown> }) {
  const fields = Object.entries(metadata)
  if (!fields.length) return null
  return (
    <p className="flex flex-wrap gap-x-4 text-xs">
      {fields.map(([key, value]) => (
        <span key={key} className="min-w-0 break-all">
          <span className="text-muted">{key}</span>{' '}
          <Mono>{typeof value === 'string' ? value : JSON.stringify(value)}</Mono>
        </span>
      ))}
    </p>
  )
}

export function Events({ jobId }: { jobId: string }) {
  const query = useJobEvents(jobId)
  if (!query.data) {
    return query.error ? <LoadError error={query.error} /> : <Loading />
  }
  const events = query.data.pages.flatMap((page) => page.items)
  return (
    <>
      <ol aria-label="Events" className="flex flex-col">
        {events.map((event) => (
          <li key={event.sequence} className="border-b border-line py-1.5 last:border-0">
            <div className="flex flex-wrap items-baseline justify-between gap-x-3">
              <Mono>{event.event_type}</Mono>
              <span className="text-xs text-muted">
                <Time value={event.occurred_at} />
              </span>
            </div>
            <EventMetadata metadata={event.metadata} />
          </li>
        ))}
      </ol>
      <MoreButton query={query} />
    </>
  )
}
