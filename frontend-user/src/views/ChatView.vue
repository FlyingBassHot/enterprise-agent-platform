<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import { useExecutionStream, type ExecutionEventDto } from '@shared/composables/useExecutionStream'
import {
  mergeKnowledgeCitations,
  parseKnowledgeCitations,
  type KnowledgeCitation,
} from '@shared/components/knowledgeCitations'
import { formatBytes } from '@shared/utils/format'
import { toolLabel } from '@shared/utils/approvalView'
import ApprovalDetails from '@shared/components/ApprovalDetails.vue'
import {
  appendReasoning,
  createReasoningState,
  finishReasoningSegment,
  resetReasoningState,
  stopReasoning,
  type ThinkingStep,
} from '@shared/components/thinking'
import AgentHeader from '@own/components/layout/AgentHeader.vue'
import AgentSelector from '@own/components/layout/AgentSelector.vue'
import AppSidebar from '@own/components/layout/AppSidebar.vue'
import Composer from '@own/components/chat/Composer.vue'
import EmptyState from '@own/components/chat/EmptyState.vue'
import MessageList from '@own/components/chat/MessageList.vue'
import ArtifactPanel from '@own/components/ArtifactPanel.vue'
import FileExplorer from '@own/components/files/FileExplorer.vue'
import FilePreviewDialog from '@own/components/FilePreviewDialog.vue'
import QuotaBar from '@own/components/QuotaBar.vue'
import { describeError, httpStatus } from '@own/api/client'
import { approvalsApi, toApprovalRequest, type ApprovalRequest } from '@own/api/approvals'
import { knowledgeApi } from '@own/api/knowledge'
import { artifactsApi, executionsApi, filesApi, modelsApi, storageApi, userAgentsApi } from '@own/api/user'
import { useAgentsStore } from '@own/stores/agents'
import { useAuthStore } from '@own/stores/auth'
import type {
  AgentSuggestion,
  AgentView,
  ArtifactInfo,
  AvailableModel,
  ChatMessage,
  ConversationInfo,
  ExecutionInfo,
  KnowledgeChunk,
  MemoryReport,
  MessageInfo,
  SessionItem,
  SessionWorkspace,
  StorageQuota,
  WorkspaceSessionGroup,
  ToolCallView,
  UserFileEntry,
} from '@own/types'

const ACTIVE_STATUSES = new Set(['pending', 'queued', 'running', 'waiting_approval', 'cancelling'])
const STATUS_LABELS: Record<string, string> = {
  pending: '准备中',
  queued: '排队中',
  running: '生成中',
  waiting_approval: '等待审批',
  cancelling: '正在停止',
  completed: '已完成',
  incomplete: '未完成',
  failed: '失败',
  cancelled: '已停止',
  timed_out: '已超时',
}

const RISK_LABELS: Record<string, string> = {
  low: '低',
  medium: '中',
  high: '高',
  critical: '严重',
}

const AGENT_STORAGE_KEY = 'user_agent_id'
const SIDEBAR_STORAGE_KEY = 'user_sidebar_collapsed'

const SUGGESTIONS: AgentSuggestion[] = [
  { label: '总结文档', prompt: '帮我总结这份文档的核心结论' },
  { label: '生成周报', prompt: '根据本周进展生成一份简洁周报' },
  { label: '分析数据', prompt: '分析我上传的数据并给出关键发现' },
  { label: '起草方案', prompt: '起草一份项目实施方案，包含里程碑与风险' },
]
const suggestions = SUGGESTIONS

const route = useRoute()
const router = useRouter()
const auth = useAuthStore()
const agentsStore = useAgentsStore()

const agentId = computed(() => String(route.params.agentId || ''))
const selectedAgent = computed<AgentView | null>(() => agentsStore.byId(agentId.value))

const conversations = ref<ConversationInfo[]>([])
const conversationsLoading = ref(false)
const availableModels = ref<AvailableModel[]>([])
const selectedModelId = ref('')
const conversationsError = ref('')

interface WorkspaceFolder {
  path: string
  label: string
}

interface ConversationRuntime {
  executionId: string
  execution: ExecutionInfo
  status: string
  queuePosition: number | null
  lastEventSeq: number
  assistantDraftId: string
  liveToolCalls: ToolCallView[]
}

const DEFAULT_WORKSPACE: WorkspaceFolder = { path: '', label: '个人空间' }
const workspaceFolders = ref<WorkspaceFolder[]>([{ ...DEFAULT_WORKSPACE }])

const workspaceUserKey = auth.user?.id || 'anonymous'
const WORKSPACE_LIST_KEY = `user_workspace_list:${workspaceUserKey}`
const WORKSPACE_CURRENT_KEY = `user_workspace_path:${workspaceUserKey}`

function readWorkspaceList(): string[] {
  try {
    const raw = JSON.parse(localStorage.getItem(WORKSPACE_LIST_KEY) || '[]')
    if (!Array.isArray(raw)) return []
    return [
      ...new Set(
        raw
          .filter((item): item is string => typeof item === 'string')
          .map((item) => groupKey(item)),
      ),
    ].filter(Boolean)
  } catch {
    return []
  }
}

const addedWorkspaces = ref<string[]>(readWorkspaceList())
const storedWorkspace = groupKey(localStorage.getItem(WORKSPACE_CURRENT_KEY))
const currentWorkspacePath = ref(
  storedWorkspace && addedWorkspaces.value.includes(storedWorkspace) ? storedWorkspace : '',
)
const latestExecutions = ref<Record<string, ExecutionInfo>>({})
const runtimes = reactive<Record<string, ConversationRuntime>>({})

const selectedConversationId = ref('')
const selectedConversation = computed(
  () => conversations.value.find((item) => item.id === selectedConversationId.value) || null,
)

function groupKey(path: string | null | undefined): string {
  return (path || '').trim().replace(/^\/+|\/+$/g, '')
}

function toSession(conversation: ConversationInfo): SessionItem {
  return {
    id: conversation.id,
    title: conversation.title || '未命名会话',
    updated_at: conversation.updated_at,
    status: latestExecutions.value[conversation.id]?.status ?? null,
  }
}

/** Every workspace the server exposes, used by the sidebar "+" picker. */
const availableWorkspaces = computed<SessionWorkspace[]>(() => {
  const options = new Map<string, SessionWorkspace>()
  const add = (path: string, label: string) => {
    const key = groupKey(path)
    if (!options.has(key)) options.set(key, { path: key, label, count: 0 })
  }
  add('', DEFAULT_WORKSPACE.label)
  for (const folder of workspaceFolders.value) add(folder.path, folder.label)
  for (const conversation of conversations.value) {
    const path = groupKey(conversation.workspace_path)
    add(path, path.split('/').filter(Boolean).pop() || DEFAULT_WORKSPACE.label)
  }
  for (const option of options.values()) {
    option.count = conversations.value.filter(
      (conversation) => groupKey(conversation.workspace_path) === option.path,
    ).length
  }
  return [...options.values()].sort((a, b) => {
    if (a.path === '') return -1
    if (b.path === '') return 1
    return a.label.localeCompare(b.label, 'zh-CN') || a.path.localeCompare(b.path)
  })
})

/** Only the default workspace plus the ones explicitly added by the user. */
const workspaceGroups = computed<WorkspaceSessionGroup[]>(() => {
  const paths = ['', ...addedWorkspaces.value]
  return paths.map((path) => {
    const meta = availableWorkspaces.value.find((workspace) => workspace.path === path)
    return {
      path,
      label:
        meta?.label || path.split('/').filter(Boolean).pop() || DEFAULT_WORKSPACE.label,
      removable: path !== '',
      sessions: conversations.value
        .filter((conversation) => groupKey(conversation.workspace_path) === path)
        .map(toSession),
    }
  })
})

const messages = ref<ChatMessage[]>([])
const messagesLoading = ref(false)
const messagesError = ref('')

const draft = ref('')
const attachmentIngest = ref<'default' | 'save' | 'skip'>('default')
const attachments = ref<ArtifactInfo[]>([])
const uploading = ref(false)
const sending = ref(false)

const execution = ref<ExecutionInfo | null>(null)
const liveStatus = ref('')
const liveToolCalls = ref<ToolCallView[]>([])
const thinkingSteps = ref<ThinkingStep[]>([])
const thinkingHint = ref('')
const reasoning = reactive(createReasoningState())
const answering = ref(false)
const liveUsage = ref<Record<string, number>>({})
const streamSeq = ref(0)
const assistantDraftId = ref('')
const cancelLoading = ref(false)
const chatError = ref('')

const pendingApprovals = ref<ApprovalRequest[]>([])
const approvalVisible = ref(false)
const approvalComment = ref('')
const approvalSubmitting = ref(false)
let approvalsToken = 0

const currentApproval = computed<ApprovalRequest | null>(
  () => pendingApprovals.value[0] || null,
)
const approvalRiskLabel = computed(() => {
  const risk = currentApproval.value?.risk_level || ''
  return RISK_LABELS[risk] || risk || '未标注'
})
const approvalRiskType = computed<'success' | 'warning' | 'danger' | 'info'>(() => {
  const risk = currentApproval.value?.risk_level || ''
  if (risk === 'low') return 'success'
  if (risk === 'medium') return 'warning'
  if (risk === 'high' || risk === 'critical') return 'danger'
  return 'info'
})
const approvalPolicyLabel = computed(() => {
  const policy = currentApproval.value?.policy
  if (!policy) return ''
  return policy.reason || policy.code || policy.effect
})

const artifacts = ref<ArtifactInfo[]>([])
const activeArtifact = ref<ArtifactInfo | null>(null)
const rightVisible = ref(false)
const queuePosition = ref<number | null>(null)
const pendingMemoryReport = ref<MemoryReport | null>(null)

const sidebarCollapsed = ref(localStorage.getItem(SIDEBAR_STORAGE_KEY) === '1')
const mobileOpen = ref(false)

const accountOpen = ref(false)
const agentsOpen = ref(false)
const accountQuota = ref<StorageQuota | null>(null)
const accountQuotaLoading = ref(false)

const fileTab = ref<'files' | 'artifacts'>('files')
const previewVisible = ref(false)
const previewFile = ref<UserFileEntry | null>(null)
const previewOwnerId = ref('')
const explorerRef = ref<InstanceType<typeof FileExplorer> | null>(null)
const FILE_MUTATING_TOOLS = new Set([
  'platform_write_file',
  'platform_replace_in_file',
  'platform_delete_file',
])

function refreshFileTree() {
  void explorerRef.value?.refresh()
}

const PANEL_WIDTH_KEY = 'files.panel.width'
const PANEL_MIN_WIDTH = 280
const PANEL_MAX_WIDTH = 560
const CHAT_MIN_WIDTH = 420
const previewWidth = ref(
  Math.min(
    PANEL_MAX_WIDTH,
    Math.max(PANEL_MIN_WIDTH, Number(localStorage.getItem(PANEL_WIDTH_KEY)) || 340),
  ),
)
const resizing = ref(false)
const contentRow = ref<HTMLElement | null>(null)

let messagesToken = 0
let viewEpoch = 0
let appliedSeq = 0
let autoSelectPending = true
let queueTimer: number | null = null
let statusTimer: number | null = null
let statusLoading = false
let mediaQuery: MediaQueryList | null = null
let resizeCleanup: (() => void) | null = null

const {
  connected,
  error: streamError,
  start: startStream,
  stop: stopStream,
} = useExecutionStream({ onEvent: handleStreamEvent })

