/** The graph of a run, its nodes, and cancelling and rerunning it. */
import { fireEvent, screen, waitFor, within } from '@testing-library/react'
import { beforeAll, describe, expect, it } from 'vitest'

import { attempt, definition, event, id, node, page, run, sequence } from '../../test/fixtures'
import { FakeSource, fakeApi, ok, renderApp, type Route } from '../../test/harness'
import { layoutGraph } from './layout'

const RUN = `/api/v1/workflow-runs/${id(7)}`

beforeAll(async () => {
  await import('./run-page')
})

function routes(value = run()): Record<string, Route> {
  const [load, sum] = value.nodes
  return {
    [`GET ${RUN}`]: ok(value),
    [`GET /api/v1/workflow-definitions/${id(8)}`]: ok(definition()),
    [`GET /api/v1/jobs/${load!.id}`]: ok({ ...load, result: { total: 6 } }),
    [`GET /api/v1/jobs/${load!.id}/attempts`]: ok(sequence([attempt()])),
    [`GET /api/v1/jobs/${load!.id}/events`]: ok(sequence([event()])),
    [`GET /api/v1/jobs/${sum!.id}`]: ok({ ...sum, result: null }),
    [`GET /api/v1/jobs/${sum!.id}/attempts`]: ok(
      sequence([attempt({ outcome: null, finished_at: null })]),
    ),
    [`GET /api/v1/jobs/${sum!.id}/events`]: ok(sequence([event()])),
  }
}

const graph = () => screen.findByRole('group', { name: /Nodes and dependencies/ })
const graphNode = async (name: string) => {
  const found = (await graph()).querySelector<HTMLElement>(`.react-flow__node[data-id="${name}"]`)
  expect(found).not.toBeNull()
  return found!
}
const panel = (name: string) => screen.findByRole('region', { name: `Node ${name}` })

describe('the graph', () => {
  it('draws every node with its task and state', async () => {
    fakeApi(routes())

    renderApp(`/workflows/runs/${id(7)}`)

    expect((await graph()).querySelectorAll('.react-flow__node')).toHaveLength(3)
    expect(await graphNode('load')).toHaveTextContent(/load.*demo\.sum v2.*Succeeded/)
    expect(await graphNode('sum')).toHaveTextContent('Running')
    expect(await graphNode('report')).toHaveTextContent('Blocked')
  })

  it('places every node to the right of what it depends on', () => {
    const items = [
      { id: 'a' },
      { id: 'b', depends_on: ['a'] },
      { id: 'c', depends_on: ['a'] },
      { id: 'd', depends_on: ['b', 'c'] },
    ]

    const at = layoutGraph(items)

    for (const item of items) {
      for (const parent of item.depends_on ?? []) {
        expect(at.get(item.id)!.x).toBeGreaterThan(at.get(parent)!.x)
      }
    }
    expect(at.get('b')!.y).not.toBe(at.get('c')!.y)
  })

  it('opens a node with its result and attempts, by mouse and by keyboard', async () => {
    fakeApi(routes())
    const { user } = renderApp(`/workflows/runs/${id(7)}`)

    fireEvent.click(await graphNode('load'))

    const load = within(await panel('load'))
    expect(await load.findByLabelText('Result of node load')).toHaveTextContent('"total": 6')
    expect(await load.findByRole('table', { name: 'Attempts' })).toHaveTextContent('Succeeded')

    await user.click(load.getByRole('button', { name: 'Close the node details' }))
    ;(await graphNode('sum')).focus()
    await user.keyboard('{Enter}')

    expect(await panel('sum')).toHaveTextContent('Only a succeeded node has a result.')
  })

  it('follows the state of a node as the server reports changes', async () => {
    const api = fakeApi(routes())
    renderApp(`/workflows/runs/${id(7)}?node=sum`)
    FakeSource.latest.emit('ready')
    expect(await panel('sum')).toHaveTextContent('Running')

    const done = run({ state: 'SUCCEEDED' })
    done.nodes[1] = node('sum', { id: id(3), depends_on: ['load'] })
    api.set(`GET ${RUN}`, ok(done))
    FakeSource.latest.emit('invalidate', { topics: ['workflows'] })

    await waitFor(async () => expect(await graphNode('sum')).toHaveTextContent('Succeeded'), {
      timeout: 4_000,
    })
    expect(await panel('sum')).toHaveTextContent('Succeeded')
  })

  it('opens the graph fullscreen and restores focus and selection on Escape', async () => {
    fakeApi(routes())
    const { user } = renderApp(`/workflows/runs/${id(7)}?node=load`)
    const button = await screen.findByRole('button', { name: 'Open fullscreen graph' })
    await user.click(button)
    const dialog = await screen.findByRole('dialog', { name: 'Workflow graph' })
    expect(within(dialog).getByRole('group', { name: /Nodes and dependencies/ })).toBeVisible()
    expect(dialog.querySelector('[data-id="load"]')).toHaveClass('selected')
    await user.keyboard('{Escape}')
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
    expect(button).toHaveFocus()
    expect(await graphNode('load')).toHaveClass('selected')
  })
})

