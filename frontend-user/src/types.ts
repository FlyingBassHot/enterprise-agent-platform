export interface UserProfile {
  id: string
  username: string
  display_name?: string | null
  avatar?: string | null
  role?: string | null
  roles?: string[] | null
  status?: string | null
  storage_quota_bytes?: number | null
  storage_quota?: number | null
  created_at?: string | null
  last_login_at?: string | null
}

export interface AvailableAgent {
  id: string
  name: string
  display_name?: string | null
  description?: string | null
  avatar?: string | null
  status?: string | null
  online?: boolean | null
  published?: boolean | null
  max_concurrency?: number | null
  max_queue_size?: number | null
  running?: number | null
  queued?: number | null
  queue_size?: number | null
  utilization?: number | null
  avg_duration_ms?: number | null
  average_duration_ms?: number | null
  success_rate?: number | null
  completed?: number | null
  failed?: number | null
  total?: number | null
}

export interface AgentMetrics {
  agent_id?: string
  online?: boolean | null
  running?: number | null
  active?: number | null
  max_concurrency?: number | null
  queued?: number | null
  queue_size?: number | null
  max_queue_size?: number | null
  utilization?: number | null
  avg_duration_ms?: number | null
  average_duration_ms?: number | null
  avg_response_time_ms?: number | null
  avg_first_token_latency_ms?: number | null
  success_rate?: number | null
  sampled_at?: string | null
}

export interface AgentView {
  id: string
  name: string
  displayName: string
  description: string
  avatar: string
  online: boolean
  running: number | null
  maxConcurrency: number | null
  queued: number | null
  maxQueueSize: number | null
  utilization: number | null
  avgDurationMs: number | null
  successRate: number | null
  version: number | null
  /** False when the metrics endpoint returned no data; unknown, not zero. */
  metricsKnown: boolean
  raw: AvailableAgent
}

export interface ConversationInfo {
  id: string
  agent_id: string
  user_id: string
  root_id?: string | null
  title: string
  created_at: string
  updated_at: string
}

export interface MessageInfo {
  id: string
  conversation_id: string
  role: string
  content: string
  tool_calls?: unknown[] | null
  execution_id?: string | null
  created_at: string
}

export interface ExecutionInfo {
  id: string
  agent_id: string
  conversation_id?: string | null
  status: string
  input_text?: string
  output_text?: string | null
  error?: string | null
  token_usage?: Record<string, number>
  started_at?: string | null
  finished_at?: string | null
  created_at: string
  updated_at?: string
}

/** Mirrors the shared ArtifactInfo so shared renderers accept it unchanged. */
export interface ArtifactInfo {
  id: string
  filename: string
  content_type: string
  size: number
  storage_key: string
  owner_id: string
  conversation_id: string | null
  format: string
  status: 'pending' | 'generating' | 'ready' | 'failed' | string
  version: number
  execution_id: string | null
  message_id: string | null
  checksum: string | null
  error: string | null
  mime_type: string
  preview_url: string
  download_url: string
  created_at: string
}

export interface UserFileEntry {
  id?: string | null
  owner_id?: string | null
  name: string
  path: string
  type: 'file' | 'directory'
  size: number
  modified_at?: string | null
}

export interface StorageQuota {
  usedBytes: number
  quotaBytes: number
  remainingBytes: number | null
  fileBytes: number | null
  artifactBytes: number | null
}

export interface DirectoryPermission {
  id: string
  directory_id: string
  owner_id: string
  grantee_id: string
  allow: string[]
  deny: string[]
  inherit: boolean
  created_at?: string | null
  updated_at?: string | null
}

export interface AuthorizedDirectory {
  id: string
  name: string
  ownerId: string
  ownerName: string
  permission: 'read' | 'write' | string
  isOwner: boolean
  path: string
  permissions: string[]
  raw: Record<string, unknown>
}

export interface ChatMessage {
  id: string
  role: string
  content: string
  created_at?: string | null
  execution_id?: string | null
  streaming?: boolean
  pending?: boolean
  artifacts?: ArtifactInfo[]
  error?: string | null
}

export interface ToolCallView {
  id: string
  name: string
  status: string
  ok?: boolean | null
  durationMs?: number | null
  arguments?: Record<string, unknown> | null
  error?: string | null
}

export interface SessionItem {
  id: string
  title: string
  updated_at: string
}

export interface AgentSuggestion {
  label: string
  prompt: string
}
