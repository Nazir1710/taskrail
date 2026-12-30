/** Who is signed in, and the way out. Part of the navigation. */
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { LogOut } from 'lucide-react'

import { signOut } from '../api/endpoints'
import { SESSION_KEY } from '../api/queries'
import { Notice } from '../components/display'
import { errorText } from '../components/feedback'
import { Button, cn } from '../components/ui'
import { usePrincipal } from './context'

export function Account({ compact }: { compact?: boolean }) {
  const { name, role } = usePrincipal()
  const queries = useQueryClient()
  const leave = useMutation({
    mutationFn: signOut,
    onSuccess: () => queries.setQueryData(SESSION_KEY, null),
  })
  return (
    <section aria-label="Account" className="flex flex-col gap-2 border-t border-line pt-3">
      <p className={cn('px-2.5', compact && 'sr-only')}>
        <span className="block truncate font-medium" title={name}>
          {name}
        </span>
        <span className="text-xs text-muted capitalize">{role}</span>
      </p>
      {leave.error && (
        <Notice tone="error" className="text-xs">
          Still signed in: {errorText(leave.error)}
        </Notice>
      )}
      <Button
        variant="ghost"
        className={cn(!compact && 'justify-start')}
        disabled={leave.isPending}
        onClick={() => leave.mutate()}
        aria-label="Sign out"
        title={compact ? `Sign out ${name} (${role})` : undefined}
      >
        <LogOut size={16} aria-hidden />
        {!compact && (leave.isPending ? 'Signing out…' : 'Sign out')}
      </Button>
    </section>
  )
}