const status = computed(() => liveStatus.value || execution.value?.status || '')
const statusLabel = computed(() => STATUS_LABELS[status.value] || status.value || '空闲')
const headerStatusLabel = computed(() =>
  status.value === 'queued' ? queueLabel.value : statusLabel.value,
)
const isActive = computed(() => ACTIVE_STATUSES.has(status.value))
/** Flurry logo state: reasoning/tool phase vs streaming answer vs idle. */
const flurryMode = computed<'idle' | 'thinking' | 'output'>(() => {
  if (!isActive.value) return 'idle'
  return answering.value ? 'output' : 'thinking'
})
const canStop = computed(() => isActive.value && Boolean(execution.value) && !cancelLoading.value)
const streamConnected = computed(() =>
  isActive.value && execution.value ? connected.value : true,
)

const canSend = computed(
  () =>
    Boolean(selectedAgent.value) &&
    !isActive.value &&
    !sending.value &&
    !uploading.value &&
    (draft.value.trim().length > 0 || attachments.value.length > 0),
)

const composerDisabled = computed(() => !selectedAgent.value || sending.value)

const panelArtifacts = computed(() => {
  const seen = new Set<string>()
  const merged: ArtifactInfo[] = []
  for (const item of [...attachments.value, ...artifacts.value]) {
    if (seen.has(item.id)) continue
    seen.add(item.id)
    merged.push(item)
  }
  return merged
})

function isUploadedArtifact(artifact: ArtifactInfo): boolean {
  if (artifact.origin) return artifact.origin === 'uploaded'
  return attachments.value.some((item) => item.id === artifact.id)
}

const artifactGroups = computed(() => {
  const uploaded: ArtifactInfo[] = []
  const generated: ArtifactInfo[] = []
  for (const artifact of panelArtifacts.value) {
    if (isUploadedArtifact(artifact)) uploaded.push(artifact)
    else generated.push(artifact)
  }
  return [
    { key: 'uploaded', title: '我上传的', items: uploaded },
    { key: 'generated', title: '生成的内容', items: generated },
  ]
})

const queueLabel = computed(() =>
  queuePosition.value !== null ? `排队第 ${queuePosition.value} 位` : '排队中',
)

const showEmpty = computed(
  () => !messages.value.length && !messagesLoading.value && !isActive.value,
)

const chatAlert = computed(() => {
  const parts: string[] = []
  if (chatError.value) parts.push(chatError.value)
  if (messagesError.value) parts.push(messagesError.value)
  if (streamError.value) parts.push(`流式连接中断：${streamError.value}，正在自动重连`)
  return parts.join('；')
})

const previewStyle = computed(() => ({ width: `${previewWidth.value}px` }))

function statusClass(value: string): string {
  if (value === 'running' || value === 'pending' || value === 'queued') return 'live'
  if (value === 'failed') return 'error'
  if (value === 'completed') return 'done'
  return ''
}

function clearQueuePolling() {
  if (queueTimer !== null) {
    window.clearInterval(queueTimer)
    queueTimer = null
  }
}

function isRuntimeActive(status: string | null | undefined): boolean {
  return ACTIVE_STATUSES.has(status || '')
}

function ensureRuntime(conversationId: string, execution: ExecutionInfo): ConversationRuntime {
  const existing = runtimes[conversationId]
  if (existing) return existing
  const runtime: ConversationRuntime = {
    executionId: execution.id,
    execution,
    status: execution.status,
    queuePosition: null,
    lastEventSeq: 0,
    assistantDraftId: '',
    liveToolCalls: [],
  }
  runtimes[conversationId] = runtime
  return runtime
}

function resetRuntimes() {
  for (const key of Object.keys(runtimes)) delete runtimes[key]
  latestExecutions.value = {}
  clearStatusPolling()
}

function captureCurrentRuntime() {
  const conversationId = selectedConversationId.value
  if (!conversationId || !execution.value) return
  const runtime = ensureRuntime(conversationId, execution.value)
  const currentStatus = status.value || execution.value.status
  runtime.executionId = execution.value.id
  runtime.execution = { ...execution.value, status: currentStatus }
  runtime.status = currentStatus
  runtime.queuePosition = queuePosition.value
  runtime.lastEventSeq = Math.max(runtime.lastEventSeq, streamSeq.value)
  runtime.assistantDraftId = assistantDraftId.value
  runtime.liveToolCalls = [...liveToolCalls.value]
}

function clearStatusPolling() {
  if (statusTimer !== null) {
    window.clearInterval(statusTimer)
    statusTimer = null
  }
}

function hasActiveExecutions(): boolean {
  return (
    Object.values(latestExecutions.value).some((item) => isRuntimeActive(item.status)) ||
    Object.values(runtimes).some((item) => isRuntimeActive(item.status))
  )
}

function scheduleStatusPolling() {
  if (!hasActiveExecutions()) {
    clearStatusPolling()
    return
  }
  if (statusTimer === null) {
    statusTimer = window.setInterval(() => {
      void refreshExecutionStatuses()
    }, 5000)
  }
}

async function refreshExecutionStatuses() {
  const requestAgentId = agentId.value
  if (!requestAgentId || statusLoading) return
  statusLoading = true
  try {
    const list = await executionsApi.listForAgent(requestAgentId, 100)
    if (requestAgentId !== agentId.value) return
    const next: Record<string, ExecutionInfo> = {}
    for (const entry of list) {
      const conversationId = entry.conversation_id
      if (!conversationId || next[conversationId]) continue
      const status = String(entry.status || '')
      next[conversationId] = { ...entry, status }
    }
    latestExecutions.value = next
    for (const [conversationId, runtime] of Object.entries(runtimes)) {
      const latest = next[conversationId]
      if (!latest || latest.id !== runtime.executionId) continue
      runtime.status = latest.status
      runtime.execution = { ...runtime.execution, status: latest.status }
      if (conversationId === selectedConversationId.value && execution.value?.id === latest.id) {
        execution.value = { ...execution.value, status: latest.status }
        if (!isRuntimeActive(latest.status)) {
          liveStatus.value = latest.status
          clearQueuePolling()
          queuePosition.value = null
        }
      }
    }
  } catch {
    // Status polling is best-effort; keep the last known session statuses.
  } finally {
    statusLoading = false
    scheduleStatusPolling()
  }
}

async function loadWorkspaceFolders() {
  try {
    const entries = await filesApi.list({ path: '' })
    const folders = entries
      .filter((entry) => entry.type === 'directory')
      .map<WorkspaceFolder>((entry) => ({
        path: groupKey(entry.path || entry.name),
        label: entry.name,
      }))
      .filter((entry) => entry.path)
    workspaceFolders.value = [{ ...DEFAULT_WORKSPACE }, ...folders]
  } catch {
    workspaceFolders.value = [{ ...DEFAULT_WORKSPACE }]
  }
}

async function refreshQueuePosition(id: string) {
  try {
    const data = await executionsApi.queue(id)
    if (execution.value?.id !== id) {
      clearQueuePolling()
      return
    }
    if (data.status === 'queued') {
      queuePosition.value = data.position ?? null
      if (liveStatus.value !== 'cancelling') liveStatus.value = 'queued'
      return
    }
    queuePosition.value = null
    if (data.status === 'running' && liveStatus.value !== 'cancelling') {
      liveStatus.value = 'running'
    }
    if (data.status && data.status !== 'pending') clearQueuePolling()
  } catch {
    clearQueuePolling()
  }
}

function startQueuePolling(id: string) {
  clearQueuePolling()
  queuePosition.value = null
  void refreshQueuePosition(id)
  queueTimer = window.setInterval(() => {
    void refreshQueuePosition(id)
  }, 3000)
}

function resetLiveState() {
  appliedSeq = 0
  streamSeq.value = 0
  liveToolCalls.value = []
  thinkingSteps.value = []
  thinkingHint.value = ''
  resetReasoningState(reasoning)
  answering.value = false
  liveUsage.value = {}
  assistantDraftId.value = ''
  pendingMemoryReport.value = null
  liveStatus.value = ''
  clearQueuePolling()
  queuePosition.value = null
}

function resetApprovalState() {
  approvalsToken += 1
  pendingApprovals.value = []
  approvalVisible.value = false
  approvalComment.value = ''
  approvalSubmitting.value = false
}

function enqueueApproval(payload: Record<string, unknown>, executionId: string) {
  const approval = toApprovalRequest({ ...payload, execution_id: executionId })
  if (!approval) return
  // A newer event wins over any in-flight list response for this execution.
  approvalsToken += 1
  const index = pendingApprovals.value.findIndex((item) => item.id === approval.id)
  if (index >= 0) pendingApprovals.value.splice(index, 1, approval)
  else {
    if (!pendingApprovals.value.length) approvalComment.value = ''
    pendingApprovals.value.push(approval)
  }
  approvalVisible.value = true
}

function removeApproval(approvalId: string) {
  if (!approvalId) return
  pendingApprovals.value = pendingApprovals.value.filter((item) => item.id !== approvalId)
  if (!pendingApprovals.value.length) {
    approvalVisible.value = false
    approvalComment.value = ''
  }
}

/**
 * Server rows are the source of truth when restoring a dialog after a reload
 * or when an approve/reject raced another client. SSE stays the live path.
 */
async function loadPendingApprovals(executionId: string, conversationId = '') {
  if (!executionId) return
  const token = ++approvalsToken
  try {
    const items = await approvalsApi.list(executionId)
    if (token !== approvalsToken) return
    if (conversationId && conversationId !== selectedConversationId.value) return
    if (execution.value?.id && execution.value.id !== executionId) return
    const fetched = items.filter((item) => item.status === 'pending')
    const others = pendingApprovals.value.filter((item) => item.execution_id !== executionId)
    pendingApprovals.value = [...others, ...fetched]
    approvalVisible.value = pendingApprovals.value.length > 0
    if (!approvalVisible.value) approvalComment.value = ''
  } catch {
    // Best-effort: the SSE stream still delivers approval_required events.
  }
}

async function restorePendingApprovals(conversationId: string) {
  const latestExecutionId = messages.value.reduce<string>(
    (latest, message) => message.execution_id || latest,
    '',
  )
  if (latestExecutionId) await loadPendingApprovals(latestExecutionId, conversationId)
}

async function decideApproval(approved: boolean) {
  const approval = currentApproval.value
  if (!approval || approvalSubmitting.value) return
  const executionId = approval.execution_id || execution.value?.id || ''
  const comment = approvalComment.value.trim()
  approvalSubmitting.value = true
  try {
    if (approved) await approvalsApi.approve(approval.id, comment)
    else await approvalsApi.reject(approval.id, comment)
    removeApproval(approval.id)
    if (!pendingApprovals.value.length) {
      if (liveStatus.value === 'waiting_approval') liveStatus.value = 'running'
      thinkingHint.value = ''
    }
    ElMessage.success(approved ? '已批准，执行将继续' : '已拒绝，执行将继续')
    if (executionId) void loadPendingApprovals(executionId)
  } catch (err) {
    const status = httpStatus(err)
    ElMessage.error(`审批失败：${describeError(err)}`)
    if (status === 403 || status === 409) {
      // The approval may have been resolved by another client or the role may
      // lack approvals:write; resync so the dialog reflects the server.
      if (executionId) await loadPendingApprovals(executionId)
    }
  } finally {
    approvalSubmitting.value = false
  }
}

