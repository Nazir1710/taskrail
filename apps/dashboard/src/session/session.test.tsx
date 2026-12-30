/** Signing in and out, the end of a session and what each role is offered. */
import { screen, waitFor, within } from '@testing-library/react'
import { describe, expect, it } from 'vitest'

import { definition, id, job, overview, page, principal, run, schedule } from '../test/fixtures'
import { apiError, FakeSource, fakeApi, ok, renderApp } from '../test/harness'

const KEY = 'trk_' + 'k'.repeat(43)
const nobody = apiError(401, 'authentication_required', 'send an API key')
const over = apiError(401, 'session_expired', 'the session is over, sign in again')
const field = () => screen.findByLabelText('API key')

describe('signing in', () => {
  it('asks a stranger for a key and then opens the page of the address', async () => {
    const api = fakeApi({
      'GET /api/v1/session': nobody,
      'POST /api/v1/session': ok(principal()),
    })
    const { user } = renderApp('/jobs?state=DEAD', null)

    await user.type(await field(), KEY)
    // Nothing else is requested before somebody is signed in.
    expect(api.calls.map((call) => call.path)).toEqual(['/api/v1/session'])
    expect(FakeSource.all).toHaveLength(0)
    await user.click(screen.getByRole('button', { name: 'Sign in' }))

    expect(await screen.findByRole('heading', { level: 1, name: 'Jobs' })).toBeInTheDocument()
    expect(screen.getByLabelText('State')).toHaveValue('DEAD')
    expect(api.sent('POST /api/v1/session')[0]!.body).toEqual({ api_key: KEY })
  })

  it('says why a key was refused, and keeps the key nowhere', async () => {
    const api = fakeApi({
      'GET /api/v1/session': nobody,
      'POST /api/v1/session': apiError(401, 'invalid_credentials', 'the API key is not valid'),
    })
    const { user, queries } = renderApp('/', null)
    const input = await field()
    expect(input).toHaveAttribute('type', 'password')

    await user.type(input, `${KEY}{Enter}`)

    expect(await screen.findByRole('alert')).toHaveTextContent('the API key is not valid')
    expect(input).toHaveValue('')
    expect(window.location.href).not.toContain(KEY)
    expect(['taskrail.theme', 'taskrail.sidebar'].map((key) => localStorage.getItem(key))).toEqual([
      null,
      null,
    ])
    expect(api.sent('POST /api/v1/session')).toHaveLength(1)
    expect(
      queries
        .getMutationCache()
        .getAll()
        .map(({ state }) => state.variables),
    ).toEqual([undefined])
  })

  it('does not mistake an unreachable API for a missing session', async () => {
    fakeApi({ 'GET /api/v1/session': () => 'network' })
    renderApp('/', null)

    expect(
      await screen.findByText(/could not be reached/, undefined, { timeout: 3000 }),
    ).toBeInTheDocument()
    expect(screen.queryByLabelText('API key')).not.toBeInTheDocument()
  })
})

describe('the end of a session', () => {
  it('signs out, closes the stream and hides the data', async () => {
    const api = fakeApi({ 'DELETE /api/v1/session': () => ({ status: 204, body: null }) })
    const { user } = renderApp('/')
    expect(await screen.findByText('12')).toBeInTheDocument()

    await user.click(screen.getByRole('button', { name: 'Sign out' }))

    expect(await field()).toBeInTheDocument()
    expect(screen.queryByText('12')).not.toBeInTheDocument()
    expect(FakeSource.latest.closed).toBe(true)
    expect(api.sent('DELETE /api/v1/session')).toHaveLength(1)
  })

  it('does not claim to be signed out when the API did not answer', async () => {
    fakeApi({ 'DELETE /api/v1/session': () => 'network' })
    const { user } = renderApp('/jobs')

    await user.click(screen.getByRole('button', { name: 'Sign out' }))

    expect(await screen.findByText(/Still signed in/)).toBeInTheDocument()
    expect(screen.getByRole('heading', { level: 1, name: 'Jobs' })).toBeInTheDocument()
  })

  it('returns to the sign-in form when the stream ends because of a revoked key', async () => {
    const api = fakeApi()
    renderApp('/jobs')
    FakeSource.latest.emit('ready')

    api.set('GET /api/v1/session', over)
    FakeSource.latest.emit('error')

    expect(await field()).toBeInTheDocument()
    expect(screen.getByText(/Your session has ended/)).toBeInTheDocument()
  })

  it('returns to the sign-in form when a change is refused, without sending it again', async () => {
    const path = `/api/v1/jobs/${id(1)}`
    const active = job({ state: 'READY', finished_at: null, result: null })
    const api = fakeApi({
      [`GET ${path}`]: ok(active),
      [`GET ${path}/attempts`]: ok({ items: [], next_after: null }),
      [`GET ${path}/events`]: ok({ items: [], next_after: null }),
      [`POST ${path}/cancel`]: over,
    })
    const { user } = renderApp(`/jobs/${id(1)}`)
    await user.click(await screen.findByRole('button', { name: 'Cancel job' }))
    api.set('GET /api/v1/session', over)
    await user.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Cancel job' }))

    expect(await field()).toBeInTheDocument()
    expect(api.sent(`POST ${path}/cancel`)).toHaveLength(1)
  })

  it('keeps the page while the API cannot say who is signed in', async () => {
    const api = fakeApi({ 'GET /api/v1/overview': ok(overview()) })
    renderApp('/')
    expect(await screen.findByText('12')).toBeInTheDocument()

    api.set('GET /api/v1/session', () => 'network')
    FakeSource.latest.emit('error')

    await waitFor(() => expect(api.sent('GET /api/v1/session').length).toBeGreaterThan(0))
    expect(screen.getByText('12')).toBeInTheDocument()
  })
})

describe('roles', () => {
  const RUN = `/api/v1/workflow-runs/${id(7)}`
  const routes = {
    'GET /api/v1/schedules': ok(page([schedule()])),
    'GET /api/v1/workflow-definitions': ok(page([])),
    [`GET ${RUN}`]: ok(run()),
    [`GET ${RUN}/events`]: ok(page([])),
    [`GET /api/v1/workflow-definitions/${id(8)}`]: ok(definition()),
  }

  it.each([
    ['/jobs', 'Submit job', ['submitter', 'operator', 'administrator']],
    ['/schedules', 'Create schedule', ['operator', 'administrator']],
    ['/workflows', 'Start run', ['submitter', 'operator', 'administrator']],
    ['/workflows/definitions', 'Publish definition', ['operator', 'administrator']],
    [`/workflows/runs/${id(7)}`, 'Cancel run', ['operator', 'administrator']],
  ])('offers on %s "%s" only to the roles that may do it', async (path, name, allowed) => {
    for (const role of ['viewer', 'submitter', 'operator', 'administrator'] as const) {
      fakeApi(routes)
      const { unmount } = renderApp(path, role)
      await screen.findByRole('heading', { level: 1 })
      await waitFor(() => expect(screen.queryByText('Loading…')).not.toBeInTheDocument())
      expect(screen.queryAllByRole('button', { name }), role).toHaveLength(
        allowed.includes(role) ? 1 : 0,
      )
      unmount()
    }
  })

  it('has no page for access keys without the permission', async () => {
    fakeApi()
    renderApp('/access-keys', 'operator')

    expect(await screen.findByText('There is no such page.')).toBeInTheDocument()
    expect(screen.queryByRole('link', { name: 'Access keys' })).not.toBeInTheDocument()
  })
})
