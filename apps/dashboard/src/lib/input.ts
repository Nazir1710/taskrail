/**
 * Checks of values typed into forms, made before anything is sent. The API validates every
 * request again; these checks only report obvious mistakes early. A schema keyword that is not
 * understood is left to the API, so that the dashboard does not refuse what the API accepts.
 */

export type Json = null | boolean | number | string | Json[] | { [key: string]: Json }

export function parseJson(text: string): { value: Json } | { error: string } {
  try {
    return { value: JSON.parse(text) as Json }
  } catch (error) {
    return { error: `Not valid JSON: ${error instanceof Error ? error.message : 'parse error'}` }
  }
}

export interface Schema {
  type?: string
  properties?: Record<string, Schema>
  required?: string[]
  additionalProperties?: boolean | Schema
  items?: Schema
  anyOf?: Schema[]
  $ref?: string
  $defs?: Record<string, Schema>
  default?: Json
  minimum?: number
  maximum?: number
  minLength?: number
  maxLength?: number
  minItems?: number
  maxItems?: number
}

const resolve = (schema: Schema, root: Schema): Schema =>
  schema.$ref ? (root.$defs?.[schema.$ref.replace('#/$defs/', '')] ?? {}) : schema

export function schemaProblems(
  value: Json,
  schema: Schema,
  root: Schema = schema,
  path = 'input',
): string[] {
  const node = resolve(schema, root)
  if (node.anyOf) {
    const attempts = node.anyOf.map((option) => schemaProblems(value, option, root, path))
    return attempts.some((problems) => !problems.length) ? [] : (attempts[0] ?? [])
  }
  const range = (size: number, min?: number, max?: number, unit = '') => {
    if (min !== undefined && size < min) return [`${path} must be at least ${min}${unit}`]
    if (max !== undefined && size > max) return [`${path} must be at most ${max}${unit}`]
    return []
  }
  switch (node.type) {
    case 'object': {
      if (typeof value !== 'object' || value === null || Array.isArray(value)) {
        return [`${path} must be an object`]
      }
      const properties = node.properties ?? {}
      return [
        ...(node.required ?? [])
          .filter((name) => !(name in value))
          .map((name) => `${path}.${name} is required`),
        ...Object.entries(value).flatMap(([name, member]) => {
          const property = Object.hasOwn(properties, name) ? properties[name] : undefined
          if (property) return schemaProblems(member, property, root, `${path}.${name}`)
          return node.additionalProperties === false ? [`${path}.${name} is not a known field`] : []
        }),
      ]
    }
    case 'array':
      if (!Array.isArray(value)) return [`${path} must be a list`]
      return [
        ...range(value.length, node.minItems, node.maxItems, ' items'),
        ...value.flatMap((item, index) =>
          schemaProblems(item, node.items ?? {}, root, `${path}[${index}]`),
        ),
      ]
    case 'string':
      if (typeof value !== 'string') return [`${path} must be text`]
      return range([...value].length, node.minLength, node.maxLength, ' characters')
    case 'integer':
    case 'number': {
      // The API also reads numbers from text such as "5".
      const number = typeof value === 'string' && value.trim() ? Number(value) : value
      if (typeof number !== 'number' || !Number.isFinite(number)) {
        return [`${path} must be a number`]
      }
      if (node.type === 'integer' && !Number.isInteger(number)) {
        return [`${path} must be a whole number`]
      }
      return range(number, node.minimum, node.maximum)
    }
    case 'null':
      return value === null ? [] : [`${path} must be null`]
    default:
      return []
  }
}

/** A starting point for the input of a task: its required fields with placeholder values. */
export function skeleton(schema: Schema, root: Schema = schema): Json {
  const node = resolve(schema, root)
  if (node.default !== undefined) return node.default
  switch (node.type) {
    case 'object':
      return Object.fromEntries(
        (node.required ?? []).map((name) => [name, skeleton(node.properties?.[name] ?? {}, root)]),
      )
    case 'array':
      return node.minItems ? [skeleton(node.items ?? {}, root)] : []
    case 'string':
      return ''
    case 'integer':
    case 'number':
      return Math.max(0, node.minimum ?? 0)
    case 'boolean':
      return false
    default:
      return null
  }
}

export const QUEUE_PATTERN = /^[a-z0-9][a-z0-9_.-]{0,62}$/
export const NAME_PATTERN = /^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)*$/
