/**
 * Keeps the screen current. The stream says which data changed; a readiness check says whether
 * the API and its database answer; polling covers whatever the stream misses.
 */
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { useEffect, useState, type ReactNode } from 'react'

import { ApiError } from '../api/client'
import { ready } from '../api/endpoints'
import { SESSION_KEY } from '../api/queries'
import { ConnectionContext, type Connection } from './context'
import { openStream, type Source, type StreamState } from './stream'

/** Which cached data a change to each part of the database makes outdated. */
export const TOPIC_QUERIES: Record<string, string[]> = {
  jobs: ['overview', 'jobs', 'dead-letters', 'runs', 'workers'],
  workflows: ['overview', 'runs', 'definitions'],
  schedules: ['overview', 'schedules'],
  workers: ['overview', 'workers'],
}

const LIVE_REFRESH_MS = 30_000
const POLL_REFRESH_MS = 5_000
const INVALIDATE_DELAY_MS = 750

export function ConnectionProvider({
  children,
  createSource,
}: {
  children: ReactNode
  createSource?: (url: string) => Source
}) {
  const queries = useQueryClient()
  const [stream, setStream] = useState<StreamState>('connecting')

  useEffect(() => {
    const dirty = new Set<string>()
    let timer: ReturnType<typeof setTimeout> | undefined
    // Do not cancel a read that is under way: frequent hints would otherwise starve it.
    const refresh = (root?: string) =>
      void queries.invalidateQueries(
        { queryKey: root ? [root] : undefined },
        { cancelRefetch: false },
      )
    const flush = () => {
      timer = undefined
      dirty.forEach(refresh)
      dirty.clear()
    }
    let close: (() => void) | undefined
    const open = () => {
      close = openStream({
        url: '/api/v1/events/stream',
        create: createSource,
        onState: (state) => {
          setStream(state)
          // The stream ends with the session, and the browser does not say why it ended.
          if (state === 'offline') void queries.invalidateQueries({ queryKey: SESSION_KEY })
        },
        onReady: () => refresh(),
        onInvalidate: (topics) => {
          topics.flatMap((topic) => TOPIC_QUERIES[topic] ?? []).forEach((root) => dirty.add(root))
          timer ??= setTimeout(flush, INVALIDATE_DELAY_MS)
        },
      })
    }
    // A browser allows few connections to one origin, so a hidden tab gives its own back.
    const follow = () => {
      if (document.hidden) {
        close?.()
        close = undefined
        clearTimeout(timer)
        timer = undefined
        dirty.clear()
        setStream('offline')
      } else if (!close) {
        open()
      }
    }
    follow()
    document.addEventListener('visibilitychange', follow)
    return () => {
      document.removeEventListener('visibilitychange', follow)
      clearTimeout(timer)
      close?.()
    }
  }, [queries, createSource])

  const health = useQuery({
    queryKey: ['health'],
    queryFn: ({ signal }) => ready(signal),
    refetchInterval: (query) => (query.state.error ? POLL_REFRESH_MS : 10_000),
    retry: false,
  })

  let status: Connection['status']
  if (health.error) {
    const code = health.error instanceof ApiError ? health.error.code : undefined
    status =
      code === 'storage_unavailable'
        ? 'database'
        : code === 'schema_incompatible'
          ? 'schema'
          : 'unreachable'
  } else if (!health.data) {
    status = 'connecting'
  } else {
    status = stream === 'live' ? 'live' : 'polling'
  }

  return (
    <ConnectionContext
      value={{ status, refreshMs: stream === 'live' ? LIVE_REFRESH_MS : POLL_REFRESH_MS }}
    >
      {children}
    </ConnectionContext>
  )
}
