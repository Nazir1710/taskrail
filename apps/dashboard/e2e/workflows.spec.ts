import type { APIRequestContext, Locator } from '@playwright/test'

import { composeContainers, docker, expect, open, post, read, test, unique } from './support'

const sum = (id: string, depends_on: string[] = []) => ({
  id,
  task_name: 'demo.sum',
  task_version: 2,
  depends_on,
  input: { values: [1, 2] },
})

const sleep = (id: string, seconds: number, depends_on: string[] = []) => ({
  id,
  task_name: 'demo.sleep',
  task_version: 1,
  depends_on,
  input: { seconds },
})

/** The row of one node in the table under the graph; node names also appear as dependencies. */
const rowOf = (table: Locator, node: string) =>
  table
    .getByRole('row')
    .filter({ has: table.page().getByRole('button', { name: node, exact: true }) })

async function start(request: APIRequestContext, nodes: object[]) {
  const name = unique('e2e.flow')
  await post(request, '/workflow-definitions', { name, version: 1, nodes })
  return post<{ id: string; nodes: { id: string; node_id: string }[] }>(request, '/workflow-runs', {
    workflow_name: name,
    workflow_version: 1,
    input: {},
  })
}

test('a workflow is published, started, inspected and run again', async ({ page }) => {
  const name = unique('e2e.published')
  await open(page, '/workflows/definitions')
  await page.getByRole('button', { name: 'Publish definition' }).click()
  await page.getByLabel('Definition (JSON)').fill(
    JSON.stringify({
      name,
      version: 1,
      nodes: [
        sum('load'),
        sum('left', ['load']),
        sum('right', ['load']),
        sum('join', ['left', 'right']),
      ],
    }),
  )
  await page.getByRole('button', { name: 'Publish', exact: true }).click()
  await expect(page.getByRole('heading', { level: 1 })).toContainText(name)

  await page.getByRole('button', { name: 'Start run' }).click()
  await page.getByRole('dialog').getByRole('button', { name: 'Start run' }).click()

  const graph = page.getByRole('group', { name: /Nodes and dependencies/ })
  await expect(graph.locator('.react-flow__node')).toHaveCount(4)
  await expect(graph.locator('.react-flow__edge')).toHaveCount(4)
  await expect(graph.locator('.react-flow__node', { hasText: 'Succeeded' })).toHaveCount(4)

  // Every node lies inside the graph without the reader moving it.
  const frame = (await graph.boundingBox())!
  await graph.locator('.react-flow__node[data-id="join"]').click()
  const panel = page.getByRole('region', { name: 'Node join' })
  await expect(panel.getByLabel('Result of node join')).toContainText('"total": 3')
  await expect(panel.getByRole('table', { name: 'Attempts' })).toContainText('Succeeded')
  for (const node of await graph.locator('.react-flow__node').all()) {
    const box = (await node.boundingBox())!
    expect(box.x).toBeGreaterThanOrEqual((await graph.boundingBox())!.x)
    expect(box.x + box.width).toBeLessThanOrEqual(frame.x + frame.width)
  }

  const first = page.url()
  await page.getByRole('button', { name: 'Rerun workflow' }).click()
  await expect(page.getByRole('dialog')).toContainText('including those that succeeded')
  await page.getByRole('button', { name: 'Rerun all nodes' }).click()
  await expect(page).not.toHaveURL(first)
  await expect(
    page.getByRole('link', { name: first.match(/runs\/([0-9a-f]{8})/)![1]! }),
  ).toBeVisible()
})

test('a failed node leaves the nodes after it skipped', async ({ page, request }) => {
  const run = await start(request, [
    { id: 'broken', task_name: 'demo.fail', task_version: 2, input: { permanent: true } },
    sum('after', ['broken']),
  ])

  await open(page, `/workflows/runs/${run.id}`)

  const nodes = page.getByRole('table', { name: 'Nodes' })
  await expect(rowOf(nodes, 'broken')).toContainText('Dead')
  await expect(rowOf(nodes, 'after')).toContainText('Skipped')
  await expect(page.getByText('Failed').first()).toBeVisible()
})

test('cancelling a run stops it', async ({ page, request }) => {
  const run = await start(request, [sleep('wait', 30), sum('after', ['wait'])])
  await open(page, `/workflows/runs/${run.id}`)
  const nodes = page.getByRole('table', { name: 'Nodes' })
  await expect(rowOf(nodes, 'wait')).toContainText('Running')

  await page.getByRole('button', { name: 'Cancel run' }).click()
  await page.getByRole('dialog').getByRole('button', { name: 'Cancel run' }).click()

  await expect(page.getByRole('button', { name: 'Rerun workflow' })).toBeVisible({
    timeout: 60_000,
  })
  await expect(rowOf(nodes, 'after')).toContainText('Cancelled')
})

test('a run whose worker is killed recovers, and the dashboard shows it', async ({
  page,
  request,
}) => {
  test.setTimeout(240_000)
  const run = await start(request, [sleep('long', 15), sum('after', ['long'])])
  const long = run.nodes.find((node) => node.node_id === 'long')!
  await open(page, `/workflows/runs/${run.id}?node=long`)
  const panel = page.getByRole('region', { name: 'Node long' })
  const attempts = panel.getByRole('table', { name: 'Attempts' })
  await expect(attempts).toContainText('Running')

  const [attempt] = (
    await read<{ items: { worker_id: string }[] }>(request, `/jobs/${long.id}/attempts`)
  ).items
  const workers = await read<{ items: { id: string; label: string; state: string }[] }>(
    request,
    '/workers?limit=100',
  )
  const alive = workers.items.filter((worker) => worker.state === 'ALIVE')
  expect(alive.length, 'another worker must be there to take over').toBeGreaterThan(1)
  const label = workers.items.find((worker) => worker.id === attempt!.worker_id)!.label
  const victims = composeContainers('worker').filter((id) => id.startsWith(label))
  expect(victims).toHaveLength(1)
  const victim = victims[0]!

  docker('kill', victim)
  try {
    // No reload: the lease expires, another worker takes the job and the run finishes.
    await expect(attempts).toContainText('Expired', { timeout: 90_000 })
    await expect(attempts.getByRole('row')).toHaveCount(3, { timeout: 60_000 })
    const graph = page.getByRole('group', { name: /Nodes and dependencies/ })
    await expect(graph.locator('.react-flow__node', { hasText: 'Succeeded' })).toHaveCount(2, {
      timeout: 90_000,
    })

    await open(page, '/workers')
    // By id: a container that was restarted earlier has the same label as its old process.
    const killed = attempt!.worker_id.slice(0, 8)
    await expect(page.getByRole('row').filter({ hasText: killed })).toContainText('Lost', {
      timeout: 60_000,
    })
  } finally {
    docker('start', victim)
  }
})
