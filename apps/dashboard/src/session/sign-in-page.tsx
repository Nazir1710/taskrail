import { useMutation, useQueryClient } from '@tanstack/react-query'
import { LogIn } from 'lucide-react'
import { useRef } from 'react'

import { signIn } from '../api/endpoints'
import { SESSION_KEY } from '../api/queries'
import { Mono, Notice } from '../components/display'
import { errorText } from '../components/feedback'
import { Button, TextField } from '../components/ui'

export function SignInPage({ ended }: { ended: boolean }) {
  const queries = useQueryClient()
  const form = useRef<HTMLFormElement>(null)
  const pendingKey = useRef<string | null>(null)
  const attempt = useMutation({
    mutationFn: () => {
      // Mutation variables can outlive a failed request while the form remains mounted.
      const key = pendingKey.current!
      pendingKey.current = null
      return signIn(key)
    },
    onSuccess: (principal) => queries.setQueryData(SESSION_KEY, principal),
    // The key stays in the form only while it is being checked.
    onSettled: () => form.current?.reset(),
  })
  return (
    <main className="mx-auto flex min-h-dvh max-w-sm flex-col justify-center gap-4 p-5">
      <div className="flex items-center gap-2 text-lg font-semibold tracking-tight">
        <img src="/favicon.svg" alt="" width={28} height={28} />
        TaskRail
      </div>
      {ended && !attempt.error && (
        <Notice>Your session has ended. Sign in to continue where you were.</Notice>
      )}
      <form
        ref={form}
        method="post"
        className="flex flex-col gap-4 rounded-lg border border-line bg-surface p-5"
        onSubmit={(event) => {
          event.preventDefault()
          const key = new FormData(event.currentTarget).get('api_key')
          if (typeof key === 'string' && !attempt.isPending && pendingKey.current === null) {
            pendingKey.current = key.trim()
            attempt.mutate()
          }
        }}
      >
        <h1 className="text-base font-semibold">Sign in</h1>
        <TextField
          label="API key"
          name="api_key"
          type="password"
          autoComplete="current-password"
          spellCheck={false}
          autoFocus
          required
          placeholder="trk_…"
          hint="The key is exchanged for a session cookie and is not stored by the dashboard."
        />
        {attempt.error && (
          <Notice tone="error">
            <p className="font-medium">You are not signed in.</p>
            <p>{errorText(attempt.error)}</p>
          </Notice>
        )}
        <Button type="submit" variant="primary" disabled={attempt.isPending}>
          <LogIn size={15} aria-hidden /> {attempt.isPending ? 'Signing in…' : 'Sign in'}
        </Button>
      </form>
      <p className="text-xs text-muted">
        An administrator creates keys under Access keys. The first key is created on the server with{' '}
        <Mono className="text-xs">taskrail-admin create-key</Mono>.
      </p>
    </main>
  )
}
