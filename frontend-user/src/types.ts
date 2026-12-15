import type { KnowledgeCitation } from '@shared/components/knowledgeCitations'

export interface UserProfile {
  id: string
  username: string
  display_name?: string | null
  avatar?: string | null
  role?: string | null
  roles?: string[] | null
  permissions?: string[] | null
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

export interface AvailableModel {
  id: string
  name: string
  display_name: string
  provider_type: string
  provider_name: string
  model_name: string
  is_default: boolean
  description: string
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
  workspace_path?: string | null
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

export interface ExecutionDetailInfo extends ExecutionInfo {
  output_payload?: Record<string, unknown> | null
  input_payload?: Record<string, unknown>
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
  /** w42b artifact ingestion state: pending/processing/ready/failed, null if none. */
  ingestion_status?: string | null
  knowledge_document_id?: string | null
  knowledge_base_id?: string | null
  ingestion_error?: string | null
  origin?: 'uploaded' | 'generated'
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

export interface MemoryReportItem {
  id: string
  scope?: string
  kind?: string
  content: string
  tokens?: number
}

export interface MemoryReport {
  candidates: number
  accepted: number
  tokens: number
  max_tokens?: number
  tokens_by_scope?: Record<string, number>
  dropped?: Array<{ id?: string; reason?: string }>
  items?: MemoryReportItem[]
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
  citations?: KnowledgeCitation[]
  memory?: MemoryReport | null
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
  output?: unknown
}

export interface SessionItem {
  id: string
  title: string
  updated_at: string
  /** running / queued / waiting_approval / completed / failed / cancelled ... */
  status?: string | null
}

export interface SessionWorkspace {
  path: string
  label: string
  count?: number
}

export interface WorkspaceSessionGroup {
  path: string
  label: string
  removable: boolean
  sessions: SessionItem[]
}

export interface AgentSuggestion {
  label: string
  prompt: string
}

export type MemoryKind = 'fact' | 'preference' | 'goal' | 'profile'

export type MemoryScope = 'user' | 'workspace' | 'agent'
export type MemoryStatus = 'active' | 'conflicted' | 'archived' | 'deleted'

export interface MemoryDetail extends MemoryInfo {
  content_version?: number | null
  observation_count?: number | null
  index_status?: string | null
  access_count?: number | null
  last_accessed_at?: string | null
  expires_at?: string | null
  superseded_by?: string | null
  subject_type?: string | null
  subject_key?: string | null
  attribute_key?: string | null
  deleted_at?: string | null
}

export interface MemoryInfo {
  id: string
  kind: MemoryKind
  content: string
  confidence: number
  /** Effective sharing scope. Older rows without a scope are user-level. */
  scope?: MemoryScope | null
  /** Target agent for agent-level memories. */
  agent_id?: string | null
  /** FileRoot id that owns a workspace-level memory. */
  workspace_id?: string | null
  conversation_id?: string | null
  source_agent_id?: string | null
  source_session_id?: string | null
  status?: string | null
  importance?: number | null
  summary?: string | null
  revision?: number | null
  created_at?: string | null
  updated_at?: string | null
  /** w43a lifecycle fields; absent on older rows. */
  content_version?: number | null
  observation_count?: number | null
  index_status?: string | null
  access_count?: number | null
  last_accessed_at?: string | null
  expires_at?: string | null
  superseded_by?: string | null
  subject_type?: string | null
  subject_key?: string | null
  attribute_key?: string | null
}

export interface MemoryStats {
  total: number
  by_kind: Record<string, number>
  by_scope?: Record<string, number> | null
  last_updated_at: string | null
  read_enabled: boolean
  write_enabled: boolean
}

export interface MemorySettings {
  read_enabled: boolean
  write_enabled: boolean
  /** Allow user-level memories to be read by every agent of this user. */
  share_user: boolean
  /** Allow workspace-level memories to be read by authorized agents. */
  share_workspace: boolean
}

export interface MemoryListParams {
  query?: string
  kind?: MemoryKind | ''
  scope?: MemoryScope | ''
  status?: MemoryStatus | ''
  workspace_id?: string
  agent_id?: string
  offset?: number
  limit?: number
}

export interface MemoryCreatePayload {
  content: string
  kind: MemoryKind
  confidence?: number
  scope?: MemoryScope
  workspace_id?: string | null
  agent_id?: string | null
  conversation_id?: string | null
  confirm_scope?: boolean
  importance?: number
  summary?: string | null
}

export type MemoryUpdatePayload = Partial<
  Pick<
    MemoryCreatePayload,
    | 'content'
    | 'kind'
    | 'confidence'
    | 'scope'
    | 'workspace_id'
    | 'agent_id'
    | 'conversation_id'
    | 'confirm_scope'
    | 'importance'
    | 'summary'
  >
>

export interface KnowledgeBase {
  id: string
  name: string
  description: string
  owner_id: string
  access_scope: string
  status: string
  embedding_model: string
  chunk_size: number | null
  chunk_overlap: number | null
  document_count: number
  index_generation?: string | null
  is_personal?: boolean
  created_at?: string | null
  updated_at?: string | null
}

export interface KnowledgeDocument {
  id: string
  knowledge_base_id: string
  owner_id: string
  filename: string
  content_type: string
  size: number
  status: string
  version: number
  ready_version?: number | null
  pending_version?: number | null
  pending_status?: string | null
  error: string
  metadata: Record<string, unknown>
  access_scope: string
  chunk_count: number
  parser_version?: string | null
  source?: string | null
  tags: string[]
  original_available?: boolean
  created_at?: string | null
  updated_at?: string | null
}

export interface KnowledgeChunk {
  id: string
  document_id: string
  version: number
  chunk_index: number
  content: string
  char_count: number
  metadata: Record<string, unknown>
}

export interface KnowledgeSearchHit {
  chunk_id: string
  document_id: string
  document_title: string
  knowledge_base_id: string
  content: string
  score: number | null
  metadata: Record<string, unknown>
}

export interface DocumentPreviewSection {
  title: string
  page: number | null
  content: string
}

export interface DocumentPreview {
  document_id: string | null
  version: number | null
  markdown: string
  text: string
  sections: DocumentPreviewSection[]
  original_available?: boolean
  parser_version?: string | null
  warnings: string[]
}

export interface DocumentVersion {
  id: string
  document_id: string
  version: number
  kind: string
  status: string
  size: number
  checksum: string
  created_by: string | null
  created_at: string | null
}

export interface PersonalKnowledgeSettings {
  auto_ingest_attachments: boolean
  auto_ingest_scope: string
  search_top_k: number
}

export interface AttachmentIngestResult {
  document_id: string | null
  knowledge_base_id: string | null
  status: string | null
  error: string | null
}

export interface MemoryVersion {
  id: string
  memory_id: string
  revision: number
  content: string
  kind: string
  status: string
  confidence: number
  importance?: number | null
  subject_type?: string | null
  subject_key?: string | null
  attribute_key?: string | null
  action: string
  actor_type: string
  actor_id?: string | null
  source_id?: string | null
  created_at?: string | null
}

export interface MemorySource {
  id: string
  source_type: string
  source_id?: string | null
  conversation_id?: string | null
  message_id?: string | null
  excerpt?: string | null
  verified?: boolean | null
  created_at?: string | null
}

export interface MemoryConsolidationRun {
  id: string
  trigger: string
  status: string
  scope?: string | null
  agent_id?: string | null
  workspace_id?: string | null
  candidate_count: number
  added: number
  merged: number
  updated: number
  skipped: number
  archived: number
  conflicted: number
  error?: string | null
  started_at?: string | null
  finished_at?: string | null
  created_at?: string | null
}
