/** What the operator sees while data loads, when it fails and after a change. */
import type { UseQueryResult } from '@tanstack/react-query'
import type { ReactNode } from 'react'

import type { Action } from '../api/actions'
import { ApiError, outcomeUnknown } from '../api/client'
import { formatTime } from '../lib/format'
import { Loading, Notice } from './display'
import { Dialog } from './dialog'
import { Button, cn } from './ui'

export function errorText(error: unknown): string {
  return error instanceof Error ? error.message : 'Something went wrong.'
}

function ErrorDetails({ error }: { error: unknown }) {
  if (!(error instanceof ApiError)) return null
  return (
    <>
      {error.details.length > 0 && (
        <ul className="mt-1 list-disc pl-5">
          {error.details.map((detail, index) => (
            <li key={index}>
              {detail.loc?.filter((part) => part !== 'body').join('.') || 'Request'}:{' '}
              {detail.message}
            </li>
          ))}
        </ul>
      )}
      {(error.code || error.requestId) && (
        <p className="mt-1 font-mono text-xs text-muted">
          {[error.code, error.requestId && `request ${error.requestId}`]
            .filter(Boolean)
            .join(' · ')}
        </p>
      )}
    </>
  )
}

export function LoadError({ error, onRetry }: { error: unknown; onRetry?: () => void }) {
  return (
    <Notice tone="error">
      <p className="font-medium">Could not load this data.</p>
      <p>{errorText(error)}</p>
      <ErrorDetails error={error} />
      {onRetry && (
        <Button className="mt-2" onClick={onRetry}>
          Try again
        </Button>
      )}
    </Notice>
  )
}

/** Shows data when there is any, also when the latest attempt to refresh it failed. */
export function Resource<T>({
  query,
  children,
}: {
  query: UseQueryResult<T>
  children: (data: T) => ReactNode
}) {
  if (query.data === undefined) {
    return query.error ? (
      <LoadError error={query.error} onRetry={() => void query.refetch()} />
    ) : (
      <Loading />
    )
  }
  // Subscribe to every successful snapshot, including identical rows whose due times passed.
  const updatedAt = query.dataUpdatedAt
  return (
    <>
      {query.error && (
        <Notice tone="warn" className="mb-3">
          Refreshing failed: {errorText(query.error)} Showing data from{' '}
          {formatTime(new Date(updatedAt).toISOString())}.
        </Notice>
      )}
      {query.isPlaceholderData && (
        <p role="status" className="mb-2 text-sm text-muted">
          Updating results…
        </p>
      )}
      <div
        aria-busy={query.isPlaceholderData || undefined}
        inert={query.isPlaceholderData || undefined}
        className={cn(query.isPlaceholderData && 'opacity-60')}
      >
        {children(query.data)}
      </div>
    </>
  )
}

/**
 * The result of a change that did not succeed. `replayable` means the request carried an
 * idempotency key or is otherwise safe to send again unchanged.
 */
export function ActionFeedback({
  action,
  replayable,
}: {
  action: Action<never, unknown>
  replayable?: string
}) {
  if (!action.error) return null
  if (!outcomeUnknown(action.error)) {
    return (
      <Notice tone="error" className="mt-3">
        <p className="font-medium">The request was refused. Nothing changed.</p>
        <p>{errorText(action.error)}</p>
        <ErrorDetails error={action.error} />
      </Notice>
    )
  }
  return (
    <Notice tone="warn" className="mt-3">
      <p className="font-medium">It is not known whether the change was made.</p>
      <p>
        {errorText(action.error)} {replayable ?? 'Check the current state before trying again.'}
      </p>
      <ErrorDetails error={action.error} />
      <div className="mt-2 flex flex-wrap gap-2">
        {replayable && (
          <Button onClick={action.resend} disabled={action.pending}>
            {action.pending ? 'Sending…' : 'Send the same request again'}
          </Button>
        )}
        <Button variant="ghost" onClick={action.reset} disabled={action.pending}>
          Dismiss
        </Button>
      </div>
    </Notice>
  )
}

/** True while the form must not send a new request on top of one with an unknown outcome. */
export const unsettled = (action: Action<never, unknown>) =>
  action.pending || (action.error !== null && outcomeUnknown(action.error))

/** Asks before a change that cannot be undone. */
export function ConfirmDialog({
  open,
  title,
  confirm,
  children,
  action,
  replayable,
  onConfirm,
  onClose,
}: {
  open: boolean
  title: string
  confirm: string
  children: ReactNode
  action: Action<never, unknown>
  replayable?: string
  onConfirm: () => void
  onClose: () => void
}) {
  const close = () => {
    if (action.pending) return
    action.reset()
    onClose()
  }
  return (
    <Dialog open={open} onClose={close} title={title} description={children}>
      <ActionFeedback action={action} replayable={replayable} />
      <div className="mt-4 flex justify-end gap-2">
        <Button onClick={close} disabled={action.pending}>
          Keep as it is
        </Button>
        <Button variant="danger" onClick={onConfirm} disabled={unsettled(action)}>
          {action.pending ? 'Sending…' : confirm}
        </Button>
      </div>
    </Dialog>
  )
}
