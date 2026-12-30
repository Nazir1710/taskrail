import { useState, type FormEvent } from 'react'

import { useAction } from '../../api/actions'
import { submitJob } from '../../api/endpoints'
import { useTasks } from '../../api/queries'
import type { Job, SubmitJob } from '../../api/types'
import { Dialog } from '../../components/dialog'
import { Mono } from '../../components/display'
import { ActionFeedback, Resource, unsettled } from '../../components/feedback'
import { Button, SelectField, TextField } from '../../components/ui'
import { formatTime } from '../../lib/format'
import { QUEUE_PATTERN } from '../../lib/input'
import {
  POLICY_DEFAULTS,
  PolicyFields,
  policyNumbers,
  policyProblems,
  type PolicyValues,
} from '../policy-fields'
import { checkInput, InputField, TaskSelect, taskKey, template } from '../task-fields'

const MAX_DELAY_SECONDS = 366 * 86_400

export function SubmitJobDialog({
  onClose,
  onSubmitted,
}: {
  onClose: () => void
  onSubmitted: (job: Job) => void
}) {
  const tasks = useTasks()
  const [selected, setSelected] = useState('')
  const [queue, setQueue] = useState('default')
  const [input, setInput] = useState('{}')
  const [start, setStart] = useState<'now' | 'delay' | 'at'>('now')
  const [delay, setDelay] = useState('60')
  const [at, setAt] = useState('')
  const [policy, setPolicy] = useState<PolicyValues>(POLICY_DEFAULTS)
  const [checked, setChecked] = useState(false)
  const action = useAction<SubmitJob, Job>(submitJob, onSubmitted)

  const task = tasks.data?.items.find((item) => taskKey(item) === selected)
  const parsed = checkInput(input, task)
  const queueError = QUEUE_PATTERN.test(queue)
    ? null
    : 'Use lower-case letters, digits, ".", "_" and "-".'
  const delaySeconds = Number(delay)
  const delayError =
    start === 'delay' && !(delaySeconds > 0 && delaySeconds <= MAX_DELAY_SECONDS)
      ? 'Enter a number of seconds above 0, at most a year.'
      : null
  const atError =
    start === 'at' && Number.isNaN(Date.parse(`${at}Z`)) ? 'Choose a date and time.' : null

  const submit = (event: FormEvent) => {
    event.preventDefault()
    setChecked(true)
    if (!task || 'error' in parsed || queueError || delayError || atError) return
    if (Object.keys(policyProblems(policy)).length) return
    // Computed once: sending the same request again must carry the same start time.
    const runAt =
      start === 'delay'
        ? new Date(Date.now() + delaySeconds * 1000).toISOString()
        : start === 'at'
          ? new Date(`${at}Z`).toISOString()
          : undefined
    action.submit({
      task_name: task.name,
      task_version: task.version,
      queue,
      input: parsed.value,
      ...policyNumbers(policy),
      ...(runAt ? { run_at: runAt } : {}),
    })
  }

  return (
    <Dialog open onClose={() => !action.pending && onClose()} title="Submit a job" wide>
      <Resource query={tasks}>
        {({ items }) => (
          <form onSubmit={submit} noValidate className="flex flex-col gap-3">
            <TaskSelect
              tasks={items}
              value={selected}
              error={checked && !task ? 'Choose a task.' : null}
              onChange={(next) => {
                setSelected(next ? taskKey(next) : '')
                setInput(template(next))
              }}
            />
            <TextField
              label="Queue"
              value={queue}
              error={queueError}
              hint="Only workers that subscribe to the queue run the job."
              onChange={(event) => setQueue(event.target.value)}
            />
            <InputField
              value={input}
              onChange={setInput}
              schema={task?.input_schema}
              error={task && 'error' in parsed ? parsed.error : null}
              hint="Stored with the job. The API never returns it, so keep your own copy."
            />
            <div className="grid gap-3 sm:grid-cols-2">
              <SelectField
                label="Start"
                value={start}
                onChange={(event) => setStart(event.target.value as typeof start)}
              >
                <option value="now">As soon as possible</option>
                <option value="delay">After a delay</option>
                <option value="at">At a time (UTC)</option>
              </SelectField>
              {start === 'delay' && (
                <TextField
                  label="Delay (seconds)"
                  inputMode="decimal"
                  value={delay}
                  error={delayError}
                  hint={
                    delayError ? null : `Counted from this computer's clock, as of when you submit.`
                  }
                  onChange={(event) => setDelay(event.target.value)}
                />
              )}
              {start === 'at' && (
                <TextField
                  label="Start at (UTC)"
                  type="datetime-local"
                  value={at}
                  error={checked ? atError : null}
                  hint="A time in the past means now."
                  onChange={(event) => setAt(event.target.value)}
                />
              )}
            </div>
            <details>
              <summary className="cursor-pointer font-medium">
                Priority, timeout and retries
              </summary>
              <div className="mt-3">
                <PolicyFields values={policy} onChange={setPolicy} showProblems />
              </div>
            </details>
            <ActionFeedback
              action={action}
              replayable="Sending the same request again cannot create a second job: it carries the same idempotency key."
            />
            {action.result && (
              <p role="status">
                Job <Mono>{action.result.id}</Mono> was accepted to run from{' '}
                {formatTime(action.result.available_at)}.
              </p>
            )}
            <div className="mt-1 flex justify-end gap-2">
              <Button onClick={onClose} disabled={action.pending}>
                Close
              </Button>
              <Button type="submit" variant="primary" disabled={unsettled(action)}>
                {action.pending ? 'Submitting…' : 'Submit job'}
              </Button>
            </div>
          </form>
        )}
      </Resource>
    </Dialog>
  )
}
