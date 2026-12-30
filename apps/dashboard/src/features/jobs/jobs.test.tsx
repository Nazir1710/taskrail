/** Listing, filtering, submitting and cancelling jobs. */
import { screen, waitFor, within } from '@testing-library/react'
import { describe, expect, it } from 'vitest'

import { attempt, event, id, job, page, sequence } from '../../test/fixtures'
import { apiError, fakeApi, ok, renderApp, type Route } from '../../test/harness'

const jobRoutes = (value = job()): Record<string, Route> => ({
  [`GET /api/v1/jobs/${value.id}`]: ok(value),
  [`GET /api/v1/jobs/${value.id}/attempts`]: ok(sequence([attempt()])),
  [`GET /api/v1/jobs/${value.id}/events`]: ok(sequence([event()])),
})

it('returns from job history to details and then to the filtered cursor', async () => {
  const api = fakeApi({ 'GET /api/v1/jobs': ok(page([job()])), ...jobRoutes() })
  const { user } = renderApp('/jobs?state=READY&queue=payments&page=previous,next')
  const list = await screen.findByRole('table', { name: 'Jobs' })
  await user.click(within(list).getByRole('link'))
  await user.click(await screen.findByRole('link', { name: 'Open full history' }))
  expect(await screen.findByRole('heading', { name: 'Job history' })).toBeVisible()
  await user.click(screen.getByRole('button', { name: 'Back to Job details' }))
  await user.click(await screen.findByRole('button', { name: 'Back to Jobs' }))
  expect(await screen.findByText('Page 3')).toBeVisible()
  expect(screen.getByLabelText('State')).toHaveValue('READY')
  expect(screen.getByLabelText('Queue')).toHaveValue('payments')
  expect(api.sent('GET /api/v1/jobs')[0]?.query.get('cursor')).toBe('next')
})

it('uses Jobs as a safe fallback when details are opened directly', async () => {
  fakeApi(jobRoutes())
  const { user } = renderApp(`/jobs/${job().id}`)
  await user.click(screen.getByRole('button', { name: 'Back to Jobs' }))
  expect(await screen.findByRole('heading', { name: 'Jobs' })).toBeVisible()
})

describe('job list', () => {
  it('shows loading, then that there is nothing', async () => {
    fakeApi()

    renderApp('/jobs')

    expect(screen.getByText('Loading…')).toBeInTheDocument()
    expect(await screen.findByText('No jobs yet.')).toBeInTheDocument()
  })

  it('offers to try again when the list cannot be loaded', async () => {
    const api = fakeApi({
      'GET /api/v1/jobs': apiError(503, 'storage_unavailable', 'The database is unavailable.'),
    })
    const { user } = renderApp('/jobs')
    expect(await screen.findByText('The database is unavailable.')).toBeInTheDocument()

    api.set('GET /api/v1/jobs', ok(page([job()])))
    await user.click(screen.getByRole('button', { name: 'Try again' }))

    expect(await screen.findByRole('table', { name: 'Jobs' })).toBeInTheDocument()
  })

  it('filters on the server and pages with cursors', async () => {
    const api = fakeApi({ 'GET /api/v1/jobs': ok(page([job()], 'cursor-2')) })
    const { user } = renderApp('/jobs')
    await screen.findByRole('table', { name: 'Jobs' })
    const last = () => Object.fromEntries(api.sent('GET /api/v1/jobs').at(-1)!.query)

    await user.click(screen.getByRole('button', { name: /Older/ }))
    await waitFor(() => expect(last()).toEqual({ limit: '25', cursor: 'cursor-2' }))
    expect(screen.getByText('Page 2')).toBeInTheDocument()

    // A new filter starts again at the first page.
    await user.selectOptions(screen.getByLabelText('State'), 'Dead')
    await waitFor(() => expect(last()).toEqual({ limit: '25', state: 'DEAD' }))
    expect(screen.getByText('Page 1')).toBeInTheDocument()

    await user.type(screen.getByLabelText('Queue'), 'Not A Queue{Enter}')
    expect(screen.getByText('That is not a queue name.')).toBeInTheDocument()
    await user.clear(screen.getByLabelText('Queue'))
    await user.type(screen.getByLabelText('Queue'), 'reports{Enter}')
    await waitFor(() => expect(last()).toMatchObject({ queue: 'reports', state: 'DEAD' }))

    await user.click(screen.getByRole('button', { name: 'Clear filters' }))
    expect(screen.getByLabelText('State')).toHaveValue('')
    expect(screen.getByLabelText('Queue')).toHaveValue('')
  })
})