describe('actions on a run', () => {
  it('cancels a running run after confirmation', async () => {
    const api = fakeApi({ ...routes(), [`POST ${RUN}/cancel`]: ok(run()) })
    const { user } = renderApp(`/workflows/runs/${id(7)}`)

    await user.click(await screen.findByRole('button', { name: 'Cancel run' }))
    expect(api.sent(`POST ${RUN}/cancel`)).toHaveLength(0)
    const dialog = within(screen.getByRole('dialog'))
    await user.click(dialog.getByRole('button', { name: 'Cancel run' }))

    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
    expect(api.sent(`POST ${RUN}/cancel`)).toHaveLength(1)
    expect(screen.queryByRole('button', { name: 'Rerun workflow' })).not.toBeInTheDocument()
  })

  it('says that a rerun repeats every node, then opens the new run', async () => {
    const failed = run({ state: 'FAILED' })
    const next = run({ id: id(6), original_run_id: id(7) })
    const api = fakeApi({
      ...routes(failed),
      [`POST ${RUN}/rerun`]: () => ({ status: 201, body: next }),
      [`GET /api/v1/workflow-runs/${id(6)}`]: ok(next),
    })
    const { user } = renderApp(`/workflows/runs/${id(7)}`)

    await user.click(await screen.findByRole('button', { name: 'Rerun workflow' }))
    const dialog = screen.getByRole('dialog')
    expect(dialog).toHaveTextContent('every node runs again, including those that succeeded')
    await user.click(within(dialog).getByRole('button', { name: 'Rerun all nodes' }))

    await waitFor(() =>
      expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent('run 66666666'),
    )
    expect(api.sent(`POST ${RUN}/rerun`)[0]!.headers['Idempotency-Key']).toBeTruthy()
  })
})

describe('starting and publishing', () => {
  it('starts a run of the chosen version with its input', async () => {
    const api = fakeApi({
      ...routes(),
      'GET /api/v1/workflow-definitions': ok(page([definition()])),
      'POST /api/v1/workflow-runs': () => ({ status: 201, body: run() }),
    })
    const { user } = renderApp('/workflows')

    await user.click(await screen.findByRole('button', { name: 'Start run' }))
    const dialog = within(await screen.findByRole('dialog'))
    await user.selectOptions(await dialog.findByLabelText('Workflow version'), 'demo.pipeline@1')
    await user.click(dialog.getByRole('button', { name: 'Start run' }))

    await waitFor(() => expect(api.sent('POST /api/v1/workflow-runs')).toHaveLength(1))
    expect(api.sent('POST /api/v1/workflow-runs')[0]!.body).toEqual({
      workflow_name: 'demo.pipeline',
      workflow_version: 1,
      input: {},
    })
  })

  it('does not publish a definition with a cycle', async () => {
    const api = fakeApi({ 'GET /api/v1/workflow-definitions': ok(page([])) })
    const { user } = renderApp('/workflows/definitions')

    await user.click(await screen.findByRole('button', { name: 'Publish definition' }))
    const dialog = within(await screen.findByRole('dialog'))
    const step = (name: string, after: string) => ({
      id: name,
      task_name: 'demo.sum',
      task_version: 2,
      depends_on: [after],
    })
    const editor = dialog.getByLabelText('Definition (JSON)')
    fireEvent.change(editor, {
      target: {
        value: JSON.stringify({
          name: 'demo.loop',
          version: 1,
          nodes: [step('a', 'b'), step('b', 'a')],
        }),
      },
    })
    await user.click(dialog.getByRole('button', { name: 'Publish' }))

    expect(dialog.getByText('The dependencies form a cycle.')).toBeInTheDocument()
    expect(api.sent('POST /api/v1/workflow-definitions')).toHaveLength(0)
  })
})
