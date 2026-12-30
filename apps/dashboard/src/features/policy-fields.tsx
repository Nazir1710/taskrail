/** The execution settings that jobs and schedules share, with the server's limits. */
import { TextField } from '../components/ui'

export const POLICY_DEFAULTS = {
  priority: '0',
  max_attempts: '5',
  timeout_seconds: '60',
  retry_initial_delay_seconds: '1',
  retry_max_delay_seconds: '300',
}

export type PolicyValues = typeof POLICY_DEFAULTS
type PolicyName = keyof PolicyValues

const FIELDS: Record<PolicyName, { label: string; min: number; max: number; whole?: boolean }> = {
  priority: { label: 'Priority', min: -100, max: 100, whole: true },
  max_attempts: { label: 'Maximum attempts', min: 1, max: 100, whole: true },
  timeout_seconds: { label: 'Timeout per attempt (seconds)', min: 1, max: 86_400 },
  retry_initial_delay_seconds: { label: 'First retry delay (seconds)', min: 0, max: 86_400 },
  retry_max_delay_seconds: { label: 'Longest retry delay (seconds)', min: 0, max: 86_400 },
}

const NAMES = Object.keys(FIELDS) as PolicyName[]

export function policyProblems(values: PolicyValues): Partial<Record<PolicyName, string>> {
  const problems: Partial<Record<PolicyName, string>> = {}
  for (const name of NAMES) {
    const { min, max, whole } = FIELDS[name]
    const value = values[name].trim() === '' ? NaN : Number(values[name])
    if (!(value >= min && value <= max) || (whole && !Number.isInteger(value))) {
      problems[name] = `Enter ${whole ? 'a whole number' : 'a number'} from ${min} to ${max}.`
    }
  }
  if (
    !problems.retry_initial_delay_seconds &&
    !problems.retry_max_delay_seconds &&
    Number(values.retry_initial_delay_seconds) > Number(values.retry_max_delay_seconds)
  ) {
    problems.retry_initial_delay_seconds = 'Must not exceed the longest retry delay.'
  }
  return problems
}

export const policyNumbers = (values: PolicyValues) =>
  Object.fromEntries(NAMES.map((name) => [name, Number(values[name])])) as Record<
    PolicyName,
    number
  >

export function PolicyFields({
  values,
  onChange,
  showProblems,
}: {
  values: PolicyValues
  onChange: (values: PolicyValues) => void
  showProblems: boolean
}) {
  const problems = showProblems ? policyProblems(values) : {}
  return (
    <div className="grid gap-3 sm:grid-cols-2">
      {NAMES.map((name) => (
        <TextField
          key={name}
          label={FIELDS[name].label}
          inputMode="decimal"
          value={values[name]}
          error={problems[name]}
          onChange={(event) => onChange({ ...values, [name]: event.target.value })}
        />
      ))}
    </div>
  )
}
