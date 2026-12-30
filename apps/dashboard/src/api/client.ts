/**
 * One HTTP request to the TaskRail API, and what can be concluded when it fails.
 *
 * Nothing here repeats a request. Reads are refreshed by TanStack Query; a change is only
 * ever sent again when the operator asks for it.
 */

export const REQUEST_TIMEOUT_MS = 15_000

export interface ErrorDetail {
  loc?: (string | number)[]
  message?: string
  type?: string
}

/**
 * - `rejected`: the API answered 4xx. Nothing changed.
 * - `server`: 5xx. A change may have happened.
 * - `network`: no answer arrived. A change may have happened.
 * - `unreadable`: an answer that is not the API's. A change may have happened.
 */
export type FailureKind = 'rejected' | 'server' | 'network' | 'unreadable'

export class ApiError extends Error {
  constructor(
    readonly kind: FailureKind,
    message: string,
    readonly status?: number,
    readonly code?: string,
    readonly requestId?: string,
    readonly details: ErrorDetail[] = [],
  ) {
    super(message)
    this.name = 'ApiError'
  }
}

/** The session or the credential behind it is over, or there never was one. */
export const isUnauthenticated = (error: unknown): boolean =>
  error instanceof ApiError && error.status === 401

export function outcomeUnknown(error: unknown): boolean {
  return !(error instanceof ApiError && error.kind === 'rejected')
}

export type Query = Record<string, string | number | boolean | null | undefined>

interface Options {
  method?: 'GET' | 'POST' | 'PATCH' | 'DELETE'
  query?: Query
  body?: unknown
  idempotencyKey?: string
  signal?: AbortSignal
}

function isObject(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

function errorDetails(value: unknown): ErrorDetail[] {
  if (!Array.isArray(value)) return []
  return value.filter(isObject).map(({ loc, message, type }) => ({
    loc: Array.isArray(loc)
      ? loc.filter((part) => typeof part === 'string' || typeof part === 'number')
      : undefined,
    message: typeof message === 'string' ? message : undefined,
    type: typeof type === 'string' ? type : undefined,
  }))
}

/**
 * `fields` are the members without which the response cannot be the one that was asked for;
 * none for an operation that answers without a body.
 */
export async function request<T>(
  path: string,
  fields: readonly (keyof T & string)[],
  { method = 'GET', query = {}, body, idempotencyKey, signal }: Options = {},
): Promise<T> {
  const params = new URLSearchParams()
  for (const [name, value] of Object.entries(query)) {
    if (value !== undefined && value !== null && value !== '') params.set(name, String(value))
  }
  const headers: Record<string, string> = { Accept: 'application/json' }
  if (body !== undefined) headers['Content-Type'] = 'application/json'
  if (idempotencyKey) headers['Idempotency-Key'] = idempotencyKey
  const timeout = AbortSignal.timeout(REQUEST_TIMEOUT_MS)

  let response: Response
  let text: string
  try {
    response = await fetch(params.size ? `${path}?${params}` : path, {
      method,
      headers,
      body: body === undefined ? undefined : JSON.stringify(body),
      signal: signal ? AbortSignal.any([signal, timeout]) : timeout,
      // The API never redirects; following one could send a change somewhere else.
      redirect: 'error',
      cache: 'no-store',
    })
    text = await response.text()
  } catch (error) {
    // A cancelled read is not a failure; let TanStack Query handle it.
    if (signal?.aborted) throw error
    const message = timeout.aborted
      ? 'The server did not answer in time.'
      : 'The server could not be reached.'
    throw new ApiError('network', message)
  }

  let data: unknown
  try {
    data = JSON.parse(text)
  } catch {
    data = undefined
  }
  if (!response.ok) {
    if (isObject(data) && typeof data.code === 'string' && typeof data.message === 'string') {
      throw new ApiError(
        response.status < 500 ? 'rejected' : 'server',
        data.message,
        response.status,
        data.code,
        typeof data.request_id === 'string' ? data.request_id : undefined,
        errorDetails(data.details),
      )
    }
    // A proxy answered, not the API: 502 and 504 mean it could not get an answer.
    throw new ApiError(
      response.status < 500 ? 'rejected' : 'server',
      response.status === 502 || response.status === 504
        ? 'The API behind the dashboard could not be reached.'
        : `The server answered with status ${response.status}.`,
      response.status,
    )
  }
  if (response.status === 204 && fields.length === 0) return undefined as T
  if (
    !isObject(data) ||
    fields.some(
      (field) => data[field] === undefined || (field === 'items' && !Array.isArray(data[field])),
    )
  ) {
    throw new ApiError(
      'unreadable',
      'The server sent a response that the dashboard cannot read.',
      response.status,
    )
  }
  return data as T
}
