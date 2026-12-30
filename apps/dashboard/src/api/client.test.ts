/** What the dashboard concludes from each kind of response. */
import { afterEach, describe, expect, it, vi } from 'vitest'

import { ApiError, outcomeUnknown, request } from './client'

const answer = (response: () => Response | Promise<Response>) => {
  const fetch = vi.fn<(path: string, init: RequestInit) => Promise<Response>>(async () =>
    response(),
  )
  vi.stubGlobal('fetch', fetch)
  return fetch
}

const failure = async (response: () => Response) => {
  answer(response)
  const error = await request<{ id: string }>('/api/v1/jobs', ['id']).catch((e: unknown) => e)
  expect(error).toBeInstanceOf(ApiError)
  return error as ApiError
}

afterEach(() => void vi.unstubAllGlobals())

describe('request', () => {
  it('returns the body and sends only the parameters that are set', async () => {
    const fetch = answer(() => Response.json({ id: 'a' }))

    await expect(
      request('/api/v1/jobs', ['id'], {
        query: { state: 'DEAD', queue: '', cursor: undefined, limit: 25 },
        idempotencyKey: 'key-1',
        method: 'POST',
        body: { n: 1 },
      }),
    ).resolves.toEqual({ id: 'a' })

    const [path, init] = fetch.mock.calls[0]!
    expect(path).toBe('/api/v1/jobs?state=DEAD&limit=25')
    expect(init).toMatchObject({ method: 'POST', body: '{"n":1}', redirect: 'error' })
    expect(init.headers).toMatchObject({ 'Idempotency-Key': 'key-1' })
  })

  it('reads the error of the API, and knows that a refusal changed nothing', async () => {
    const error = await failure(() =>
      Response.json(
        {
          code: 'validation_error',
          message: 'The request is not valid.',
          request_id: 'req-9',
          details: [{ loc: ['body', 'queue'], message: 'too long' }],
        },
        { status: 422 },
      ),
    )

    expect(error).toMatchObject({
      kind: 'rejected',
      status: 422,
      code: 'validation_error',
      requestId: 'req-9',
    })
    expect(error.details).toHaveLength(1)
    expect(outcomeUnknown(error)).toBe(false)
  })

  it('discards malformed error details without hiding the failure', async () => {
    const error = await failure(() =>
      Response.json(
        {
          code: 'validation_error',
          message: 'Refused.',
          details: [null, { loc: ['body', {}], message: 'Bad value' }],
        },
        { status: 422 },
      ),
    )
    expect(error.details).toEqual([{ loc: ['body'], message: 'Bad value', type: undefined }])
  })

  it('rejects a response with a non-array item list', async () => {
    answer(() => Response.json({ items: null, next_cursor: null }))
    await expect(request<{ items: unknown[] }>('/api/v1/jobs', ['items'])).rejects.toMatchObject({
      kind: 'unreadable',
    })
  })

  it.each([
    ['server', () => Response.json({ code: 'internal', message: 'Failed.' }, { status: 500 })],
    ['server', () => new Response('<html>Bad Gateway</html>', { status: 502 })],
    ['unreadable', () => new Response('<html>a sign-in page</html>')],
    ['unreadable', () => Response.json({ state: 'READY' })],
  ] as const)('leaves the outcome unknown after a %s failure', async (kind, response) => {
    const error = await failure(response)

    expect(error.kind).toBe(kind)
    expect(outcomeUnknown(error)).toBe(true)
  })

  it('leaves the outcome unknown when no answer arrives', async () => {
    const error = await failure(() => {
      throw new TypeError('Failed to fetch')
    })

    expect(error).toMatchObject({ kind: 'network', message: 'The server could not be reached.' })
    expect(outcomeUnknown(error)).toBe(true)
  })
})
