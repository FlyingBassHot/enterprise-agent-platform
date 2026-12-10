export interface PermissionInfo {
  id: string
  code: string
  name: string
  description: string
  resource_type: string
}

export interface RoleInfo {
  id: string
  name: string
  description: string
  is_system: boolean
  permissions: string[]
  created_at: string
}

export type UserRole = 'admin' | 'user'

export interface UserInfo {
  id: string
  username: string
  email: string | null
  display_name: string
  is_active: boolean
  is_superuser: boolean
  role: UserRole
  status: string
  avatar: string
  storage_quota_bytes: number | null
  department_id: string | null
  roles: string[]
  created_at: string
}

export interface UserCreate {
  username: string
  password: string
  display_name?: string
  email?: string | null
  role?: UserRole
  avatar?: string
  storage_quota_bytes?: number | null
}

export interface UserUpdate {
  display_name?: string
  email?: string | null
  password?: string
  role?: UserRole
  is_active?: boolean
  avatar?: string
  storage_quota_bytes?: number | null
}

export interface ModelProvider {
  id: string
  name: string
  provider_type: string
  base_url: string | null
  enabled: boolean
  description: string
  has_api_key: boolean
  masked_api_key: string
  extra: Record<string, unknown>
  created_at: string
}

export interface ModelParams {
  temperature: number
  max_tokens: number
  top_p: number
}

export interface ModelCapabilities {
  supports_tools: boolean
  supports_streaming: boolean
  supports_vision: boolean
  vision_formats: string[]
  supports_json: boolean
  context_window: number
  max_output_tokens: number | null
  auto_output_limit: boolean
  supports_reasoning: boolean
  reasoning_efforts: string[]
  reasoning_field: string
  thinking_format: 'none' | 'reasoning_content' | 'think_tags' | 'anthropic_thinking'
  thinking_budget_field: string
  reserve_tokens: number
}

export interface ModelCatalogEntry {
  id: string
  label: string
  source: 'catalog'
  context_window: number
  max_tokens: number
  reserve_tokens: number
  supports_tools: boolean
  supports_streaming: boolean
  supports_json: boolean
  supports_reasoning: boolean
  supports_vision: boolean
  reasoning_field: string
  thinking_format: 'none' | 'reasoning_content' | 'think_tags' | 'anthropic_thinking'
}

export interface ModelProbe {
  ok: boolean
  message: string
  context_window: number | null
  latency_ms: number
}

export interface ProviderModel {
  id: string
  owned_by: string
}

export interface ProviderProbe {
  ok: boolean
  message: string
  latency_ms: number
  context_window: number | null
  models: ProviderModel[]
}

export interface ModelCatalogLookup {
  model_name: string
  entry: ModelCatalogEntry | null
  probe: ModelProbe | null
}

