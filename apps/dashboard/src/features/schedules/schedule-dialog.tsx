/** Creating a schedule, or changing one. The task of a schedule cannot be changed. */
import { useState, type FormEvent } from 'react'

import { useAction } from '../../api/actions'
import { createSchedule, updateSchedule } from '../../api/endpoints'
import { useTasks } from '../../api/queries'
import type { CreateSchedule, Schedule, Task, UpdateSchedule } from '../../api/types'
import { Dialog } from '../../components/dialog'
import { Mono, Notice } from '../../components/display'
import { ActionFeedback, Resource, unsettled } from '../../components/feedback'
import { Button, TextField } from '../../components/ui'
import { cronProblem } from '../../lib/cron'
import { parseJson, QUEUE_PATTERN } from '../../lib/input'
import {
  POLICY_DEFAULTS,
  PolicyFields,
  policyNumbers,
  policyProblems,
  type PolicyValues,
} from '../policy-fields'
import { checkInput, InputField, TaskSelect, taskKey, template } from '../task-fields'

export function ScheduleDialog({
  schedule,
  onClose,
  onSaved,
}: {
  /** The schedule to change; without it a new one is created. */
  schedule?: Schedule
  onClose: () => void
  onSaved: (schedule: Schedule) => void
}) {
  const tasks = useTasks()
  return (
    <Dialog
      open
      onClose={onClose}
      title={schedule ? 'Edit schedule' : 'Create a schedule'}
      description="The cron expression is evaluated in UTC. Changes affect future runs only."
      wide
    >
      <Resource query={tasks}>
        {({ items }) => (
          <ScheduleForm tasks={items} schedule={schedule} onClose={onClose} onSaved={onSaved} />
        )}
      </Resource>
    </Dialog>
  )
}

function initialPolicy(schedule: Schedule | undefined): PolicyValues {
  if (!schedule) return POLICY_DEFAULTS
  return {
    priority: String(schedule.priority),
    max_attempts: String(schedule.max_attempts),
    timeout_seconds: String(schedule.timeout_seconds),
    retry_initial_delay_seconds: String(schedule.retry_initial_delay_seconds),
    retry_max_delay_seconds: String(schedule.retry_max_delay_seconds),
  }
}

