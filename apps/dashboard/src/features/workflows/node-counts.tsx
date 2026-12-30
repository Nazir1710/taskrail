/** How many nodes of a run are in each state. */
import { stateStatus } from '../../components/state-badge'
import { cn } from '../../components/ui'

export function NodeCounts({ counts }: { counts: Record<string, number | undefined> }) {
  return (
    <span className="flex flex-wrap gap-x-2 gap-y-0.5">
      {Object.entries(counts).map(([state, count]) => {
        const { label, icon: Icon, tone } = stateStatus(state)
        return (
          <span
            key={state}
            className="inline-flex items-center gap-1 whitespace-nowrap"
            title={label}
          >
            <Icon size={13} className={cn(tone)} aria-hidden />
            {count}
            <span className="sr-only">{label}</span>
          </span>
        )
      })}
    </span>
  )
}
