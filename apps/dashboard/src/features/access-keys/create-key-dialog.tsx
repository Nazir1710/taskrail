import { useState } from 'react'

import { useAction } from '../../api/actions'
import { createCredential } from '../../api/endpoints'
import type { CreateCredential, IssuedCredential, Role } from '../../api/types'
import { Dialog } from '../../components/dialog'
import { ActionFeedback, unsettled } from '../../components/feedback'
import { Button, SelectField, TextField } from '../../components/ui'

const ROLES: Record<Role, string> = {
  viewer: 'Reads everything, including job results. Changes nothing.',
  submitter: 'Reads, submits jobs and starts workflow runs.',
  operator: 'Everything except managing access keys.',
  administrator: 'Everything, including access keys.',
}
const NAME_PATTERN = /^[A-Za-z0-9][A-Za-z0-9 _.@-]{0,99}$/
const DAY_MS = 86_400_000

export function CreateKeyDialog({
  onClose,
  onIssued,
}: {
  onClose: () => void
  onIssued: (credential: IssuedCredential) => void
}) {
  const [name, setName] = useState('')
  const [role, setRole] = useState<Role>('viewer')
  const [days, setDays] = useState(90)
  const action = useAction<CreateCredential, IssuedCredential>(
    (body) => createCredential(body),
    onIssued,
  )
  const error =
    name && !NAME_PATTERN.test(name)
      ? 'Use letters, digits, spaces and _ . @ - and start with a letter or digit.'
      : null
  const close = () => {
    if (!action.pending) onClose()
  }
  return (
    <Dialog open onClose={close} title="Create an access key">
      <form
        className="flex flex-col gap-3"
        onSubmit={(event) => {
          event.preventDefault()
          if (error || unsettled(action)) return
          action.submit({
            name,
            role,
            expires_at: days ? new Date(Date.now() + days * DAY_MS).toISOString() : null,
          })
        }}
      >
        <TextField
          label="Name"
          required
          value={name}
          onChange={(event) => setName(event.target.value)}
          error={error}
          hint="Who or what uses the key. Names are unique among the keys that are not revoked."
        />
        <SelectField
          label="Role"
          value={role}
          onChange={(event) => setRole(event.target.value as Role)}
          hint={ROLES[role]}
        >
          {Object.keys(ROLES).map((value) => (
            <option key={value} value={value}>
              {value[0]!.toUpperCase() + value.slice(1)}
            </option>
          ))}
        </SelectField>
        <SelectField
          label="Expires"
          value={days}
          onChange={(event) => setDays(Number(event.target.value))}
        >
          <option value={30}>In 30 days</option>
          <option value={90}>In 90 days</option>
          <option value={365}>In one year</option>
          <option value={0}>Never</option>
        </SelectField>
        <ActionFeedback action={action} />
        <div className="mt-1 flex justify-end gap-2">
          <Button onClick={close} disabled={action.pending}>
            Close
          </Button>
          <Button type="submit" variant="primary" disabled={unsettled(action)}>
            {action.pending ? 'Creating…' : 'Create key'}
          </Button>
        </div>
      </form>
    </Dialog>
  )
}