describe('submitting a job', () => {
  async function form(routes: Record<string, Route>) {
    const api = fakeApi(routes)
    const view = renderApp('/jobs')
    await view.user.click(screen.getByRole('button', { name: 'Submit job' }))
    const dialog = within(await screen.findByRole('dialog'))
    const submit = () => view.user.click(dialog.getByRole('button', { name: 'Submit job' }))
    const fill = async (input: string) => {
      await view.user.selectOptions(await dialog.findByLabelText('Task'), 'demo.sum@2')
      await view.user.clear(dialog.getByLabelText('Input (JSON)'))
      await view.user.type(dialog.getByLabelText('Input (JSON)'), input.replace(/[[{]/g, '$&$&'))
    }
    return { api, dialog, submit, fill, ...view }
  }

  it('sends nothing until the input fits the schema of the task', async () => {
    const { api, dialog, submit, fill } = await form({})

    await fill('{"values": ["x"]}')
    await submit()

    expect(dialog.getByText('input.values[0] must be a number')).toBeInTheDocument()
    expect(api.sent('POST /api/v1/jobs')).toHaveLength(0)
  })

  it('sends the job with its settings and opens it', async () => {
    const created = job({ state: 'READY' })
    const { api, submit, fill } = await form({
      'POST /api/v1/jobs': () => ({ status: 201, body: created }),
      ...jobRoutes(created),
    })

    await fill('{"values": [1, 2]}')
    await submit()

    expect(await screen.findByRole('heading', { level: 1, name: /^Job/ })).toBeInTheDocument()
    const [sent] = api.sent('POST /api/v1/jobs')
    expect(sent!.body).toEqual({
      task_name: 'demo.sum',
      task_version: 2,
      queue: 'default',
      input: { values: [1, 2] },
      priority: 0,
      max_attempts: 5,
      timeout_seconds: 60,
      retry_initial_delay_seconds: 1,
      retry_max_delay_seconds: 300,
    })
    expect(sent!.headers['Idempotency-Key']).toMatch(/^[0-9a-f-]{36}$/)
  })

  it('never repeats a request by itself, and repeats it unchanged when asked', async () => {
    const created = job()
    const { api, dialog, submit, fill, user } = await form({
      'POST /api/v1/jobs': () => 'network',
      ...jobRoutes(created),
    })
    await fill('{"values": [1]}')
    await user.selectOptions(dialog.getByLabelText('Start'), 'delay')

    await submit()

    expect(await dialog.findByText('It is not known whether the change was made.')).toBeVisible()
    expect(dialog.getByRole('button', { name: 'Submit job' })).toBeDisabled()
    expect(api.sent('POST /api/v1/jobs')).toHaveLength(1)

    api.set('POST /api/v1/jobs', ok(created))
    await user.click(dialog.getByRole('button', { name: 'Send the same request again' }))

    await screen.findByRole('heading', { level: 1, name: /^Job/ })
    const [first, second] = api.sent('POST /api/v1/jobs')
    expect(second!.headers['Idempotency-Key']).toBe(first!.headers['Idempotency-Key'])
    expect(second!.body).toEqual(first!.body)
  })

  it('shows why the API refused, and that nothing changed', async () => {
    const { dialog, submit, fill } = await form({
      'POST /api/v1/jobs': apiError(422, 'unknown_task', 'The task is not registered.'),
    })

    await fill('{"values": [1]}')
    await submit()

    expect(await dialog.findByText('The request was refused. Nothing changed.')).toBeVisible()
    expect(dialog.getByText('The task is not registered.')).toBeInTheDocument()
    expect(dialog.getByRole('button', { name: 'Submit job' })).toBeEnabled()
  })
})

describe('job page', () => {
  it('cancels only after confirmation, and once', async () => {
    const waiting = job({ state: 'READY', finished_at: null })
    const cancel = `POST /api/v1/jobs/${waiting.id}/cancel`
    const api = fakeApi({
      ...jobRoutes(waiting),
      [cancel]: ok({ ...waiting, state: 'CANCELLED' }),
    })
    const { user } = renderApp(`/jobs/${waiting.id}`)

    await user.click(await screen.findByRole('button', { name: 'Cancel job' }))
    await user.click(screen.getByRole('button', { name: 'Keep as it is' }))
    expect(api.sent(cancel)).toHaveLength(0)

    await user.click(screen.getByRole('button', { name: 'Cancel job' }))
    const dialog = within(screen.getByRole('dialog'))
    await user.dblClick(dialog.getByRole('button', { name: 'Cancel job' }))

    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
    expect(api.sent(cancel)).toHaveLength(1)
  })

  it('shows attempts, events and the result, and no action that does not apply', async () => {
    const done = job({ original_job_id: id(6) })
    fakeApi(jobRoutes(done))

    renderApp(`/jobs/${done.id}`)

    expect(await screen.findByLabelText('Result of the job')).toHaveTextContent('"total": 6')
    expect(await screen.findByRole('table', { name: 'Attempts' })).toHaveTextContent('Succeeded')
    expect(screen.getByRole('list', { name: 'Events' })).toHaveTextContent('job.submitted')
    expect(screen.queryByRole('button', { name: /Cancel|Redrive/ })).not.toBeInTheDocument()
  })
})
