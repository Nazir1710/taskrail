import { useState, type FormEvent } from 'react'

import { useAction } from '../../api/actions'
import { publishDefinition } from '../../api/endpoints'
import { useTasks } from '../../api/queries'
import type { Definition, PublishWorkflow } from '../../api/types'
import { Dialog } from '../../components/dialog'
import { ActionFeedback, unsettled } from '../../components/feedback'
import { Button, TextAreaField } from '../../components/ui'
import { definitionProblems } from './definition-check'

const EXAMPLE = {
  name: 'example.totals',
  version: 1,
  nodes: [
    { id: 'load', task_name: 'demo.sum', task_version: 2, input: { values: [1, 2, 3] } },
    {
      id: 'report',
      task_name: 'demo.echo',
      task_version: 1,
      depends_on: ['load'],
      input: { message: 'done' },
    },
  ],
}

export function PublishDialog({
  onClose,
  onPublished,
}: {
  onClose: () => void
  onPublished: (definition: Definition) => void
}) {
  const tasks = useTasks()
  const [text, setText] = useState(() => JSON.stringify(EXAMPLE, null, 2))
  const [checked, setChecked] = useState(false)
  const action = useAction<PublishWorkflow, Definition>(publishDefinition, onPublished)
  const problems = definitionProblems(text, tasks.data?.items)

  const submit = (event: FormEvent) => {
    event.preventDefault()
    setChecked(true)
    if (!('value' in problems)) return
    action.submit(problems.value)
  }

  return (
    <Dialog
      open
      onClose={() => !action.pending && onClose()}
      title="Publish a workflow version"
      description="A published version never changes. To change a workflow, publish a new version."
      wide
    >
      <form onSubmit={submit} noValidate className="flex flex-col gap-3">
        <TextAreaField
          label="Definition (JSON)"
          rows={16}
          value={text}
          onChange={(event) => setText(event.target.value)}
          error={checked && 'errors' in problems ? problems.errors.join(' ') : null}
          hint="Nodes may set queue, priority, timeout and retry fields, as jobs do."
        />
        <ActionFeedback
          action={action}
          replayable="Publishing the same name and version again is safe: it cannot create a second definition."
        />
        <div className="flex justify-end gap-2">
          <Button onClick={onClose} disabled={action.pending}>
            Close
          </Button>
          <Button type="submit" variant="primary" disabled={unsettled(action)}>
            {action.pending ? 'Publishing…' : 'Publish'}
          </Button>
        </div>
      </form>
    </Dialog>
  )
}