function clearChat() {
  viewEpoch += 1
  stopStream()
  selectedConversationId.value = ''
  messagesToken += 1
  messages.value = []
  messagesError.value = ''
  chatError.value = ''
  draft.value = ''
  attachments.value = []
  execution.value = null
  artifacts.value = []
  activeArtifact.value = null
  rightVisible.value = false
  resetLiveState()
  resetApprovalState()
}

async function loadAvailableModels() {
  try {
    const models = await modelsApi.available()
    availableModels.value = models
    restoreModelSelection(models)
  } catch {
    availableModels.value = []
  }
}

const MODEL_SELECTION_KEY = 'selected_model_id'

function modelSelectionKey(): string {
  return `${MODEL_SELECTION_KEY}:${auth.user?.id || 'anon'}`
}

function readStoredModel(): string {
  try {
    return localStorage.getItem(modelSelectionKey()) || ''
  } catch {
    return ''
  }
}

function rememberModel(id: string) {
  try {
    if (id) localStorage.setItem(modelSelectionKey(), id)
    else localStorage.removeItem(modelSelectionKey())
  } catch {
    // Storage may be unavailable; the selection still works for this session.
  }
}

function restoreModelSelection(models: AvailableModel[]) {
  const available = new Set(models.map((item) => item.id))
  // Keep the current pick, then the stored pick, then the platform default.
  // Switching Agents or reloading must not silently move the user back to
  // another model (e.g. the seeded offline Mock).
  if (selectedModelId.value && available.has(selectedModelId.value)) return
  const stored = readStoredModel()
  if (stored && available.has(stored)) {
    selectedModelId.value = stored
    return
  }
  selectedModelId.value =
    models.find((item) => item.is_default)?.id || models[0]?.id || ''
}

watch(selectedModelId, (id) => rememberModel(id))

async function loadConversations(autoSelect = false) {
  const currentAgentId = agentId.value
  if (!currentAgentId) return
  conversationsLoading.value = true
  conversationsError.value = ''
  try {
    const [list] = await Promise.all([
      userAgentsApi.conversations(currentAgentId, { limit: 100 }),
      refreshExecutionStatuses(),
    ])
    if (currentAgentId !== agentId.value) return
    conversations.value = list
      .filter((item) => !item.agent_id || item.agent_id === currentAgentId)
      .sort((a, b) => Date.parse(b.updated_at) - Date.parse(a.updated_at))
    if (autoSelect && !selectedConversationId.value) {
      const candidate = conversations.value.find(
        (item) => groupKey(item.workspace_path) === currentWorkspacePath.value,
      )
      if (candidate) await selectConversation(candidate)
    }
  } catch (err) {
    if (currentAgentId === agentId.value) {
      conversations.value = []
      conversationsError.value = describeError(err)
    }
  } finally {
    if (currentAgentId === agentId.value) conversationsLoading.value = false
  }
}

function refreshConversations() {
  void loadConversations(false)
}

function mapMessages(list: MessageInfo[]): ChatMessage[] {
  return list.map((item) => ({
    id: item.id,
    role: item.role,
    content: item.content,
    created_at: item.created_at,
    execution_id: item.execution_id,
    artifacts: [],
    citations: [],
  }))
}

const citationChunkCache = new Map<string, Map<string, KnowledgeChunk>>()

function metaNumber(metadata: Record<string, unknown>, key: string): number | null {
  if (!(key in metadata)) return null
  const value = Number(metadata[key])
  return Number.isFinite(value) ? value : null
}

function metaText(metadata: Record<string, unknown>, key: string): string | null {
  if (!(key in metadata)) return null
  const value = metadata[key]
  if (value === null || value === undefined) return null
  const text = String(value)
  return text || null
}

async function loadCitationChunks(documentId: string): Promise<Map<string, KnowledgeChunk>> {
  const cached = citationChunkCache.get(documentId)
  if (cached) return cached
  const map = new Map<string, KnowledgeChunk>()
  citationChunkCache.set(documentId, map)
  try {
    const chunks = await knowledgeApi.chunks(documentId)
    for (const chunk of chunks) map.set(chunk.id, chunk)
  } catch {
    // Citation still renders title/label; overlay just lacks page metadata.
  }
  return map
}

/**
 * Runtime citations carry chunk_id + document_id but not the chunk's source
 * location. Fetch the authorized chunk list once per document and overlay
 * page/section/sheet/slide so the chat shows where the snippet came from.
 */
async function enrichCitationLocations(
  citations: KnowledgeCitation[],
): Promise<KnowledgeCitation[]> {
  const needsLocation = citations.filter(
    (citation) =>
      citation.document_id &&
      !citation.page &&
      !citation.section &&
      !citation.sheet &&
      !citation.slide &&
      (citation.chunk_index === null || citation.chunk_index === undefined),
  )
  const documentIds = Array.from(
    new Set(needsLocation.map((citation) => citation.document_id)),
  ).slice(0, 8)
  await Promise.all(documentIds.map((documentId) => loadCitationChunks(documentId)))
  return citations.map((citation) => {
    const chunks = citationChunkCache.get(citation.document_id)
    const chunk = chunks?.get(citation.chunk_id)
    if (!chunk) return citation
    return {
      ...citation,
      page: citation.page ?? metaNumber(chunk.metadata, 'page'),
      section: citation.section ?? metaText(chunk.metadata, 'section'),
      sheet: citation.sheet ?? metaText(chunk.metadata, 'sheet'),
      slide: citation.slide ?? metaNumber(chunk.metadata, 'slide'),
      chunk_index: citation.chunk_index ?? chunk.chunk_index,
      source_start: citation.source_start ?? metaNumber(chunk.metadata, 'source_start'),
      source_end: citation.source_end ?? metaNumber(chunk.metadata, 'source_end'),
    }
  })
}

async function hydrateCitations(loaded: ChatMessage[], token: number) {
  // History only stores execution ids; citations live in the execution's
  // output_payload, so fetch the latest assistant runs and merge them in.
  const targets = loaded
    .filter((message) => message.role === 'assistant' && message.execution_id)
    .slice(-30)
  const unique = Array.from(new Set(targets.map((message) => message.execution_id as string)))
  const citationsByExecution = new Map<string, ReturnType<typeof parseKnowledgeCitations>>()
  const memoryByExecution = new Map<string, MemoryReport>()
  for (let start = 0; start < unique.length; start += 4) {
    const batch = unique.slice(start, start + 4)
    const results = await Promise.allSettled(
      batch.map((executionId) => executionsApi.detail(executionId)),
    )
    for (let index = 0; index < results.length; index += 1) {
      const result = results[index]
      if (result.status !== 'fulfilled') continue
      const payload = result.value.output_payload
      const record =
        payload && typeof payload === 'object'
          ? (payload as Record<string, unknown>)
          : null
      const contextReport =
        record?.context_budget_report && typeof record.context_budget_report === 'object'
          ? (record.context_budget_report as Record<string, unknown>)
          : null
      const memory = parseMemoryReport(record?.memory_report ?? contextReport?.memory)
      if (memory) memoryByExecution.set(batch[index], memory)
      const citations = parseKnowledgeCitations(record?.knowledge_citations)
      if (citations.length) {
        citationsByExecution.set(batch[index], await enrichCitationLocations(citations))
      }
    }
  }
  if (token !== messagesToken) return
  for (const message of messages.value) {
    if (message.role !== 'assistant' || !message.execution_id) continue
    const citations = citationsByExecution.get(message.execution_id)
    if (citations) message.citations = mergeKnowledgeCitations(citations)
    const memory = memoryByExecution.get(message.execution_id)
    if (memory) message.memory = memory
  }
}

async function loadMessages(conversationId: string) {
  const currentAgentId = agentId.value
  const token = ++messagesToken
  messagesLoading.value = true
  messagesError.value = ''
  try {
    const [list, artifactList] = await Promise.all([
      userAgentsApi.messages(currentAgentId, conversationId),
      artifactsApi.listForConversation(conversationId).catch(() => null),
    ])
    if (token !== messagesToken || currentAgentId !== agentId.value) return
    messages.value = mapMessages(list)
    if (artifactList) artifacts.value = artifactList
    reattachArtifacts()
    void hydrateCitations(messages.value, token)
  } catch (err) {
    if (token === messagesToken) messagesError.value = describeError(err)
  } finally {
    if (token === messagesToken) messagesLoading.value = false
  }
}

function activeExecutionFor(conversationId: string): ExecutionInfo | null {
  const runtime = runtimes[conversationId]
  if (runtime && isRuntimeActive(runtime.status)) {
    return { ...runtime.execution, status: runtime.status }
  }
  const latest = latestExecutions.value[conversationId]
  if (latest && isRuntimeActive(latest.status)) return latest
  return null
}

async function adoptExecution(conversationId: string, entry: ExecutionInfo) {
  const runtime = ensureRuntime(conversationId, entry)
  runtime.executionId = entry.id
  runtime.execution = { ...entry }
  runtime.status = entry.status
  runtime.queuePosition = null
  runtime.lastEventSeq = 0
  runtime.assistantDraftId = ''
  runtime.liveToolCalls = []
  execution.value = { ...entry }
  resetLiveState()
  resetApprovalState()
  liveStatus.value = entry.status
  chatError.value = ''
  await loadMessages(conversationId)
  if (conversationId !== selectedConversationId.value || execution.value?.id !== entry.id) return
  void loadPendingApprovals(entry.id, conversationId)
  startStream(entry.id, 0)
  if (entry.status === 'queued' || entry.status === 'pending') startQueuePolling(entry.id)
  scheduleStatusPolling()
}

async function selectConversation(conversation: ConversationInfo) {
  if (conversation.id === selectedConversationId.value) return
  viewEpoch += 1
  captureCurrentRuntime()
  stopStream()
  selectedConversationId.value = conversation.id
  currentWorkspacePath.value = groupKey(conversation.workspace_path)
  localStorage.setItem(WORKSPACE_CURRENT_KEY, currentWorkspacePath.value)
  execution.value = null
  artifacts.value = []
  activeArtifact.value = null
  chatError.value = ''
  draft.value = ''
  attachments.value = []
  resetLiveState()
  resetApprovalState()
  const activeExecution = activeExecutionFor(conversation.id)
  if (activeExecution) {
    await adoptExecution(conversation.id, activeExecution)
    return
  }
  await loadMessages(conversation.id)
  void restorePendingApprovals(conversation.id)
}

function newChat(path = '') {
  captureCurrentRuntime()
  clearChat()
  currentWorkspacePath.value = groupKey(path)
  autoSelectPending = false
}

function handleNewChat() {
  newChat(currentWorkspacePath.value)
  mobileOpen.value = false
}

function persistWorkspaces() {
  localStorage.setItem(WORKSPACE_LIST_KEY, JSON.stringify(addedWorkspaces.value))
}

function applyWorkspace(path: string) {
  const next = groupKey(path)
  mobileOpen.value = false
  currentWorkspacePath.value = next
  localStorage.setItem(WORKSPACE_CURRENT_KEY, next)
  const selected = selectedConversation.value
  if (selected && groupKey(selected.workspace_path) === next) return
  const latest = conversations.value.find(
    (conversation) => groupKey(conversation.workspace_path) === next,
  )
  if (latest) void selectConversation(latest)
  else newChat(next)
}

function handleAddWorkspace(path: string) {
  const next = groupKey(path)
  if (!next || addedWorkspaces.value.includes(next)) return
  addedWorkspaces.value = [...addedWorkspaces.value, next]
  persistWorkspaces()
  mobileOpen.value = false
}

