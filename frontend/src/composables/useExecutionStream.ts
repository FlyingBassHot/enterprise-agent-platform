import { onBeforeUnmount, ref } from 'vue'

export interface ExecutionEventDto {
  seq: number
  execution_id: string
  type: string
  payload: Record<string, unknown>
  created_at?: string
}

export interface StreamOptions {
  onEvent?: (event: ExecutionEventDto) => void
  onClose?: (reason: string) => void
}

const TERMINAL_EVENTS: Record<string, true> = {
  execution_completed: true,
  execution_incomplete: true,
  execution_failed: true,
  execution_cancelled: true,
}

/**
 * SSE over fetch: EventSource cannot send the Authorization header.
 * Reconnects with the last seen sequence, so missed events are replayed.
 * At most one reader exists at any time: a new connection aborts the previous
 * one, and the pending retry timer is cleared whenever the stream is restarted.
 */
export function useExecutionStream(options: StreamOptions = {}) {
  const events = ref<ExecutionEventDto[]>([])
  const connected = ref(false)
  const error = ref('')
  let controller: AbortController | null = null
  let retryTimer: number | null = null
  let stopped = false
  let lastSeq = 0
  let executionId = ''
  let generation = 0

  function clearRetry(): void {
    if (retryTimer !== null) {
      window.clearTimeout(retryTimer)
      retryTimer = null
    }
  }

  function scheduleRetry(run: number): void {
    clearRetry()
    retryTimer = window.setTimeout(() => {
      retryTimer = null
      if (stopped || run !== generation) return
      void connect(lastSeq)
    }, 1500)
  }

  async function connect(afterSeq = lastSeq): Promise<void> {
    const run = generation
    clearRetry()
    controller?.abort()
    const local = new AbortController()
    controller = local
    const token = localStorage.getItem('access_token') || ''
    try {
      const response = await fetch(
        `/api/v1/executions/${executionId}/stream?after=${afterSeq}`,
        {
          headers: token ? { Authorization: `Bearer ${token}` } : {},
          signal: local.signal,
        },
      )
      if (run !== generation || local.signal.aborted) return
      if (!response.ok || !response.body) {
        throw new Error(`流式请求失败：HTTP ${response.status}`)
      }
      connected.value = true
      error.value = ''
      const reader = response.body.getReader()
      const decoder = new TextDecoder()
      let buffer = ''
      try {
        while (!stopped && run === generation) {
          const { done, value } = await reader.read()
          if (done) break
          buffer += decoder.decode(value, { stream: true })
          const blocks = buffer.split('\n\n')
          buffer = blocks.pop() || ''
          for (const block of blocks) {
            const parsed = parseEventBlock(block)
            if (!parsed) continue
            if (parsed.seq <= lastSeq) continue
            lastSeq = parsed.seq
            events.value.push(parsed)
            options.onEvent?.(parsed)
            if (TERMINAL_EVENTS[parsed.type]) {
              connected.value = false
              options.onClose?.(parsed.type)
              return
            }
          }
        }
        connected.value = false
        if (!stopped && run === generation) {
          // A backend restart can close the HTTP stream cleanly without a
          // terminal event. Treat that as a lost connection and replay from
          // the last sequence instead of leaving the UI stuck in "thinking".
          error.value = '事件流提前结束，正在重新连接…'
          scheduleRetry(run)
        }
      } finally {
        void reader.cancel().catch(() => undefined)
      }
    } catch (err) {
      if (stopped || run !== generation || local.signal.aborted) return
      connected.value = false
      error.value = err instanceof Error && /[\u4e00-\u9fff]/.test(err.message) ? err.message : '执行流异常'
      scheduleRetry(run)
    } finally {
      if (controller === local) controller = null
    }
  }

  function start(id: string, afterSeq = 0) {
    stop()
    generation += 1
    executionId = id
    lastSeq = afterSeq
    stopped = false
    error.value = ''
    events.value = []
    void connect(afterSeq)
  }

  function stop() {
    stopped = true
    generation += 1
    clearRetry()
    connected.value = false
    controller?.abort()
    controller = null
  }

  onBeforeUnmount(stop)

  return { events, connected, error, start, stop }
}

function parseEventBlock(block: string): ExecutionEventDto | null {
  let seq = 0
  let type = 'message'
  const dataLines: string[] = []
  for (const line of block.split('\n')) {
    if (line.startsWith('id:')) seq = Number(line.slice(3).trim())
    else if (line.startsWith('event:')) type = line.slice(6).trim()
    else if (line.startsWith('data:')) dataLines.push(line.slice(5).trim())
    else if (line.startsWith(':')) continue
  }
  if (!dataLines.length) return null
  try {
    const data = JSON.parse(dataLines.join('\n'))
    return {
      seq: seq || Number(data.seq) || 0,
      execution_id: data.execution_id || '',
      type: data.type || type,
      payload: data.payload || data,
      created_at: data.created_at,
    }
  } catch {
    return null
  }
}
