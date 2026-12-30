import { execFileSync } from 'node:child_process'

import {
  expect,
  request as api,
  test as base,
  type APIRequestContext,
  type Page,
} from '@playwright/test'

export const DASHBOARD_URL = process.env.DASHBOARD_URL ?? 'http://127.0.0.1:8080'

/** The key of an administrator, with which the tests sign in and prepare what they need. */
export function adminKey(): string {
  const key = process.env.TASKRAIL_API_KEY
  if (!key) throw new Error('set TASKRAIL_API_KEY to the key of an administrator')
  return key
}

export const SIGNED_OUT = { cookies: [], origins: [] }

/**
 * A signed-in browser: the cookie that the sign-in form would have received. It starts without
 * cookies, because Playwright otherwise adds those of the test, and signing in ends the session
 * that a browser had before.
 */
export async function signedIn(key: string) {
  const context = await api.newContext({ baseURL: DASHBOARD_URL, storageState: SIGNED_OUT })
  const response = await context.post('/api/v1/session', {
    headers: { Origin: new URL(DASHBOARD_URL).origin },
    data: { api_key: key },
  })
  expect(response.status(), 'sign in').toBe(200)
  const state = await context.storageState()
  await context.dispose()
  return state
}

type Session = Awaited<ReturnType<typeof signedIn>>

/**
 * Pages are signed in as an administrator, and `request` sends the administrator's key. Every
 * test fails on an error in the browser, unless it says that it expects some.
 */
export const test = base.extend<{ browserErrors: string[] }, { session: Session }>({
  // eslint-disable-next-line no-empty-pattern -- Playwright insists on a destructured argument
  session: [async ({}, provide) => provide(await signedIn(adminKey())), { scope: 'worker' }],
  storageState: ({ session }, provide) => provide(session),
  request: async ({ baseURL }, provide) => {
    const context = await api.newContext({
      baseURL,
      extraHTTPHeaders: { Authorization: `Bearer ${adminKey()}` },
    })
    await provide(context)
    await context.dispose()
  },
  browserErrors: [
    async ({ page }, use) => {
      const errors: string[] = []
      page.on('console', (message) => {
        if (message.type() === 'error') errors.push(message.text())
      })
      page.on('pageerror', (error) => errors.push(error.message))
      await use(errors)
      expect(errors).toEqual([])
    },
    { auto: true },
  ],
})

export { expect }

/** Tests run again and again against one database. */
export const unique = (prefix: string) => `${prefix}_${Date.now().toString(36)}`

export const connection = (page: Page) => page.locator('[aria-label="Connection"]')

export async function open(page: Page, path: string) {
  await page.goto(path)
  await expect(connection(page)).toHaveText('Live')
}

export async function post<T>(request: APIRequestContext, path: string, data?: unknown) {
  const response = await request.post(`/api/v1${path}`, { data })
  expect(response.ok(), `${path}: ${response.status()}`).toBe(true)
  return (await response.json()) as T
}

export async function read<T>(request: APIRequestContext, path: string) {
  const response = await request.get(`/api/v1${path}`)
  expect(response.ok(), `${path}: ${response.status()}`).toBe(true)
  return (await response.json()) as T
}

/** Controls containers of the Compose stack, to make real failures. */
export const docker = (...args: string[]) => execFileSync('docker', args, { encoding: 'utf8' })

export function composeContainers(service: 'api' | 'worker') {
  const project = process.env.COMPOSE_PROJECT_NAME ?? 'taskrail'
  const find = (name: string) =>
    docker(
      'ps',
      '--no-trunc',
      '--format',
      '{{.ID}}',
      '--filter',
      `label=com.docker.compose.project=${project}`,
      '--filter',
      `label=com.docker.compose.service=${name}`,
    )
      .trim()
      .split('\n')
      .filter(Boolean)
  // In a public deployment only the ingress publishes a port.
  const [entrance] = [...find('ingress'), ...find('dashboard')]
  expect(entrance, `running dashboard for Compose project ${project}`).toBeDefined()
  const address = new URL(DASHBOARD_URL)
  expect(['localhost', '127.0.0.1']).toContain(address.hostname)
  const port = address.port || (address.protocol === 'https:' ? '443' : '80')
  expect(
    docker('port', entrance!).split('\n'),
    'Compose project serves the test URL',
  ).toContainEqual(expect.stringMatching(new RegExp(`-> 127\\.0\\.0\\.1:${port}$`)))
  return find(service)
}