async function handleRemoveWorkspace(path: string) {
  const group = workspaceGroups.value.find((item) => item.path === path)
  if (!group?.removable) return
  try {
    await ElMessageBox.confirm(
      `从侧栏移除「${group.label}」？工作区文件与会话不会被删除，可随时重新添加。`,
      '移除工作区',
      { type: 'warning', confirmButtonText: '移除', cancelButtonText: '取消' },
    )
  } catch {
    return
  }
  addedWorkspaces.value = addedWorkspaces.value.filter((item) => item !== path)
  persistWorkspaces()
  if (currentWorkspacePath.value === path) applyWorkspace('')
}

function handleNewChatInWorkspace(path: string) {
  const next = groupKey(path)
  currentWorkspacePath.value = next
  localStorage.setItem(WORKSPACE_CURRENT_KEY, next)
  newChat(next)
  mobileOpen.value = false
}

async function handleDeleteSession(id: string) {
  const conversation = conversations.value.find((item) => item.id === id)
  const requestAgentId = agentId.value
  if (!conversation || !requestAgentId) return
  try {
    await ElMessageBox.confirm(
      `确定删除会话「${conversation.title || '未命名会话'}」？会话消息将删除，执行记录仍保留在执行中心。`,
      '删除会话',
      { type: 'warning', confirmButtonText: '删除', cancelButtonText: '取消' },
    )
  } catch {
    return
  }
  try {
    await userAgentsApi.deleteConversation(requestAgentId, id)
  } catch (err) {
    ElMessage.error(`删除失败：${describeError(err)}`)
    return
  }
  if (requestAgentId !== agentId.value) return
  const remaining = conversations.value.filter((item) => item.id !== id)
  conversations.value = remaining
  delete latestExecutions.value[id]
  delete runtimes[id]
  if (selectedConversationId.value === id) {
    clearChat()
    const next = remaining.find(
      (item) => groupKey(item.workspace_path) === currentWorkspacePath.value,
    )
    if (next) void selectConversation(next)
  }
  ElMessage.success('会话已删除')
}

function openSidebarFiles() {
  openFileManager(currentWorkspacePath.value ? { path: currentWorkspacePath.value } : undefined)
}

function handleSelectSession(id: string) {
  const conversation = conversations.value.find((item) => item.id === id)
  if (!conversation) return
  mobileOpen.value = false
  void selectConversation(conversation)
}

function toggleSidebar() {
  sidebarCollapsed.value = !sidebarCollapsed.value
  localStorage.setItem(SIDEBAR_STORAGE_KEY, sidebarCollapsed.value ? '1' : '0')
}

function agentQueueRank(agent: AgentView): number {
  return agent.queued ?? Number.POSITIVE_INFINITY
}

function agentUtilizationRank(agent: AgentView): number {
  return agent.utilization ?? Number.POSITIVE_INFINITY
}

function persistAgent(id: string) {
  if (id) localStorage.setItem(AGENT_STORAGE_KEY, id)
}

async function ensureDefaultAgent() {
  await agentsStore.load()
  const available = agentsStore.agents
  if (!available.length) return
  const routeId = agentId.value
  if (routeId && available.some((item) => item.id === routeId)) {
    persistAgent(routeId)
    return
  }
  const stored = localStorage.getItem(AGENT_STORAGE_KEY) || ''
  const remembered = available.find((item) => item.id === stored)
  const chosen =
    remembered ||
    [...available].sort(
      (a, b) =>
        agentQueueRank(a) - agentQueueRank(b) ||
        agentUtilizationRank(a) - agentUtilizationRank(b) ||
        a.displayName.localeCompare(b.displayName, 'zh-CN'),
    )[0]
  persistAgent(chosen.id)
  if (agentId.value !== chosen.id) {
    await router.replace({ name: 'chat', params: { agentId: chosen.id } })
  }
}

async function openAccount() {
  accountOpen.value = true
  accountQuotaLoading.value = true
  try {
    await auth.fetchMe()
    accountQuota.value = await storageApi.quota()
  } catch (err) {
    ElMessage.error(`账户信息加载失败：${describeError(err)}`)
  } finally {
    accountQuotaLoading.value = false
  }
}

async function openAgents() {
  agentsOpen.value = true
  await agentsStore.load(true)
}

function chooseAgentById(id: string) {
  const agent = agentsStore.byId(id)
  if (!agent) return
  if (isActive.value) {
    ElMessage.warning('当前会话正在生成，请先停止生成或等待完成')
    return
  }
  persistAgent(agent.id)
  if (agent.id === agentId.value) return
  void router.push({ name: 'chat', params: { agentId: agent.id } })
}

async function logout() {
  auth.logout()
  await router.push('/login')
}

function openFileManager(target?: { ownerId?: string; path?: string }) {
  mobileOpen.value = false
  const query: Record<string, string> = {}
  if (target?.ownerId) query.owner_id = target.ownerId
  if (target?.path) query.path = target.path
  void router.push({ name: 'files', query })
}

function openPanelInManager() {
  const target = explorerRef.value?.getManagerTarget()
  openFileManager(
    target || (currentWorkspacePath.value ? { path: currentWorkspacePath.value } : undefined),
  )
}

function togglePreview() {
  if (rightVisible.value) {
    rightVisible.value = false
    return
  }
  openFilesPanel()
}

function openFilesPanel() {
  activeArtifact.value = null
  fileTab.value = 'files'
  rightVisible.value = true
}

function closePreview() {
  rightVisible.value = false
  activeArtifact.value = null
}

function closeArtifact() {
  activeArtifact.value = null
}

function switchTab(tab: 'files' | 'artifacts') {
  fileTab.value = tab
  activeArtifact.value = null
  if (tab === 'files') refreshFileTree()
}

function findArtifact(id: string): ArtifactInfo | null {
  return (
    panelArtifacts.value.find((item) => item.id === id) ||
    messages.value.flatMap((item) => item.artifacts || []).find((item) => item.id === id) ||
    null
  )
}

function selectArtifact(id: string) {
  const artifact = findArtifact(id)
  if (!artifact) return
  activeArtifact.value = artifact
}

function upsertArtifact(artifact: ArtifactInfo) {
  const list = artifacts.value
  const index = list.findIndex((item) => item.id === artifact.id)
  if (index >= 0) list.splice(index, 1, artifact)
  else list.push(artifact)
  if (activeArtifact.value?.id === artifact.id) activeArtifact.value = artifact
}

function attachArtifactToMessage(artifact: ArtifactInfo) {
  for (const message of messages.value) {
    const list = message.artifacts
    if (!list?.length) continue
    const index = list.findIndex((item) => item.id === artifact.id)
    if (index >= 0) {
      list.splice(index, 1, artifact)
      return
    }
  }
  const target =
    (artifact.message_id
      ? messages.value.find((item) => item.id === artifact.message_id)
      : null) ||
    messages.value.find((item) => item.id === assistantDraftId.value) ||
    lastAssistantMessage()
  if (!target) return
  target.artifacts = target.artifacts || []
  target.artifacts.push(artifact)
}

function lastAssistantMessage(): ChatMessage | null {
  for (let index = messages.value.length - 1; index >= 0; index -= 1) {
    const message = messages.value[index]
    if (message?.role === 'assistant') return message
  }
  return null
}

function reattachArtifacts() {
  for (const message of messages.value) message.artifacts = []
  for (const artifact of artifacts.value) {
    if (artifact.status === 'failed') continue
    const target =
      (artifact.message_id
        ? messages.value.find((item) => item.id === artifact.message_id)
        : null) ||
      (artifact.execution_id
        ? messages.value.find((item) => item.execution_id === artifact.execution_id)
        : null)
    if (target) {
      target.artifacts = target.artifacts || []
      target.artifacts.push(artifact)
    }
  }
}

function openArtifact(artifact: ArtifactInfo) {
  activeArtifact.value = artifact
  fileTab.value = 'artifacts'
  rightVisible.value = true
}

function onArtifactUpdated(artifact: ArtifactInfo) {
  upsertArtifact(artifact)
  attachArtifactToMessage(artifact)
  activeArtifact.value = artifact
}

function textField(value: unknown, fallback: string): string {
  if (value === undefined || value === null || value === '') return fallback
  return String(value)
}

function countField(value: unknown, fallback: number): number {
  if (typeof value === 'number' && Number.isFinite(value)) return value
  if (value === undefined || value === null || value === '') return fallback
  const parsed = Number(value)
  return Number.isFinite(parsed) ? parsed : fallback
}

function artifactFromEvent(
  payload: Record<string, unknown>,
  previous: ArtifactInfo | null,
): ArtifactInfo | null {
  const id = String(payload.id || payload.artifact_id || '')
  if (!id) return null
  const mime = textField(payload.mime_type || payload.content_type, previous?.mime_type || '')
  const conversationId = payload.conversation_id
    ? String(payload.conversation_id)
    : previous?.conversation_id ?? (selectedConversationId.value || null)
  const executionId = payload.execution_id
    ? String(payload.execution_id)
    : previous?.execution_id ?? (execution.value?.id || null)
  return {
    id,
    filename: textField(payload.filename, previous?.filename || '生成文件'),
    content_type: mime,
    mime_type: mime,
    format: textField(payload.format, previous?.format || ''),
    status: textField(payload.status, previous?.status || 'ready'),
    version: countField(payload.version, previous?.version || 1),
    size: countField(payload.size, previous?.size || 0),
    checksum: payload.checksum ? String(payload.checksum) : previous?.checksum ?? null,
    error:
      payload.error !== undefined
        ? payload.error
          ? String(payload.error)
          : null
        : previous?.error ?? null,
    owner_id: textField(payload.owner_id, previous?.owner_id || auth.user?.id || ''),
    conversation_id: conversationId,
    execution_id: executionId,
    message_id: payload.message_id ? String(payload.message_id) : previous?.message_id ?? null,
    storage_key: previous?.storage_key || '',
    preview_url: textField(payload.preview_url, previous?.preview_url || ''),
    download_url: textField(payload.download_url, previous?.download_url || ''),
    created_at: textField(payload.created_at, previous?.created_at || new Date().toISOString()),
  }
}

function applyArtifactEvent(payload: Record<string, unknown>) {
  const id = String(payload.id || payload.artifact_id || '')
  if (!id) return
  const artifact = artifactFromEvent(payload, findArtifact(id))
  if (!artifact) return
  upsertArtifact(artifact)
  attachArtifactToMessage(artifact)
}

function parseMemoryReport(value: unknown): MemoryReport | null {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return null
  const record = value as Record<string, unknown>
  const accepted = Number(record.accepted)
  if (!Number.isFinite(accepted)) return null
  const candidates = Number(record.candidates)
  const tokens = Number(record.tokens)
  const maxTokens = Number(record.max_tokens)
  return {
    candidates: Number.isFinite(candidates) ? candidates : accepted,
    accepted,
    tokens: Number.isFinite(tokens) ? tokens : 0,
    max_tokens: Number.isFinite(maxTokens) ? maxTokens : undefined,
    tokens_by_scope:
      record.tokens_by_scope && typeof record.tokens_by_scope === 'object'
        ? (record.tokens_by_scope as Record<string, number>)
        : undefined,
    dropped: Array.isArray(record.dropped)
      ? (record.dropped as Array<{ id?: string; reason?: string }>)
      : undefined,
    items: Array.isArray(record.items)
      ? record.items.flatMap((raw) => {
          if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return []
          const item = raw as Record<string, unknown>
          const content = String(item.content ?? '')
          if (!content.trim()) return []
          const tokens = Number(item.tokens)
          return [{
            id: String(item.id ?? ''),
            scope: item.scope ? String(item.scope) : undefined,
            kind: item.kind ? String(item.kind) : undefined,
            content,
            tokens: Number.isFinite(tokens) ? tokens : undefined,
          }]
        })
      : undefined,
  }
}

