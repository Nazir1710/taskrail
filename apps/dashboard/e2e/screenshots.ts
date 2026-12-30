import type { Page } from '@playwright/test'
import { join } from 'node:path'
import { fileURLToPath } from 'node:url'

import { expect, SIGNED_OUT, test } from './support'

const OUTPUT =
  process.env.SCREENSHOT_DIR ?? fileURLToPath(new URL('../screenshots/', import.meta.url))
const DESKTOP = { width: 1366, height: 860 }
const MOBILE = { width: 390, height: 844 }

/** Fails on any browser error, such as a blocked resource or an exception. */
function watch(page: Page): string[] {
  const errors: string[] = []
  page.on('console', (message) => message.type() === 'error' && errors.push(message.text()))
  page.on('pageerror', (error) => errors.push(error.message))
  return errors
}

async function shot(page: Page, name: string, fullPage = false) {
  // Not by role: an open dialog hides the rest of the page from the accessibility tree.
  await expect(page.locator('[aria-label="Connection"]')).toHaveText('Live')
  await expect(page.getByText('Loading…')).toHaveCount(0)
  // Nothing may be wider than the screen.
  const overflow = await page.evaluate(
    () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
  )
  expect(overflow, `${name} scrolls sideways`).toBeLessThanOrEqual(0)
  // Growing the window instead of stitching keeps the sticky sidebar and header whole.
  const size = page.viewportSize()!
  if (fullPage) {
    const height = await page.evaluate(() => document.documentElement.scrollHeight)
    await page.setViewportSize({ width: size.width, height })
    await page.waitForTimeout(300) // the chart redraws after a resize
  }
  await page.screenshot({ path: join(OUTPUT, `${name}.png`) })
  await page.setViewportSize(size)
}

async function runOf(page: Page, workflow: string): Promise<string> {
  const response = await page.request.get(`/api/v1/workflow-runs?workflow_name=${workflow}`)
  const { items } = (await response.json()) as { items: { id: string }[] }
  return items[0]!.id
}

