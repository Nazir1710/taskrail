/** Overview, workers, schedules and dead letters. */
import { screen, waitFor, within } from '@testing-library/react'
import { describe, expect, it } from 'vitest'

import { attempt, id, job, overview, page, schedule, sequence, worker } from '../test/fixtures'
import { fakeApi, ok, renderApp, type Route } from '../test/harness'

const row = (table: HTMLElement, text: string) =>
  within(within(table).getByText(text).closest('tr')!)

describe('overview', () => {
  it('shows the counts of the server and the jobs no worker can run', async () => {
    fakeApi({
      'GET /api/v1/overview': ok(
        overview({
          queues: [
            {
              queue: 'reports',
              running: 0,
              due: 4,
              waiting: 0,
              blocked: 0,
              live_workers: 0,
              oldest_due_at: '2026-03-01T09:00:00Z',
            },
          ],
          unserved: [{ queue: 'reports', task_name: 'demo.sum', task_version: 2, due_jobs: 4 }],
        }),
      ),
    })

    renderApp('/')

    expect(await screen.findByText(/Due jobs that no live worker can run/)).toBeInTheDocument()
    expect(screen.getByRole('table', { name: 'Queues' })).toHaveTextContent('reports')
    expect(screen.getByText('12')).toBeInTheDocument()
  })
})

describe('workers', () => {
  it('tells live, lost and stopped workers apart and shows their capacity', async () => {
    fakeApi({
      'GET /api/v1/workers': ok(
        page([
          worker(),
          worker({ id: id(2), label: 'worker-b', state: 'LOST', active_jobs: 0 }),
          worker({
            id: id(3),
            label: 'worker-c',
            state: 'STOPPED',
            active_jobs: 0,
            shutdown_at: '2026-03-01T10:05:00Z',
          }),
        ]),
      ),
    })

    renderApp('/workers')

    const table = await screen.findByRole('table', { name: 'Workers' })
    expect(row(table, 'worker-a').getByText('Alive')).toBeInTheDocument()
    expect(row(table, 'worker-a').getByText('1 of 4 slots')).toBeInTheDocument()
    expect(row(table, 'worker-b').getByText('Lost')).toBeInTheDocument()
    expect(row(table, 'worker-c').getByText('Stopped')).toBeInTheDocument()
  })
})

