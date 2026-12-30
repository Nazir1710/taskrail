/**
 * The SSE connection that says when something changed. Its messages are hints, not data: they
 * can be late, repeated or missing, so the dashboard always reads the state itself.
 */

export type StreamState = 'connecting' | 'live' | 'offline'

/** The part of `EventSource` that is used, so that tests can stand in for it. */
export interface Source {
  addEventListener(type: string, listener: (event: MessageEvent<string>) => void): void
  close(): void
}

export interface StreamOptions {
  url: string
  onState: (state: StreamState) => void
  /** Called on every (re)connection, when anything may have changed in between. */
  onReady: () => void
  onInvalidate: (topics: string[]) => void
  create?: (url: string) => Source
}

export const SILENCE_LIMIT_MS = 45_000
export const RECONNECT_DELAYS_MS = [1_000, 2_000, 5_000, 10_000, 30_000]

/** Keeps one connection open until the returned function is called. */
export function openStream({
  url,
  onState,
  onReady,
  onInvalidate,
  create = (address) => new EventSource(address),
}: StreamOptions): () => void {
  let source: Source | null = null
  let failures = 0
  let watchdog: ReturnType<typeof setTimeout> | undefined
  let retry: ReturnType<typeof setTimeout> | undefined

  const close = () => {
    clearTimeout(watchdog)
    source?.close()
    source = null
  }

  // The browser's own reconnection gives up after a response that is not 200, such as the
  // one for too many streams, so reconnecting is done here.
  const fail = () => {
    close()
    onState('offline')
    const delay = RECONNECT_DELAYS_MS[Math.min(failures, RECONNECT_DELAYS_MS.length - 1)]
    failures += 1
    retry = setTimeout(connect, delay)
  }

  const heard = () => {
    clearTimeout(watchdog)
    watchdog = setTimeout(fail, SILENCE_LIMIT_MS)
  }

  const connect = () => {
    onState('connecting')
    const current = create(url)
    source = current
    heard()
    current.addEventListener('ready', () => {
      if (source !== current) return
      failures = 0
      heard()
      onState('live')
      onReady()
    })
    current.addEventListener('ping', () => {
      if (source === current) heard()
    })
    current.addEventListener('invalidate', (event) => {
      if (source !== current) return
      heard()
      onInvalidate(parseTopics(event.data))
    })
    current.addEventListener('error', () => {
      if (source === current) fail()
    })
  }

  connect()
  return () => {
    clearTimeout(retry)
    close()
  }
}

function parseTopics(data: string): string[] {
  try {
    const { topics } = JSON.parse(data) as { topics?: unknown }
    return Array.isArray(topics) ? topics.filter((topic) => typeof topic === 'string') : []
  } catch {
    return []
  }
}
