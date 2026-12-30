import { NavLink } from 'react-router'

import { useDashboardNavigation } from '../../components/navigation-context'
import { cn } from '../../components/ui'

const TABS = [
  { to: '/workflows', label: 'Runs' },
  { to: '/workflows/definitions', label: 'Definitions' },
]

export function WorkflowTabs() {
  const { listHref } = useDashboardNavigation()
  return (
    <nav aria-label="Workflow sections" className="mb-4 flex gap-4 border-b border-line">
      {TABS.map((tab) => (
        <NavLink
          key={tab.to}
          to={listHref(tab.to)}
          end
          className={({ isActive }) =>
            cn(
              '-mb-px border-b-2 px-1 py-2 font-medium',
              isActive ? 'border-accent text-ink' : 'border-transparent text-muted hover:text-ink',
            )
          }
        >
          {tab.label}
        </NavLink>
      ))}
    </nav>
  )
}
