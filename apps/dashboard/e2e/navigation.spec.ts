import type { Locator } from '@playwright/test'

import { expect, open, post, test, unique } from './support'

test('Back restores the queue, state, cursor and scroll of the original job list', async ({
  page,
  request,
}) => {
  const queue = unique('nav')
  for (let index = 0; index < 51; index += 1) {
    await post(request, '/jobs', {
      task_name: 'demo.echo',
      task_version: 1,
      queue,
      input: { message: `navigation job ${index}` },
      run_at: '2099-01-01T00:00:00Z',
    })
  }
  await open(page, `/jobs?state=READY&queue=${queue}`)
  const links = page.getByRole('table', { name: 'Jobs' }).getByRole('link')
  await expect(links).toHaveCount(25)
  const newest = (await links.first().getAttribute('href')) ?? ''
  await page.getByRole('button', { name: 'Older' }).click()
  await expect(page).toHaveURL(/page=/)
  // The rows of the first page stay until those of the second one have arrived.
  await expect(links.first()).not.toHaveAttribute('href', newest)
  await expect(links).toHaveCount(25)
  const filtered = page.url()
  const item = links.last()
  await item.scrollIntoViewIfNeeded()
  await expect.poll(() => page.evaluate(() => window.scrollY)).toBeGreaterThan(100)
  const top = await page.evaluate(() => window.scrollY)
  await item.click()
  await page.getByRole('link', { name: 'Open full history' }).click()
  await expect(page.getByRole('heading', { name: 'Job history' })).toBeVisible()
  await page.getByRole('button', { name: 'Back to Job details' }).click()
  await page.getByRole('button', { name: 'Back to Jobs' }).click()
  await expect(page).toHaveURL(filtered)
  await expect(page.getByLabel('State')).toHaveValue('READY')
  await expect(page.getByRole('textbox', { name: 'Queue' })).toHaveValue(queue)
  await expect
    .poll(() => page.evaluate((want) => Math.abs(window.scrollY - want), top))
    .toBeLessThan(12)
  await page.getByRole('button', { name: 'Clear filters' }).click()
  await expect(page.getByRole('textbox', { name: 'Queue' })).toHaveValue('')
  await expect(page).toHaveURL(/\/jobs$/)
})

test('a direct schedule URL returns to Schedules inside TaskRail', async ({ page, request }) => {
  const schedule = await post<{ id: string }>(request, '/schedules', {
    task_name: 'demo.echo',
    task_version: 1,
    input: { message: 'navigation only' },
    cron_expression: '0 1 1 1 *',
    enabled: false,
  })
  await page.goto('about:blank')
  await open(page, `/schedules/${schedule.id}`)
  await expect(page.getByRole('navigation', { name: 'Breadcrumb' })).toContainText(
    'Schedule details',
  )
  await page.getByRole('button', { name: 'Back to Schedules' }).click()
  await expect(page).toHaveURL(/\/schedules$/)
  await expect(page.getByRole('heading', { name: 'Schedules' })).toBeVisible()
})

test('workflow tabs keep their filters and Back returns to the selected tab', async ({
  page,
  request,
}) => {
  const name = unique('nav_flow')
  await post(request, '/workflow-definitions', {
    name,
    version: 1,
    nodes: [{ id: 'one', task_name: 'demo.echo', task_version: 1, input: { message: 'one' } }],
  })
  await open(page, '/workflows/definitions')
  await page.getByLabel('Workflow name').fill(name)
  await page.getByRole('button', { name: 'Filter by name' }).click()
  await expect(page).toHaveURL(new RegExp(`name=${name}`))
  const tabs = page.getByRole('navigation', { name: 'Workflow sections' })
  await tabs.getByRole('link', { name: 'Runs' }).click()
  await tabs.getByRole('link', { name: 'Definitions' }).click()
  await expect(page.getByLabel('Workflow name')).toHaveValue(name)
  await page
    .getByRole('table', { name: 'Workflow definitions' })
    .getByRole('link', { name })
    .click()
  await page.getByRole('button', { name: 'Back to Definitions' }).click()
  await expect(tabs.getByRole('link', { name: 'Definitions' })).toHaveAttribute(
    'aria-current',
    'page',
  )
  await expect(page.getByLabel('Workflow name')).toHaveValue(name)
})

const transform = (graph: Locator) =>
  graph.locator('.react-flow__viewport').evaluate((node) => getComputedStyle(node).transform)

test('fullscreen and a live refresh preserve a graph viewport and selected node', async ({
  page,
  request,
}) => {
  const name = unique('viewport')
  const queue = unique('unserved')
  const nodes = [
    { id: 'root', task_name: 'demo.echo', task_version: 1, input: { message: 'root' }, queue },
    ...Array.from({ length: 8 }, (_, i) => ({
      id: `branch-${i}`,
      task_name: 'demo.echo',
      task_version: 1,
      input: { message: `branch ${i}` },
      depends_on: ['root'],
    })),
    {
      id: 'join',
      task_name: 'demo.echo',
      task_version: 1,
      input: { message: 'join' },
      depends_on: Array.from({ length: 8 }, (_, i) => `branch-${i}`),
    },
  ]
  await post(request, '/workflow-definitions', { name, version: 1, nodes })
  const run = await post<{ id: string }>(request, '/workflow-runs', {
    workflow_name: name,
    workflow_version: 1,
  })
  await open(page, `/workflows/runs/${run.id}`)
  await page.getByLabel('Go to node').selectOption('branch-0')
  await expect(page.getByRole('region', { name: 'Node branch-0' })).toBeVisible()
  const fullscreen = page.getByRole('button', { name: 'Open fullscreen graph' })
  await fullscreen.click()
  const modal = page.getByRole('dialog', { name: 'Workflow graph' })
  const graph = modal.getByRole('group', { name: /Nodes and dependencies/ })
  await expect(graph.locator('.react-flow__minimap')).toBeVisible()
  await expect(graph.locator('.react-flow__edge')).toHaveCount(16)
  await expect(graph.locator('.react-flow__node.selected')).toHaveAttribute('data-id', 'branch-0')
  const initial = await transform(graph)
  await graph.getByRole('button', { name: 'Zoom in' }).click()
  await expect.poll(() => transform(graph)).not.toBe(initial)
  const zoomed = await transform(graph)
  const box = (await graph.boundingBox())!
  await page.mouse.move(box.x + 45, box.y + 35)
  await page.mouse.down()
  await page.mouse.move(box.x + 115, box.y + 75, { steps: 6 })
  await page.mouse.up()
  await expect.poll(() => transform(graph)).not.toBe(zoomed)
  const chosen = await transform(graph)

  await post(request, `/workflow-runs/${run.id}/cancel`)
  const committed = Date.now()
  await expect(graph.locator('.react-flow__node').filter({ hasText: 'Cancelled' })).toHaveCount(
    10,
    { timeout: 45_000 },
  )
  console.log(
    `Dashboard observed committed workflow cancellation after ${Date.now() - committed} ms`,
  )
  expect(await transform(graph)).toBe(chosen)
  await expect(graph.locator('.react-flow__node.selected')).toHaveAttribute('data-id', 'branch-0')
  await page.keyboard.press('Escape')
  await expect(modal).toBeHidden()
  await expect(fullscreen).toBeFocused()
  await expect(page.getByRole('region', { name: 'Node branch-0' })).toContainText('Cancelled')
})
