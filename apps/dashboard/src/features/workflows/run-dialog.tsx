import { useState, type FormEvent } from 'react'

import { useAction } from '../../api/actions'
import { submitRun } from '../../api/endpoints'
import { useDefinitions } from '../../api/queries'
import type { Run, SubmitRun } from '../../api/types'
import { Dialog } from '../../components/dialog'
import { ActionFeedback, Resource, unsettled } from '../../components/feedback'
import { Button, SelectField } from '../../components/ui'
import { parseJson } from '../../lib/input'
import { InputField } from '../task-fields'

export function RunDialog({
  initial,
  onClose,
  onStarted,
}: {
  /** The version chosen when opened from a definition. */
  initial?: { name: string; version: number }
  onClose: () => void
  onStarted: (run: Run) => void
}) {
  const definitions = useDefinitions({ limit: 100, name: initial?.name })
  const [selected, setSelected] = useState(initial ? `${initial.name}@${initial.version}` : '')
  const [input, setInput] = useState('{}')
  const [checked, setChecked] = useState(false)
  const action = useAction<SubmitRun, Run>(submitRun, onStarted)
  const parsed = parseJson(input)

  const submit = (event: FormEvent) => {
    event.preventDefault()
    setChecked(true)
    const at = selected.lastIndexOf('@')
    if (at < 0 || 'error' in parsed) return
    action.submit({
      workflow_name: selected.slice(0, at),
      workflow_version: Number(selected.slice(at + 1)),
      input: parsed.value,
    })
  }

  return (
    <Dialog open onClose={() => !action.pending && onClose()} title="Start a workflow run" wide>
      <Resource query={definitions}>
        {({ items, next_cursor }) => (
          <form onSubmit={submit} noValidate className="flex flex-col gap-3">
            <SelectField
              label="Workflow version"
              value={selected}
              error={checked && !selected ? 'Choose a workflow version.' : null}
              hint={
                next_cursor
                  ? 'Lists the 100 newest versions. Start older ones from their definition page.'
                  : null
              }
              onChange={(event) => setSelected(event.target.value)}
            >
              <option value="">Choose a published version</option>
              {items.map((item) => (
                <option key={item.id} value={`${item.name}@${item.version}`}>
                  {item.name} (version {item.version}, {item.node_count} nodes)
                </option>
              ))}
              {initial && !items.some((item) => item.version === initial.version) && (
                <option value={`${initial.name}@${initial.version}`}>
                  {initial.name} (version {initial.version})
                </option>
              )}
            </SelectField>
            <InputField
              label="Run input (JSON)"
              value={input}
              onChange={setInput}
              error={'error' in parsed ? parsed.error : null}
              hint="Nodes can refer to values in it. The API never returns it."
            />
            <ActionFeedback
              action={action}
              replayable="Sending the same request again cannot start a second run: it carries the same idempotency key."
            />
            <div className="flex justify-end gap-2">
              <Button onClick={onClose} disabled={action.pending}>
                Close
              </Button>
              <Button type="submit" variant="primary" disabled={unsettled(action)}>
                {action.pending ? 'Starting…' : 'Start run'}
              </Button>
            </div>
          </form>
        )}
      </Resource>
    </Dialog>
  )
}
