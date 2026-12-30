import type { Page } from '@playwright/test'

import {
  adminKey,
  connection,
  DASHBOARD_URL,
  expect,
  open,
  post,
  signedIn,
  SIGNED_OUT,
  test,
  unique,
} from './support'

/** The browser logs every refused request, and these tests provoke some. */
function allowRefusals(errors: string[]) {
  const other = errors.filter((text) => !/status of 40[13]/.test(text))
  errors.splice(0, errors.length, ...other)
}

async function signIn(page: Page, key: string) {
  await page.getByLabel('API key').fill(key)
  await page.getByRole('button', { name: 'Sign in' }).click()
}

const issue = (request: Parameters<typeof post>[0], role: string) =>
  post<{ id: string; name: string; api_key: string }>(request, '/credentials', {
    name: unique(`e2e-${role}`),
    role,
  })

test.describe('without a session', () => {
  test.use({ storageState: SIGNED_OUT })

  test('a key opens a session that ends for good when signing out', async ({
    page,
    browserErrors,
  }) => {
    await page.goto('/jobs?state=DEAD')
    await signIn(page, `trk_${'x'.repeat(43)}`)
    await expect(page.getByRole('alert')).toContainText('the API key is not valid')

    await signIn(page, adminKey())
    await expect(connection(page)).toHaveText('Live')
    await expect(page).toHaveURL(/\/jobs\?state=DEAD$/)
    const [cookie] = await page.context().cookies()
    expect(cookie).toMatchObject({ httpOnly: true, sameSite: 'Strict', path: '/' })
    const visible = await page.evaluate(
      () =>
        JSON.stringify({ ...localStorage, ...sessionStorage }) + document.cookie + location.href,
    )
    expect(visible).not.toContain(adminKey())
    expect(visible).not.toContain(cookie!.value)

    await page.getByRole('button', { name: 'Sign out' }).click()
    await expect(page.getByLabel('API key')).toBeVisible()
    await page.reload()
    await expect(page.getByLabel('API key')).toBeVisible()
    // Also a copy of the cookie is worthless now.
    const replay = await page.request.get('/api/v1/jobs', {
      headers: { Cookie: `${cookie!.name}=${cookie!.value}` },
    })
    expect(replay.status()).toBe(401)
    allowRefusals(browserErrors)
  })
})

test('a viewer sees no controls, and the API refuses what the page does not offer', async ({
  browser,
  request,
}) => {
  const viewer = await issue(request, 'viewer')
  const context = await browser.newContext({
    baseURL: DASHBOARD_URL,
    storageState: await signedIn(viewer.api_key),
  })
  const page = await context.newPage()
  await open(page, '/jobs')
  await expect(page.getByRole('region', { name: 'Account' })).toContainText(viewer.name)
  await expect(page.getByRole('button', { name: 'Submit job' })).toHaveCount(0)
  await expect(page.getByRole('link', { name: 'Access keys' })).toHaveCount(0)

  const statuses = await page.evaluate(async () => {
    const send = async (path: string, body: object) => {
      const response = await fetch(`/api/v1${path}`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
      })
      return response.status
    }
    return [
      await send('/jobs', { task_name: 'demo.echo', task_version: 1, input: { message: 'no' } }),
      await send('/credentials', { name: 'mine', role: 'administrator' }),
      (await fetch('/api/v1/credentials')).status,
    ]
  })
  expect(statuses).toEqual([403, 403, 403])
  await context.close()
  await post(request, `/credentials/${viewer.id}/revoke`)
})

test('a key created here works until it is revoked, also in an open browser', async ({
  page,
  browser,
}) => {
  const name = unique('e2e-key')
  await open(page, '/access-keys')
  await page.getByRole('button', { name: 'Create key' }).click()
  const dialog = page.getByRole('dialog')
  await dialog.getByLabel('Name').fill(name)
  await dialog.getByLabel('Role').selectOption('operator')
  await dialog.getByRole('button', { name: 'Create key' }).click()
  const key = (await dialog.getByText(/^trk_/).textContent())!
  await dialog.getByRole('button', { name: 'I have copied the key' }).click()
  await expect(page.getByText(key)).toHaveCount(0)

  const context = await browser.newContext({
    baseURL: DASHBOARD_URL,
    storageState: SIGNED_OUT,
  })
  const other = await context.newPage()
  await other.goto('/jobs')
  await signIn(other, key)
  await expect(connection(other)).toHaveText('Live')
  await expect(other.getByRole('button', { name: 'Submit job' })).toBeVisible()

  await page.getByRole('button', { name: `Revoke ${name}` }).click()
  await dialog.getByRole('button', { name: 'Revoke key' }).click()
  await expect(dialog).toBeHidden()
  const revoked = Date.now()
  await expect(other.getByText('Your session has ended.')).toBeVisible({ timeout: 15_000 })
  console.log(`The other browser was signed out ${Date.now() - revoked} ms after the revocation`)
  await expect(other.getByRole('table', { name: 'Jobs' })).toHaveCount(0)
  await context.close()
})

test('the monitoring page shows what the workers just did', async ({ page, request }) => {
  const job = await post<{ id: string }>(request, '/jobs', {
    task_name: 'demo.echo',
    task_version: 1,
    input: { message: 'measured' },
  })
  await open(page, `/jobs/${job.id}`)
  await expect(page.getByRole('list', { name: 'Events' })).toContainText('job.succeeded')

  await page.getByRole('link', { name: 'Monitoring' }).click()
  const totals = page.getByRole('region', { name: 'Totals of the period' })
  await expect(totals).toContainText(/[1-9]\d* jobs ended/)
  await expect(totals).toContainText(/\d+\.\d %/)
  const execution = page
    .getByRole('table', { name: 'Latency' })
    .getByRole('row', { name: /Attempt duration \(claim to finish\)/ })
  await expect(execution).toContainText(/ m?s/)
  await page.getByRole('combobox', { name: 'Period' }).selectOption('24h')
  await expect(page).toHaveURL(/window=24h/)
})