function applyMemoryReport(report: MemoryReport | null) {
  if (!report) return
  pendingMemoryReport.value = report
  const draft = assistantDraftId.value
    ? messages.value.find((item) => item.id === assistantDraftId.value)
    : null
  if (draft) draft.memory = report
}

function ensureDraft(): ChatMessage {
  const existing = messages.value.find((item) => item.id === assistantDraftId.value)
  if (existing) return existing
  const message: ChatMessage = {
    id: `local-assistant-${Date.now()}`,
    role: 'assistant',
    content: '',
    created_at: new Date().toISOString(),
    streaming: true,
    memory: pendingMemoryReport.value || undefined,
  }
  assistantDraftId.value = message.id
  messages.value.push(message)
  return message
}

function stopDraftStreaming() {
  const message = messages.value.find((item) => item.id === assistantDraftId.value)
  if (message) message.streaming = false
  assistantDraftId.value = ''
}

function finalizeAssistant(payload: Record<string, unknown>) {
  const content = String(payload.content ?? '')
  const index = messages.value.findIndex((item) => item.id === assistantDraftId.value)
  if (index >= 0) {
    const message = messages.value[index]
    message.content = content || message.content
    message.streaming = false
    assistantDraftId.value = ''
    return
  }
  if (content) {
    messages.value.push({
      id: `local-assistant-${Date.now()}`,
      role: 'assistant',
      content,
      created_at: new Date().toISOString(),
      memory: pendingMemoryReport.value || undefined,
    })
  }
}

function markThinkingSteps(status: 'success' | 'failed') {
  for (const step of thinkingSteps.value) {
    if (step.status === 'running') step.status = status
    if (step.kind === 'thinking') {
      step.title = status === 'success' ? '已完成思考' : '思考中断'
    }
  }
}

function usageFrom(value: unknown): Record<string, number> {
  const result: Record<string, number> = {}
  if (value && typeof value === 'object') {
    for (const [key, raw] of Object.entries(value as Record<string, unknown>)) {
      const parsed = Number(raw)
      if (Number.isFinite(parsed)) result[key] = parsed
    }
  }
  return result
}

function mergeUsage(target: Record<string, number>, value: unknown): void {
  for (const [key, parsed] of Object.entries(usageFrom(value))) target[key] = parsed
}

function upsertTool(payload: Record<string, unknown>, completed: boolean) {
  const key = String(payload.tool_call_id || `${payload.tool_name || 'tool'}-${streamSeq.value}`)
  const existing = liveToolCalls.value.find((item) => item.id === key)
  const parsedArguments =
    payload.arguments && typeof payload.arguments === 'object'
      ? (payload.arguments as Record<string, unknown>)
      : existing?.arguments || null
  const next: ToolCallView = {
    id: key,
    name: String(payload.tool_name || existing?.name || '工具'),
    status: completed ? String(payload.status || (payload.ok ? 'success' : 'failed')) : 'running',
    ok: completed ? Boolean(payload.ok) : null,
    durationMs:
      completed && typeof payload.duration_ms === 'number' ? payload.duration_ms : null,
    arguments: parsedArguments,
    error: completed && payload.error ? String(payload.error) : null,
    output: completed ? payload.output : existing?.output,
  }
  if (existing) Object.assign(existing, next)
  else liveToolCalls.value.push(next)

  const stepId = `tool:${key}`
  const step = thinkingSteps.value.find((item) => item.id === stepId)
  const stepData: ThinkingStep = {
    id: stepId,
    kind: 'tool',
    title: next.name,
    status: next.status,
    durationMs: next.durationMs,
    arguments: next.arguments,
    error: next.error,
    output: next.output,
  }
  if (step) Object.assign(step, stepData)
  else thinkingSteps.value.push(stepData)
}

async function finalizeRun(nextStatus: string) {
  liveStatus.value = nextStatus
  resetApprovalState()
  clearQueuePolling()
  queuePosition.value = null
  const conversationId = selectedConversationId.value
  if (execution.value) execution.value = { ...execution.value, status: nextStatus }
  if (conversationId) {
    const runtime = runtimes[conversationId]
    if (runtime && execution.value && runtime.executionId === execution.value.id) {
      runtime.status = nextStatus
      runtime.execution = { ...runtime.execution, status: nextStatus }
      runtime.queuePosition = null
      runtime.assistantDraftId = assistantDraftId.value
      runtime.liveToolCalls = [...liveToolCalls.value]
    }
    const latest = latestExecutions.value[conversationId]
    if (latest && runtime && latest.id === runtime.executionId) {
      latestExecutions.value = {
        ...latestExecutions.value,
        [conversationId]: { ...latest, status: nextStatus },
      }
    }
  }
  await Promise.all([loadConversations(false), conversationId ? loadMessages(conversationId) : null])
  // Agent runs write into the personal workspace behind the file store's cache.
  refreshFileTree()
  scheduleStatusPolling()
}

function handleStreamEvent(event: ExecutionEventDto) {
  const activeId = execution.value?.id
  if (!activeId) return
  if (event.execution_id && event.execution_id !== activeId) return
  if (event.seq > 0 && event.seq <= appliedSeq) return
  if (event.seq > appliedSeq) appliedSeq = event.seq
  if (event.seq > streamSeq.value) streamSeq.value = event.seq
  const payload = event.payload || {}
  switch (event.type) {
    case 'execution_queued': {
      liveStatus.value = 'queued'
      thinkingHint.value = '正在排队…'
      const position = Number(payload.position)
      if (Number.isFinite(position) && position > 0) queuePosition.value = position
      startQueuePolling(activeId)
      break
    }
    case 'execution_started':
      liveStatus.value = 'running'
      thinkingHint.value = '正在理解你的问题…'
      reasoning.stopped = false
      if (!thinkingSteps.value.some((item) => item.id === 'thinking')) {
        thinkingSteps.value.push({
          id: 'thinking',
          kind: 'thinking',
          title: '正在理解问题…',
          status: 'running',
        })
      }
      clearQueuePolling()
      queuePosition.value = null
      break
    case 'model_thinking_delta': {
      const content = String(payload.content ?? '')
      if (!content) break
      appendReasoning(reasoning, content)
      break
    }
    case 'model_thinking_completed': {
      const duration = Number(payload.duration_ms)
      finishReasoningSegment(
        reasoning,
        Number.isFinite(duration) ? duration : undefined,
      )
      break
    }
    case 'message_delta': {
      const delta = String(payload.delta ?? payload.content ?? '')
      if (!delta) break
      answering.value = true
      thinkingHint.value = '正在生成回答…'
      const thinking = thinkingSteps.value.find((item) => item.id === 'thinking')
      if (thinking) thinking.title = '正在生成回答…'
      ensureDraft().content += delta
      break
    }
    case 'message_completed':
      finalizeAssistant(payload)
      break
    case 'artifact_created':
    case 'artifact_completed':
    case 'artifact_failed':
      applyArtifactEvent(payload)
      break
    case 'context_budget_report': {
      const record = payload as Record<string, unknown>
      const nested =
        record.report && typeof record.report === 'object'
          ? (record.report as Record<string, unknown>)
          : null
      applyMemoryReport(parseMemoryReport(payload.memory ?? nested?.memory))
      break
    }
    case 'knowledge_retrieved': {
      const citations = parseKnowledgeCitations(payload.citations ?? payload)
      if (citations.length) {
        const draft = ensureDraft()
        const draftId = draft.id
        void enrichCitationLocations(citations).then((enriched) => {
          const target = messages.value.find((item) => item.id === draftId)
          if (target) {
            target.citations = mergeKnowledgeCitations(target.citations || [], enriched)
          }
        })
      }
      break
    }
    case 'tool_call_started':
      liveStatus.value = 'running'
      thinkingHint.value = `正在调用工具 ${String(payload.tool_name || '')}…`
      upsertTool(payload, false)
      break
    case 'tool_call_completed':
      thinkingHint.value = '正在整理工具结果…'
      upsertTool(payload, true)
      if (payload.ok !== false && FILE_MUTATING_TOOLS.has(String(payload.tool_name || ''))) {
        refreshFileTree()
      }
      break
    case 'llm_call_completed': {
      const tokens = usageFrom(payload)
      const stepId = `model:${event.seq}`
      if (!thinkingSteps.value.some((item) => item.id === stepId)) {
        thinkingSteps.value.push({
          id: stepId,
          kind: 'model',
          title: `模型调用 · ${String(payload.model || payload.provider || '模型')}`,
          status: String(payload.status || 'success'),
          durationMs:
            typeof payload.duration_ms === 'number' ? payload.duration_ms : null,
          tokens,
          error: payload.error ? String(payload.error) : null,
        })
      }
      mergeUsage(liveUsage.value, payload.cumulative ?? payload)
      thinkingHint.value = '正在思考下一步…'
      break
    }
    case 'approval_required':
      liveStatus.value = 'waiting_approval'
      thinkingHint.value = '等待人工审批…'
      enqueueApproval(payload, activeId)
      break
    case 'approval_resolved': {
      removeApproval(String(payload.approval_id || ''))
      if (liveStatus.value === 'waiting_approval') liveStatus.value = 'running'
      if (!pendingApprovals.value.length) thinkingHint.value = ''
      break
    }
    case 'execution_completed': {
      stopDraftStreaming()
      thinkingHint.value = ''
      finishReasoningSegment(reasoning)
      reasoning.stopped = false
      markThinkingSteps('success')
      mergeUsage(liveUsage.value, payload.usage)
      const output = String(payload.output ?? '')
      if (output && !messages.value.some((item) => item.role === 'assistant' && item.content)) {
        messages.value.push({
          id: `local-assistant-${Date.now()}`,
          role: 'assistant',
          content: output,
          created_at: new Date().toISOString(),
          memory: pendingMemoryReport.value || undefined,
        })
      }
      void finalizeRun('completed')
      break
    }
    case 'execution_incomplete': {
      stopDraftStreaming()
      thinkingHint.value = ''
      stopReasoning(reasoning)
      markThinkingSteps('failed')
      mergeUsage(liveUsage.value, payload.usage)
      const stopReason = String(payload.stop_reason || '')
      const payloadError = String(payload.error || '')
      const output = String(payload.output || '')
      if (output && !messages.value.some((item) => item.role === 'assistant' && item.content)) {
        messages.value.push({
          id: `local-assistant-${Date.now()}`,
          role: 'assistant',
          content: output,
          created_at: new Date().toISOString(),
          memory: pendingMemoryReport.value || undefined,
        })
      }
      if (!chatError.value) {
        if (payloadError) chatError.value = payloadError
        else if (stopReason === 'empty_response')
          chatError.value = '模型未返回有效回答；本轮未完成，可直接发送下一条消息继续。'
        else if (stopReason === 'reasoning_exhausted')
          chatError.value =
            '模型把输出预算用于内部推理，没有产生正文或工具调用；请降低 reasoning effort 或换用非推理模型。'
        else if (stopReason === 'output_limit')
          chatError.value =
            '模型连续达到输出上限，已用完两次续接；请拆分任务或降低 reasoning effort 后重试。'
        else if (stopReason === 'output_truncated')
          chatError.value =
            '模型输出或工具参数被截断，平台已停止本轮；请拆分任务或改用分块写入工作区后重试。'
        else if (stopReason === 'token_budget')
          chatError.value = '本轮 token 预算已用完；请提高预算或拆分任务后重试。'
        else if (stopReason === 'phase_token_budget')
          chatError.value = '当前阶段 token 预算已用完；请提高预算或拆分任务后重试。'
        else if (stopReason)
          chatError.value = `本轮未完成（${stopReason}），可继续发送下一条消息。`
        else chatError.value = '本轮未完成，可继续发送下一条消息。'
      }
      void finalizeRun('incomplete')
      break
    }
    case 'execution_failed':
      stopDraftStreaming()
      thinkingHint.value = ''
      stopReasoning(reasoning)
      markThinkingSteps('failed')
      chatError.value = String(payload.error || '执行失败')
      void finalizeRun('failed')
      break
    case 'execution_cancelled':
      stopDraftStreaming()
      thinkingHint.value = ''
      stopReasoning(reasoning)
      markThinkingSteps('failed')
      void finalizeRun('cancelled')
      break
    default:
      break
  }
  const conversationId = selectedConversationId.value
  if (conversationId) {
    const runtime = runtimes[conversationId]
    if (runtime && runtime.executionId === activeId) {
      runtime.status = liveStatus.value || runtime.status
      runtime.queuePosition = queuePosition.value
      runtime.lastEventSeq = Math.max(runtime.lastEventSeq, event.seq)
      runtime.assistantDraftId = assistantDraftId.value
      runtime.liveToolCalls = [...liveToolCalls.value]
      if (execution.value) {
        runtime.execution = { ...execution.value, status: runtime.status }
      }
    }
  }
}

