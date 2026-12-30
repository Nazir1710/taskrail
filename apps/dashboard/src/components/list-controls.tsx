/** Filters and pages of a list, kept in the address so that reload and Back keep them. */
import { ChevronLeft, ChevronRight } from 'lucide-react'
import { useSearchParams } from 'react-router'

import { Button } from './ui'

export function useListParams() {
  const [params, setParams] = useSearchParams()
  // The API pages with cursors that only point forward. Earlier ones are remembered here.
  const cursors = (params.get('page') ?? '').split(',').filter(Boolean)
  return {
    get: (name: string) => params.get(name) ?? '',
    cursor: cursors.at(-1),
    page: cursors.length + 1,
    set(changes: Record<string, string>) {
      setParams(
        (current) => {
          const next = new URLSearchParams(current)
          next.delete('page')
          for (const [name, value] of Object.entries(changes)) {
            if (value) next.set(name, value)
            else next.delete(name)
          }
          return next
        },
        { replace: true },
      )
    },
    go(stack: string[]) {
      setParams((current) => {
        const next = new URLSearchParams(current)
        if (stack.length) next.set('page', stack.join(','))
        else next.delete('page')
        return next
      })
    },
    cursors,
  }
}

export function Pagination({
  list,
  nextCursor,
  busy,
}: {
  list: ReturnType<typeof useListParams>
  nextCursor: string | null | undefined
  busy?: boolean
}) {
  if (list.page === 1 && !nextCursor) return null
  return (
    <nav aria-label="Pages" className="mt-3 flex items-center justify-end gap-2">
      <span className="text-muted">Page {list.page}</span>
      <Button disabled={list.page === 1} onClick={() => list.go(list.cursors.slice(0, -1))}>
        <ChevronLeft size={15} aria-hidden /> Newer
      </Button>
      <Button
        disabled={!nextCursor || busy}
        onClick={() => nextCursor && list.go([...list.cursors, nextCursor])}
      >
        Older <ChevronRight size={15} aria-hidden />
      </Button>
    </nav>
  )
}

export function ClearFilters({ onClear, disabled }: { onClear: () => void; disabled?: boolean }) {
  return (
    <Button variant="ghost" onClick={onClear} disabled={disabled}>
      Clear filters
    </Button>
  )
}
