/** Choosing a registered task and writing an input that matches its declared schema. */
import type { Task } from '../api/types'
import { SelectField, TextAreaField } from '../components/ui'
import { parseJson, schemaProblems, skeleton, type Json, type Schema } from '../lib/input'

export const taskKey = (task: { name: string; version: number }) => `${task.name}@${task.version}`

export const template = (task: Task | undefined) =>
  task ? JSON.stringify(skeleton(task.input_schema as Schema), null, 2) : '{}'

/** The parsed input, or what is wrong with it. */
export function checkInput(
  text: string,
  task: Task | undefined,
): { value: Json } | { error: string } {
  const parsed = parseJson(text)
  if ('error' in parsed || !task) return parsed
  const problems = schemaProblems(parsed.value, task.input_schema as Schema)
  return problems.length ? { error: problems.join('; ') } : parsed
}

export function TaskSelect({
  tasks,
  value,
  onChange,
  error,
}: {
  tasks: Task[]
  value: string
  onChange: (task: Task | undefined) => void
  error?: string | null
}) {
  const chosen = tasks.find((task) => taskKey(task) === value)
  return (
    <SelectField
      label="Task"
      value={value}
      error={error}
      hint={chosen?.description}
      onChange={(event) => onChange(tasks.find((task) => taskKey(task) === event.target.value))}
    >
      <option value="">Choose a registered task</option>
      {tasks.map((task) => (
        <option key={taskKey(task)} value={taskKey(task)}>
          {task.name} (version {task.version})
        </option>
      ))}
    </SelectField>
  )
}

export function InputField({
  label = 'Input (JSON)',
  value,
  onChange,
  error,
  hint,
  schema,
}: {
  label?: string
  value: string
  onChange: (value: string) => void
  error?: string | null
  hint?: string
  schema?: unknown
}) {
  return (
    <div>
      <TextAreaField
        label={label}
        rows={6}
        value={value}
        hint={hint}
        error={error}
        onChange={(event) => onChange(event.target.value)}
      />
      {schema !== undefined && (
        <details className="mt-1 text-xs text-muted">
          <summary className="cursor-pointer">Input schema</summary>
          <pre
            tabIndex={0}
            aria-label="Input schema"
            className="mt-1 max-h-48 overflow-auto rounded-md bg-raised p-2 font-mono"
          >
            {JSON.stringify(schema, null, 2)}
          </pre>
        </details>
      )}
    </div>
  )
}