function openCitation(documentId: string) {
  if (!documentId) return
  void router.push({ name: 'knowledge', query: { doc: documentId } })
}

async function send() {
  if (!canSend.value || !selectedAgent.value) return
  const requestAgentId = agentId.value
  const sourceConversationId = selectedConversationId.value
  const sourceWorkspacePath = sourceConversationId
    ? groupKey(selectedConversation.value?.workspace_path)
    : currentWorkspacePath.value
  const text = draft.value.trim()
  const uploaded = [...attachments.value]
  const artifactIds = uploaded.map((item) => item.id)
  const localUserId = `local-user-${Date.now()}`
  const viewEpochAtStart = viewEpoch
  let conversationId = sourceConversationId
  chatError.value = ''
  sending.value = true
  try {
    if (!conversationId) {
      // Without an explicitly selected shared workspace/root the server binds
      // the caller's personal workspace automatically.
      const createPayload: {
        title: string
        root_id?: string | null
        workspace_path?: string
      } = { title: text.slice(0, 40) }
      if (sourceWorkspacePath) {
        createPayload.workspace_path = sourceWorkspacePath
        const sourceRootId = selectedConversation.value?.root_id
        if (sourceRootId) createPayload.root_id = sourceRootId
      }
      const createdConversation = await userAgentsApi.createConversation(
        requestAgentId,
        createPayload,
      )
      if (requestAgentId !== agentId.value) return
      conversationId = createdConversation.id
      conversations.value = [
        createdConversation,
        ...conversations.value.filter((item) => item.id !== createdConversation.id),
      ]
      autoSelectPending = false
      if (selectedConversationId.value === '' && viewEpoch === viewEpochAtStart) {
        selectedConversationId.value = conversationId
        currentWorkspacePath.value = groupKey(createdConversation.workspace_path)
      }
    }

    if (selectedConversationId.value === conversationId && viewEpoch === viewEpochAtStart) {
      messages.value.push({
        id: localUserId,
        role: 'user',
        content: text,
        created_at: new Date().toISOString(),
        artifacts: uploaded.length ? [...uploaded] : undefined,
      })
      draft.value = ''
      attachments.value = []
      attachmentIngest.value = 'default'
      messagesToken += 1
      execution.value = null
      resetLiveState()
      liveStatus.value = 'pending'
    }

    const created = await executionsApi.create({
      agent_id: requestAgentId,
      conversation_id: conversationId,
      input: text,
      model_config_id: selectedModelId.value || null,
      artifact_ids: artifactIds,
    })
    if (requestAgentId !== agentId.value) return
    latestExecutions.value = { ...latestExecutions.value, [conversationId]: created }
    const runtime = ensureRuntime(conversationId, created)
    runtime.executionId = created.id
    runtime.execution = { ...created }
    runtime.status = created.status
    runtime.queuePosition = null
    runtime.lastEventSeq = 0
    runtime.assistantDraftId = ''
    runtime.liveToolCalls = []
    if (selectedConversationId.value === conversationId) {
      execution.value = created
      liveStatus.value = created.status
      if (viewEpoch !== viewEpochAtStart) await loadMessages(conversationId)
      if (selectedConversationId.value === conversationId && execution.value?.id === created.id) {
        startStream(created.id, 0)
        if (created.status === 'queued' || created.status === 'pending') {
          startQueuePolling(created.id)
        }
      }
    }
    scheduleStatusPolling()
    void loadConversations(false)
  } catch (err) {
    const message = describeError(err)
    if (selectedConversationId.value === conversationId) {
      messages.value = messages.value.filter((item) => item.id !== localUserId)
      draft.value = text
      attachments.value = uploaded
      chatError.value = message
    } else {
      ElMessage.error(`发送失败：${message}`)
    }
  } finally {
    sending.value = false
  }
}

async function onAttach(files: File[]) {
  if (!files.length || uploading.value || isActive.value) return
  uploading.value = true
  try {
    for (const file of files) {
      const artifact = await artifactsApi.upload(file, selectedConversationId.value || null, {
        ingest:
          attachmentIngest.value === 'save'
            ? true
            : attachmentIngest.value === 'skip'
              ? false
              : null,
      })
      attachments.value.push(artifact)
    }
  } catch (err) {
    ElMessage.error(`附件上传失败：${describeError(err)}`)
  } finally {
    uploading.value = false
  }
}

function removeAttachment(index: number) {
  attachments.value.splice(index, 1)
}

function applySuggestion(prompt: string) {
  draft.value = prompt
}

async function cancelGeneration() {
  const id = execution.value?.id
  if (!id || cancelLoading.value) return
  const conversationId = selectedConversationId.value
  cancelLoading.value = true
  try {
    await executionsApi.cancel(id)
    liveStatus.value = 'cancelling'
    if (conversationId) {
      const runtime = runtimes[conversationId]
      if (runtime && runtime.executionId === id) {
        runtime.status = 'cancelling'
        runtime.execution = { ...runtime.execution, status: 'cancelling' }
      }
      const latest = latestExecutions.value[conversationId]
      if (latest?.id === id) {
        latestExecutions.value = {
          ...latestExecutions.value,
          [conversationId]: { ...latest, status: 'cancelling' },
        }
      }
    }
    scheduleStatusPolling()
    ElMessage.success('已请求停止生成')
  } catch (err) {
    ElMessage.error(`停止失败：${describeError(err)}`)
  } finally {
    cancelLoading.value = false
  }
}

function openPreviewFile(entry: UserFileEntry, ownerId = '') {
  previewFile.value = entry
  previewOwnerId.value = ownerId
  previewVisible.value = true
}

function notifyCopied() {
  ElMessage.success('已复制到剪贴板')
}

function artifactStatusLabel(value: string): string {
  if (value === 'ready') return '可预览'
  if (value === 'generating') return '生成中'
  if (value === 'pending') return '待处理'
  if (value === 'failed') return '失败'
  return value || '未知'
}

function isCompactViewport(): boolean {
  return window.matchMedia('(max-width: 1279px)').matches
}

function endResize() {
  resizeCleanup?.()
  resizeCleanup = null
  resizing.value = false
  document.body.style.userSelect = ''
}

function clampPreviewWidth(width: number, containerWidth?: number): number {
  const upper = containerWidth
    ? Math.max(PANEL_MIN_WIDTH, Math.min(PANEL_MAX_WIDTH, containerWidth - CHAT_MIN_WIDTH))
    : PANEL_MAX_WIDTH
  return Math.min(upper, Math.max(PANEL_MIN_WIDTH, Math.round(width)))
}

function startResize(event: PointerEvent) {
  if (isCompactViewport()) return
  const row = contentRow.value
  if (!row) return
  event.preventDefault()
  resizing.value = true
  document.body.style.userSelect = 'none'
  const rect = row.getBoundingClientRect()
  const move = (pointer: PointerEvent) => {
    previewWidth.value = clampPreviewWidth(rect.right - pointer.clientX, rect.width)
  }
  const stop = () => endResize()
  window.addEventListener('pointermove', move)
  window.addEventListener('pointerup', stop)
  window.addEventListener('pointercancel', stop)
  resizeCleanup = () => {
    window.removeEventListener('pointermove', move)
    window.removeEventListener('pointerup', stop)
    window.removeEventListener('pointercancel', stop)
  }
}

function onResizeKeydown(event: KeyboardEvent) {
  if (event.key !== 'ArrowLeft' && event.key !== 'ArrowRight') return
  const row = contentRow.value
  if (!row) return
  event.preventDefault()
  const step = event.key === 'ArrowLeft' ? 20 : -20
  previewWidth.value = clampPreviewWidth(
    previewWidth.value + step,
    row.getBoundingClientRect().width,
  )
}

watch(previewWidth, (width) => localStorage.setItem(PANEL_WIDTH_KEY, String(width)), {
  flush: 'post',
})

function handleViewportChange(event: MediaQueryListEvent) {
  if (!event.matches) mobileOpen.value = false
}

function handleGlobalKeydown(event: KeyboardEvent) {
  if (event.key !== 'Escape' || event.defaultPrevented) return
  if (accountOpen.value || agentsOpen.value || previewVisible.value) return
  if (document.querySelector('.preview-container.is-fullscreen')) return
  if (mobileOpen.value) {
    mobileOpen.value = false
    return
  }
  if (rightVisible.value && isCompactViewport()) closePreview()
}

watch(
  () => agentId.value,
  async (next, previous) => {
    if (next === previous) return
    if (next) persistAgent(next)
    void loadAvailableModels()
    clearChat()
    resetRuntimes()
    autoSelectPending = true
    chatError.value = ''
    if (next) {
      void agentsStore.load()
      await loadConversations(true)
    }
  },
)

watch(selectedConversationId, () => {
  chatError.value = ''
})

onMounted(async () => {
  mediaQuery = window.matchMedia('(max-width: 1279px)')
  mediaQuery.addEventListener('change', handleViewportChange)
  window.addEventListener('keydown', handleGlobalKeydown)
  void loadWorkspaceFolders()
  void loadAvailableModels()
  await ensureDefaultAgent()
  if (agentId.value) {
    await loadConversations(autoSelectPending)
    autoSelectPending = false
  }
})

onBeforeUnmount(() => {
  clearQueuePolling()
  clearStatusPolling()
  stopStream()
  endResize()
  mediaQuery?.removeEventListener('change', handleViewportChange)
  window.removeEventListener('keydown', handleGlobalKeydown)
})
</script>

