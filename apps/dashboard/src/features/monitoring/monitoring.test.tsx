import { screen, within } from '@testing-library/react'
import { expect, it } from 'vitest'

import { overview, statistics } from '../../test/fixtures'
import { apiError, fakeApi, ok, renderApp } from '../../test/harness'

const STATISTICS = 'GET /api/v1/statistics'
const region = (name: string) => within(screen.getByRole('region', { name }))
const busy = statistics({
  buckets: [
    { start: '2026-03-01T10:00:00Z', succeeded: 80, dead: 2, cancelled: 3 },
    { start: '2026-03-01T10:02:00Z', succeeded: 28, dead: 2, cancelled: 5 },
  ],
  attempts: { SUCCEEDED: 108, FAILED: 10, EXPIRED: 2, CANCELLED: 5 },
  execution: { samples: 118, p50: 0.042, p95: 3.5 },
  waiting: { samples: 120, p50: 0.0061, p95: 150 },
  workflow_runs: { SUCCEEDED: 3, FAILED: 1, CANCELLED: 0 },
})

it('computes rates from what the server measured', async () => {
  fakeApi({
    [STATISTICS]: ok(busy),
    'GET /api/v1/overview': ok(
      overview({
        queues: [
          { queue: 'a', due: 4, waiting: 1, oldest_due_at: '2026-03-01T09:00:00Z' },
          { queue: 'b', due: 3, waiting: 0, oldest_due_at: null },
        ].map((queue) => ({ ...queue, running: 0, blocked: 0, live_workers: 1 })),
      }),
    ),
  })
  renderApp('/monitoring')

  expect(await screen.findByText('2.00 / min')).toBeInTheDocument()
  const totals = region('Totals of the period')
  expect(totals.getByText('96.4 %')).toBeInTheDocument() // 108 of 112
  expect(totals.getByText('3.6 %')).toBeInTheDocument()
  expect(totals.getByText('9.6 %')).toBeInTheDocument() // 12 of 125 attempts
  expect(region('Backlog now').getByText('7')).toBeInTheDocument()
  expect(region('Worker utilization now').getByText('12.5 %')).toBeInTheDocument()
  const latency = screen.getByRole('table', { name: 'Latency' })
  expect(latency).toHaveTextContent('Attempt duration (claim to finish)42 ms3.50 s118')
  expect(latency).toHaveTextContent('Wait before the last attempt6.1 ms2.5 min120')
  expect(latency).toHaveTextContent('Whole workflow runNo dataNo data0')
  expect(screen.getByRole('table', { name: 'Workflow outcomes' })).toHaveTextContent('75.0 %')
})

it('shows no rate or latency when nothing happened, instead of zero', async () => {
  fakeApi({
    [STATISTICS]: ok(statistics()),
    'GET /api/v1/overview': ok(
      overview({ workers: { alive: 0, lost: 0, stopped: 0, slots: 0, active_jobs: 0 } }),
    ),
  })
  renderApp('/monitoring')

  expect(await screen.findByText('No job ended in this period.')).toBeInTheDocument()
  expect(region('Totals of the period').getAllByText('—')).toHaveLength(3)
  expect(screen.getAllByText('No data')).toHaveLength(6)
  expect(screen.getByText('Not available without a live worker')).toBeInTheDocument()
})

it('reads another period and keeps it in the address', async () => {
  const api = fakeApi({ [STATISTICS]: ok(busy) })
  const { user } = renderApp('/monitoring?window=6h')
  await screen.findByText('2.00 / min')

  await user.selectOptions(screen.getByLabelText('Period'), 'Last 24 hours')

  expect(screen.getByLabelText('Period')).toHaveValue('24h')
  expect(api.sent(STATISTICS).map((call) => call.query.get('window'))).toEqual(['6h', '24h'])
})

it('says when the measurements are unavailable, and still shows the rest', async () => {
  fakeApi({ [STATISTICS]: apiError(503, 'storage_unavailable', 'the database is unavailable') })
  renderApp('/monitoring')

  expect(await screen.findByText('Could not load this data.')).toBeInTheDocument()
  expect(screen.getByText('the database is unavailable')).toBeInTheDocument()
  expect(region('Worker utilization now').getByText('Live workers')).toBeInTheDocument()
  expect(screen.queryByRole('table', { name: 'Latency' })).not.toBeInTheDocument()
})
