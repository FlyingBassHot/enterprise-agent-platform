export type ThinkingStepKind = 'thinking' | 'tool' | 'model' | 'status'

export interface ThinkingStep {
  id: string
  kind: ThinkingStepKind
  title: string
  detail?: string | null
  status?: string | null
  durationMs?: number | null
  tokens?: Record<string, number> | null
  arguments?: Record<string, unknown> | null
  output?: unknown
  error?: string | null
}

/** Raw reasoning retained for one execution. Bounded to keep long traces cheap. */
export const REASONING_TEXT_LIMIT = 200_000

export interface ReasoningState {
  text: string
  running: boolean
  /** Epoch ms of the first delta in the current reasoning segment. */
  startedAt: number | null
  /** Total reasoning time across completed segments. */
  durationMs: number
  stopped: boolean
  truncated: boolean
}

export function createReasoningState(): ReasoningState {
  return {
    text: '',
    running: false,
    startedAt: null,
    durationMs: 0,
    stopped: false,
    truncated: false,
  }
}

export function resetReasoningState(state: ReasoningState): void {
  Object.assign(state, createReasoningState())
}

/** Append a provider reasoning delta, starting a new timed segment if needed. */
export function appendReasoning(state: ReasoningState, content: string, at = Date.now()): void {
  if (!content) return
  if (!state.running) {
    state.running = true
    state.startedAt = at
  }
  state.stopped = false
  const room = REASONING_TEXT_LIMIT - state.text.length
  if (room <= 0) {
    state.truncated = true
    return
  }
  if (content.length > room) {
    state.text += content.slice(0, room)
    state.truncated = true
    return
  }
  state.text += content
}

/** Close the current reasoning segment, optionally with the provider's timing. */
export function finishReasoningSegment(
  state: ReasoningState,
  durationMs?: number | null,
  at = Date.now(),
): void {
  if (!state.running) return
  state.running = false
  const elapsed =
    typeof durationMs === 'number' && Number.isFinite(durationMs) && durationMs >= 0
      ? durationMs
      : state.startedAt
        ? at - state.startedAt
        : 0
  state.durationMs += Math.max(0, Math.round(elapsed))
  state.startedAt = null
}

/** Terminal failure/cancel: freeze the timer and mark the trace as interrupted. */
export function stopReasoning(state: ReasoningState, at = Date.now()): void {
  if (state.running) finishReasoningSegment(state, null, at)
  if (state.text) state.stopped = true
}

export function formatTokenCount(value?: number | null): string {
  const parsed = Number(value)
  if (!Number.isFinite(parsed) || parsed <= 0) return '0'
  return parsed.toLocaleString('zh-CN')
}