<template>
  <div class="chat-page">
    <AppSidebar
      :collapsed="sidebarCollapsed"
      :mobile-open="mobileOpen"
      :groups="workspaceGroups"
      :workspaces="availableWorkspaces"
      :active-workspace-path="currentWorkspacePath"
      :active-session-id="selectedConversationId"
      :loading="conversationsLoading"
      :error="conversationsError"
      :agent-name="selectedAgent?.displayName || ''"
      :user="auth.user"
      :mode="flurryMode"
      @toggle="toggleSidebar"
      @new-chat="handleNewChat"
      @select-workspace="applyWorkspace"
      @add-workspace="handleAddWorkspace"
      @remove-workspace="handleRemoveWorkspace"
      @new-chat-in-workspace="handleNewChatInWorkspace"
      @select-session="handleSelectSession"
      @delete-session="handleDeleteSession"
      @open-files="openSidebarFiles"
      @open-account="openAccount"
      @refresh="refreshConversations"
      @close-mobile="mobileOpen = false"
    />

    <div class="main-column">
      <div class="main-top">
        <button
          class="mobile-menu"
          type="button"
          aria-label="打开会话侧边栏"
          title="打开会话侧边栏"
          @click="mobileOpen = true"
        >
          <svg viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" aria-hidden="true">
            <path d="M4 7h16M4 12h16M4 17h16" />
          </svg>
        </button>

        <AgentHeader
          class="main-header"
          :agent="selectedAgent"
          :status-label="headerStatusLabel"
          :status-class="statusClass(status)"
          :mode="flurryMode"
          :connected="streamConnected"
          :artifact-count="panelArtifacts.length"
          :right-open="rightVisible"
          :conversation-title="selectedConversation?.title || ''"
          :loading="agentsStore.loading"
          @open-agents="openAgents"
          @toggle-files="togglePreview"
        />

      </div>

      <div ref="contentRow" class="content-row" :class="{ resizing }">
        <section class="chat-column" aria-label="对话">
          <div v-if="showEmpty" class="empty-wrap">
            <el-alert
              v-if="chatAlert"
              class="empty-alert"
              type="error"
              show-icon
              :closable="false"
              :title="chatAlert"
            />
            <EmptyState
              class="empty-hero"
              :agent-name="selectedAgent?.displayName"
              :suggestions="suggestions"
              @pick="applySuggestion"
            />
            <div class="empty-composer">
              <Composer
                v-model="draft"
                :attachments="attachments"
                :models="availableModels"
                :model-id="selectedModelId"
                :model-disabled="isActive || sending"
                :sending="sending"
                :uploading="uploading"
                :can-send="canSend"
                :can-stop="canStop"
                :disabled="composerDisabled"
                :hint="isActive ? '当前会话执行中，可停止生成' : 'Enter 发送 · Shift + Enter 换行'"
                @send="send"
                @stop="cancelGeneration"
                @attach="onAttach"
                :attachment-ingest="attachmentIngest"
                @remove-attachment="removeAttachment"
                @update:model-id="selectedModelId = $event"
                @update:attachment-ingest="attachmentIngest = $event"
              />
            </div>
          </div>

          <template v-else>
            <MessageList
        @open-citation="openCitation"
              class="messages"
              :messages="messages"
              :loading="messagesLoading"
              :streaming="isActive"
              :tool-calls="liveToolCalls"
              :thinking-steps="thinkingSteps"
              :thinking-hint="thinkingHint"
              :reasoning="reasoning"
              :answering="answering"
              :usage="liveUsage"
              :error="chatAlert"
              @open-artifact="openArtifact"
              @copy="notifyCopied"
            />
            <div class="composer-dock">
              <Composer
                v-model="draft"
                :attachments="attachments"
                :models="availableModels"
                :model-id="selectedModelId"
                :model-disabled="isActive || sending"
                :sending="sending"
                :uploading="uploading"
                :can-send="canSend"
                :can-stop="canStop"
                :disabled="composerDisabled"
                :hint="isActive ? '当前会话执行中，可停止生成' : 'Enter 发送 · Shift + Enter 换行'"
                @send="send"
                @stop="cancelGeneration"
                @attach="onAttach"
                :attachment-ingest="attachmentIngest"
                @remove-attachment="removeAttachment"
                @update:model-id="selectedModelId = $event"
                @update:attachment-ingest="attachmentIngest = $event"
              />
            </div>
          </template>
        </section>

        <Transition name="preview-drawer">
          <aside
            v-if="rightVisible"
            class="preview-column"
            :style="previewStyle"
            aria-label="文件与产物预览"
          >
            <div
              class="preview-resizer"
              role="separator"
              aria-orientation="vertical"
              aria-label="拖动调整预览宽度"
              tabindex="0"
              @pointerdown="startResize"
              @keydown="onResizeKeydown"
            />

            <header class="preview-head">
                <div class="preview-tabs" role="tablist" aria-label="预览类型">
                  <button
                    type="button"
                    class="preview-tab"
                    role="tab"
                    :aria-selected="fileTab === 'files'"
                    :class="{ active: fileTab === 'files' }"
                    @click="switchTab('files')"
                  >
                    文件
                  </button>
                  <button
                    type="button"
                    class="preview-tab"
                    role="tab"
                    :aria-selected="fileTab === 'artifacts'"
                    :class="{ active: fileTab === 'artifacts' }"
                    @click="switchTab('artifacts')"
                  >
                    产物
                    <span v-if="panelArtifacts.length" class="tab-count">{{ panelArtifacts.length }}</span>
                  </button>
                </div>
                <div class="preview-head-actions">
                  <button
                    type="button"
                    class="preview-close"
                    aria-label="在完整工作区打开"
                    title="在完整工作区打开"
                    @click="openPanelInManager"
                  >
                    <svg viewBox="0 0 20 20" width="15" height="15" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
                      <path d="M11 4h5v5M16 4l-6.5 6.5" />
                      <path d="M15 12v3a1.5 1.5 0 0 1-1.5 1.5h-8A1.5 1.5 0 0 1 4 15V7a1.5 1.5 0 0 1 1.5-1.5H8" />
                    </svg>
                  </button>
                  <button
                    type="button"
                    class="preview-close"
                    aria-label="关闭预览"
                    title="关闭预览"
                    @click="closePreview"
                  >
                    <svg viewBox="0 0 20 20" width="16" height="16" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" aria-hidden="true">
                      <path d="M5 5l10 10M15 5 5 15" />
                    </svg>
                  </button>
                </div>
            </header>

            <ArtifactPanel
              v-if="fileTab === 'artifacts' && activeArtifact"
              :artifact="activeArtifact"
              :siblings="panelArtifacts"
              :open="true"
              @close="closeArtifact"
              @select="selectArtifact"
              @updated="onArtifactUpdated"
            />

            <div v-show="fileTab === 'files'" class="preview-body">
                <FileExplorer
                  ref="explorerRef"
                  :key="currentWorkspacePath || 'root'"
                  class="preview-browser"
                  :workspace-path="currentWorkspacePath"
                  @open-file="openPreviewFile($event.entry, $event.ownerId)"
                />
              </div>

              <div v-if="fileTab === 'artifacts' && !activeArtifact" class="preview-body">
                <div v-if="panelArtifacts.length" class="artifact-list">
                  <section
                    v-for="group in artifactGroups"
                    v-show="group.items.length"
                    :key="group.key"
                    class="artifact-group"
                  >
                    <div class="artifact-group-head">
                      <span class="artifact-group-title">{{ group.title }}</span>
                      <span class="artifact-group-count">{{ group.items.length }}</span>
                    </div>
                    <button
                      v-for="artifact in group.items"
                      :key="artifact.id"
                      type="button"
                      class="artifact-row"
                      @click="openArtifact(artifact)"
                    >
                      <span class="artifact-icon" aria-hidden="true">
                        <svg viewBox="0 0 20 20" width="18" height="18" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round">
                          <path d="M12 2.5H6a1.5 1.5 0 0 0-1.5 1.5v12A1.5 1.5 0 0 0 6 17.5h8a1.5 1.5 0 0 0 1.5-1.5V6z" />
                          <path d="M12 2.5V6h3.5" />
                        </svg>
                      </span>
                      <span class="artifact-text">
                        <span class="artifact-name" :title="artifact.filename">{{ artifact.filename }}</span>
                        <span class="artifact-meta">
                          {{ artifactStatusLabel(artifact.status) }} · {{ formatBytes(artifact.size) }}
                        </span>
                      </span>
                    </button>
                  </section>
                </div>
                <div v-else class="preview-empty">
                  执行生成的产物与上传的附件会出现在这里，点击后在右侧预览。
                </div>
              </div>
          </aside>
        </Transition>
      </div>
    </div>

    <div v-if="currentApproval && !approvalVisible" class="approval-reminder" role="alert">
      <span>工具「{{ toolLabel(currentApproval.tool_name) }}」等待审批</span>
      <el-button size="small" type="primary" @click="approvalVisible = true">查看</el-button>
    </div>

    <div v-if="rightVisible" class="preview-backdrop" aria-hidden="true" @click="closePreview" />

    <el-dialog
      v-model="approvalVisible"
      title="工具调用审批"
      width="min(560px, calc(100vw - 32px))"
      append-to-body
      :close-on-click-modal="false"
      :close-on-press-escape="false"
    >
      <div v-if="currentApproval" class="approval-body">
        <div class="approval-head">
          <div class="approval-tool">
            <span class="approval-tool-name">{{ toolLabel(currentApproval.tool_name) }}</span>
            <el-tag size="small" :type="approvalRiskType" effect="light">
              风险：{{ approvalRiskLabel }}
            </el-tag>
          </div>
          <p v-if="approvalPolicyLabel" class="approval-reason">{{ approvalPolicyLabel }}</p>
        </div>
        <ApprovalDetails
          class="approval-section"
          :tool-name="currentApproval.tool_name"
          :arguments="currentApproval.arguments"
        />
        <div class="approval-section">
          <span class="approval-label">备注（可选）</span>
          <el-input
            v-model="approvalComment"
            type="textarea"
            :rows="2"
            maxlength="500"
            show-word-limit
            placeholder="说明批准或拒绝的原因，会记录在审批记录中"
          />
        </div>
        <p v-if="pendingApprovals.length > 1" class="approval-queue">
          还有 {{ pendingApprovals.length - 1 }} 个待审批项
        </p>
      </div>
      <template #footer>
        <div class="approval-actions">
          <el-button :disabled="approvalSubmitting" @click="decideApproval(false)">拒绝</el-button>
          <el-button type="primary" :loading="approvalSubmitting" @click="decideApproval(true)">
            批准
          </el-button>
        </div>
      </template>
    </el-dialog>

    <el-dialog v-model="accountOpen" title="账户" width="min(420px, calc(100vw - 32px))">
      <div v-loading="accountQuotaLoading" class="account-dialog">
        <div class="account-profile">
          <el-avatar :size="48" :src="auth.avatar || undefined">
            {{ (auth.displayName || 'U').slice(0, 1) }}
          </el-avatar>
          <div class="account-profile-text">
            <strong>{{ auth.displayName }}</strong>
            <span class="muted">@{{ auth.user?.username }}</span>
          </div>
          <el-tag size="small" effect="light">{{ auth.roleLabel }}</el-tag>
        </div>
        <QuotaBar
          v-if="accountQuota"
          :used="accountQuota.usedBytes"
          :quota="accountQuota.quotaBytes"
        />
        <div class="account-meta">
          <span class="muted">用户 ID</span>
          <code>{{ auth.user?.id || '-' }}</code>
        </div>
        <el-button type="danger" plain @click="logout">退出登录</el-button>
      </div>
    </el-dialog>

    <AgentSelector
      v-model="agentsOpen"
      :agents="agentsStore.agents"
      :active-id="agentId"
      :loading="agentsStore.loading"
      :error="agentsStore.error"
      @select="chooseAgentById"
    />

    <FilePreviewDialog v-model="previewVisible" :file="previewFile" :owner-id="previewOwnerId" />
  </div>