function ScheduleForm({
  tasks,
  schedule,
  onClose,
  onSaved,
}: {
  tasks: Task[]
  schedule: Schedule | undefined
  onClose: () => void
  onSaved: (schedule: Schedule) => void
}) {
  // As the schedule was when the form opened; a refresh behind it does not change the form.
  const [original] = useState(schedule)
  const [selected, setSelected] = useState(
    original ? `${original.task_name}@${original.task_version}` : '',
  )
  const [queue, setQueue] = useState(original?.queue ?? 'default')
  const [cron, setCron] = useState(original?.cron_expression ?? '0 * * * *')
  const [grace, setGrace] = useState(String(original?.misfire_grace_seconds ?? 300))
  const [input, setInput] = useState(original ? '' : '{}')
  const [policy, setPolicy] = useState(() => initialPolicy(original))
  const [enabled, setEnabled] = useState(true)
  const [checked, setChecked] = useState(false)
  const [unchanged, setUnchanged] = useState(false)
  const create = useAction<CreateSchedule, Schedule>(createSchedule, onSaved)
  const update = useAction<UpdateSchedule, Schedule>(
    (body) => updateSchedule(original!.id, body),
    onSaved,
  )
  const action = original ? update : create

  const task = tasks.find((item) => taskKey(item) === selected)
  const keepInput = original !== undefined && input.trim() === ''
  const parsed = keepInput ? null : original ? parseJson(input) : checkInput(input, task)
  const inputError = parsed && 'error' in parsed ? parsed.error : null
  const cronError = cronProblem(cron)
  const queueError = QUEUE_PATTERN.test(queue) ? null : 'That is not a queue name.'
  const graceSeconds = grace.trim() === '' ? NaN : Number(grace)
  const graceError =
    graceSeconds >= 0 && graceSeconds <= 604_800 ? null : 'Enter seconds from 0 to 604800.'

  const submit = (event: FormEvent) => {
    event.preventDefault()
    setChecked(true)
    setUnchanged(false)
    if (cronError || queueError || graceError || inputError) return
    if (Object.keys(policyProblems(policy)).length) return
    const cronExpression = cron.trim().split(/\s+/).join(' ')
    if (original) {
      const wanted = {
        queue,
        cron_expression: cronExpression,
        misfire_grace_seconds: graceSeconds,
        ...policyNumbers(policy),
      }
      // Only what changed is sent, so that this form does not undo another operator's edit.
      const changes: UpdateSchedule = Object.fromEntries(
        Object.entries(wanted).filter(
          ([name, value]) => value !== original[name as keyof typeof wanted],
        ),
      )
      if (parsed && 'value' in parsed) changes.input = parsed.value
      if (!Object.keys(changes).length) setUnchanged(true)
      else update.submit(changes)
    } else if (task && parsed && 'value' in parsed) {
      create.submit({
        task_name: task.name,
        task_version: task.version,
        queue,
        input: parsed.value,
        cron_expression: cronExpression,
        misfire_grace_seconds: graceSeconds,
        enabled,
        ...policyNumbers(policy),
      })
    }
  }

  return (
    <form onSubmit={submit} noValidate className="flex flex-col gap-3">
      {original ? (
        <p>
          Task{' '}
          <Mono>
            {original.task_name} v{original.task_version}
          </Mono>
          . To run another task or version, create a new schedule.
        </p>
      ) : (
        <TaskSelect
          tasks={tasks}
          value={selected}
          error={checked && !task ? 'Choose a task.' : null}
          onChange={(next) => {
            setSelected(next ? taskKey(next) : '')
            setInput(template(next))
          }}
        />
      )}
      <div className="grid gap-3 sm:grid-cols-2">
        <TextField
          label="Cron expression (UTC)"
          className="font-mono"
          value={cron}
          error={cronError}
          hint="Minute, hour, day of month, month, day of week."
          onChange={(event) => setCron(event.target.value)}
        />
        <TextField
          label="Queue"
          value={queue}
          error={queueError}
          onChange={(event) => setQueue(event.target.value)}
        />
        <TextField
          label="Misfire grace (seconds)"
          inputMode="decimal"
          value={grace}
          error={graceError}
          hint="A run that is later than this is skipped."
          onChange={(event) => setGrace(event.target.value)}
        />
      </div>
      <InputField
        value={input}
        onChange={setInput}
        schema={task?.input_schema}
        error={inputError}
        hint={
          original
            ? 'Leave empty to keep the stored input, which the API never returns.'
            : 'Stored with the schedule. The API never returns it.'
        }
      />
      <details>
        <summary className="cursor-pointer font-medium">Priority, timeout and retries</summary>
        <div className="mt-3">
          <PolicyFields values={policy} onChange={setPolicy} showProblems />
        </div>
      </details>
      {!original && (
        <label className="flex items-center gap-2">
          <input
            type="checkbox"
            checked={enabled}
            onChange={(event) => setEnabled(event.target.checked)}
          />
          Enabled
        </label>
      )}
      {unchanged && <Notice>Nothing was changed, so nothing was sent.</Notice>}
      <ActionFeedback
        action={action}
        replayable={
          original
            ? undefined
            : 'Sending the same request again cannot create a second schedule: it carries the same idempotency key.'
        }
      />
      <div className="flex justify-end gap-2">
        <Button onClick={onClose} disabled={action.pending}>
          Close
        </Button>
        <Button type="submit" variant="primary" disabled={unsettled(action)}>
          {action.pending ? 'Saving…' : original ? 'Save changes' : 'Create schedule'}
        </Button>
      </div>
    </form>
  )
}
