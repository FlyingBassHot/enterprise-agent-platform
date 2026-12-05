import { defineStore } from 'pinia'
import { computed, ref } from 'vue'
import { fetchAgentMetrics, fetchAvailableAgents } from '@own/api/agents'
import { describeError } from '@own/api/client'
import { readBoolean, readNumber, readString } from '@own/api/normalize'
import type { AgentMetrics, AgentView, AvailableAgent } from '@own/types'

function ratioToPercent(value: number | null): number | null {
  if (value === null || !Number.isFinite(value)) return null
  const percent = value <= 1 ? value * 100 : value
  return Math.max(0, Math.min(100, percent))
}

function composeAgent(raw: AvailableAgent, metrics: AgentMetrics | null): AgentView {
  const status = (readString(raw, 'status') || '').toLowerCase()
  const metricsKnown = metrics !== null
  const online =
    readBoolean(metrics || {}, 'online') ??
    !['offline', 'disabled', 'unpublished', 'maintenance'].includes(status)
  const running = metrics ? readNumber(metrics, 'running', 'active') : null
  const maxConcurrency =
    readNumber(metrics || {}, 'max_concurrency') ?? readNumber(raw, 'max_concurrency')
  const queued = metrics ? readNumber(metrics, 'queued', 'queue_size') : null
  const maxQueueSize =
    readNumber(metrics || {}, 'max_queue_size') ?? readNumber(raw, 'max_queue_size')
  // Capacity percentages are derived from real metrics only; missing data stays unknown.
  const utilization = metrics
    ? ratioToPercent(readNumber(metrics, 'utilization', 'occupancy'))
    : null
  const successRate = metrics
    ? ratioToPercent(readNumber(metrics, 'success_rate', 'successRate'))
    : null
  const avgDurationMs = metrics
    ? readNumber(metrics, 'avg_response_time_ms', 'avg_duration_ms', 'average_duration_ms')
    : null
  const id = readString(raw, 'id') || ''
  const name = readString(raw, 'name', 'display_name') || '未命名 Agent'
  return {
    id,
    name,
    displayName: readString(raw, 'display_name', 'name') || name,
    description: readString(raw, 'description') || '',
    avatar: readString(raw, 'avatar') || '',
    online,
    running,
    maxConcurrency,
    queued,
    maxQueueSize,
    utilization,
    avgDurationMs,
    successRate,
    version: readNumber(raw, 'current_version'),
    metricsKnown,
    raw,
  }
}

export const useAgentsStore = defineStore('user-agents', () => {
  const agents = ref<AgentView[]>([])
  const loading = ref(false)
  const error = ref('')
  const loadedAt = ref(0)
  let inflight: Promise<void> | null = null

  const onlineCount = computed(() => agents.value.filter((item) => item.online).length)

  function byId(id: string): AgentView | null {
    return agents.value.find((item) => item.id === id) || null
  }

  async function load(force = false) {
    if (inflight) return inflight
    if (!force && loadedAt.value && Date.now() - loadedAt.value < 15000) return
    inflight = (async () => {
      loading.value = true
      error.value = ''
      try {
        const list = await fetchAvailableAgents()
        const metrics = await Promise.allSettled(
          list.map((agent) => {
            const id = readString(agent, 'id')
            return id ? fetchAgentMetrics(id) : Promise.resolve<AgentMetrics | null>(null)
          }),
        )
        agents.value = list
          .map((agent, index) => {
            const result = metrics[index]
            const value = result && result.status === 'fulfilled' ? result.value : null
            return composeAgent(agent, value)
          })
          .filter((agent) => agent.id)
        loadedAt.value = Date.now()
      } catch (err) {
        error.value = describeError(err)
      } finally {
        loading.value = false
        inflight = null
      }
    })()
    return inflight
  }

  return { agents, loading, error, loadedAt, onlineCount, byId, load }
})
