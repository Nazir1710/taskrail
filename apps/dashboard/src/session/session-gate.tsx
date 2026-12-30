/** Shows the dashboard to a signed-in browser and the sign-in form to any other. */
import { useQueryClient } from '@tanstack/react-query'
import { useEffect, useState, type ReactNode } from 'react'

import { SESSION_KEY, useSessionQuery } from '../api/queries'
import { Loading } from '../components/display'
import { LoadError } from '../components/feedback'
import { SessionContext } from './context'
import { SignInPage } from './sign-in-page'

export function SessionGate({ children }: { children: ReactNode }) {
  const queries = useQueryClient()
  const session = useSessionQuery()
  const principal = session.data
  // Once somebody was signed in, a missing session means that it ended.
  const [seen, setSeen] = useState(false)
  if (principal && !seen) setSeen(true)

  useEffect(() => {
    // What one identity has read must not be on the screen of the next one.
    if (principal === null) {
      queries.removeQueries({ predicate: (query) => query.queryKey[0] !== SESSION_KEY[0] })
    }
  }, [principal, queries])

  if (principal === undefined) {
    return (
      <main className="mx-auto max-w-lg p-5">
        {session.error ? (
          <LoadError error={session.error} onRetry={() => void session.refetch()} />
        ) : (
          <Loading />
        )}
      </main>
    )
  }
  // The address stays as it is, so signing in leads back to the same page without a redirect.
  if (principal === null) return <SignInPage ended={seen} />
  return (
    // A new identity starts with new pages, without open dialogs of the previous one.
    <SessionContext value={principal} key={principal.credential_id}>
      {children}
    </SessionContext>
  )
}