test('pages on a laptop screen', async ({ page }) => {
  const errors = watch(page)
  await page.setViewportSize(DESKTOP)

  await page.goto('/')
  await expect(page.getByRole('region', { name: 'Jobs by state' })).toBeVisible()
  await expect(page.locator('.recharts-bar-rectangle').first()).toBeVisible()
  await shot(page, 'overview', true)

  await page.goto('/jobs')
  await expect(page.getByRole('table', { name: 'Jobs' })).toBeVisible()
  await shot(page, 'jobs')
  await page.goto('/jobs?state=DEAD&task_name=demo.fail')
  await page.getByRole('table', { name: 'Jobs' }).getByRole('link').last().click()
  await expect(page.getByRole('table', { name: 'Attempts' })).toBeVisible()
  await shot(page, 'job-details', true)
  await page.getByRole('link', { name: 'Open full history' }).click()
  await expect(page.getByRole('heading', { name: 'Job history' })).toBeVisible()
  await shot(page, 'job-history')

  await page.goto(`/workflows/runs/${await runOf(page, 'demo.failing_import')}?node=validate`)
  await expect(page.getByRole('region', { name: 'Node validate' })).toBeVisible()
  await expect(page.locator('.react-flow__node')).toHaveCount(5)
  await shot(page, 'workflow-graph', true)

  await page.goto(`/workflows/runs/${await runOf(page, 'demo.sharded_totals')}`)
  await expect(page.locator('.react-flow__node')).toHaveCount(37)
  await shot(page, 'workflow-large-graph')
  await page.getByRole('button', { name: 'Open fullscreen graph' }).click()
  const minimap = page
    .getByRole('dialog', { name: 'Workflow graph' })
    .locator('.react-flow__minimap')
  await expect(minimap).toBeVisible()
  expect(
    await minimap.evaluate((element) => element.scrollWidth <= element.clientWidth),
  ).toBeTruthy()
  await shot(page, 'workflow-fullscreen')
  await page.keyboard.press('Escape')

  await page.goto('/workflows')
  await expect(page.getByRole('table', { name: 'Workflow runs' })).toBeVisible()
  await shot(page, 'workflow-runs')
  await page
    .getByRole('navigation', { name: 'Workflow sections' })
    .getByRole('link', { name: 'Definitions' })
    .click()
  await page
    .getByRole('table', { name: 'Workflow definitions' })
    .getByRole('link', { name: 'demo.fan_in' })
    .click()
  await expect(page.getByRole('navigation', { name: 'Breadcrumb' })).toContainText(
    'Definition details',
  )
  await expect(page.locator('.react-flow__node')).toHaveCount(5)
  await shot(page, 'workflow-definition')

  await page.goto('/workers')
  await expect(page.getByRole('table', { name: 'Workers' })).toBeVisible()
  await shot(page, 'workers')

  await page.goto('/schedules')
  await expect(page.getByRole('table', { name: 'Schedules' })).toBeVisible()
  await shot(page, 'schedules')
  await page.getByRole('table', { name: 'Schedules' }).getByRole('link').first().click()
  await expect(page.getByRole('navigation', { name: 'Breadcrumb' })).toContainText(
    'Schedule details',
  )
  await shot(page, 'schedule-details')
  await page.getByRole('button', { name: 'Back to Schedules' }).click()
  await page.getByRole('button', { name: 'Create schedule' }).click()
  await expect(page.getByLabel('Cron expression (UTC)')).toBeVisible()
  await shot(page, 'schedule-form')

  await page.goto('/dead-letters')
  await expect(page.getByRole('table', { name: 'Dead letters' })).toBeVisible()
  await shot(page, 'dead-letters')

  await page.goto('/monitoring?window=1h')
  await expect(page.locator('.recharts-bar-rectangle').first()).toBeVisible()
  await shot(page, 'monitoring', true)
  await page.goto('/access-keys')
  await expect(page.getByRole('table', { name: 'Access keys' })).toBeVisible()
  await shot(page, 'access-keys')

  await page.goto('/')
  await page.getByRole('button', { name: 'Use the light theme' }).click()
  await expect(page.locator('.recharts-bar-rectangle').first()).toBeVisible()
  await shot(page, 'light-overview', true)
  await page.goto('/monitoring')
  await expect(page.locator('.recharts-bar-rectangle').first()).toBeVisible()
  await shot(page, 'light-monitoring', true)
  await page.goto(`/workflows/runs/${await runOf(page, 'demo.fan_in')}?node=combine`)
  await expect(page.getByRole('region', { name: 'Node combine' })).toBeVisible()
  await shot(page, 'light-workflow-graph', true)

  expect(errors).toEqual([])
})

test('pages on a phone', async ({ page }) => {
  const errors = watch(page)
  await page.setViewportSize(MOBILE)
  await page.goto('/')
  await expect(page.locator('.recharts-bar-rectangle').first()).toBeVisible()
  const summary = page.getByRole('region', { name: 'Recent workflow runs table' })
  expect(
    await summary.evaluate((element) => element.scrollWidth <= element.clientWidth),
  ).toBeTruthy()
  await shot(page, 'mobile-overview', true)
  await page.goto('/jobs')
  await expect(page.getByRole('table', { name: 'Jobs' })).toBeVisible()
  await shot(page, 'mobile-jobs')
  await page.goto(`/workflows/runs/${await runOf(page, 'demo.fan_in')}`)
  await expect(page.locator('.react-flow__node')).toHaveCount(5)
  await shot(page, 'mobile-workflow', true)
  await page.goto('/monitoring')
  await expect(page.locator('.recharts-bar-rectangle').first()).toBeVisible()
  await shot(page, 'mobile-monitoring', true)
  await page.getByRole('button', { name: 'Open the navigation' }).click()
  await expect(page.getByRole('dialog')).toBeVisible()
  await shot(page, 'mobile-navigation')
  expect(errors).toEqual([])
})

test.describe('without a session', () => {
  test.use({ storageState: SIGNED_OUT })

  test('the sign-in form', async ({ page, browserErrors }) => {
    await page.setViewportSize(DESKTOP)
    await page.goto('/')
    await expect(page.getByLabel('API key')).toBeVisible()
    await page.screenshot({ path: join(OUTPUT, 'sign-in.png') })
    browserErrors.length = 0 // the browser logs the 401 that says nobody is signed in
  })
})
