import client from './client'
import type { AgentMetrics, AvailableAgent } from '@own/types'

interface AgentListPayload {
  items?: AvailableAgent[]
  agents?: AvailableAgent[]
  available?: AvailableAgent[]
}

export async function fetchAvailableAgents(): Promise<AvailableAgent[]> {
  const { data } = await client.get<AvailableAgent[] | AgentListPayload>('/agents/available')
  if (Array.isArray(data)) return data
  return data.items || data.agents || data.available || []
}

export async function fetchAgentMetrics(agentId: string): Promise<AgentMetrics | null> {
  const { data } = await client.get<AgentMetrics | { metrics: AgentMetrics } | null>(
    `/agents/${agentId}/metrics`,
    { silent: true },
  )
  if (!data) return null
  if ('metrics' in data) return data.metrics
  return data
}
