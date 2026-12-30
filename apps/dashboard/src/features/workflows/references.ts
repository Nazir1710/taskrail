/** A node input can take values from the input of the run or from the result of another node. */
export function describeReference(reference: Record<string, unknown>): string {
  const path = Array.isArray(reference.path) ? reference.path.map(String) : []
  const source =
    reference.source === 'node_output' ? `result of ${String(reference.node)}` : 'run input'
  return path.length ? `${source}: ${path.join('.')}` : source
}
