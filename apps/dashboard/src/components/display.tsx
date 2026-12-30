/** Ways of showing data: panels, tables, identifiers, times and the states around them. */
import { Check, Copy } from 'lucide-react'
import { useState, type ReactNode } from 'react'

import { formatRelative, formatTime, shortId } from '../lib/format'
import { Button, cn } from './ui'

export function PageHeader({
  title,
  children,
  actions,
}: {
  title: ReactNode
  children?: ReactNode
  actions?: ReactNode
}) {
  return (
    <header className="mb-5 flex flex-wrap items-start justify-between gap-3">
      <div className="min-w-0">
        <h1 className="text-xl font-semibold tracking-tight break-words">{title}</h1>
        {children && <div className="mt-1 text-muted">{children}</div>}
      </div>
      {actions && <div className="flex flex-wrap gap-2">{actions}</div>}
    </header>
  )
}

export function Panel({
  title,
  actions,
  children,
  className,
}: {
  title: string
  actions?: ReactNode
  children: ReactNode
  className?: string
}) {
  return (
    <section
      aria-label={title}
      className={cn('min-w-0 rounded-lg border border-line bg-surface', className)}
    >
      <div className="flex min-h-11 flex-wrap items-center justify-between gap-2 border-b border-line px-4 py-1.5">
        <h2 className="text-sm font-semibold">{title}</h2>
        {actions}
      </div>
      <div className="p-4">{children}</div>
    </section>
  )
}

export interface Column<T> {
  header: string
  cell: (row: T) => ReactNode
  /** Hidden below this width, where the other columns matter more. */
  from?: 'sm' | 'md' | 'lg' | 'xl'
  className?: string
}

const FROM = {
  sm: 'hidden sm:table-cell',
  md: 'hidden md:table-cell',
  lg: 'hidden lg:table-cell',
  xl: 'hidden xl:table-cell',
}

export function DataTable<T>({
  label,
  rows,
  columns,
  rowKey,
}: {
  label: string
  rows: readonly T[]
  columns: Column<T>[]
  rowKey: (row: T) => string
}) {
  return (
    // Focusable so that a table wider than the screen can be scrolled with the keyboard.
    <div className="overflow-x-auto" tabIndex={0} role="region" aria-label={`${label} table`}>
      <table className="w-full border-collapse text-left">
        <caption className="sr-only">{label}</caption>
        <thead>
          <tr className="border-b border-line text-xs text-muted">
            {columns.map((column) => (
              <th
                key={column.header}
                scope="col"
                className={cn('px-2 py-2 font-medium first:pl-0', column.from && FROM[column.from])}
              >
                {column.header}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.map((row) => (
            <tr key={rowKey(row)} className="border-b border-line align-top last:border-0">
              {columns.map((column) => (
                <td
                  key={column.header}
                  className={cn(
                    'px-2 py-2 first:pl-0',
                    column.from && FROM[column.from],
                    column.className,
                  )}
                >
                  {column.cell(row)}
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}

export function Details({ items }: { items: [string, ReactNode][] }) {
  return (
    <dl className="grid grid-cols-[auto_minmax(0,1fr)] gap-x-4 gap-y-1.5">
      {items.map(([name, value]) => (
        <div key={name} className="contents">
          <dt className="text-muted">{name}</dt>
          <dd className="min-w-0 break-words [&_time]:whitespace-normal">{value}</dd>
        </div>
      ))}
    </dl>
  )
}

export function Mono({ children, className }: { children: ReactNode; className?: string }) {
  return <span className={cn('font-mono text-[0.8125rem]', className)}>{children}</span>
}

export function Identifier({
  id,
  full = false,
  label = `Copy ${id}`,
}: {
  id: string
  full?: boolean
  label?: string
}) {
  const [copied, setCopied] = useState(false)
  return (
    <span className="inline-flex items-center gap-1">
      <Mono className={full ? 'break-all' : 'whitespace-nowrap'}>
        <span title={id}>{full ? id : shortId(id)}</span>
      </Mono>
      <button
        type="button"
        className="cursor-pointer rounded p-1 text-muted hover:text-ink"
        aria-label={label}
        onClick={() => {
          void navigator.clipboard?.writeText(id).then(() => {
            setCopied(true)
            setTimeout(() => setCopied(false), 1500)
          })
        }}
      >
        {copied ? <Check size={13} aria-hidden /> : <Copy size={13} aria-hidden />}
      </button>
    </span>
  )
}

export function Time({ value }: { value: string | null | undefined }) {
  if (!value) return <span className="text-muted">—</span>
  return (
    <time
      dateTime={value}
      title={formatRelative(value)}
      className="tabular-nums sm:whitespace-nowrap"
    >
      {formatTime(value)}
    </time>
  )
}

/** For narrow lists: how long ago, with the exact time on hover. */
export function Age({ value }: { value: string }) {
  return (
    <time dateTime={value} title={formatTime(value)} className="whitespace-nowrap">
      {formatRelative(value)}
    </time>
  )
}

const JSON_PREVIEW = 4000

/** Shows stored JSON as text. React escapes it, so it is never interpreted as markup. */
export function JsonView({ value, label }: { value: unknown; label: string }) {
  const [all, setAll] = useState(false)
  const text = JSON.stringify(value, null, 2) ?? 'null'
  const long = text.length > JSON_PREVIEW
  return (
    <div>
      <pre
        tabIndex={0}
        aria-label={label}
        className="max-h-96 overflow-auto rounded-md bg-raised p-3 font-mono text-xs leading-5 whitespace-pre-wrap break-words"
      >
        {long && !all ? `${text.slice(0, JSON_PREVIEW)}…` : text}
      </pre>
      {long && (
        <Button variant="ghost" className="mt-1" onClick={() => setAll(!all)}>
          {all ? 'Show less' : `Show all ${text.length.toLocaleString()} characters`}
        </Button>
      )}
    </div>
  )
}

export function Empty({ title, children }: { title: string; children?: ReactNode }) {
  return (
    <div className="py-8 text-center">
      <p className="font-medium">{title}</p>
      {children && <div className="mt-1 text-muted">{children}</div>}
    </div>
  )
}

export function Loading({ label = 'Loading' }: { label?: string }) {
  return (
    <p role="status" className="py-8 text-center text-muted">
      {label}…
    </p>
  )
}

export function Notice({
  tone = 'info',
  children,
  className,
}: {
  tone?: 'info' | 'warn' | 'error' | 'success'
  children: ReactNode
  className?: string
}) {
  const tones = {
    info: 'border-line-strong',
    warn: 'border-warn',
    error: 'border-state-failed',
    success: 'border-state-done',
  }
  return (
    <div
      role={tone === 'error' || tone === 'warn' ? 'alert' : 'status'}
      className={cn(
        'rounded-md border border-l-4 bg-surface px-3 py-2 break-words',
        tones[tone],
        className,
      )}
    >
      {children}
    </div>
  )
}
