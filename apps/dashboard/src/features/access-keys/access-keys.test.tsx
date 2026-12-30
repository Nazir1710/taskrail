import { screen, waitFor, within } from '@testing-library/react'
import { expect, it } from 'vitest'

import { credential, id, page, principal } from '../../test/fixtures'
import { apiError, fakeApi, ok, renderApp, type Route } from '../../test/harness'

const KEY = 'trk_' + 'n'.repeat(43)
const mine = credential({ id: principal().credential_id, name: 'me', role: 'administrator' })
const routes = (): Record<string, Route> => ({
  'GET /api/v1/credentials': ok(
    page([
      credential(),
      mine,
      credential({ id: id('c'), name: 'old', revoked_at: '2026-03-01T10:00:00Z' }),
      credential({ id: id('d'), name: 'late', expires_at: '2026-03-01T10:00:00Z' }),
    ]),
  ),
})
const dialog = () => within(screen.getByRole('dialog'))
const table = () => screen.findByRole('table', { name: 'Access keys' })

it('creates a key and shows it once', async () => {
  const api = fakeApi({
    ...routes(),
    'POST /api/v1/credentials': () => ({
      status: 201,
      body: { ...credential({ name: 'nightly' }), api_key: KEY },
    }),
  })
  const { user } = renderApp('/access-keys')
  await user.click(screen.getByRole('button', { name: 'Create key' }))
  await user.type(dialog().getByLabelText('Name'), 'nightly')
  await user.selectOptions(dialog().getByLabelText('Role'), 'submitter')
  await user.selectOptions(dialog().getByLabelText('Expires'), 'Never')
  await user.click(dialog().getByRole('button', { name: 'Create key' }))

  expect(await screen.findByText(KEY)).toBeInTheDocument()
  expect(api.sent('POST /api/v1/credentials').map((call) => call.body)).toEqual([
    { name: 'nightly', role: 'submitter', expires_at: null },
  ])
  await user.click(dialog().getByRole('button', { name: 'I have copied the key' }))
  expect(screen.queryByText(KEY)).not.toBeInTheDocument()
})

it('does not send a creation again when its outcome is unknown', async () => {
  const api = fakeApi({ ...routes(), 'POST /api/v1/credentials': () => 'network' })
  const { user } = renderApp('/access-keys')
  await user.click(screen.getByRole('button', { name: 'Create key' }))
  await user.type(dialog().getByLabelText('Name'), 'nightly')
  await user.click(dialog().getByRole('button', { name: 'Create key' }))

  expect(
    await screen.findByText('It is not known whether the change was made.'),
  ).toBeInTheDocument()
  expect(dialog().getByRole('button', { name: 'Create key' })).toBeDisabled()
  expect(dialog().queryByRole('button', { name: /again/ })).not.toBeInTheDocument()
  expect(api.sent('POST /api/v1/credentials')).toHaveLength(1)
})

it('tells active, expired and revoked keys apart and protects the one in use', async () => {
  fakeApi(routes())
  renderApp('/access-keys')
  const row = (name: string, keys: HTMLElement) =>
    within(within(keys).getByText(name).closest('tr')!)

  const keys = await table()
  expect(row('ci', keys).getByText('Active')).toBeInTheDocument()
  expect(row('ci', keys).getByRole('button', { name: 'Revoke ci' })).toBeInTheDocument()
  expect(row('me', keys).getByRole('button', { name: 'Rotate me' })).toBeInTheDocument()
  expect(row('me', keys).queryByRole('button', { name: 'Revoke me' })).not.toBeInTheDocument()
  expect(row('old', keys).getByText('Revoked')).toBeInTheDocument()
  expect(row('late', keys).getByText('Expired')).toBeInTheDocument()
  expect(row('old', keys).queryByRole('button')).not.toBeInTheDocument()
})

it('rotates with the chosen overlap and shows the new key', async () => {
  const path = `/api/v1/credentials/${id('b')}/rotate`
  const api = fakeApi({
    ...routes(),
    [`POST ${path}`]: ok({ ...credential(), api_key: KEY }),
  })
  const { user } = renderApp('/access-keys')
  await user.click(within(await table()).getByRole('button', { name: 'Rotate ci' }))
  await user.selectOptions(dialog().getByLabelText('The old key'), 'Works for 1 more hour')
  await user.click(dialog().getByRole('button', { name: 'Rotate key' }))

  expect(await screen.findByText(KEY)).toBeInTheDocument()
  expect(api.sent(`POST ${path}`)[0]!.body).toEqual({ grace_seconds: 3600 })
})

it('revokes after confirmation and shows a refusal of the server', async () => {
  const path = `/api/v1/credentials/${id('b')}/revoke`
  const api = fakeApi({
    ...routes(),
    [`POST ${path}`]: apiError(403, 'permission_denied', 'the role operator does not include it'),
  })
  const { user } = renderApp('/access-keys')
  await user.click(within(await table()).getByRole('button', { name: 'Revoke ci' }))
  expect(api.sent(`POST ${path}`)).toHaveLength(0)
  await user.click(dialog().getByRole('button', { name: 'Revoke key' }))
  expect(await screen.findByText(/does not include it/)).toBeInTheDocument()

  api.set(`POST ${path}`, ok(credential({ revoked_at: '2026-03-01T10:00:00Z' })))
  await user.click(dialog().getByRole('button', { name: 'Revoke key' }))
  await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
  expect(api.sent(`POST ${path}`)).toHaveLength(2)
})