</template>

<style scoped>
.chat-page {
  display: flex;
  width: 100%;
  height: 100%;
  min-width: 0;
  min-height: 0;
  overflow: hidden;
  background: var(--bg);
  color: var(--text);
}

.main-column {
  display: flex;
  flex: 1 1 auto;
  flex-direction: column;
  min-width: 0;
  min-height: 0;
  overflow: hidden;
}

.main-top {
  display: flex;
  flex: 0 0 auto;
  align-items: stretch;
  min-width: 0;
  background: var(--bg);
}

.main-header {
  flex: 1 1 auto;
  min-width: 0;
}

.mobile-menu {
  display: none;
  flex: 0 0 48px;
  place-items: center;
  width: 48px;
  height: 56px;
  padding: 0;
  border: 0;
  border-right: 1px solid var(--border);
  border-bottom: 1px solid var(--border);
  background: var(--bg);
  color: var(--muted);
  cursor: pointer;
}

.mobile-menu:hover {
  background: var(--surface);
  color: var(--text);
}

.content-row {
  position: relative;
  display: flex;
  flex: 1 1 auto;
  min-width: 0;
  min-height: 0;
  overflow: hidden;
}

.content-row.resizing {
  cursor: col-resize;
}

.chat-column {
  display: flex;
  flex: 1 1 auto;
  flex-direction: column;
  min-width: 0;
  min-height: 0;
  overflow: hidden;
  background: var(--bg);
}

.empty-wrap {
  display: flex;
  flex: 1 1 auto;
  flex-direction: column;
  justify-content: center;
  align-items: center;
  min-height: 0;
  padding: 24px;
  overflow-y: auto;
}

.empty-wrap > .empty-hero {
  flex: 0 0 auto;
  width: 100%;
  min-height: 0;
  padding: 0 0 16px;
}

.empty-composer {
  flex: 0 0 auto;
  width: 100%;
}

.empty-alert {
  flex: 0 0 auto;
  width: 100%;
  max-width: 800px;
  margin-bottom: 12px;
}

.chat-body {
  display: flex;
  flex: 1 1 auto;
  flex-direction: column;
  min-height: 0;
}

.chat-body > .messages {
  flex: 1 1 auto;
  min-height: 0;
}

.composer-dock {
  flex: 0 0 auto;
  padding: 8px 24px 18px;
  background: var(--bg);
}

.preview-column {
  position: relative;
  display: flex;
  flex: 0 0 auto;
  flex-direction: column;
  width: 340px;
  min-width: 280px;
  max-width: 560px;
  min-height: 0;
  overflow: hidden;
  border-left: 1px solid var(--border);
  background: var(--bg);
}

.preview-column > .artifact-panel {
  flex: 1 1 auto;
  min-height: 0;
}

.preview-resizer {
  position: absolute;
  top: 0;
  bottom: 0;
  left: -4px;
  z-index: 2;
  width: 8px;
  cursor: col-resize;
  touch-action: none;
}

.preview-resizer::after {
  position: absolute;
  top: 0;
  bottom: 0;
  left: 3px;
  width: 2px;
  background: transparent;
  content: '';
  transition: background-color 140ms ease;
}

.preview-resizer:hover::after,
.preview-resizer:focus-visible::after,
.content-row.resizing .preview-resizer::after {
  background: var(--accent);
}

.preview-resizer:focus-visible {
  outline: none;
}

.preview-head {
  display: flex;
  flex: 0 0 auto;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  min-height: 48px;
  padding: 0 12px;
  border-bottom: 1px solid var(--border);
  background: var(--bg);
}

.preview-tabs {
  display: flex;
  align-items: center;
  gap: 4px;
}

.preview-tab {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  height: 30px;
  padding: 0 10px;
  border: 1px solid transparent;
  border-radius: var(--radius-sm);
  background: transparent;
  color: var(--muted);
  font-family: inherit;
  font-size: 13px;
  font-weight: 500;
  cursor: pointer;
  transition:
    background-color 140ms ease,
    color 140ms ease,
    border-color 140ms ease;
}

.preview-tab:hover {
  background: var(--surface);
  color: var(--text);
}

.preview-tab.active {
  border-color: var(--border);
  background: var(--surface);
  color: var(--text);
}

.tab-count {
  display: inline-grid;
  place-items: center;
  min-width: 18px;
  height: 18px;
  padding: 0 5px;
  border-radius: 999px;
  background: var(--bg);
  color: var(--muted);
  font-size: 11px;
  line-height: 1;
}

.preview-head-actions {
  display: flex;
  flex: 0 0 auto;
  align-items: center;
  gap: 2px;
}

.preview-close {
  display: grid;
  flex: 0 0 auto;
  place-items: center;
  width: 30px;
  height: 30px;
  padding: 0;
  border: 1px solid transparent;
  border-radius: var(--radius-sm);
  background: transparent;
  color: var(--muted);
  cursor: pointer;
}

.preview-close:hover {
  background: var(--surface);
  color: var(--text);
}

.preview-body {
  display: flex;
  flex: 1 1 auto;
  flex-direction: column;
  min-height: 0;
  overflow: hidden;
}

.preview-body > .preview-browser {
  flex: 1 1 auto;
  min-height: 0;
}

.artifact-list {
  display: flex;
  flex-direction: column;
  gap: 12px;
  padding: 10px;
  overflow-y: auto;
}

.artifact-group {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.artifact-group-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 2px 4px;
  color: var(--muted);
  font-size: 11.5px;
  font-weight: 600;
  letter-spacing: 0.02em;
}

.artifact-group-count {
  color: var(--placeholder);
  font-weight: 500;
}

.artifact-row {
  display: flex;
  align-items: center;
  gap: 10px;
  width: 100%;
  padding: 9px 10px;
  border: 1px solid var(--border);
  border-radius: var(--radius-sm);
  background: var(--bg);
  color: var(--text);
  font-family: inherit;
  text-align: left;
  cursor: pointer;
  transition:
    background-color 140ms ease,
    border-color 140ms ease;
}

.artifact-row:hover {
  border-color: var(--accent);
  background: var(--surface);
}

.artifact-icon {
  display: grid;
  flex: 0 0 auto;
  place-items: center;
  width: 30px;
  height: 30px;
  border-radius: var(--radius-sm);
  background: var(--surface);
  color: var(--accent);
}

.artifact-text {
  display: flex;
  flex-direction: column;
  gap: 1px;
  min-width: 0;
}

.artifact-name {
  overflow: hidden;
  font-size: 13px;
  font-weight: 500;
  white-space: nowrap;
  text-overflow: ellipsis;
}

.artifact-meta {
  color: var(--muted);
  font-size: 11.5px;
}

.preview-empty {
  display: flex;
  flex: 1 1 auto;
  align-items: center;
  justify-content: center;
  padding: 32px 24px;
  color: var(--muted);
  font-size: 13px;
  line-height: 1.7;
  text-align: center;
}

.preview-backdrop {
  display: none;
}

.preview-drawer-enter-active,
.preview-drawer-leave-active {
  transition:
    opacity 160ms ease,
    transform 160ms ease;
}

.preview-drawer-enter-from,
.preview-drawer-leave-to {
  opacity: 0;
}

.account-dialog {
  display: flex;
  flex-direction: column;
  gap: 16px;
}

.account-profile {
  display: flex;
  align-items: center;
  gap: 12px;
}

.account-profile-text {
  display: flex;
  flex: 1 1 auto;
  flex-direction: column;
  gap: 2px;
  min-width: 0;
}

.account-profile-text strong {
  overflow: hidden;
  font-size: 15px;
  white-space: nowrap;
  text-overflow: ellipsis;
}

.account-profile-text .muted {
  overflow: hidden;
  font-size: 12px;
  white-space: nowrap;
  text-overflow: ellipsis;
}

.account-meta {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 10px 12px;
  border-radius: var(--radius-sm);
  background: var(--surface);
  font-size: 12px;
}

.account-meta code {
  overflow: hidden;
  color: var(--muted);
  font-family: var(--font-mono);
  font-size: 12px;
  white-space: nowrap;
  text-overflow: ellipsis;
}

.approval-reminder {
  position: fixed;
  bottom: 96px;
  left: 50%;
  z-index: 80;
  display: flex;
  align-items: center;
  gap: 12px;
  max-width: calc(100vw - 32px);
  padding: 10px 14px;
  border: 1px solid var(--border);
  border-radius: var(--radius-md);
  background: var(--bg);
  box-shadow: 0 12px 32px rgba(15, 23, 42, 0.18);
  color: var(--text);
  font-size: 13px;
  transform: translateX(-50%);
}

.approval-reminder span {
  overflow: hidden;
  white-space: nowrap;
  text-overflow: ellipsis;
}

.approval-body {
  display: flex;
  flex-direction: column;
  gap: 16px;
}

.approval-head {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.approval-tool {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}

.approval-tool-name {
  overflow: hidden;
  font-family: var(--font-mono);
  font-size: 14px;
  font-weight: 600;
  word-break: break-all;
}

.approval-reason {
  margin: 0;
  color: var(--muted);
  font-size: 12.5px;
  line-height: 1.6;
}

.approval-section {
  display: flex;
  flex-direction: column;
  gap: 6px;
  min-width: 0;
}

.approval-label {
  color: var(--muted);
  font-size: 12px;
  font-weight: 500;
}

.approval-queue {
  margin: 0;
  color: var(--muted);
  font-size: 12px;
}

.approval-actions {
  display: flex;
  justify-content: flex-end;
  gap: 8px;
}

.chat-page button:focus-visible {
  outline: 2px solid var(--accent);
  outline-offset: 2px;
}

@media (max-width: 1279px) {
  .preview-column {
    position: fixed;
    top: 0;
    right: 0;
    bottom: 0;
    z-index: 70;
    width: min(480px, 92vw) !important;
    min-width: 0;
    max-width: none;
    border-left: 1px solid var(--border);
    box-shadow: -12px 0 40px rgba(15, 23, 42, 0.16);
  }

  .preview-resizer {
    display: none;
  }

  .preview-backdrop {
    position: fixed;
    inset: 0;
    z-index: 65;
    display: block;
    background: rgba(16, 24, 40, 0.28);
  }

  .preview-drawer-enter-from,
  .preview-drawer-leave-to {
    opacity: 0;
    transform: translateX(18px);
  }
}

@media (max-width: 768px) {
  .mobile-menu {
    display: grid;
  }

  .preview-column {
    width: 100vw !important;
    border-left: 0;
    box-shadow: none;
  }

  .empty-wrap {
    padding: 12px;
  }

  .composer-dock {
    padding: 8px 12px 12px;
  }

  .approval-reminder {
    bottom: 84px;
    width: calc(100vw - 24px);
  }
}

@media (prefers-reduced-motion: reduce) {
  .preview-tab,
  .preview-close,
  .artifact-row,
  .preview-resizer::after,
  .preview-drawer-enter-active,
  .preview-drawer-leave-active {
    transition: none !important;
  }
}
</style>
