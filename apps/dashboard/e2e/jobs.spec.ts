import { expect, open, post, test, unique } from './support'

test('a job submitted in the form runs and its history appears without reloading', async ({
  page,
}) => {
  await open(page, '/jobs')
  await page.getByRole('button', { name: 'Submit job' }).click()
  const dialog = page.getByRole('dialog')
  await dialog.getByLabel('Task').selectOption('demo.sum@2')
  await dialog.getByLabel('Input (JSON)').fill('{"values": [2, 3, 4]}')
  await dialog.getByRole('button', { name: 'Submit job' }).click()

  await expect(page.getByRole('heading', { level: 1 })).toContainText('Job')
  await expect(page.getByLabel('Result of the job')).toContainText('"total": 9')
  await expect(page.getByRole('table', { name: 'Attempts' })).toContainText('Succeeded')
  await expect(page.getByRole('list', { name: 'Events' })).toContainText('job.succeeded')
})

test('a delayed job can be cancelled, and is found by its filters', async ({ page }) => {
  const queue = unique('e2e')
  await open(page, '/jobs')
  await page.getByRole('button', { name: 'Submit job' }).click()
  const dialog = page.getByRole('dialog')
  await dialog.getByLabel('Task').selectOption('demo.echo@1')
  await dialog.getByLabel('Queue').fill(queue)
  await dialog.getByLabel('Start').selectOption('delay')
  await dialog.getByLabel('Delay (seconds)', { exact: true }).fill('3600')
  await dialog.getByRole('button', { name: 'Submit job' }).click()
  // Other scheduled jobs can be in the list that the dialog was opened from.
  await expect(page.getByRole('heading', { level: 1, name: /^Job [0-9a-f]{8}$/ })).toBeVisible()
  await expect(page.getByText('Scheduled', { exact: true })).toBeVisible()

  await page.getByRole('button', { name: 'Cancel job' }).click()
  await page.getByRole('dialog').getByRole('button', { name: 'Cancel job' }).click()
  await expect(page.getByText('Cancelled').first()).toBeVisible()

  await open(page, `/jobs?queue=${queue}&state=CANCELLED`)
  await expect(page.getByRole('table', { name: 'Jobs' }).getByRole('row')).toHaveCount(2)
})

test('a dead job is redriven as a new job', async ({ page, request }) => {
  const queue = 'default'
  const dead = await post<{ id: string }>(request, '/jobs', {
    task_name: 'demo.fail',
    task_version: 2,
    queue,
    input: { permanent: true },
  })
  await open(page, `/jobs/${dead.id}`)
  await expect(page.getByRole('button', { name: 'Redrive' })).toBeVisible()

  await open(page, '/dead-letters')
  const row = page.getByRole('row').filter({ hasText: dead.id.slice(0, 8) })
  await row.getByRole('button', { name: /History/ }).click()
  await expect(page.getByRole('dialog')).toContainText('task_error')
  await page.keyboard.press('Escape')
  await row.getByRole('button', { name: /Redrive/ }).click()
  await page.getByRole('dialog').getByRole('button', { name: 'Redrive job' }).click()

  await expect(page.getByRole('heading', { level: 1 })).not.toContainText(dead.id.slice(0, 8))
  await expect(page.getByRole('link', { name: dead.id.slice(0, 8) })).toBeVisible()
})
