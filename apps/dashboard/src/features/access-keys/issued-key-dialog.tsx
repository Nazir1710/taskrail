import type { IssuedCredential } from '../../api/types'
import { Identifier, Notice } from '../../components/display'
import { Dialog } from '../../components/dialog'
import { Button } from '../../components/ui'

export function IssuedKeyDialog({
  credential,
  onClose,
}: {
  credential: IssuedCredential
  onClose: () => void
}) {
  return (
    <Dialog
      open
      onClose={onClose}
      title={`Key of ${credential.name}`}
      description="Copy the key to where it will be used, such as a secret store."
    >
      <div className="rounded-md bg-raised p-3">
        <Identifier id={credential.api_key} full label="Copy the key" />
      </div>
      <Notice tone="warn" className="mt-3">
        It cannot be shown again. If it is lost, rotate the key to get a new one.
      </Notice>
      <div className="mt-4 flex justify-end">
        <Button variant="primary" onClick={onClose}>
          I have copied the key
        </Button>
      </div>
    </Dialog>
  )
}
