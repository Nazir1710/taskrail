import { ArrowLeft, ChevronRight } from 'lucide-react'
import { useLayoutEffect, useRef, useState, type ReactNode } from 'react'
import { Link, useLocation, useNavigate, useNavigationType, type Location } from 'react-router'

import { NavigationContext, useDashboardNavigation, type Navigation } from './navigation-context'
import { Button } from './ui'

const LISTS = {
  '/': 'Overview',
  '/jobs': 'Jobs',
  '/workflows': 'Runs',
  '/workflows/definitions': 'Definitions',
  '/workers': 'Workers',
  '/schedules': 'Schedules',
  '/dead-letters': 'Dead letters',
  '/monitoring': 'Monitoring',
  '/access-keys': 'Access keys',
}

function nameOf(path: string) {
  if (Object.hasOwn(LISTS, path)) return LISTS[path as keyof typeof LISTS]
  if (path.endsWith('/history')) return 'Job history'
  if (path.startsWith('/jobs/')) return 'Job details'
  if (path.startsWith('/workflows/runs/')) return 'Workflow run'
  if (path.startsWith('/workflows/definitions/')) return 'Workflow definition'
  if (path.startsWith('/schedules/')) return 'Schedule details'
  return 'Previous page'
}

interface Trail {
  entries: Location[]
  index: number
  lists: Record<string, string>
}

function record(trail: Trail, location: Location, action: 'PUSH' | 'REPLACE' | 'POP'): Trail {
  const lists = Object.hasOwn(LISTS, location.pathname)
    ? { ...trail.lists, [location.pathname]: location.pathname + location.search }
    : trail.lists
  if (action === 'PUSH') {
    const entries = [...trail.entries.slice(0, trail.index + 1), location]
    return { entries, index: entries.length - 1, lists }
  }
  if (action === 'REPLACE') {
    const entries = trail.entries.slice()
    entries[trail.index] = location
    return { entries, index: trail.index, lists }
  }
  const index = trail.entries.findIndex((entry) => entry.key === location.key)
  return index < 0 ? { entries: [location], index: 0, lists } : { ...trail, index, lists }
}

export function NavigationProvider({ children }: { children: ReactNode }) {
  const location = useLocation()
  const action = useNavigationType()
  const [stored, setTrail] = useState(() =>
    record({ entries: [], index: 0, lists: {} }, location, 'POP'),
  )
  const trail =
    stored.entries[stored.index]?.key === location.key ? stored : record(stored, location, action)
  if (trail !== stored) setTrail(trail)

  const scroll = useRef(new Map<string, number>())
  const previous = useRef<Location | null>(null)
  useLayoutEffect(() => {
    const original = window.history.scrollRestoration
    window.history.scrollRestoration = 'manual'
    return () => {
      window.history.scrollRestoration = original
    }
  }, [])
  useLayoutEffect(() => {
    const last = previous.current
    previous.current = location
    const positions = scroll.current
    const save = () => positions.set(location.key, window.scrollY)
    window.addEventListener('scroll', save, { passive: true })

    let observer: ResizeObserver | undefined
    let timeout: ReturnType<typeof setTimeout> | undefined
    if (last && !(action === 'REPLACE' && last.pathname === location.pathname)) {
      const top = action === 'POP' ? (positions.get(location.key) ?? 0) : 0
      if (window.scrollY !== top) window.scrollTo(0, top)
      if (top > 0 && window.scrollY < top) {
        // A cache miss or a lazy page may need to render before it can scroll this far.
        observer = new ResizeObserver(() => {
          if (document.documentElement.scrollHeight - window.innerHeight < top) return
          observer?.disconnect()
          window.scrollTo(0, top)
        })
        observer.observe(document.body)
        timeout = setTimeout(() => observer?.disconnect(), 2000)
      }
    }
    return () => {
      window.removeEventListener('scroll', save)
      observer?.disconnect()
      clearTimeout(timeout)
    }
  }, [action, location])

  const backIndex = trail.entries.findLastIndex(
    (entry, index) => index < trail.index && entry.pathname !== location.pathname,
  )
  const nav: Navigation = {
    previous:
      backIndex < 0
        ? undefined
        : { pathname: trail.entries[backIndex]!.pathname, delta: backIndex - trail.index },
    listHref: (path) => trail.lists[path] ?? path,
  }
  return <NavigationContext value={nav}>{children}</NavigationContext>
}

export function DetailNavigation({ parent, current }: { parent: string; current: string }) {
  const navigate = useNavigate()
  const { previous, listHref } = useDashboardNavigation()
  const parentName = nameOf(parent)
  const backName = previous ? nameOf(previous.pathname) : parentName

  return (
    <div className="mb-3 flex flex-wrap items-center gap-x-3 gap-y-1">
      <Button
        variant="ghost"
        aria-label={`Back to ${backName}`}
        onClick={() => {
          // Only a history entry seen by this application qualifies for history navigation.
          if (previous) void navigate(previous.delta)
          else void navigate(parent, { replace: true })
        }}
      >
        <ArrowLeft size={16} aria-hidden /> Back
      </Button>
      <nav aria-label="Breadcrumb" className="min-w-0 text-xs text-muted">
        <ol className="flex flex-wrap items-center gap-1.5">
          <li>
            <Link className="link" to={listHref(parent)}>
              {parentName}
            </Link>
          </li>
          <li className="flex items-center gap-1.5" aria-current="page">
            <ChevronRight size={13} aria-hidden /> {current}
          </li>
        </ol>
      </nav>
    </div>
  )
}
