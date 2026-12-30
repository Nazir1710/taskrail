import { createContext, use } from 'react'

import type { Permission, Principal } from '../api/types'

export const SessionContext = createContext<Principal | null>(null)

export function usePrincipal(): Principal {
  const principal = use(SessionContext)
  if (!principal) throw new Error('usePrincipal needs a signed-in session')
  return principal
}

/**
 * Says which controls are worth showing. It protects nothing: the API checks the permission of
 * every request itself.
 */
export function useCan(): (permission: Permission) => boolean {
  const { permissions } = usePrincipal()
  return (permission) => permissions.includes(permission)
}
