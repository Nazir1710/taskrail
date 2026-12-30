/** The frame of every page: navigation, connection state and theme. */
import * as Radix from '@radix-ui/react-dialog'
import {
  Activity,
  CalendarClock,
  Cpu,
  GitFork,
  Inbox,
  KeyRound,
  LayoutDashboard,
  ListChecks,
  Menu,
  Moon,
  PanelLeftClose,
  PanelLeftOpen,
  Sun,
} from 'lucide-react'
import { useEffect, useRef, useState, type ReactNode } from 'react'
import { NavLink, useLocation } from 'react-router'

import { currentTheme, setTheme } from '../lib/theme'
import { useConnection, type Connection } from '../live/context'
import { Account } from '../session/account'
import { useCan } from '../session/context'
import { Notice } from './display'
import { useDashboardNavigation } from './navigation-context'
import { Button, cn } from './ui'

const PAGES = [
  { to: '/', label: 'Overview', icon: LayoutDashboard },
  { to: '/jobs', label: 'Jobs', icon: ListChecks },
  { to: '/workflows', label: 'Workflows', icon: GitFork },
  { to: '/workers', label: 'Workers', icon: Cpu },
  { to: '/schedules', label: 'Schedules', icon: CalendarClock },
  { to: '/dead-letters', label: 'Dead letters', icon: Inbox },
  { to: '/monitoring', label: 'Monitoring', icon: Activity },
]
const ACCESS_KEYS = { to: '/access-keys', label: 'Access keys', icon: KeyRound }

const STATUS: Record<Connection['status'], { label: string; dot: string; notice?: string }> = {
  connecting: { label: 'Connecting', dot: 'bg-muted' },
  live: { label: 'Live', dot: 'bg-state-done' },
  polling: { label: 'Polling', dot: 'bg-state-retry' },
  database: {
    label: 'Database unavailable',
    dot: 'bg-state-failed',
    notice: 'The API cannot reach its database.',
  },
  schema: {
    label: 'Schema mismatch',
    dot: 'bg-state-failed',
    notice: 'The database schema does not match this version of the API. Run the migrations.',
  },
  unreachable: {
    label: 'Unreachable',
    dot: 'bg-state-failed',
    notice: 'The TaskRail API cannot be reached.',
  },
}

function Logo({ compact }: { compact?: boolean }) {
  return (
    <span className="flex items-center gap-2 font-semibold tracking-tight">
      <img src="/favicon.svg" alt="" width={24} height={24} />
      <span className={cn(compact && 'sr-only')}>TaskRail</span>
    </span>
  )
}

function Navigation({ compact, onNavigate }: { compact?: boolean; onNavigate?: () => void }) {
  const { listHref } = useDashboardNavigation()
  const can = useCan()
  const pages = can('credentials:manage') ? [...PAGES, ACCESS_KEYS] : PAGES
  return (
    <nav aria-label="Main">
      <ul className="flex flex-col gap-0.5">
        {pages.map(({ to, label, icon: Icon }) => (
          <li key={to}>
            <NavLink
              to={listHref(to)}
              end={to === '/'}
              onClick={onNavigate}
              title={compact ? label : undefined}
              className={({ isActive }) =>
                cn(
                  'flex min-h-9 items-center gap-2.5 rounded-md px-2.5 font-medium',
                  compact && 'justify-center',
                  isActive
                    ? 'bg-raised text-ink shadow-[inset_2px_0_0_var(--accent)]'
                    : 'text-muted hover:bg-raised hover:text-ink',
                )
              }
            >
              <Icon size={17} aria-hidden />
              <span className={cn(compact && 'sr-only')}>{label}</span>
            </NavLink>
          </li>
        ))}
      </ul>
    </nav>
  )
}

function ThemeToggle() {
  const [theme, setState] = useState(currentTheme)
  const next = theme === 'dark' ? 'light' : 'dark'
  return (
    <Button
      variant="ghost"
      aria-label={`Use the ${next} theme`}
      onClick={() => {
        setTheme(next)
        setState(next)
      }}
    >
      {theme === 'dark' ? <Sun size={16} aria-hidden /> : <Moon size={16} aria-hidden />}
    </Button>
  )
}

