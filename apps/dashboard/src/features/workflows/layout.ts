/** Places the nodes of a workflow from left to right, each after what it depends on. */
import { Graph, layout } from '@dagrejs/dagre'

export const NODE_WIDTH = 224
export const NODE_HEIGHT = 84

export interface Dependencies {
  id: string
  depends_on?: readonly string[]
}

export function layoutGraph(nodes: readonly Dependencies[]): Map<string, { x: number; y: number }> {
  const graph = new Graph()
  graph.setGraph({ rankdir: 'LR', nodesep: 24, ranksep: 64 })
  graph.setDefaultEdgeLabel(() => ({}))
  for (const node of nodes) graph.setNode(node.id, { width: NODE_WIDTH, height: NODE_HEIGHT })
  for (const node of nodes) {
    for (const parent of node.depends_on ?? []) graph.setEdge(parent, node.id)
  }
  layout(graph)
  return new Map(
    nodes.map(({ id }) => {
      const { x = 0, y = 0 } = graph.node(id)
      return [id, { x: x - NODE_WIDTH / 2, y: y - NODE_HEIGHT / 2 }]
    }),
  )
}

/** Changes only when nodes or dependencies do, so that new states do not move the graph. */
export const topology = (nodes: readonly Dependencies[]): string =>
  JSON.stringify(
    nodes
      .map((node) => ({ id: node.id, depends_on: [...(node.depends_on ?? [])].sort() }))
      .sort((a, b) => a.id.localeCompare(b.id)),
  )
