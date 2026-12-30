/** Checks made on typed values, and the words used for job states and times. */
import { describe, expect, it } from 'vitest'

import { jobStatus } from '../components/state-badge'
import { cronProblem } from './cron'
import { formatRelative, formatTime } from './format'
import { schemaProblems, skeleton, type Schema } from './input'

const NOW = Date.parse('2026-03-01T12:00:00Z')
const at = (offset: number) => new Date(NOW + offset * 1000).toISOString()

describe('cron expressions', () => {
  it.each(['* * * * *', '*/15 0-6 1,15 JAN-MAR MON-FRI', '0 0 * * 7'])('accepts %s', (cron) => {
    expect(cronProblem(cron)).toBeNull()
  })

  it.each(['* * * *', '60 * * * *', '* * 0 * *', '*/0 * * * *', '@daily * * * *', '* * L * *'])(
    'reports %s',
    (cron) => expect(cronProblem(cron)).not.toBeNull(),
  )
})

describe('input schemas', () => {
  const schema: Schema = {
    type: 'object',
    additionalProperties: false,
    required: ['point', 'seconds'],
    properties: {
      point: { $ref: '#/$defs/Point' },
      seconds: { type: 'number', minimum: 0 },
      note: { anyOf: [{ type: 'string', maxLength: 3 }, { type: 'null' }] },
    },
    $defs: {
      Point: { type: 'object', required: ['x'], properties: { x: { type: 'integer' } } },
    },
  }

  it('accepts what the API accepts, including numbers written as text', () => {
    expect(schemaProblems({ point: { x: '2' }, seconds: '1.5', note: null }, schema)).toEqual([])
  })

  it('reports missing, unknown and out of range members', () => {
    expect(schemaProblems({ point: {}, seconds: -1, extra: 1 }, schema)).toEqual([
      'input.point.x is required',
      'input.seconds must be at least 0',
      'input.extra is not a known field',
    ])
  })

  it('leaves unknown keywords to the API', () => {
    expect(schemaProblems('anything', { type: 'something-new' })).toEqual([])
  })

  it('suggests the required fields', () => {
    expect(skeleton(schema)).toEqual({ point: { x: 0 }, seconds: 0 })
  })
})

describe('words for a job', () => {
  const job = { state: 'READY', available_at: at(-1), attempt_count: 0 }

  it.each([
    ['Queued', job],
    ['Scheduled', { ...job, available_at: at(60) }],
    ['Retry wait', { ...job, available_at: at(60), attempt_count: 1 }],
    ['Cancelling', { ...job, state: 'RUNNING', cancel_requested_at: at(0) }],
    ['Running', { ...job, state: 'RUNNING' }],
    ['Dead', { ...job, state: 'DEAD' }],
  ])('%s', (label, value) => expect(jobStatus(value, NOW).label).toBe(label))
})

it('writes times in UTC and as distances', () => {
  expect(formatTime('2026-03-01T13:30:00+01:00')).toBe('2026-03-01 12:30:00 UTC')
  expect(formatTime(null)).toBe('—')
  expect(formatRelative(at(-30), NOW)).toBe('30 s ago')
  expect(formatRelative(at(7200), NOW)).toBe('in 2 h')
})
