/**
 * A check of the cron syntax that the API accepts, to report mistakes while typing. The API
 * remains the authority: it also refuses expressions that are never due.
 */

const MONTHS = ['JAN', 'FEB', 'MAR', 'APR', 'MAY', 'JUN', 'JUL', 'AUG', 'SEP', 'OCT', 'NOV', 'DEC']
const WEEKDAYS = ['SUN', 'MON', 'TUE', 'WED', 'THU', 'FRI', 'SAT']

const FIELDS: { name: string; min: number; max: number; words?: string[] }[] = [
  { name: 'minute', min: 0, max: 59 },
  { name: 'hour', min: 0, max: 23 },
  { name: 'day of month', min: 1, max: 31 },
  { name: 'month', min: 1, max: 12, words: MONTHS },
  { name: 'day of week', min: 0, max: 7, words: WEEKDAYS },
]

const TERM = /^(\*|(\d{1,2}|[A-Za-z]{3})(-(\d{1,2}|[A-Za-z]{3}))?)(\/(\d{1,2}))?$/

export function cronProblem(expression: string): string | null {
  const parts = expression.trim().split(/\s+/)
  if (parts.length !== 5) return 'Use five fields: minute, hour, day of month, month, day of week.'
  for (const [index, part] of parts.entries()) {
    const field = FIELDS[index]!
    for (const term of part.split(',')) {
      const match = TERM.exec(term)
      if (!match) return `The ${field.name} field has a term that is not supported: ${term}`
      for (const value of [match[2], match[4]]) {
        if (value === undefined) continue
        const valid = /^\d+$/.test(value)
          ? Number(value) >= field.min && Number(value) <= field.max
          : (field.words?.includes(value.toUpperCase()) ?? false)
        if (!valid) return `${value} is out of range for the ${field.name} field.`
      }
      if (match[6] !== undefined && Number(match[6]) === 0) {
        return `The step in the ${field.name} field must be at least 1.`
      }
    }
  }
  return null
}
