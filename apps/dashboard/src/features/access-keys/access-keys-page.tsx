/** The credentials of this deployment. Only administrators reach this page. */
import { Plus } from 'lucide-react'
import { useState } from 'react'

import { useAction } from '../../api/actions'
import { revokeCredential, rotateCredential } from '../../api/endpoints'
import { useCredentials } from '../../api/queries'
import type { Credential, IssuedCredential } from '../../api/types'
import { DataTable, Empty, Mono, PageHeader, Panel, Time } from '../../components/display'
import { ConfirmDialog, Resource } from '../../components/feedback'
import { Pagination, useListParams } from '../../components/list-controls'
import { StateBadge } from '../../components/state-badge'
import { Button, SelectField } from '../../components/ui'
import { usePrincipal } from '../../session/context'
import { CreateKeyDialog } from './create-key-dialog'
import { IssuedKeyDialog } from './issued-key-dialog'

const isOver = (value: string | null) => value !== null && Date.parse(value) <= Date.now()

function stateOf(credential: Credential): 'ACTIVE' | 'EXPIRED' | 'REVOKED' {
  if (credential.revoked_at) return 'REVOKED'
  return isOver(credential.expires_at) ? 'EXPIRED' : 'ACTIVE'
}

type Change = { kind: 'rotate' | 'revoke'; credential: Credential }

export function AccessKeysPage() {
  const list = useListParams()
  const self = usePrincipal()
  const credentials = useCredentials({ limit: 25, cursor: list.cursor })
  const [creating, setCreating] = useState(false)
  const [change, setChange] = useState<Change | null>(null)
  // Held here only, until the dialog that shows it is closed.
  const [issued, setIssued] = useState<IssuedCredential | null>(null)
  return (
    <>
      <PageHeader
        title="Access keys"
        actions={
          <Button variant="primary" onClick={() => setCreating(true)}>
            <Plus size={15} aria-hidden /> Create key
          </Button>
        }
      >
        Each person and program should have a key of its own, with the smallest role that does.
      </PageHeader>
      <Panel title="Keys">
        <Resource query={credentials}>
          {(page) =>
            page.items.length ? (
              <>
                <DataTable
                  label="Access keys"
                  rows={page.items}
                  rowKey={(credential) => credential.id}
                  columns={[
                    {
                      header: 'Name',
                      cell: (credential) => (
                        <>
                          <span className="font-medium wrap-anywhere">{credential.name}</span>
                          {credential.id === self.credential_id && (
                            <span className="text-muted"> (you)</span>
                          )}
                        </>
                      ),
                    },
                    {
                      header: 'Role',
                      cell: (credential) => <span className="capitalize">{credential.role}</span>,
                    },
                    {
                      header: 'State',
                      cell: (credential) => <StateBadge state={stateOf(credential)} />,
                    },
                    {
                      header: 'Starts with',
                      cell: (credential) => <Mono>{credential.key_hint}…</Mono>,
                      from: 'lg',
                    },
                    {
                      header: 'Last used',
                      cell: (credential) => <Time value={credential.last_used_at} />,
                      from: 'md',
                    },
                    {
                      header: 'Expires',
                      cell: (credential) =>
                        credential.expires_at ? <Time value={credential.expires_at} /> : 'Never',
                      from: 'lg',
                    },
                    {
                      header: 'Previous key',
                      cell: (credential) =>
                        credential.previous_key_valid_until &&
                        !credential.revoked_at &&
                        !isOver(credential.previous_key_valid_until) ? (
                          <>
                            Works until <Time value={credential.previous_key_valid_until} />
                          </>
                        ) : (
                          '—'
                        ),
                      from: 'xl',
                    },
                    {
                      header: 'Actions',
                      cell: (credential) =>
                        stateOf(credential) === 'ACTIVE' && (
                          <span className="flex flex-wrap gap-1.5">
                            <Button
                              aria-label={`Rotate ${credential.name}`}
                              onClick={() => setChange({ kind: 'rotate', credential })}
                            >
                              Rotate
                            </Button>
                            {/* The API refuses it too: nobody can lock themselves out by accident. */}
                            {credential.id !== self.credential_id && (
                              <Button
                                aria-label={`Revoke ${credential.name}`}
                                onClick={() => setChange({ kind: 'revoke', credential })}
                              >
                                Revoke
                              </Button>
                            )}
                          </span>
                        ),
                    },
                  ]}
                />
                <Pagination
                  list={list}
                  nextCursor={page.next_cursor}
                  busy={credentials.isPlaceholderData}
                />
              </>
            ) : (
              <Empty title="No keys on this page." />
            )
          }
        </Resource>
      </Panel>
      {creating && (
        <CreateKeyDialog
          onClose={() => setCreating(false)}
          onIssued={(credential) => {
            setCreating(false)
            setIssued(credential)
          }}
        />
      )}
      {change?.kind === 'rotate' && (
        <RotateDialog
          credential={change.credential}
          onClose={() => setChange(null)}
          onIssued={(credential) => {
            setChange(null)
            setIssued(credential)
          }}
        />
      )}
      {change?.kind === 'revoke' && (
        <RevokeDialog credential={change.credential} onClose={() => setChange(null)} />
      )}
      {issued && <IssuedKeyDialog credential={issued} onClose={() => setIssued(null)} />}
    </>
  )
}

const HOUR = 3600

function RotateDialog({
  credential,
  onClose,
  onIssued,
}: {
  credential: Credential
  onClose: () => void
  onIssued: (credential: IssuedCredential) => void
}) {
  const [grace, setGrace] = useState(0)
  const action = useAction(
    (seconds: number) => rotateCredential(credential.id, seconds),
    (result) => onIssued(result),
  )
  return (
    <ConfirmDialog
      open
      title="Replace this key?"
      confirm="Rotate key"
      action={action}
      onConfirm={() => action.submit(grace)}
      onClose={onClose}
    >
      <p className="mb-3">
        <strong>{credential.name}</strong> gets a new key, shown once. Name, role and expiry stay.
        Browsers signed in with this key are signed out, except this one.
      </p>
      <SelectField
        label="The old key"
        value={grace}
        onChange={(event) => setGrace(Number(event.target.value))}
        hint="Choose no overlap if the key may have leaked."
      >
        <option value={0}>Stops working at once</option>
        <option value={HOUR}>Works for 1 more hour</option>
        <option value={24 * HOUR}>Works for 24 more hours</option>
        <option value={7 * 24 * HOUR}>Works for 7 more days</option>
      </SelectField>
    </ConfirmDialog>
  )
}

function RevokeDialog({ credential, onClose }: { credential: Credential; onClose: () => void }) {
  const action = useAction((id: string) => revokeCredential(id), onClose)
  return (
    <ConfirmDialog
      open
      title="Revoke this key?"
      confirm="Revoke key"
      action={action}
      onConfirm={() => action.submit(credential.id)}
      onClose={onClose}
    >
      <strong>{credential.name}</strong> loses access at once and for good, including browsers
      signed in with it. Jobs that it submitted keep running.
    </ConfirmDialog>
  )
}
