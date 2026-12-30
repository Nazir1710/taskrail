/** Times are shown in UTC, the time zone that schedules and the API use. */
export function formatTime(value: string | null | undefined): string {
  if (!value) return '—'
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return '—'
  return `${date.toISOString().slice(0, 19).replace('T', ' ')} UTC`
}

export function formatRelative(value: string, now: number = Date.now()): string {
  const seconds = Math.round((new Date(value).getTime() - now) / 1000)
  const size = Math.abs(seconds)
  const [amount, unit] =
    size < 90
      ? [size, 's']
      : size < 5400
        ? [Math.round(size / 60), 'min']
        : size < 129_600
          ? [Math.round(size / 3600), 'h']
          : [Math.round(size / 86_400), 'd']
  return seconds > 0 ? `in ${amount} ${unit}` : `${amount} ${unit} ago`
}

export function formatSeconds(seconds: number): string {
  if (seconds < 120) return `${seconds} s`
  if (seconds < 7200) return `${Math.round((seconds / 60) * 10) / 10} min`
  return `${Math.round((seconds / 3600) * 10) / 10} h`
}

/** For measured durations, which are often far below a second. */
export function formatDuration(seconds: number): string {
  if (seconds < 0.0995) return `${(seconds * 1000).toFixed(seconds < 0.00995 ? 1 : 0)} ms`
  if (seconds < 120) return `${seconds.toFixed(seconds < 9.95 ? 2 : 1)} s`
  return formatSeconds(seconds)
}

/** A share in percent. Rounding never turns "nearly all" into 100 % or "a few" into 0 %. */
export function formatShare(part: number, whole: number): string {
  const percent = (part / whole) * 100
  if (part > 0 && percent < 0.1) return '< 0.1 %'
  if (part < whole && percent > 99.9) return '> 99.9 %'
  return `${percent.toFixed(1)} %`
}

export const shortId = (id: string): string => id.slice(0, 8)

export const UUID_PATTERN = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i
