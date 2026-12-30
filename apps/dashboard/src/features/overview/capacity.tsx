export function Capacity({ active, slots }: { active: number; slots: number }) {
  if (!slots) return <p className="mb-3 text-muted">No live worker offers a slot.</p>
  return (
    <div className="mb-3">
      <p className="mb-1">
        <span className="text-2xl font-semibold">{active}</span>
        <span className="text-muted"> of {slots} slots busy</span>
      </p>
      <div
        role="meter"
        aria-label="Busy worker slots"
        aria-valuemin={0}
        aria-valuemax={slots}
        aria-valuenow={active}
        className="h-2 overflow-hidden rounded-full bg-accent/20"
      >
        <div
          className="h-full rounded-full bg-accent"
          style={{ width: `${Math.min(100, (active / slots) * 100)}%` }}
        />
      </div>
    </div>
  )
}