export function Shell({ children }: { children: ReactNode }) {
  const [compact, setCompact] = useState(
    () => localStorage.getItem('taskrail.sidebar') === 'compact',
  )
  const [drawer, setDrawer] = useState(false)
  const { status } = useConnection()
  const { pathname } = useLocation()
  const main = useRef<HTMLElement>(null)
  const visited = useRef(pathname)

  // After navigating, move focus to the new page so that keyboard users start there.
  useEffect(() => {
    if (visited.current === pathname) return
    visited.current = pathname
    main.current?.focus({ preventScroll: true })
  }, [pathname])

  const current = STATUS[status]
  const toggle = () => {
    localStorage.setItem('taskrail.sidebar', compact ? 'full' : 'compact')
    setCompact(!compact)
  }
  return (
    <div className="flex min-h-dvh">
      <a
        href="#content"
        className="sr-only z-50 rounded-md bg-accent px-3 py-2 text-accent-ink focus:not-sr-only focus:fixed focus:top-2 focus:left-2"
      >
        Skip to content
      </a>
      <aside
        className={cn(
          'sticky top-0 hidden h-dvh shrink-0 flex-col gap-4 border-r border-line bg-surface p-3 md:flex',
          compact ? 'w-16' : 'w-52',
        )}
      >
        <div className={cn('flex h-8 items-center', compact ? 'justify-center' : 'px-1.5')}>
          <Logo compact={compact} />
        </div>
        <Navigation compact={compact} />
        <div className="mt-auto">
          <Account compact={compact} />
        </div>
        <Button
          variant="ghost"
          className={cn(!compact && 'justify-start')}
          onClick={toggle}
          aria-expanded={!compact}
          aria-label={compact ? 'Expand the sidebar' : 'Collapse the sidebar'}
        >
          {compact ? (
            <PanelLeftOpen size={16} aria-hidden />
          ) : (
            <>
              <PanelLeftClose size={16} aria-hidden /> Collapse
            </>
          )}
        </Button>
      </aside>
      <div className="flex min-w-0 flex-1 flex-col">
        <header className="sticky top-0 z-30 flex h-14 items-center gap-2 border-b border-line bg-surface px-3 sm:px-5">
          <Radix.Root open={drawer} onOpenChange={setDrawer}>
            <Radix.Trigger asChild>
              <Button variant="ghost" className="md:hidden" aria-label="Open the navigation">
                <Menu size={18} aria-hidden />
              </Button>
            </Radix.Trigger>
            <Radix.Portal>
              <Radix.Overlay className="fixed inset-0 z-40 bg-black/60" />
              <Radix.Content
                aria-describedby={undefined}
                className="fixed inset-y-0 left-0 z-50 flex w-64 max-w-[85vw] flex-col gap-4 border-r border-line bg-surface p-3"
              >
                <Radix.Title className="px-1.5 pt-1">
                  <Logo />
                </Radix.Title>
                <Navigation onNavigate={() => setDrawer(false)} />
                <Account />
              </Radix.Content>
            </Radix.Portal>
          </Radix.Root>
          <span className="md:hidden">
            <Logo />
          </span>
          <div className="ml-auto flex items-center gap-2">
            <span
              role="status"
              aria-label="Connection"
              className="flex items-center gap-1.5 text-xs text-muted"
            >
              <span className={cn('size-2 rounded-full', current.dot)} aria-hidden />
              {current.label}
            </span>
            <ThemeToggle />
          </div>
        </header>
        <main
          id="content"
          ref={main}
          tabIndex={-1}
          className="min-w-0 flex-1 p-3 outline-none sm:p-5"
        >
          {current.notice && (
            <Notice tone="error" className="mb-4">
              {current.notice} What is shown may be out of date.
            </Notice>
          )}
          {children}
        </main>
      </div>
    </div>
  )
}
