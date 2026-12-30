import { composeContainers, connection, docker, expect, open, post, test, unique } from './support'

test('a schedule is created, edited and disabled', async ({ page }) => {
  const queue = unique('e2e')
  await open(page, '/schedules')
  await page.getByRole('button', { name: 'Create schedule' }).click()
  const dialog = page.getByRole('dialog')
  await dialog.getByLabel('Task').selectOption('demo.echo@1')
  await dialog.getByLabel('Queue').fill(queue)
  await dialog.getByLabel('Cron expression (UTC)').fill('0 3 1 1 *')
  await dialog.getByRole('button', { name: 'Create schedule' }).click()
  const definition = page.getByRole('region', { name: 'Definition' })
  await expect(definition).toContainText(queue)
  await expect(definition).toContainText('0 3 1 1 *')

  await page.getByRole('button', { name: 'Edit', exact: true }).click()
  await dialog.getByLabel('Cron expression (UTC)').fill('30 4 1 1 *')
  await dialog.getByRole('button', { name: 'Save changes' }).click()
  await expect(definition).toContainText('30 4 1 1 *')

  await page.getByRole('button', { name: /^Disable schedule / }).click()
  await expect(dialog).toContainText('are not cancelled')
  await dialog.getByRole('button', { name: 'Disable schedule' }).click()
  await expect(page.getByText('Disabled', { exact: true })).toBeVisible()
  await expect(page.getByRole('button', { name: /^Enable schedule / })).toBeVisible()
})

test('workers are listed with their capacity', async ({ page }) => {
  await open(page, '/workers')

  const alive = page.getByRole('row').filter({ hasText: 'Alive' })
  await expect(alive.first()).toContainText(/\d+ of 4 slots/)
})

test('polling shows committed changes when the browser receives no stream messages', async ({
  page,
  request,
}) => {
  await page.addInitScript(() => {
    Object.defineProperty(window, 'EventSource', {
      value: class extends EventTarget {
        close() {}
      },
    })
  })
  const queue = unique('polling')
  const job = await post<{ id: string }>(request, '/jobs', {
    task_name: 'demo.echo',
    task_version: 1,
    input: { message: 'polling' },
    queue,
  })
  await page.goto(`/jobs/${job.id}`)
  await expect(connection(page)).toHaveText('Polling')
  await expect(page.getByRole('button', { name: 'Cancel job' })).toBeVisible()
  await post(request, `/jobs/${job.id}/cancel`)
  const committed = Date.now()
  await expect(page.getByRole('button', { name: 'Cancel job' })).toHaveCount(0, { timeout: 15_000 })
  await expect(page.getByText('Cancelled', { exact: true }).first()).toBeVisible()
  console.log(
    `Dashboard polling observed committed job cancellation after ${Date.now() - committed} ms`,
  )
})

test('an API outage is reported and recovered from', async ({ page, browserErrors }) => {
  test.setTimeout(180_000)
  await open(page, '/')
  await expect(page.getByRole('region', { name: 'Jobs by state' })).toBeVisible()
  const apis = composeContainers('api')
  expect(apis).toHaveLength(1)
  const api = apis[0]!

  const beforeOutage = browserErrors.length
  docker('stop', api)
  try {
    await expect(connection(page)).toHaveText('Unreachable', { timeout: 30_000 })
    await expect(page.getByText('What is shown may be out of date.')).toBeVisible()
    // What was read before stays on screen.
    await expect(page.getByRole('region', { name: 'Jobs by state' })).toBeVisible()
  } finally {
    docker('start', api)
  }

  await expect(connection(page)).toHaveText('Live', { timeout: 90_000 })
  await expect(page.getByText('What is shown may be out of date.')).toBeHidden()
  // The reverse proxy reports upstream failures while the API is deliberately stopped.
  const gatewayStatus = /^Failed to load resource: the server responded with a status of 50[234]\b/
  const duringOutage = browserErrors.splice(beforeOutage)
  browserErrors.push(...duringOutage.filter((message) => !gatewayStatus.test(message)))
})
