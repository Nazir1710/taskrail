import AxeBuilder from '@axe-core/playwright'
import type { APIRequestContext, Page } from '@playwright/test'

import { expect, open, read, test } from './support'

/** One page of each kind, with real data where the deployment has some. */
async function pages(request: APIRequestContext) {
  const first = async (path: string) =>
    (await read<{ items: { id: string }[] }>(request, path)).items[0]?.id
  const job = await first('/jobs?limit=1')
  const run = await first('/workflow-runs?limit=1')
  const definition = await first('/workflow-definitions?limit=1')
  const schedule = await first('/schedules?limit=1')
  return [
    '/',
    '/jobs',
    job && `/jobs/${job}`,
    job && `/jobs/${job}/history`,
    '/workflows',
    run && `/workflows/runs/${run}`,
    '/workflows/definitions',
    definition && `/workflows/definitions/${definition}`,
    '/workers',
    '/schedules',
    schedule && `/schedules/${schedule}`,
    '/dead-letters',
    '/monitoring',
    '/access-keys',
  ].filter((path): path is string => Boolean(path))
}

const settled = async (page: Page) => {
  await expect(page.getByText('Loading…')).toHaveCount(0)
  await expect(page.getByRole('heading', { level: 1 })).toBeVisible()
}

for (const theme of ['dark', 'light']) {
  test(`axe finds no violation in the ${theme} theme`, async ({ page, request }) => {
    test.setTimeout(240_000)
    await page.addInitScript((name) => localStorage.setItem('taskrail.theme', name), theme)
    const check = async (label: string) => {
      const { violations } = await new AxeBuilder({ page }).analyze()
      const found = violations.map(
        (violation) => `${label}: ${violation.id} ${violation.nodes[0]?.target.join(' ')}`,
      )
      expect.soft(found).toEqual([])
    }

    for (const path of await pages(request)) {
      await open(page, path)
      await settled(page)
      await check(path)
    }
    for (const [path, button] of [
      ['/jobs', 'Submit job'],
      ['/schedules', 'Create schedule'],
      ['/workflows', 'Start run'],
      ['/workflows/definitions', 'Publish definition'],
      ['/access-keys', 'Create key'],
    ]) {
      await open(page, path!)
      await page.getByRole('button', { name: button }).click()
      await expect(page.getByRole('dialog')).toBeVisible()
      // An open dialog hides the rest of the page from the accessibility tree.
      await expect(page.getByText('Loading…')).toHaveCount(0)
      await check(`${button} dialog`)
    }
    const graphPath = (await pages(request)).find((path) => path.startsWith('/workflows/runs/'))
    if (graphPath) {
      await open(page, graphPath)
      await page.getByRole('button', { name: 'Open fullscreen graph' }).click()
      await expect(page.getByRole('dialog', { name: 'Workflow graph' })).toBeVisible()
      await check('Fullscreen graph')
    }
  })
}

test('a job can be submitted with the keyboard alone', async ({ page }) => {
  await open(page, '/jobs')
  const opener = page.getByRole('button', { name: 'Submit job' })
  await page.keyboard.press('Tab')
  await expect(page.getByRole('link', { name: 'Skip to content' })).toBeFocused()
  for (let presses = 0; presses < 15; presses += 1) {
    if (await opener.evaluate((button) => button === document.activeElement)) break
    await page.keyboard.press('Tab')
  }
  await expect(opener).toBeFocused()

  await page.keyboard.press('Enter')
  await page.keyboard.press('Escape')
  await expect(opener).toBeFocused()
  await page.keyboard.press('Enter')
  const dialog = page.getByRole('dialog')
  await dialog.getByLabel('Task').focus()
  await dialog.getByLabel('Task').selectOption('demo.echo@1')
  await dialog.getByLabel('Input (JSON)').focus()
  await page.keyboard.press('ControlOrMeta+a')
  await page.keyboard.type('{"message": "keyboard"}')
  await dialog.getByRole('button', { name: 'Submit job' }).focus()
  await page.keyboard.press('Enter')

  await expect(page.getByRole('heading', { level: 1 })).toContainText('Job')
})

test.describe('on a phone', () => {
  test.use({ viewport: { width: 390, height: 844 }, hasTouch: true })

  test('no page is wider than the screen', async ({ page, request }) => {
    test.setTimeout(180_000)
    for (const path of await pages(request)) {
      await open(page, path)
      await settled(page)
      const overflow = await page.evaluate(
        () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
      )
      expect.soft(overflow, path).toBeLessThanOrEqual(0)
    }
  })

  test('the navigation opens as a drawer', async ({ page }) => {
    await open(page, '/')
    await expect(page.getByRole('navigation', { name: 'Main' })).toBeHidden()

    await page.getByRole('button', { name: 'Open the navigation' }).tap()
    await page.getByRole('dialog').getByRole('link', { name: 'Dead letters' }).tap()

    await expect(page.getByRole('heading', { level: 1 })).toHaveText('Dead letters')
    await expect(page.getByRole('dialog')).toBeHidden()
  })
})

test('the chosen theme survives a reload', async ({ page }) => {
  await open(page, '/')
  await page.getByRole('button', { name: 'Use the light theme' }).click()
  await page.reload()

  await expect(page.getByRole('button', { name: 'Use the dark theme' })).toBeVisible()
  await expect(page.locator('html')).not.toHaveClass(/dark/)
})
