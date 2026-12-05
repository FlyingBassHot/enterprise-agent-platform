/**
 * Backend DTOs for the ordinary-user API are still being finalized, so payloads
 * are narrowed field-by-field at the boundary instead of asserted wholesale.
 */

export function asRecord(value: unknown): Record<string, unknown> | null {
  if (typeof value !== 'object' || value === null || Array.isArray(value)) return null
  return value as Record<string, unknown>
}

export function readString(source: object, ...keys: string[]): string | null {
  for (const key of keys) {
    if (!(key in source)) continue
    const value = Reflect.get(source, key)
    if (value === null || value === undefined) continue
    const text = String(value)
    if (text) return text
  }
  return null
}

export function readNumber(source: object, ...keys: string[]): number | null {
  for (const key of keys) {
    if (!(key in source)) continue
    const value = Reflect.get(source, key)
    if (value === null || value === undefined || value === '') continue
    const parsed = Number(value)
    if (Number.isFinite(parsed)) return parsed
  }
  return null
}

export function readBoolean(source: object, ...keys: string[]): boolean | null {
  for (const key of keys) {
    if (!(key in source)) continue
    const value = Reflect.get(source, key)
    if (typeof value === 'boolean') return value
    if (value === 'true' || value === 1) return true
    if (value === 'false' || value === 0) return false
  }
  return null
}

export function readArray(source: object, ...keys: string[]): unknown[] {
  for (const key of keys) {
    if (!(key in source)) continue
    const value = Reflect.get(source, key)
    if (Array.isArray(value)) return value
  }
  return []
}

export function listFrom<T>(data: unknown, ...keys: string[]): T[] {
  if (Array.isArray(data)) return data as T[]
  const record = asRecord(data)
  if (!record) return []
  for (const key of keys) {
    const value = record[key]
    if (Array.isArray(value)) return value as T[]
  }
  return []
}
