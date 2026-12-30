/**
 * The whole dashboard against a stand-in for the API and its event stream. A request that no
 * route covers fails the test that made it.
 */
import { QueryClientProvider } from '@tanstack/react-query'
import { render } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { act } from 'react'
import { MemoryRouter } from 'react-router'
import { afterEach, expect, vi } from 'vitest'

import { createQueryClient, SESSION_KEY } from '../api/queries'
import type { Role } from '../api/types'
import { App } from '../app'
import type { Source } from '../live/stream'
import { overview, page, principal, task } from './fixtures'

export interface Call {
  method: string
  path: string
  query: URLSearchParams
  headers: Record<string, string>
  body: unknown
}

export interface Reply {
  status?: number
  body: unknown
}

/** `'network'` stands for a request that gets no answer. */
export type Route = (call: Call) => Reply | 'network' | Promise<Reply>

export const ok =
  (body: unknown): Route =>
  () => ({ body })

export const apiError = (status: number, code: string, message: string, details = []): Route => {
  return () => ({ status, body: { code, message, details, request_id: 'req-1' } })
}

const DEFAULTS: Record<string, Route> = {
  'GET /health/ready': ok({ status: 'ok' }),
  'GET /api/v1/session': ok(principal()),
  'GET /api/v1/overview': ok(overview()),
  'GET /api/v1/tasks': ok({ items: [task()] }),
  'GET /api/v1/jobs': ok(page([])),
  'GET /api/v1/workflow-runs': ok(page([])),
}

export class FakeSource implements Source {
  static all: FakeSource[] = []
  static get latest(): FakeSource {
    return FakeSource.all.at(-1)!
  }
  closed = false
  private listeners = new Map<string, ((event: MessageEvent<string>) => void)[]>()

  constructor(readonly url: string) {
    FakeSource.all.push(this)
  }
  addEventListener(type: string, listener: (event: MessageEvent<string>) => void) {
    this.listeners.set(type, [...(this.listeners.get(type) ?? []), listener])
  }
  close() {
    this.closed = true
  }
  emit(type: string, data: unknown = {}) {
    act(() => {
      this.listeners.get(type)?.forEach((listener) => {
        listener(new MessageEvent(type, { data: JSON.stringify(data) }))
      })
    })
  }
}

const createSource = (url: string) => new FakeSource(url)
let unrouted: string[] = []

afterEach(() => {
  vi.unstubAllGlobals()
  FakeSource.all = []
  expect(unrouted).toEqual([])
})

export function fakeApi(routes: Record<string, Route> = {}) {
  const table = { ...DEFAULTS, ...routes }
  const calls: Call[] = []
  unrouted = []
  vi.stubGlobal('fetch', async (input: string, init: RequestInit = {}) => {
    const url = new URL(input, 'http://dashboard.test')
    const call: Call = {
      method: init.method ?? 'GET',
      path: url.pathname,
      query: url.searchParams,
      headers: (init.headers ?? {}) as Record<string, string>,
      body: init.body ? (JSON.parse(init.body as string) as unknown) : undefined,
    }
    calls.push(call)
    const route = table[`${call.method} ${call.path}`]
    if (!route) {
      unrouted.push(`${call.method} ${call.path}`)
      throw new TypeError('no route')
    }
    const reply = await route(call)
    if (reply === 'network') throw new TypeError('Failed to fetch')
    const status = reply.status ?? 200
    return new Response(status === 204 ? null : JSON.stringify(reply.body), { status })
  })
  return {
    calls,
    /** The requests made to one route, such as `POST /api/v1/jobs`. */
    sent: (route: string) => calls.filter((call) => `${call.method} ${call.path}` === route),
    /** Replaces what a route answers from now on. */
    set: (route: string, next: Route) => {
      table[route] = next
    },
  }
}

/** Starts signed in as an administrator. With null, the application asks the API who it is. */
export function renderApp(address = '/', as: Role | null = 'administrator') {
  const queries = createQueryClient()
  if (as) queries.setQueryData(SESSION_KEY, principal(as))
  const user = userEvent.setup()
  const view = render(
    <QueryClientProvider client={queries}>
      <MemoryRouter initialEntries={[address]}>
        <App createSource={createSource} />
      </MemoryRouter>
    </QueryClientProvider>,
  )
  return { ...view, user, queries }
}
