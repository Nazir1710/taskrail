/**
 * Mistakes in a definition that can be seen before sending it. The API checks everything again,
 * including limits and references that are not checked here.
 */
import type { PublishWorkflow, Task } from '../../api/types'
import { NAME_PATTERN, parseJson, type Json } from '../../lib/input'

const NODE_ID = /^[a-z0-9][a-z0-9_-]{0,62}$/i

type Result = { value: PublishWorkflow } | { errors: string[] }

const isObject = (value: Json | undefined): value is Record<string, Json> =>
  typeof value === 'object' && value !== null && !Array.isArray(value)

export function definitionProblems(text: string, tasks: Task[] | undefined): Result {
  const parsed = parseJson(text)
  if ('error' in parsed) return { errors: [parsed.error] }
  const definition = parsed.value
  if (!isObject(definition)) return { errors: ['The definition must be an object.'] }
  const errors: string[] = []
  const { name, version, nodes } = definition
  if (typeof name !== 'string' || !NAME_PATTERN.test(name)) {
    errors.push('"name" must be lower-case words separated by dots.')
  }
  if (!Number.isInteger(version) || (version as number) < 1) {
    errors.push('"version" must be a whole number of at least 1.')
  }
  if (!Array.isArray(nodes) || !nodes.length) {
    return { errors: [...errors, '"nodes" must be a list with at least one node.'] }
  }

  const parents = new Map<string, string[]>()
  for (const [index, node] of nodes.entries()) {
    if (!isObject(node) || typeof node.id !== 'string' || !NODE_ID.test(node.id)) {
      errors.push(`Node ${index + 1} needs an "id" of letters, digits, "_" or "-".`)
      continue
    }
    if (parents.has(node.id)) errors.push(`Two nodes have the id "${node.id}".`)
    const depends = Array.isArray(node.depends_on) ? node.depends_on : []
    parents.set(node.id, depends.map(String))
    const registered =
      !tasks ||
      tasks.some((task) => task.name === node.task_name && task.version === node.task_version)
    if (!registered) errors.push(`Node "${node.id}" names a task version that is not registered.`)
  }
  for (const [id, depends] of parents) {
    for (const parent of depends) {
      if (!parents.has(parent))
        errors.push(`Node "${id}" depends on "${parent}", which is missing.`)
    }
  }
  if (!errors.length && hasCycle(parents)) errors.push('The dependencies form a cycle.')
  return errors.length ? { errors } : { value: definition as unknown as PublishWorkflow }
}

function hasCycle(parents: Map<string, string[]>): boolean {
  // Repeatedly take away the nodes whose dependencies are all gone; a cycle remains.
  const waiting = new Map(parents)
  let removed = true
  while (removed) {
    removed = false
    for (const [id, depends] of waiting) {
      if (depends.every((parent) => !waiting.has(parent))) {
        waiting.delete(id)
        removed = true
      }
    }
  }
  return waiting.size > 0
}