export interface ModelConfig {
  id: string
  name: string
  display_name: string
  provider_id: string
  provider_name: string
  provider_type: string
  model_name: string
  params: ModelParams
  capabilities: ModelCapabilities
  enabled: boolean
  is_default: boolean
  description: string
  extra: Record<string, unknown>
  catalog?: ModelCatalogEntry | null
  created_at: string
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

export interface ModelHealth {
  ok: boolean
  message: string
  latency_ms: number
}

export interface PromptVariable {
  name: string
  required: boolean
  default: string
}

export interface PromptInfo {
  id: string
  name: string
  description: string
  current_version: number
  status: string
  created_at: string
  updated_at: string
}

export interface PromptVersion {
  id: string
  prompt_id: string
  version: number
  system_prompt: string
  task_prompt: string
  tool_instructions: string
  variables: PromptVariable[]
  created_by: string | null
  created_at: string
}

export interface ResolvedPrompt {
  prompt_id: string
  version_id: string
  version: number
  system_prompt: string
  task_prompt: string
  tool_instructions: string
}

export interface AgentModelBinding {
  config_id: string
  temperature: number
  top_p: number
  thinking_level?: 'auto' | 'off' | 'low' | 'medium' | 'high' | 'max'
  thinking_budget_tokens?: number | null
}

export interface AgentPromptBinding {
  prompt_id: string
  version_id: string | null
  variables: Record<string, string>
}

export interface AgentExecutionSettings {
  mode: 'agent' | 'workflow' | 'hybrid'
  workflow_id?: string | null
  strategy: 'direct' | 'plan_build'
  plan_max_steps: number
  max_iterations: number
  timeout_seconds: number
  approval_risk_levels: string[]
  streaming: boolean
}

export interface AgentPermissionSettings {
  required_permissions: string[]
  /** Legacy field; the editor no longer writes it and always submits an empty list. */
  allowed_roles?: string[]
}

export interface AgentConfig {
  model?: AgentModelBinding | null
  prompt: AgentPromptBinding
  tools: string[]
  knowledge_base_ids: string[]
  skill_names: string[]
  retrieval: AgentKnowledgeSettings
  execution: AgentExecutionSettings
  permissions: AgentPermissionSettings
  metadata: Record<string, unknown>
}

export interface AgentInfo {
  id: string
  name: string
  description: string
  display_name: string
  avatar: string
  status: string
  owner_id: string
  visibility: AgentVisibility
  max_concurrency: number
  max_queue_size: number
  draft_config: AgentConfig
  current_version_id: string | null
  current_version: number | null
  published_at: string | null
  created_at: string
  updated_at: string
}

export type AgentVisibility = 'all' | 'selected'

export interface AgentPublishOptions {
  visibility?: AgentVisibility
  max_concurrency?: number
  max_queue_size?: number
}

export interface AgentAccessInfo {
  id: string
  agent_id: string
  user_id: string
  granted_by: string | null
  created_at: string
}

export interface AgentSkillPreview {
  name: string
  version: number | null
  declared_version: string | null
  available: boolean
}

export interface AgentSystemPreview {
  agent_id: string
  preview_kind: 'composition'
  notice: string
  kernel_version: string
  kernel_prompt: string
  prompt_available: boolean
  prompt_error: string | null
  prompt_id: string | null
  prompt_version_id: string | null
  prompt_version: number | null
  system_prompt: string
  task_prompt: string
  tool_instructions: string
  skills: AgentSkillPreview[]
  compiled_preview: string
}

export interface WorkspaceAgentInfo {
  id: string
  name: string
  description: string
  status: string
  current_version: number | null
  published_at: string | null
}

export type FileRootPermission = 'read' | 'write'

export interface FileRootInfo {
  id: string
  name: string
  description: string
  owner_id: string
  created_at: string
  updated_at: string
}

export interface DirectoryEntry {
  name: string
  path: string
}

export interface DirectoryListing {
  path: string
  name: string
  parent: string | null
  roots: string[]
  entries: DirectoryEntry[]
}

export interface FileRootAccess {
  id: string
  name: string
  description: string
  permission: FileRootPermission
}

export interface FileRootEntry {
  name: string
  path: string
  type: 'file' | 'directory'
  size: number
  modified_at: string | null
}

export interface FileRootGrant {
  id: string
  agent_id: string
  root_id: string
  permission: FileRootPermission
  agent_name: string
  created_at: string
  updated_at: string
}

export interface TaskInfo {
  id: string
  agent_id: string
  user_id: string
  conversation_id: string | null
  goal: string
  constraints: Record<string, unknown>
  success_criteria: unknown[]
  status: string
  created_at: string
  updated_at: string
}

export interface AgentVersion {
  id: string
  agent_id: string
  version: number
  config: Record<string, unknown>
  snapshot: Record<string, unknown>
  status: string
  published_by: string | null
  published_at: string | null
  created_at: string
}

export interface AgentValidation {
  valid: boolean
  errors: string[]
  warnings: string[]
}

export interface ScoreCards {
  [key: string]: number | string | null
}

export interface ToolInfo {
  id: string
  name: string
  display_name: string
  description: string
  version: string
  current_version: number
  source_type: 'native' | 'http' | string
  input_schema: Record<string, unknown>
  output_schema: Record<string, unknown>
  risk_level: string
  timeout_seconds: number
  permission_scope: string[]
  requires_approval: boolean
  enabled: boolean
  is_baseline: boolean
  denied_user_ids: string[]
  config: Record<string, unknown>
  sensitive_fields: string[]
  created_by: string | null
  created_at: string
  updated_at: string
}

export interface ToolDenialUser {
  user_id: string
  username: string
  display_name: string
}

export interface ToolTestResult {
  ok: boolean
  status: string
  result: unknown
  error: string | null
  duration_ms: number
  masked_arguments: Record<string, unknown>
}

export interface ConversationInfo {
  id: string
  agent_id: string
  user_id: string
  root_id: string | null
  title: string
  parent_conversation_id: string | null
  branch_from_message_id: string | null
  created_at: string
  updated_at: string
}

export interface ConversationBranchInfo extends ConversationInfo {
  copied_message_count: number
}

export interface MessageInfo {
  id: string
  conversation_id: string
  role: string
  content: string
  tool_calls: unknown[] | null
  execution_id: string | null
  created_at: string
}

export interface ExecutionInfo {
  id: string
  task_id: string | null
  agent_id: string
  agent_version_id: string
  agent_version: number
  workflow_id: string | null
  workflow_version_id: string | null
  user_id: string
  conversation_id: string | null
  mode: string
  status: string
  input_text: string
  output_text: string | null
  error: string | null
  trace_id: string | null
  token_usage: Record<string, number>
  started_at: string | null
  finished_at: string | null
  created_at: string
  updated_at: string
}

export interface ExecutionEventInfo {
  seq: number
  execution_id: string
  type: string
  payload: Record<string, unknown>
  created_at: string
}

export interface CompactionEntryInfo {
  id: string
  execution_id: string
  summary: string
  first_kept_entry_id: string | null
  boundary_index: number
  tokens_before: number
  tokens_after: number
  usage: Record<string, number>
  created_at: string
}

export interface LLMCallInfo {
  id: string
  execution_id: string
  model_config_id: string | null
  provider: string
  model: string
  prompt_tokens: number
  completion_tokens: number
  total_tokens: number
  latency_ms: number
  status: string
  error: string | null
  created_at: string
}

export interface ApprovalInfo {
  id: string
  execution_id: string
  kind: string
  tool_call_id: string | null
  tool_name: string
  arguments: Record<string, unknown>
  status: string
  requested_at: string
  resolved_at: string | null
  resolved_by: string | null
  comment: string | null
}

export interface TaskStepInfo {
  id: string
  step_key: string
  position: number
  title: string
  status: string
  result: string | null
  verified: boolean | null
}

export interface ExecutionDetail extends ExecutionInfo {
  steps: TaskStepInfo[]
  input_payload: Record<string, unknown>
  output_payload: Record<string, unknown> | null
  events_count: number
  approvals: ApprovalInfo[]
  llm_calls: LLMCallInfo[]
}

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

export interface AuditRuleInfo {
  rule: string
  name: string
  description: string
  severity: string
  default_options: Record<string, unknown>
}

export interface AuditRulesResponse {
  total: number
  rules: AuditRuleInfo[]
  sample_file_available: boolean
  sample_labels_available: boolean
}

export interface ToolCallRecord {
  id: string
  tool_id: string | null
  tool_name: string
  execution_id: string | null
  user_id: string
  agent_id: string | null
  arguments_masked: Record<string, unknown>
  result: unknown
  status: string
  error: string | null
  duration_ms: number
  created_at: string
}

export interface AuditReportResponse {
  format: string
  markdown: string
  truncated: boolean
  summary: Record<string, unknown>
}

export interface KnowledgeBaseInfo {
  id: string
  name: string
  description: string
  owner_id: string
  tenant_id: string
  department_id: string | null
  access_scope: 'public' | 'department' | 'private' | string
  is_personal?: boolean
  status: string
  embedding_model: string
  chunk_size: number
  chunk_overlap: number
  document_count?: number
  created_at: string
  updated_at: string
}

export interface KnowledgeSearchResponse {
  query: string
  knowledge_base_ids: string[]
  results: RetrievalResult[]
}

export interface KnowledgeDocumentInfo {
  id: string
  knowledge_base_id: string
  owner_id: string
  department_id: string | null
  tenant_id: string
  filename: string
  content_type: string
  size: number
  status: string
  version: number
  error: string | null
  metadata: Record<string, unknown>
  access_scope: string
  chunk_count?: number
  created_at: string
  updated_at: string
}

export interface KnowledgeDocumentChunk {
  id: string
  document_id: string
  version: number
  chunk_index: number
  content: string
  char_count: number
  metadata: Record<string, unknown>
}

export interface RetrievalResult {
  chunk_id: string
  document_id: string
  document_title: string
  knowledge_base_id: string
  content: string
  score: number
  metadata: Record<string, unknown>
}

export interface SkillInfo {
  id: string
  name: string
  display_name: string
  description: string
  version: string
  current_version: number
  enabled: boolean
  source: string
  scope_id: string
  content_hash: string
  source_path: string | null
  source_ref: string
  package_path: string
  status: string
  version_id: string
  required_tools: string[]
  required_permissions: string[]
  inputs: string[]
  outputs: string[]
  metadata: Record<string, unknown>
  instructions?: string
  files?: string[]
  references?: string[]
  dependencies?: Array<{ id: string; kind: string; ref: string }>
  created_at: string
  updated_at: string
}

export interface SkillIndexInfo {
  id: string
  name: string
  description: string
  version: string
  current_version: number
  enabled: boolean
  source: string
  scope_id: string
  tags: string[]
  estimated_tokens: number
  score: number
}

export interface SkillPreviewInfo {
  name: string
  declared_version: string
  description: string
  content_hash: string
  files: number
  origin: string
  conflict: string
  metadata: Record<string, unknown>
}

export interface SkillCandidateInfo {
  id: string
  name: string
  description: string
  declared_version: string
  relative_path: string
  content_hash: string
  files: string[]
  scripts: string[]
  dependencies: Record<string, unknown>
  risks: Array<{ code: string; level: string; message: string }>
  risk_level: string
  conflict: Record<string, unknown> | null
}

export interface SkillImportJobInfo {
  id: string
  status: string
  source_type: string
  source: Record<string, unknown>
  repository: string
  ref: string | null
  commit_sha: string
  subpath: string
  candidates: SkillCandidateInfo[]
  result: Record<string, unknown>
  error: string
  created_at: string
  updated_at: string
}

export interface SkillSourceInfo {
  source_type: string
  repository: string
  ref: string | null
  subpath: string | null
  selected_skills: string[]
  origin: string
  command: string | null
}

export interface SkillBindingInfo {
  id: string
  agent_id: string
  skill_id: string
  skill_name: string
  version_id: string | null
  version: number | null
  declared_version: string
  enabled: boolean
  bound_by: string | null
  created_at: string
}

export interface SkillVersionInfo {
  id: string
  skill_id: string
  version: number
  content: string
  snapshot: Record<string, unknown>
  content_hash: string
  package_path: string
  source_ref: string
  status: string
  created_by: string | null
  created_at: string
}

export interface AgentKnowledgeSettings {
  enabled: boolean
  top_k: number
}

export interface MCPServerInfo {
  id: string
  name: string
  transport: 'stdio' | 'http' | string
  command: string | null
  args: string[]
  env: Record<string, string>
  url: string | null
  headers: Record<string, string>
  enabled: boolean
  last_sync_at: string | null
  last_error: string | null
  created_by: string | null
  created_at: string
  updated_at: string
}

export interface MCPSyncResult {
  server_id: string
  server_name: string
  created: number
  updated: number
  unchanged: number
  disabled: number
  tools: ToolInfo[]
}

export type WorkflowNodeType =
  | 'start'
  | 'llm'
  | 'agent'
  | 'tool'
  | 'knowledge'
  | 'condition'
  | 'approval'
  | 'end'

export interface WorkflowNode {
  id: string
  type: WorkflowNodeType
  name: string
  config: Record<string, unknown>
  next: string | null
  on_true: string | null
  on_false: string | null
  retry?: { max_attempts: number; backoff_seconds: number } | null
}

export interface WorkflowDefinition {
  version: number
  start_node: string | null
  nodes: WorkflowNode[]
  output: string
}

export interface WorkflowInfo {
  id: string
  name: string
  description: string
  status: string
  owner_id: string
  current_version: number | null
  current_version_id: string | null
  definition: WorkflowDefinition
  published_at: string | null
  created_at: string
  updated_at: string
}

export interface WorkflowVersionInfo {
  id: string
  workflow_id: string
  version: number
  definition: Record<string, unknown>
  status: string
  created_by: string | null
  published_at: string | null
  created_at: string
}

export interface WorkflowValidation {
  valid: boolean
  errors: string[]
  warnings: string[]
}

export interface AuditLogInfo {
  id: string
  occurred_at: string
  actor_id: string | null
  actor_username: string
  action: string
  resource_type: string
  resource_id: string | null
  result: 'success' | 'failure' | 'denied' | string
  status_code: number | null
  ip_address: string | null
  request_id: string | null
  tenant_id: string
  details: Record<string, unknown>
  created_at: string
}

export interface AccessPolicyInfo {
  id: string
  name: string
  description: string
  effect: 'allow' | 'deny' | string
  resource_type: string
  action: string
  subject_roles: string[]
  subject_departments: string[]
  tenant_ids: string[]
  resource_ids: string[]
  priority: number
  enabled: boolean
  created_at: string
}

export interface SandboxRunResult {
  stdout: string
  stderr: string
  exit_code: number
  duration_ms: number
  timed_out: boolean
  truncated: boolean
}

export type CapabilityCategory =
  | 'document'
  | 'tool'
  | 'skill'
  | 'knowledge'
  | 'workspace'
  | 'runtime'
  | 'model'
  | 'memory'

export type CapabilityStatus = 'available' | 'degraded' | 'unavailable'

export interface CapabilityDescriptor {
  id: string
  category: CapabilityCategory
  title: string
  description: string
  status: CapabilityStatus
  scope: string
  constraints: Record<string, unknown>
  reason: string
  usage: string
  source: string
}

export interface CapabilityCategorySummary {
  category: CapabilityCategory
  count: number
  available: number
  degraded: number
  unavailable: number
}

export interface CapabilityResponse {
  observed_at: string
  category: CapabilityCategory | null
  query: string | null
  capabilities: CapabilityDescriptor[]
  categories: CapabilityCategorySummary[]
  provider_errors: Record<string, string>
  truncated: boolean
}

export interface CapabilityKernel {
  version: string
  prompt: string
}

export type MemoryScope = 'user' | 'workspace' | 'agent'

export interface MemoryInfo {
  id: string
  kind: string
  content: string
  confidence: number
  conversation_id: string | null
  updated_at: string
  scope: MemoryScope
  workspace_id: string | null
  agent_id: string | null
  source_agent_id: string | null
  source_session_id: string | null
  status: string
  importance: number | null
  summary: string | null
  revision: number | null
  created_at: string | null
}

export type MemoryKindBreakdown = Record<string, number>
export type MemoryScopeBreakdown = Record<string, number>

export interface MemoryStats {
  total: number
  by_kind: MemoryKindBreakdown
  by_scope?: MemoryScopeBreakdown
  last_updated_at: string | null
  read_enabled: boolean
  write_enabled: boolean
}

export interface MemorySettings {
  read_enabled: boolean
  write_enabled: boolean
  updated_at?: string | null
}

export interface AdminMemoryStats {
  users: number
  total_memories: number
  by_kind: MemoryKindBreakdown
  by_scope: MemoryScopeBreakdown
  disabled_read: number
  disabled_write: number
}

export interface AdminMemoryUser {
  user_id: string
  username?: string | null
  display_name?: string | null
  total: number
  by_kind: MemoryKindBreakdown
  by_scope?: MemoryScopeBreakdown
  updated_at: string | null
}

export interface ContextInspectorSummary {
  executions: number
  total_input_tokens: number
  total_saved_tokens: number
  avg_candidates: number
  avg_injected: number
  last_updated_at: string | null
}

export interface ContextBudgetItem {
  id?: string
  kind?: string
  source?: string
  title?: string
  tokens?: number
  score?: number
  relevance?: number
  priority?: number
  injected?: boolean
  [key: string]: unknown
}

export interface ContextBudgetReport {
  execution_id?: string
  id?: string
  created_at?: string
  model: string
  context_window: number
  input_target: number
  mandatory_tokens: number
  remaining: number
  candidate_items: number
  injected_items: number
  compressed_before_tokens: number
  compressed_after_tokens: number
  retrieval_latency_ms: number
  cache_hit: boolean
  warnings: string[]
  items: ContextBudgetItem[]
}

export interface AdminKnowledgeStats {
  users: number
  knowledge_bases: number
  personal_bases: number
  documents: number
  ready_documents: number
  failed_documents: number
  chunks: number
  bytes: number
}

export interface AdminKnowledgeUser {
  user_id: string
  username: string
  display_name: string
  personal_base_id: string | null
  documents: number
  chunks: number
  bytes: number
}

export interface AdminKnowledgePage<T> {
  items: T[]
  total: number | null
  limit: number
  offset: number
}

export interface AdminDocumentVersionInfo {
  id: string
  document_id: string
  version: number
  kind: string
  status: string
  size: number
  checksum: string
  created_by: string | null
  created_at: string
}

export interface KnowledgePreviewInfo {
  document_id: string
  version: number | null
  markdown: string
  text: string
  sections: Array<{ title: string; page: number | null; content: string }>
  parser_version: string | null
  original_available: boolean | null
  warnings: string[]
}

export interface JobInfo {
  id: string
  user_id: string
  job_type: string
  resource_id: string | null
  status: string
  payload: Record<string, unknown>
  result: Record<string, unknown>
  priority: number
  attempts: number
  max_attempts: number
  idempotency_key: string | null
  available_at: string
  lease_until: string | null
  worker_id: string | null
  error_code: string
  error_message: string
  started_at: string | null
  finished_at: string | null
  created_at: string
  updated_at: string
}

export interface JobStats {
  total: number
  by_status: Record<string, number>
  by_type: Record<string, number>
}

export interface MemoryConsolidationRun {
  id: string
  user_id: string
  trigger: string
  status: string
  scope: string | null
  agent_id: string | null
  workspace_id: string | null
  candidate_count: number
  added: number
  merged: number
  updated: number
  skipped: number
  archived: number
  conflicted: number
  error: string | null
  started_at: string | null
  finished_at: string | null
  created_at: string
  updated_at: string
}

export type RagModelRoleName = 'chat' | 'vision' | 'embedding' | 'memory' | 'reranker'

export interface ModelRoleInfo {
  role: RagModelRoleName
  label: string
  enabled: boolean
  optional: boolean
  available: boolean
  direct_config_id: string | null
  config_id: string | null
  inherited_from: string | null
  config_name: string
  provider_name: string
  provider_type: string
  model_name: string
  supports_vision: boolean
  embedding_dimensions: number | null
  max_input_tokens: number | null
  batch_size: number | null
  issues: string[]
}

export interface ModelRoleProbeResult {
  role: string
  ok: boolean
  message: string
  latency_ms: number
  config_id: string | null
  config_name: string
  provider_type: string
  model_name: string
  inherited_from: string | null
  optional: boolean
  dimension: number | null
}

export interface RetrievalGenerationInfo {
  id: string
  collection: string
  generation: string
  physical_collection: string
  provider: string
  model: string
  dimension: number
  index_version: string
  status: string
  created_by: string | null
  activated_at: string | null
  retired_at: string | null
  stats: Record<string, unknown>
  created_at: string | null
  updated_at: string | null
}

export interface RetrievalStatusInfo {
  config: {
    aliases: Record<string, string>
    qdrant_configured: boolean
    vector_enabled: boolean
    embedding_provider: string
    embedding_model: string
    embedding_dimension: number
    embedding_index_version: string
    production_hash_allowed: boolean
    rrf_k: number
    keyword_fallback: boolean
  }
  generations: Array<{
    kind: string
    alias: string
    active: RetrievalGenerationInfo | null
    recent: RetrievalGenerationInfo[]
  }>
  metrics: {
    since_minutes: number
    groups: Array<{
      kind: string
      mode: string
      count: number
      avg_latency_ms: number
      max_latency_ms: number
      degraded: number
    }>
    errors: Array<{ kind: string; error_code: string | null; count: number }>
  }
  health?: {
    qdrant?: { ok?: boolean; configured?: boolean; [key: string]: unknown }
    embedding?: { ok?: boolean; [key: string]: unknown }
    generations?: Array<Record<string, unknown>>
  }
}
