import { defineStore } from 'pinia'
import { reactive } from 'vue'
import { describeError } from '@own/api/client'
import { filesApi } from '@own/api/user'
import type { UserFileEntry } from '@own/types'

export interface DirState {
  entries: UserFileEntry[]
  loading: boolean
  error: string
  loaded: boolean
  token: number
}

const EMPTY_STATE: DirState = {
  entries: [],
  loading: false,
  error: '',
  loaded: false,
  token: 0,
}

function keyOf(ownerId: string | undefined, path: string): string {
  return `${ownerId || 'me'}\u0000${path || ''}`
}

/**
 * Shared directory cache for both file entry points.
 *
 * - Keys are owner + virtual path, so the personal space (owner "me") and
 *   every authorized shared directory live side by side.
 * - Each key carries a token; invalidating a key bumps it so an in-flight
 *   response for a stale directory can never overwrite newer data.
 * - Requests for the same key are deduplicated while in flight.
 */
export const useFilesStore = defineStore('user-files', () => {
  const dirs = reactive<Record<string, DirState>>({})
  const pending = new Map<string, Promise<void>>()

  function ensureState(ownerId: string | undefined, path: string): DirState {
    const key = keyOf(ownerId, path)
    if (!dirs[key]) dirs[key] = { ...EMPTY_STATE }
    // Return the reactive proxy, never the raw object: mutating a raw reference
    // bypasses Vue's set traps and leaves the UI stale after a request resolves.
    return dirs[key]
  }

  /** Read-only lookup safe to call from render/computed code. */
  function peek(ownerId: string | undefined, path: string): DirState {
    return dirs[keyOf(ownerId, path)] || EMPTY_STATE
  }

  async function load(ownerId: string | undefined, path: string, force = false): Promise<void> {
    const key = keyOf(ownerId, path)
    const state = ensureState(ownerId, path)
    if (!force && state.loaded && !state.error) return
    if (!force) {
      const inFlight = pending.get(key)
      if (inFlight) return inFlight
    }

    const token = ++state.token
    state.loading = true
    state.error = ''
    const job = (async () => {
      try {
        const list = await filesApi.list({
          path: path || undefined,
          ownerId: ownerId || undefined,
        })
        if (token !== state.token) return
        state.entries = list
        state.loaded = true
      } catch (err) {
        if (token !== state.token) return
        state.error = describeError(err)
      } finally {
        if (token === state.token) {
          state.loading = false
          pending.delete(key)
        }
      }
    })()
    pending.set(key, job)
    return job
  }

  function invalidate(ownerId: string | undefined, path: string): void {
    const state = ensureState(ownerId, path)
    state.loaded = false
    state.token += 1
  }

  /** Drops every cached directory of one owner (all paths). */
  function invalidateOwner(ownerId: string | undefined): void {
    const prefix = `${ownerId || 'me'}\u0000`
    for (const [key, state] of Object.entries(dirs)) {
      if (!key.startsWith(prefix)) continue
      state.loaded = false
      state.token += 1
    }
  }

  function reset(): void {
    for (const key of Object.keys(dirs)) delete dirs[key]
    pending.clear()
  }

  return { dirs, peek, load, invalidate, invalidateOwner, reset }
})