describe('schedules', () => {
  const SCHEDULE = `/api/v1/schedules/${id(5)}`
  const routes = (value = schedule()): Record<string, Route> => ({
    'GET /api/v1/schedules': ok(page([value])),
    [`GET ${SCHEDULE}`]: ok(value),
    [`GET ${SCHEDULE}/occurrences`]: ok(page([])),
    [`PATCH ${SCHEDULE}`]: ok(value),
    'POST /api/v1/schedules': () => ({ status: 201, body: value }),
  })

  it('checks the cron expression before creating a schedule', async () => {
    const api = fakeApi(routes())
    const { user } = renderApp('/schedules')
    await user.click(screen.getByRole('button', { name: 'Create schedule' }))
    const dialog = within(await screen.findByRole('dialog'))
    await user.selectOptions(await dialog.findByLabelText('Task'), 'demo.sum@2')
    const cron = dialog.getByLabelText('Cron expression (UTC)')

    await user.clear(cron)
    await user.type(cron, '0 25 * * *')
    await user.click(dialog.getByRole('button', { name: 'Create schedule' }))
    expect(dialog.getByText('25 is out of range for the hour field.')).toBeInTheDocument()
    expect(api.sent('POST /api/v1/schedules')).toHaveLength(0)

    await user.clear(cron)
    await user.type(cron, '30  6 * * MON-FRI')
    await user.click(dialog.getByRole('button', { name: 'Create schedule' }))

    await waitFor(() => expect(api.sent('POST /api/v1/schedules')).toHaveLength(1))
    expect(api.sent('POST /api/v1/schedules')[0]!.body).toMatchObject({
      cron_expression: '30 6 * * MON-FRI',
      input: { values: [] },
      enabled: true,
    })
  })

  it('sends only what an edit changed, leaving the stored input alone', async () => {
    const api = fakeApi(routes())
    const { user } = renderApp('/schedules')

    await user.click(await screen.findByRole('button', { name: /Edit schedule/ }))
    const dialog = within(await screen.findByRole('dialog'))
    await user.click(await dialog.findByRole('button', { name: 'Save changes' }))
    expect(dialog.getByText('Nothing was changed, so nothing was sent.')).toBeInTheDocument()

    await user.clear(dialog.getByLabelText('Queue'))
    await user.type(dialog.getByLabelText('Queue'), 'reports')
    await user.click(dialog.getByRole('button', { name: 'Save changes' }))

    await waitFor(() => expect(api.sent(`PATCH ${SCHEDULE}`)).toHaveLength(1))
    expect(api.sent(`PATCH ${SCHEDULE}`)[0]!.body).toEqual({ queue: 'reports' })
  })

  it('explains that disabling does not cancel jobs, then disables', async () => {
    const api = fakeApi(routes())
    const { user } = renderApp('/schedules')

    await user.click(await screen.findByRole('button', { name: /Disable schedule/ }))
    const dialog = screen.getByRole('dialog')
    expect(dialog).toHaveTextContent('Jobs that already exist are not cancelled')
    await user.click(within(dialog).getByRole('button', { name: 'Disable schedule' }))

    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
    expect(api.sent(`PATCH ${SCHEDULE}`)[0]!.body).toEqual({ enabled: false })
  })
})

describe('dead letters', () => {
  const dead = job({
    state: 'DEAD',
    error_code: 'task_error',
    latest_attempt: attempt({ outcome: 'FAILED', error_code: 'task_error' }),
  })
  const node = job({
    id: id(2),
    state: 'DEAD',
    error_code: 'reference_not_found',
    attempt_count: 0,
    workflow_run_id: id(7),
    node_id: 'report',
    latest_attempt: null,
  })
  const letters = ok(page([dead, node]))

  it('explains a failure without an attempt, and offers no redrive for a node', async () => {
    fakeApi({ 'GET /api/v1/dead-letters': letters })

    renderApp('/dead-letters')

    const table = await screen.findByRole('table', { name: 'Dead letters' })
    const nodeRow = row(table, 'reference_not_found')
    expect(nodeRow.getByText(/No attempt: the input/)).toBeInTheDocument()
    expect(nodeRow.queryByRole('button', { name: /Redrive/ })).not.toBeInTheDocument()
    expect(nodeRow.getByRole('link', { name: 'Workflow node' })).toHaveAttribute(
      'href',
      `/workflows/runs/${id(7)}?node=report`,
    )
  })

  it('redrives after confirmation and opens the new job', async () => {
    const copy = job({ id: id(3), state: 'READY', original_job_id: dead.id })
    const redrive = `POST /api/v1/jobs/${dead.id}/redrive`
    const api = fakeApi({
      'GET /api/v1/dead-letters': letters,
      [redrive]: () => ({ status: 201, body: copy }),
      [`GET /api/v1/jobs/${copy.id}`]: ok(copy),
      [`GET /api/v1/jobs/${copy.id}/attempts`]: ok(sequence([])),
      [`GET /api/v1/jobs/${copy.id}/events`]: ok(sequence([])),
    })
    const { user } = renderApp('/dead-letters')

    await user.click(await screen.findByRole('button', { name: /Redrive job/ }))
    expect(api.sent(redrive)).toHaveLength(0)
    await user.click(
      within(screen.getByRole('dialog')).getByRole('button', { name: 'Redrive job' }),
    )

    await waitFor(() =>
      expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent('33333333'),
    )
    expect(api.sent(redrive)[0]!.headers['Idempotency-Key']).toBeTruthy()
  })
})
