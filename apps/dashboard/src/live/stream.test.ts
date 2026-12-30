/** The life of one event stream connection. */
import { afterEach, beforeEach, expect, it, vi } from 'vitest'

import { openStream, SILENCE_LIMIT_MS } from './stream'
import { FakeSource } from '../test/harness'

beforeEach(() => void vi.useFakeTimers())
afterEach(() => void vi.useRealTimers())

function open() {
  const states: string[] = []
  const topics: string[][] = []
  const onReady = vi.fn()
  const close = openStream({
    url: '/stream',
    create: (url) => new FakeSource(url),
    onState: (state) => states.push(state),
    onReady,
    onInvalidate: (received) => topics.push(received),
  })
  return { states, topics, onReady, close }
}

it('reconnects with growing delays, and starts over after a success', () => {
  const stream = open()

  for (const delay of [1_000, 2_000, 5_000]) {
    const before = FakeSource.all.length
    FakeSource.latest.emit('error')
    vi.advanceTimersByTime(delay - 1)
    expect(FakeSource.all).toHaveLength(before)
    vi.advanceTimersByTime(1)
    expect(FakeSource.all).toHaveLength(before + 1)
  }
  expect(FakeSource.all.slice(0, -1).every((source) => source.closed)).toBe(true)

  FakeSource.latest.emit('ready')
  FakeSource.latest.emit('error')
  vi.advanceTimersByTime(1_000)

  expect(FakeSource.all).toHaveLength(5)
  expect(stream.onReady).toHaveBeenCalledTimes(1)
  expect(stream.states.slice(-3)).toEqual(['live', 'offline', 'connecting'])
  stream.close()
})

it('gives up on a connection that has gone silent', () => {
  const stream = open()
  FakeSource.latest.emit('ready')

  vi.advanceTimersByTime(SILENCE_LIMIT_MS - 1)
  FakeSource.latest.emit('ping')
  vi.advanceTimersByTime(SILENCE_LIMIT_MS - 1)
  expect(stream.states.at(-1)).toBe('live')
  vi.advanceTimersByTime(1)

  expect(stream.states.at(-1)).toBe('offline')
  stream.close()
})

it('passes on topics, ignoring what it cannot read, until it is closed', () => {
  const stream = open()

  FakeSource.latest.emit('invalidate', { topics: ['jobs', 7] })
  FakeSource.latest.emit('invalidate', 'nonsense')
  FakeSource.latest.emit('error')
  stream.close()
  vi.advanceTimersByTime(60_000)

  expect(stream.topics).toEqual([['jobs'], []])
  expect(FakeSource.all).toHaveLength(1)
})
