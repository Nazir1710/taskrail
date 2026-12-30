/** How the screen stays current, and what it says when it cannot. */
import { act, screen, waitFor } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'

import { overview } from '../test/fixtures'
import { apiError, FakeSource, fakeApi, ok, renderApp } from '../test/harness'

afterEach(() => {
  vi.useRealTimers()
  Reflect.deleteProperty(document, 'hidden')
})

const status = () => screen.getByRole('status', { name: 'Connection' })
const pass = (ms: number) => act(() => vi.advanceTimersByTimeAsync(ms))
const reads = (api: ReturnType<typeof fakeApi>) => api.sent('GET /api/v1/overview').length

it('polls while the stream is down and reads again when it returns', async () => {
  vi.useFakeTimers()
  const api = fakeApi()
  renderApp()
  FakeSource.latest.emit('ready')
  await pass(100)
  expect(status()).toHaveTextContent('Live')

  const whileLive = reads(api)
  await pass(6_000)
  expect(reads(api)).toBe(whileLive)

  FakeSource.latest.emit('error')
  await pass(100)
  expect(status()).toHaveTextContent('Polling')
  const beforePoll = reads(api)
  await pass(5_000)
  expect(reads(api)).toBeGreaterThan(beforePoll)

  const beforeReturn = reads(api)
  FakeSource.latest.emit('ready')
  await pass(100)
  expect(status()).toHaveTextContent('Live')
  expect(reads(api)).toBeGreaterThan(beforeReturn)
})

it('reads the named data again after a hint, once for a burst of hints', async () => {
  vi.useFakeTimers()
  const api = fakeApi()
  renderApp()
  FakeSource.latest.emit('ready')
  await pass(100)
  const [overviews, tasks] = [reads(api), api.sent('GET /api/v1/tasks').length]

  for (let hint = 0; hint < 5; hint += 1) {
    FakeSource.latest.emit('invalidate', { topics: ['workers'] })
  }
  await pass(1_000)

  expect(reads(api)).toBe(overviews + 1)
  expect(api.sent('GET /api/v1/tasks')).toHaveLength(tasks)
})

it('keeps showing the last data when a refresh fails, and says so', async () => {
  const api = fakeApi()
  renderApp()
  FakeSource.latest.emit('ready')
  expect(await screen.findByText('12')).toBeInTheDocument()

  api.set('GET /api/v1/overview', () => 'network')
  FakeSource.latest.emit('invalidate', { topics: ['jobs'] })

  expect(
    await screen.findByText(/Refreshing failed/, undefined, { timeout: 4_000 }),
  ).toBeInTheDocument()
  expect(screen.getByText('12')).toBeInTheDocument()

  api.set('GET /api/v1/overview', ok(overview({ jobs: { SUCCEEDED: 13 } })))
  FakeSource.latest.emit('invalidate', { topics: ['jobs'] })
  expect(await screen.findByText('13', undefined, { timeout: 4_000 })).toBeInTheDocument()
  expect(screen.queryByText(/Refreshing failed/)).not.toBeInTheDocument()
})

it.each([
  [
    'Database unavailable',
    'cannot reach its database',
    apiError(503, 'storage_unavailable', 'Unavailable.'),
  ],
  ['Unreachable', 'API cannot be reached', () => 'network' as const],
])('reports "%s"', async (label, notice, health) => {
  fakeApi({ 'GET /health/ready': health })

  renderApp()

  await waitFor(() => expect(status()).toHaveTextContent(label), { timeout: 3_000 })
  expect(screen.getByText(new RegExp(notice))).toBeInTheDocument()
})

it('gives its connection back while the tab is hidden', async () => {
  fakeApi()
  renderApp()
  const first = FakeSource.latest
  const show = (hidden: boolean) => {
    Object.defineProperty(document, 'hidden', { configurable: true, value: hidden })
    act(() => void document.dispatchEvent(new Event('visibilitychange')))
  }

  show(true)
  expect(first.closed).toBe(true)
  first.emit('ready')
  expect(status()).not.toHaveTextContent('Live')
  show(false)

  expect(FakeSource.latest).not.toBe(first)
  expect(FakeSource.latest.closed).toBe(false)
})

it('refreshes from the API even if a live stream never sends a hint', async () => {
  vi.useFakeTimers()
  const api = fakeApi()
  renderApp()
  FakeSource.latest.emit('ready')
  await pass(100)
  expect(screen.getByText('12')).toBeVisible()
  api.set('GET /api/v1/overview', ok(overview({ jobs: { SUCCEEDED: 14 } })))
  await pass(30_000)
  expect(screen.getByText('14')).toBeVisible()
  expect(status()).toHaveTextContent('Live')
})
