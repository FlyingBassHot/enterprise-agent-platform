<script setup lang="ts">
import { computed, nextTick, onMounted, reactive, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'
import { ArrowLeft, ArrowRight, Link, Promotion, Refresh, Upload } from '@element-plus/icons-vue'
import MessageBubble from '@/components/MessageBubble.vue'
import ArtifactCard from '@/components/artifacts/ArtifactCard.vue'
import ArtifactViewer from '@/components/artifacts/ArtifactViewer.vue'
import AgentThinkingPanel from '@/components/AgentThinkingPanel.vue'
import {
  appendReasoning,
  createReasoningState,
  finishReasoningSegment,
  resetReasoningState,
  stopReasoning,
  type ThinkingStep,
} from '@/components/thinking'
import ApprovalDialog from '@/components/ApprovalDialog.vue'
import KnowledgeCitations from '@/components/KnowledgeCitations.vue'
import MemoryReferences from '@/components/MemoryReferences.vue'
import WebCitations from '@/components/WebCitations.vue'
import CanvasPanel from '@/components/CanvasPanel.vue'
import WorkspaceRootSidebar from '@/components/WorkspaceRootSidebar.vue'
import WorkspaceFilePreview from '@/components/WorkspaceFilePreview.vue'
import WorkspaceFileTree from '@/components/WorkspaceFileTree.vue'
import StatusTag from '@/components/StatusTag.vue'
import { toolLabel } from '@/utils/approvalView'
import {
  approvalsApi,
  artifactsApi,
  executionsApi,
  modelsApi,
  workspaceApi,
} from '@/api/platform'
import { useExecutionStream, type ExecutionEventDto } from '@/composables/useExecutionStream'
import { useAuthStore } from '@/stores/auth'
import type {
  ApprovalInfo,
  ArtifactInfo,
  AvailableModel,
  ConversationInfo,
  ExecutionDetail,
  ExecutionInfo,
  FileRootAccess,
  FileRootEntry,
  WorkspaceAgentInfo,
} from '@/types/api'
import {
  mergeKnowledgeCitations,
  parseKnowledgeCitations,
  type KnowledgeCitation,
} from '@/components/knowledgeCitations'
import {
  mergeWebCitations,
  parseWebCitations,
  type WebCitation,
} from '@/components/webCitations'
import { formatBytes, formatDate } from '@/utils/format'

interface ChatMessage {
  id: string
  role: string
  content: string
  created_at?: string | null
  execution_id?: string | null
  streaming?: boolean
  pending?: boolean
  artifacts?: ArtifactInfo[]
}

interface MemoryReportItem {
  id: string
  scope?: string
  kind?: string
  content: string
  tokens?: number
}

interface MemoryReport {
  candidates: number
  accepted: number
  tokens: number
  max_tokens?: number
  tokens_by_scope?: Record<string, number>
  dropped?: Array<{ id?: string; reason?: string }>
  items?: MemoryReportItem[]
}

interface LiveApproval {
  id: string
  toolName: string
  toolCallId: string | null
  riskLevel: string
  arguments: Record<string, unknown>
  status: string
  comment: string | null
}

const ACTIVE_STATUSES = ['pending', 'running', 'waiting_approval']

/** Persisted event types that rebuild the live thinking/tool panel for history. */
const TRACE_EVENT_TYPES = new Set([
  'execution_started',
  'model_thinking_delta',
  'model_thinking_completed',
  'tool_call_started',
  'tool_call_completed',
  'context_budget_report',
  'llm_call_completed',
  'knowledge_retrieved',
  'web_citations_updated',
])

const route = useRoute()
const router = useRouter()
const auth = useAuthStore()

const agentId = computed(() => String(route.params.agentId || ''))

const agents = ref<WorkspaceAgentInfo[]>([])
const agentsLoading = ref(false)
const agentsError = ref('')
const availableModels = ref<AvailableModel[]>([])
const selectedModelId = ref('')

const conversations = ref<ConversationInfo[]>([])
const conversationsLoading = ref(false)
const conversationsError = ref('')

const fileRoots = ref<FileRootAccess[]>([])
const fileRootsLoading = ref(false)
const fileRootsError = ref('')

const activeRootId = ref<string | null>(null)
const pendingRootId = ref<string | null>(null)
const rightTab = ref<'files' | 'sessions'>('sessions')
const previewFile = ref<{
  rootId: string
  rootName: string
  entry: FileRootEntry
} | null>(null)
const conversationArtifacts = ref<ArtifactInfo[]>([])
const activeArtifact = ref<ArtifactInfo | null>(null)
const artifactPanelOpen = ref(false)
const artifactWidth = ref(560)
let resizing = false

const canvasOpen = ref(false)
const canUseCanvas = computed(() => auth.isAuthenticated)

const messages = ref<ChatMessage[]>([])
const messagesLoading = ref(false)
const selectedConversationId = ref('')

const draft = ref('')
const attachments = ref<ArtifactInfo[]>([])
const uploading = ref(false)
const sending = ref(false)
const fileInput = ref<HTMLInputElement | null>(null)

const execution = ref<ExecutionInfo | null>(null)
const executionDetail = ref<ExecutionDetail | null>(null)
const liveStatus = ref('')
const thinkingSteps = ref<ThinkingStep[]>([])
const thinkingHint = ref('')
const reasoning = reactive(createReasoningState())
const answering = ref(false)
const liveUsage = ref<Record<string, number>>({})
const liveApprovals = ref<LiveApproval[]>([])
const knowledgeCitations = ref<KnowledgeCitation[]>([])
const webCitations = ref<WebCitation[]>([])
const citationsOpen = ref(false)
const memoryReport = ref<MemoryReport | null>(null)
const approvalDialogVisible = ref(false)
const decisionLoading = ref(false)
const cancelLoading = ref(false)
const chatError = ref('')
const outputWarning = ref('')
const branching = ref(false)
const branchLoadingMessageId = ref('')
const editVisible = ref(false)
const editTargetId = ref('')
const editDraft = ref('')
const editInput = ref<{ focus: () => void } | null>(null)
const streamSeq = ref(0)
const assistantDraftId = ref('')
const chatScroll = ref<HTMLElement | null>(null)
let messagesToken = 0
let agentsToken = 0
let appliedSeq = 0

const {
  connected,
  error: streamError,
  start: startStream,
  stop: stopStream,
} = useExecutionStream({ onEvent: handleStreamEvent })

const workspaceStyle = computed(() =>
  artifactPanelOpen.value
    ? { gridTemplateColumns: `280px minmax(0, 1fr) ${artifactWidth.value}px` }
    : undefined,
)

const readyArtifacts = computed(() =>
  conversationArtifacts.value.filter((item) => item.status === 'ready'),
)

const selectedAgent = computed(
  () => agents.value.find((item) => item.id === agentId.value) || null,
)

const agentUnavailable = computed(() => !agentsLoading.value && !selectedAgent.value)

const activeRoot = computed(
  () => fileRoots.value.find((item) => item.id === activeRootId.value) || null,
)

const activeRootName = computed(
  () => activeRoot.value?.name || (activeRootId.value ? '其他会话' : '默认工作区'),
)

const rootUnavailable = computed(
  () => activeRootId.value !== null && !activeRoot.value && !selectedConversationId.value,
)

const currentRootId = computed(() => pendingRootId.value ?? activeRootId.value)

const recentSessions = computed(() =>
  [...conversations.value]
    .sort((a, b) => Date.parse(b.updated_at) - Date.parse(a.updated_at))
    .slice(0, 8),
)

const pendingApprovals = computed(() =>
  liveApprovals.value.filter((item) => item.status === 'pending'),
)

const selectedConversation = computed(
  () => conversations.value.find((item) => item.id === selectedConversationId.value) || null,
)

const conversationAgentMismatch = computed(() => {
  const conversation = selectedConversation.value
  if (!conversation) return false
  return conversation.agent_id !== agentId.value
})

const status = computed(
  () => liveStatus.value || executionDetail.value?.status || execution.value?.status || '',
)

const isActive = computed(() => Boolean(execution.value) && ACTIVE_STATUSES.includes(status.value))
const hasThinking = computed(
  () =>
    thinkingSteps.value.length > 0 ||
    reasoning.text.length > 0 ||
    isActive.value ||
    Object.keys(liveUsage.value).length > 0,
)

/** Attach the thinking panel directly above the run's answer, DeepSeek-style. */
const thinkingAnchorId = computed(() => {
  if (!hasThinking.value) return ''
  const last = messages.value[messages.value.length - 1]
  return last && last.role === 'assistant' ? last.id : ''
})

const canDecide = computed(() => {
  if (!auth.has('approvals:write')) return false
  if (auth.has('approvals:read_all') || auth.has('approvals:override')) return true
  return Boolean(execution.value && execution.value.user_id !== auth.user?.id)
})

const canCancel = computed(() => auth.has('executions:write') && isActive.value)

const dialogApproval = computed(() => {
  const approval = liveApprovals.value.find((item) => item.status === 'pending')
  if (!approval) return null
  return {
    approval_id: approval.id,
    tool_name: approval.toolName,
    tool_call_id: approval.toolCallId,
    risk_level: approval.riskLevel,
    arguments: approval.arguments,
  }
})

const canSend = computed(
  () =>
    Boolean(selectedAgent.value) &&
    !rootUnavailable.value &&
    !sending.value &&
    !isActive.value &&
    !uploading.value &&
    !conversationAgentMismatch.value &&
    draft.value.trim().length > 0,
)

const composerDisabled = computed(
  () =>
    !selectedAgent.value ||
    rootUnavailable.value ||
    isActive.value ||
    sending.value ||
    branching.value,
)

const messageActionsDisabled = computed(
  () =>
    !selectedConversation.value ||
    messagesLoading.value ||
    isActive.value ||
    sending.value ||
    branching.value,
)

function describeError(value: unknown): string {
  if (typeof value === 'object' && value !== null && 'response' in value) {
    const response = (
      value as {
        response?: {
          status?: number
          data?: { message?: string; detail?: string; error?: string }
        }
      }
    ).response
    const message =
      response?.data?.message || response?.data?.detail || response?.data?.error
    if (typeof message === 'string' && message) return message
    if (response?.status === 502) {
      return '后端服务不可用（HTTP 502）：后端可能正在重启，或反向代理无法连接上游。请稍后重试；持续失败请查看 backend 容器日志。'
    }
    if (response?.status === 504) {
      return '后端响应超时（HTTP 504）：请求已到达网关但上游未及时返回，请稍后重试。'
    }
    if (response?.status === 413) return '请求或文件超过平台大小限制（HTTP 413）。'
    if (response?.status === 409) return '当前状态不允许该操作（HTTP 409），请刷新会话后重试。'
  }
  return value instanceof Error && /[\u4e00-\u9fff]/.test(value.message) ? value.message : '请求失败'
}

function errorStatus(value: unknown): number | null {
  if (typeof value === 'object' && value !== null && 'response' in value) {
    const status = (value as { response?: { status?: number } }).response?.status
    return typeof status === 'number' ? status : null
  }
  return null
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

function availableModelLabel(model: AvailableModel): string {
  const provider = model.provider_name || model.provider_type
  return `${provider} · ${model.model_name}`
}

const MODEL_SELECTION_KEY = 'workspace_model_id'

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
  if (selectedModelId.value && available.has(selectedModelId.value)) return
  // The stored choice wins over the Agent default, so switching Agents or
  // reloading never silently falls back to another model.
  selectedModelId.value = ''
  const stored = readStoredModel()
  if (stored && available.has(stored)) selectedModelId.value = stored
}

watch(selectedModelId, (id) => rememberModel(id))

async function loadAvailableModels() {
  try {
    availableModels.value = await modelsApi.available()
  } catch {
    // The selector is optional; an Agent-specific model remains the default.
    availableModels.value = []
  }
  restoreModelSelection(availableModels.value)
}

async function loadAgents() {
  const token = ++agentsToken
  agentsLoading.value = true
  agentsError.value = ''
  try {
    const list = await workspaceApi.agents()
    if (token !== agentsToken) return
    agents.value = list.filter((item) => item.status === 'published')
  } catch (err) {
    if (token !== agentsToken) return
    agentsError.value = describeError(err)
    const status = errorStatus(err)
    if (status === 401 || status === 403) agents.value = []
  } finally {
    if (token === agentsToken) agentsLoading.value = false
  }
}

async function loadConversations() {
  const currentAgentId = agentId.value
  if (!currentAgentId) {
    conversations.value = []
    return
  }
  conversationsLoading.value = true
  conversationsError.value = ''
  try {
    const list = await workspaceApi.conversations(currentAgentId, { limit: 100 })
    if (currentAgentId !== agentId.value) return
    conversations.value = list.filter((item) => item.agent_id === currentAgentId)
  } catch (err) {
    if (currentAgentId === agentId.value) {
      conversations.value = []
      conversationsError.value = describeError(err)
    }
  } finally {
    if (currentAgentId === agentId.value) conversationsLoading.value = false
  }
}

async function loadFileRoots() {
  const currentAgentId = agentId.value
  if (!currentAgentId) {
    fileRoots.value = []
    return
  }
  fileRootsLoading.value = true
  fileRootsError.value = ''
  try {
    const list = await workspaceApi.fileRoots(currentAgentId)
    if (currentAgentId === agentId.value) fileRoots.value = list
  } catch (err) {
    if (currentAgentId === agentId.value) {
      fileRoots.value = []
      fileRootsError.value = describeError(err)
    }
  } finally {
    if (currentAgentId === agentId.value) fileRootsLoading.value = false
  }
}

async function loadWorkspaceSide() {
  await loadFileRoots()
}

async function loadMessages(conversationId: string) {
  const token = ++messagesToken
  const currentAgentId = agentId.value
  messagesLoading.value = true
  chatError.value = ''
  try {
    const list = await workspaceApi.messages(currentAgentId, conversationId)
    let artifactList: ArtifactInfo[] = []
    try {
      artifactList = await artifactsApi.conversation(conversationId)
    } catch {
      // The conversation is still readable if the artifact index is unavailable.
    }
    if (
      token !== messagesToken ||
      selectedConversationId.value !== conversationId ||
      currentAgentId !== agentId.value
    ) {
      return
    }
    const mapped: ChatMessage[] = list.map((item) => ({
      id: item.id,
      role: item.role,
      content: item.content,
      created_at: item.created_at,
      execution_id: item.execution_id,
      artifacts: [],
    }))
    attachArtifacts(mapped, artifactList)
    conversationArtifacts.value = artifactList
    messages.value = mapped
    if (activeArtifact.value) {
      const refreshed = artifactList.find((item) => item.id === activeArtifact.value?.id)
      if (refreshed) activeArtifact.value = refreshed
    }
  } catch (err) {
    if (token === messagesToken) chatError.value = describeError(err)
  } finally {
    if (token === messagesToken) messagesLoading.value = false
  }
}

function attachArtifacts(target: ChatMessage[], artifactList: ArtifactInfo[]) {
  const byMessage = new Map<string, ArtifactInfo[]>()
  const byExecution = new Map<string, ArtifactInfo[]>()
  for (const artifact of artifactList) {
    if (artifact.message_id) {
      const bucket = byMessage.get(artifact.message_id) || []
      bucket.push(artifact)
      byMessage.set(artifact.message_id, bucket)
    } else if (artifact.execution_id) {
      const bucket = byExecution.get(artifact.execution_id) || []
      bucket.push(artifact)
      byExecution.set(artifact.execution_id, bucket)
    }
  }
  for (const message of target) {
    if (message.role !== 'assistant') continue
    const attached = [
      ...(byMessage.get(message.id) || []),
      ...(byExecution.get(message.execution_id || '') || []),
    ]
    if (attached.length) message.artifacts = attached
  }
}

function upsertConversationArtifact(artifact: ArtifactInfo) {
  const index = conversationArtifacts.value.findIndex((item) => item.id === artifact.id)
  if (index >= 0) conversationArtifacts.value.splice(index, 1, artifact)
  else conversationArtifacts.value.push(artifact)
  if (activeArtifact.value?.id === artifact.id) activeArtifact.value = artifact
}

function findArtifact(artifactId: string): ArtifactInfo | null {
  const listed = conversationArtifacts.value.find((item) => item.id === artifactId)
  if (listed) return listed
  for (const message of messages.value) {
    const found = message.artifacts?.find((item) => item.id === artifactId)
    if (found) return found
  }
  return activeArtifact.value?.id === artifactId ? activeArtifact.value : null
}

function lastAssistantMessage(): ChatMessage | null {
  for (let index = messages.value.length - 1; index >= 0; index -= 1) {
    const message = messages.value[index]
    if (message?.role === 'assistant') return message
  }
  return null
}

/**
 * Artifact events are emitted from inside the tool call, i.e. after
 * `message_completed`, so an assistant draft is not necessarily open. Reuse the
 * bubble that already shows the card, then the streaming draft, then the last
 * assistant turn; never fabricate a placeholder bubble that idles at "生成中".
 */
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
    messages.value.find((item) => item.id === assistantDraftId.value) ||
    lastAssistantMessage()
  if (target) {
    target.artifacts = target.artifacts || []
    target.artifacts.push(artifact)
    return
  }
  messages.value.push({
    id: `local-artifact-${artifact.id}`,
    role: 'assistant',
    content: '',
    created_at: new Date().toISOString(),
    artifacts: [artifact],
  })
}

function openArtifact(artifact: ArtifactInfo) {
  if (artifact.status !== 'ready') return
  activeArtifact.value = artifact
  artifactPanelOpen.value = true
}

function closeArtifact() {
  artifactPanelOpen.value = false
  activeArtifact.value = null
}

function openFirstArtifact() {
  const first = readyArtifacts.value[0]
  if (first) openArtifact(first)
}

function selectArtifactById(id: string) {
  const artifact = conversationArtifacts.value.find((item) => item.id === id)
  if (artifact) openArtifact(artifact)
}

function startResize(event: PointerEvent) {
  resizing = true
  const target = event.currentTarget as HTMLElement | null
  target?.setPointerCapture?.(event.pointerId)
  event.preventDefault()
}

function onResize(event: PointerEvent) {
  if (!resizing) return
  const width = window.innerWidth - event.clientX
  artifactWidth.value = Math.min(900, Math.max(360, Math.round(width)))
}

function stopResize() {
  resizing = false
}

async function replayExecutionTrace(executionId: string, conversationId: string) {
  try {
    const events = await executionsApi.events(executionId, 0, 2000)
    if (
      execution.value?.id !== executionId ||
      selectedConversationId.value !== conversationId
    ) {
      return
    }
    for (const event of events) {
      if (!TRACE_EVENT_TYPES.has(event.type)) continue
      handleStreamEvent(event)
    }
    const status = execution.value?.status
    if (status === 'completed') {
      markThinkingSteps('success')
      finishReasoningSegment(reasoning)
      reasoning.stopped = false
    } else {
      markThinkingSteps('failed')
      stopReasoning(reasoning)
    }
    answering.value = false
    thinkingHint.value = ''
    if (status) liveStatus.value = status
  } catch {
    // Messages stay readable when the trace endpoint is unavailable.
  }
}

async function restoreConversationExecution(conversationId: string) {
  if (!conversationId) return
  const currentAgentId = agentId.value
  try {
    const list = await workspaceApi.executions(currentAgentId, { limit: 100 })
    if (
      currentAgentId !== agentId.value ||
      selectedConversationId.value !== conversationId
    ) {
      return
    }
    const latest = list.find((item) => item.conversation_id === conversationId)
    if (!latest) return
    if (latest.error) chatError.value = latest.error
    if (ACTIVE_STATUSES.includes(latest.status)) {
      execution.value = latest
      liveStatus.value = latest.status
      // The browser may have left this conversation while it was still running.
      // Reconnect from seq 0 and rebuild the draft/tool cards from persisted events.
      resetLiveState()
      startStream(latest.id, 0)
      return
    }
    // A finished run keeps its trace: replay the persisted thinking/tool events
    // so reopening the conversation does not lose the panel.
    resetLiveState()
    execution.value = latest
    liveStatus.value = latest.status
    await replayExecutionTrace(latest.id, conversationId)
  } catch {
    // A failed execution lookup must not prevent reading the conversation.
  }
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

function resetLiveState() {
  appliedSeq = 0
  thinkingSteps.value = []
  thinkingHint.value = ''
  resetReasoningState(reasoning)
  answering.value = false
  liveUsage.value = {}
  liveApprovals.value = []
  knowledgeCitations.value = []
  webCitations.value = []
  citationsOpen.value = false
  memoryReport.value = null
  approvalDialogVisible.value = false
  assistantDraftId.value = ''
  streamSeq.value = 0
}

function navigateSession(conversationId?: string) {
  const base = `/workspaces/${agentId.value}`
  const target = conversationId ? `${base}/chat/${conversationId}` : base
  const current = String(route.params.sessionId || '')
  if (current === (conversationId || '')) return
  void router.push(target)
}

function clearChatState() {
  stopStream()
  selectedConversationId.value = ''
  messagesToken += 1
  messagesLoading.value = false
  messages.value = []
  conversationArtifacts.value = []
  closeArtifact()
  draft.value = ''
  attachments.value = []
  execution.value = null
  executionDetail.value = null
  liveStatus.value = ''
  chatError.value = ''
  outputWarning.value = ''
  resetLiveState()
}

const LAST_SESSION_PREFIX = 'workspace_last_session'

function lastSessionKey(): string {
  return `${LAST_SESSION_PREFIX}:${auth.user?.id || 'anon'}:${agentId.value}`
}

function rememberSession(conversationId: string) {
  if (!conversationId || !agentId.value) return
  try {
    localStorage.setItem(lastSessionKey(), conversationId)
  } catch {
    // Storage may be unavailable; restoring the last session is best-effort.
  }
}

function forgetSession() {
  try {
    localStorage.removeItem(lastSessionKey())
  } catch {
    // Ignore storage failures.
  }
}

async function restoreLastSession() {
  if (sending.value) return
  if (route.params.sessionId || selectedConversationId.value) return
  let stored = ''
  try {
    stored = localStorage.getItem(lastSessionKey()) || ''
  } catch {
    return
  }
  if (!stored) return
  const requestedAgentId = agentId.value
  const known = conversations.value.find(
    (item) => item.id === stored && item.agent_id === requestedAgentId,
  )
  if (known) {
    await selectConversation(known)
    return
  }
  try {
    const conversation = await workspaceApi.conversation(requestedAgentId, stored)
    if (requestedAgentId !== agentId.value || route.params.sessionId) return
    if (conversation.agent_id !== requestedAgentId) {
      forgetSession()
      return
    }
    conversations.value = [
      conversation,
      ...conversations.value.filter((item) => item.id !== conversation.id),
    ]
    await selectConversation(conversation)
  } catch (err) {
    // Only a confirmed missing session clears the preference; network
    // failures keep it for the next visit.
    if (errorStatus(err) === 404 && requestedAgentId === agentId.value) {
      forgetSession()
    }
  }
}

async function selectConversation(conversation: ConversationInfo, syncRoute = true) {
  if (conversation.agent_id !== agentId.value) {
    ElMessage.warning('该对话不属于当前 Agent，已忽略')
    return
  }
  if (sending.value) {
    ElMessage.warning('正在提交消息，请稍后切换会话')
    return
  }
  selectedConversationId.value = conversation.id
  activeRootId.value = conversation.root_id
  pendingRootId.value = null
  rightTab.value =
    conversation.root_id && hasFileRoot(conversation.root_id) ? 'files' : 'sessions'
  previewFile.value = null
  closeArtifact()
  conversationArtifacts.value = []
  rememberSession(conversation.id)
  messagesToken += 1
  draft.value = ''
  attachments.value = []
  execution.value = null
  executionDetail.value = null
  liveStatus.value = ''
  resetLiveState()
  chatError.value = ''
  stopStream()
  if (syncRoute) navigateSession(conversation.id)
  await loadMessages(conversation.id)
  await restoreConversationExecution(conversation.id)
}

function hasFileRoot(rootId: string | null): boolean {
  return Boolean(rootId && fileRoots.value.some((root) => root.id === rootId))
}

function newChat(rootId: string | null = null) {
  if (sending.value) {
    ElMessage.warning('正在提交消息，请稍后新建会话')
    return
  }
  activeRootId.value = rootId
  pendingRootId.value = rootId
  rightTab.value = hasFileRoot(rootId) ? 'files' : 'sessions'
  previewFile.value = null
  closeArtifact()
  conversationArtifacts.value = []
  forgetSession()
  clearChatState()
  navigateSession()
}

function selectRoot(rootId: string | null) {
  if (sending.value) return
  activeRootId.value = rootId
  pendingRootId.value = rootId
  rightTab.value = hasFileRoot(rootId) ? 'files' : 'sessions'
  previewFile.value = null
  if (selectedConversationId.value) {
    clearChatState()
    navigateSession()
  }
}

function selectFile(payload: {
  rootId: string
  rootName: string
  entry: FileRootEntry
}) {
  previewFile.value = payload
  canvasOpen.value = false
}

function selectTreeFile(entry: FileRootEntry) {
  if (!activeRoot.value) return
  selectFile({
    rootId: activeRoot.value.id,
    rootName: activeRoot.value.name,
    entry,
  })
}

function rootLabel(rootId: string | null): string {
  if (!rootId) return '默认工作区'
  return fileRoots.value.find((root) => root.id === rootId)?.name || '其他会话'
}

async function refreshWorkspace() {
  await Promise.all([loadConversations(), loadFileRoots()])
}

async function applyRouteSession() {
  if (sending.value) return
  const sessionId = String(route.params.sessionId || '')
  if (!sessionId) {
    if (selectedConversationId.value) clearChatState()
    return
  }
  if (sessionId === selectedConversationId.value) return
  if (!agentId.value || !selectedAgent.value) return

  const requestedAgentId = agentId.value
  const known = conversations.value.find(
    (item) => item.id === sessionId && item.agent_id === requestedAgentId,
  )
  if (known) {
    await selectConversation(known, false)
    return
  }

  try {
    const conversation = await workspaceApi.conversation(requestedAgentId, sessionId)
    if (
      requestedAgentId !== agentId.value ||
      String(route.params.sessionId || '') !== sessionId
    ) {
      return
    }
    if (conversation.agent_id !== requestedAgentId) {
      throw new Error('该会话不属于当前 Agent')
    }
    conversations.value = [
      conversation,
      ...conversations.value.filter((item) => item.id !== conversation.id),
    ]
    await selectConversation(conversation, false)
  } catch (err) {
    if (
      requestedAgentId !== agentId.value ||
      String(route.params.sessionId || '') !== sessionId
    ) {
      return
    }
    clearChatState()
    chatError.value = describeError(err)
    void router.replace(`/workspaces/${requestedAgentId}`)
  }
}

function seedApprovals(approvals: ApprovalInfo[]) {
  liveApprovals.value = approvals.map((item) => ({
    id: item.id,
    toolName: item.tool_name,
    toolCallId: item.tool_call_id,
    riskLevel: 'medium',
    arguments: item.arguments,
    status: item.status,
    comment: item.comment,
  }))
}

async function finalizeExecution(nextStatus: string) {
  const targetId = execution.value?.id
  if (!targetId) return
  liveStatus.value = nextStatus
  try {
    const detail = await executionsApi.get(targetId)
    if (execution.value?.id !== targetId) return
    executionDetail.value = detail
    execution.value = detail
    liveStatus.value = detail.status
    seedApprovals(detail.approvals)
    knowledgeCitations.value = mergeKnowledgeCitations(
      knowledgeCitations.value,
      parseKnowledgeCitations(detail.output_payload?.knowledge_citations),
    )
    const payloadRecord =
      detail.output_payload && typeof detail.output_payload === 'object'
        ? (detail.output_payload as Record<string, unknown>)
        : null
    const contextReport =
      payloadRecord?.context_budget_report &&
      typeof payloadRecord.context_budget_report === 'object'
        ? (payloadRecord.context_budget_report as Record<string, unknown>)
        : null
    const memory = parseMemoryReport(payloadRecord?.memory_report ?? contextReport?.memory)
    if (memory) memoryReport.value = memory
    webCitations.value = mergeWebCitations(
      webCitations.value,
      parseWebCitations(detail.output_payload?.web_citations),
    )
    approvalDialogVisible.value = false
  } catch (err) {
    if (execution.value?.id === targetId) chatError.value = describeError(err)
  }
  await loadConversations()
  if (execution.value?.id !== targetId) return
  const conversationId =
    executionDetail.value?.conversation_id ||
    execution.value?.conversation_id ||
    selectedConversationId.value
  if (conversationId) {
    selectedConversationId.value = conversationId
    await loadMessages(conversationId)
  }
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
  }
  assistantDraftId.value = message.id
  messages.value.push(message)
  return message
}

function finalizeAssistant(payload: Record<string, unknown>) {
  const content = String(payload.content ?? '')
  const toolCalls = Array.isArray(payload.tool_calls) ? payload.tool_calls : []
  const index = messages.value.findIndex((item) => item.id === assistantDraftId.value)
  if (index >= 0) {
    const message = messages.value[index]
    if (!content && toolCalls.length > 0 && !message.artifacts?.length) {
      messages.value.splice(index, 1)
    } else {
      message.content = content || message.content
      message.streaming = false
    }
    assistantDraftId.value = ''
    return
  }
  if (content) {
    messages.value.push({
      id: `local-assistant-${Date.now()}`,
      role: 'assistant',
      content,
      created_at: new Date().toISOString(),
    })
  }
}

function stopDraftStreaming() {
  const message = messages.value.find((item) => item.id === assistantDraftId.value)
  if (message) message.streaming = false
  assistantDraftId.value = ''
}

function markThinkingSteps(status: 'success' | 'failed') {
  for (const step of thinkingSteps.value) {
    if (step.status === 'running') step.status = status
    if (step.kind === 'thinking') {
      step.title = status === 'success' ? '已完成思考' : '思考中断'
    }
  }
}

function upsertTool(payload: Record<string, unknown>, completed: boolean) {
  const key = String(
    payload.tool_call_id || `${payload.tool_name || 'tool'}-${streamSeq.value}`,
  )
  const stepId = `tool:${key}`
  const existing = thinkingSteps.value.find((item) => item.id === stepId)
  const stepData: ThinkingStep = {
    id: stepId,
    kind: 'tool',
    title: String(payload.tool_name || existing?.title || '工具'),
    status: completed
      ? String(payload.status || (payload.ok ? 'success' : 'failed'))
      : 'running',
    durationMs:
      completed && typeof payload.duration_ms === 'number' ? payload.duration_ms : null,
    arguments:
      payload.arguments && typeof payload.arguments === 'object'
        ? (payload.arguments as Record<string, unknown>)
        : existing?.arguments || null,
    error: completed && payload.error ? String(payload.error) : null,
    output: completed ? payload.output : existing?.output,
  }
  if (existing) Object.assign(existing, stepData)
  else thinkingSteps.value.push(stepData)
}

function addApproval(payload: Record<string, unknown>) {
  const id = String(payload.approval_id || '')
  if (!id || liveApprovals.value.some((item) => item.id === id)) return
  liveApprovals.value.push({
    id,
    toolName: String(payload.tool_name || '工具'),
    toolCallId: payload.tool_call_id ? String(payload.tool_call_id) : null,
    riskLevel: String(payload.risk_level || 'medium'),
    arguments:
      payload.arguments && typeof payload.arguments === 'object'
        ? (payload.arguments as Record<string, unknown>)
        : {},
    status: 'pending',
    comment: null,
  })
  approvalDialogVisible.value = canDecide.value
}

function resolveApproval(payload: Record<string, unknown>) {
  const id = String(payload.approval_id || '')
  const approval = liveApprovals.value.find((item) => item.id === id)
  if (approval) {
    approval.status = payload.approved ? 'approved' : 'rejected'
    approval.comment = payload.comment ? String(payload.comment) : null
  }
  if (dialogApproval.value?.approval_id === id) approvalDialogVisible.value = false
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

/**
 * `artifact_created` / `artifact_failed` events carry only a subset of the
 * metadata (`artifact_failed` has no filename or size), so event payloads are
 * merged over the record already known for that id instead of replacing it.
 */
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

function applyArtifactEvent(payload: Record<string, unknown>): ArtifactInfo | null {
  const id = String(payload.id || payload.artifact_id || '')
  if (!id) return null
  const artifact = artifactFromEvent(payload, findArtifact(id))
  if (!artifact) return null
  upsertConversationArtifact(artifact)
  attachArtifactToMessage(artifact)
  return artifact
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
      const message = ensureDraft()
      message.content += delta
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
    case 'model_output_truncated': {
      const hint = String(payload.hint || '')
      const maxTokens = payload.max_tokens ? `（max_tokens=${payload.max_tokens}）` : ''
      outputWarning.value = hint
        ? `${hint}${maxTokens}`
        : `模型输出达到上限${maxTokens}，工具参数或正文可能被截断。请在模型管理中提高 max_tokens 或缩小内容后重试。`
      break
    }
    case 'model_empty_response':
      liveStatus.value = 'running'
      if (!payload.retry) {
        chatError.value = String(
          payload.message || '模型未返回有效回答；本轮未完成，可直接发送下一条消息继续。',
        )
      }
      break
    case 'tool_call_started':
      liveStatus.value = 'running'
      thinkingHint.value = `正在调用工具 ${String(payload.tool_name || '')}…`
      upsertTool(payload, false)
      break
    case 'tool_call_completed':
      thinkingHint.value = '正在整理工具结果…'
      upsertTool(payload, true)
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
      addApproval(payload)
      break
    case 'approval_resolved':
      liveStatus.value = 'running'
      resolveApproval(payload)
      break
    case 'context_budget_report': {
      const record = payload as Record<string, unknown>
      const nested =
        record.report && typeof record.report === 'object'
          ? (record.report as Record<string, unknown>)
          : null
      const memory = parseMemoryReport(payload.memory ?? nested?.memory)
      if (memory) memoryReport.value = memory
      break
    }
    case 'knowledge_retrieved': {
      const incoming = parseKnowledgeCitations(payload.citations)
      if (incoming.length) {
        knowledgeCitations.value = mergeKnowledgeCitations(
          knowledgeCitations.value,
          incoming,
        )
      }
      break
    }
    case 'web_citations_updated': {
      const incoming = parseWebCitations(payload.citations ?? payload)
      if (incoming.length) {
        webCitations.value = mergeWebCitations(webCitations.value, incoming)
      }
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
      if (output && !messages.value.some((item) => item.role === 'assistant')) {
        messages.value.push({
          id: `local-assistant-${Date.now()}`,
          role: 'assistant',
          content: output,
          created_at: new Date().toISOString(),
        })
      }
      if (execution.value) {
        execution.value = {
          ...execution.value,
          status: 'completed',
          token_usage: usageFrom(payload.usage),
        }
      }
      void finalizeExecution('completed')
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
      if (output && !messages.value.some((item) => item.role === 'assistant')) {
        messages.value.push({
          id: `local-assistant-${Date.now()}`,
          role: 'assistant',
          content: output,
          created_at: new Date().toISOString(),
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
        else if (stopReason === 'phase_token_budget')
          chatError.value = '当前阶段 token 预算已用完；请提高预算或拆分任务后重试。'
        else if (stopReason)
          chatError.value = `本轮未完成（${stopReason}），可继续发送下一条消息。`
        else chatError.value = '本轮未完成，可继续发送下一条消息。'
      }
      if (execution.value) {
        execution.value = {
          ...execution.value,
          status: 'incomplete',
          token_usage: usageFrom(payload.usage),
        }
      }
      liveStatus.value = 'incomplete'
      void finalizeExecution('incomplete')
      break
    }
    case 'execution_failed': {
      stopDraftStreaming()
      thinkingHint.value = ''
      stopReasoning(reasoning)
      markThinkingSteps('failed')
      chatError.value = String(payload.error || '执行失败')
      liveStatus.value = 'failed'
      void finalizeExecution('failed')
      break
    }
    case 'execution_cancelled':
      stopDraftStreaming()
      thinkingHint.value = ''
      stopReasoning(reasoning)
      markThinkingSteps('failed')
      liveStatus.value = 'cancelled'
      void finalizeExecution('cancelled')
      break
  }
}

function reconnectStream() {
  if (!execution.value) return
  stopStream()
  startStream(execution.value.id, streamSeq.value)
}

async function send() {
  if (!canSend.value || !selectedAgent.value) return
  const requestAgentId = agentId.value
  const requestConversationId = selectedConversationId.value
  const requestRootId = requestConversationId
    ? fileRoots.value.some((root) => root.id === activeRootId.value)
      ? activeRootId.value
      : null
    : currentRootId.value
  chatError.value = ''
  const text = draft.value.trim()
  const uploaded = [...attachments.value]
  const artifactIds = uploaded.map((item) => item.id)
  const optimistic: ChatMessage = {
    id: `local-user-${Date.now()}`,
    role: 'user',
    content: text,
    created_at: new Date().toISOString(),
  }
  messagesToken += 1
  messagesLoading.value = false
  messages.value.push(optimistic)
  draft.value = ''
  attachments.value = []
  sending.value = true
  execution.value = null
  executionDetail.value = null
  liveStatus.value = ''
  resetLiveState()
  try {
    const created = await executionsApi.create({
      agent_id: requestAgentId,
      root_id: requestRootId || null,
      input: text,
      conversation_id: requestConversationId || null,
      model_config_id: selectedModelId.value || null,
      artifact_ids: artifactIds,
    })
    if (requestAgentId !== agentId.value) return
    execution.value = created
    executionDetail.value = null
    liveStatus.value = created.status
    pendingRootId.value = null
    if (created.conversation_id) {
      selectedConversationId.value = created.conversation_id
      activeRootId.value = requestRootId
      rememberSession(created.conversation_id)
      if (String(route.params.sessionId || '') !== created.conversation_id) {
        void router.replace(`/workspaces/${requestAgentId}/chat/${created.conversation_id}`)
      }
    }
    stopStream()
    startStream(created.id, 0)
    void loadConversations()
  } catch (err) {
    if (requestAgentId === agentId.value) {
      messages.value = messages.value.filter((item) => item.id !== optimistic.id)
      draft.value = text
      attachments.value = uploaded
      chatError.value = describeError(err)
    }
  } finally {
    sending.value = false
  }
}

function isLocalMessage(message: ChatMessage): boolean {
  return (
    message.id.startsWith('local-') ||
    Boolean(message.streaming) ||
    Boolean(message.pending)
  )
}

function messageIndex(message: ChatMessage): number {
  return messages.value.findIndex((item) => item.id === message.id)
}

function precedingUserMessage(message: ChatMessage): ChatMessage | null {
  const index = messageIndex(message)
  for (let cursor = index - 1; cursor >= 0; cursor -= 1) {
    const candidate = messages.value[cursor]
    if (candidate.role === 'user' && !isLocalMessage(candidate)) return candidate
  }
  return null
}

function canBranchMessage(message: ChatMessage): boolean {
  if (!selectedConversationId.value || !selectedConversation.value) return false
  if (isLocalMessage(message)) return false
  if (message.role === 'user') return true
  if (message.role === 'assistant') return precedingUserMessage(message) !== null
  return false
}

function branchTitle(suffix: string): string {
  const source = selectedConversation.value?.title?.trim() || '会话'
  return `${source} · ${suffix}`.slice(0, 255)
}

async function branchAndSend(
  requestAgentId: string,
  sourceConversationId: string,
  branchPointId: string | null,
  text: string,
  title: string,
): Promise<boolean> {
  const content = text.trim()
  if (!requestAgentId || !sourceConversationId || !content) return false
  if (isActive.value || sending.value) return false
  branching.value = true
  chatError.value = ''
  try {
    const sourceRootId =
      selectedConversation.value?.id === sourceConversationId
        ? selectedConversation.value.root_id
        : null
    const branchMessageId =
      branchPointId && !branchPointId.startsWith('local-') ? branchPointId : null
    // A null branch point means the target is the first message: start a fresh
    // conversation instead of copying the source history.
    const conversation = branchMessageId
      ? await workspaceApi.branchConversation(requestAgentId, sourceConversationId, {
          message_id: branchMessageId,
          title,
        })
      : await workspaceApi.createConversation(requestAgentId, {
          title,
          root_id: sourceRootId,
        })
    if (requestAgentId !== agentId.value) return false
    // Abort if the user switched conversations while the branch was created.
    if (selectedConversationId.value !== sourceConversationId) return false
    conversations.value = [
      conversation,
      ...conversations.value.filter((item) => item.id !== conversation.id),
    ]
    await selectConversation(conversation, true)
    if (
      requestAgentId !== agentId.value ||
      selectedConversationId.value !== conversation.id
    ) {
      return false
    }
    void loadConversations()
    draft.value = content
    await send()
    return true
  } catch (err) {
    if (requestAgentId === agentId.value) chatError.value = describeError(err)
    return false
  } finally {
    branching.value = false
  }
}

function openEditDialog(message: ChatMessage) {
  if (
    messageActionsDisabled.value ||
    !canBranchMessage(message) ||
    message.role !== 'user'
  ) {
    return
  }
  editTargetId.value = message.id
  editDraft.value = message.content
  editVisible.value = true
  void nextTick(() => editInput.value?.focus())
}

function resetEditDialog() {
  editTargetId.value = ''
  editDraft.value = ''
}

async function submitEdit() {
  if (branching.value) return
  const target = messages.value.find((item) => item.id === editTargetId.value)
  if (!target) return
  const text = editDraft.value.trim()
  if (!text) {
    ElMessage.warning('消息内容不能为空')
    return
  }
  const index = messageIndex(target)
  if (index < 0) return
  // Copy history strictly before the edited user message so the original
  // message is never duplicated in the branch.
  const branchPointId = index > 0 ? messages.value[index - 1].id : null
  const ok = await branchAndSend(
    agentId.value,
    selectedConversationId.value,
    branchPointId,
    text,
    branchTitle('编辑分支'),
  )
  if (ok) {
    editVisible.value = false
    resetEditDialog()
  }
}

async function regenerate(message: ChatMessage) {
  if (messageActionsDisabled.value || message.role !== 'assistant') return
  const userMessage = precedingUserMessage(message)
  if (!userMessage) return
  const userIndex = messageIndex(userMessage)
  if (userIndex < 0) return
  const branchPointId = userIndex > 0 ? messages.value[userIndex - 1].id : null
  branchLoadingMessageId.value = message.id
  try {
    await branchAndSend(
      agentId.value,
      selectedConversationId.value,
      branchPointId,
      userMessage.content,
      branchTitle('重新生成'),
    )
  } finally {
    branchLoadingMessageId.value = ''
  }
}

function onEnter(event: Event) {
  const keyboard = event as KeyboardEvent
  if (keyboard.isComposing) return
  event.preventDefault()
  void send()
}

function pickFile() {
  fileInput.value?.click()
}

async function onFilesChange(event: Event) {
  const target = event.target as HTMLInputElement
  const files = Array.from(target.files || [])
  target.value = ''
  if (!files.length) return
  uploading.value = true
  chatError.value = ''
  try {
    for (const file of files) {
      const artifact = await artifactsApi.upload(file)
      attachments.value.push(artifact)
    }
  } catch (err) {
    chatError.value = describeError(err)
  } finally {
    uploading.value = false
  }
}

function removeAttachment(index: number) {
  attachments.value.splice(index, 1)
}

async function decide(approved: boolean, comment: string) {
  const approval = dialogApproval.value
  if (!approval) return
  decisionLoading.value = true
  try {
    if (approved) await approvalsApi.approve(approval.approval_id, comment)
    else await approvalsApi.reject(approval.approval_id, comment)
    const item = liveApprovals.value.find((entry) => entry.id === approval.approval_id)
    if (item) {
      item.status = approved ? 'approved' : 'rejected'
      item.comment = comment || null
    }
    approvalDialogVisible.value = false
    liveStatus.value = liveApprovals.value.some((entry) => entry.status === 'pending')
      ? 'waiting_approval'
      : 'running'
    ElMessage.success(approved ? '已批准，执行将继续' : '已拒绝，执行将继续')
  } catch (err) {
    chatError.value = describeError(err)
  } finally {
    decisionLoading.value = false
  }
}

async function cancelExecution() {
  const targetId = execution.value?.id
  if (!targetId) return
  cancelLoading.value = true
  try {
    const result = await executionsApi.cancel(targetId)
    ElMessage.success('已请求取消，等待执行结束')
    if (execution.value?.id === targetId && result.status) {
      liveStatus.value = result.status
      if (!connected.value) void finalizeExecution(result.status)
    }
  } catch (err) {
    chatError.value = describeError(err)
  } finally {
    cancelLoading.value = false
  }
}

function openDetail() {
  if (execution.value) void router.push(`/executions/${execution.value.id}`)
}

function backToWorkspaces() {
  void router.push('/workspaces')
}

const totalContentLength = computed(() =>
  messages.value.reduce((total, item) => total + item.content.length, 0),
)

const chatAtBottom = ref(true)
const NEAR_BOTTOM = 80

function syncChatPosition(): void {
  const element = chatScroll.value
  if (!element) return
  chatAtBottom.value =
    element.scrollHeight - element.scrollTop - element.clientHeight <= NEAR_BOTTOM
}

async function scrollChatToBottom(): Promise<void> {
  await nextTick()
  const element = chatScroll.value
  if (!element) return
  element.scrollTop = element.scrollHeight
  chatAtBottom.value = true
}

watch(
  () => messages.value.length,
  () => {
    chatAtBottom.value = true
    void scrollChatToBottom()
  },
)

watch(totalContentLength, () => {
  if (chatAtBottom.value) void scrollChatToBottom()
})

watch(
  () => reasoning.text.length,
  () => {
    if (chatAtBottom.value) void scrollChatToBottom()
  },
)

watch(
  () => route.params.agentId,
  async (next, previous) => {
    if (!next || next === previous) return
    clearChatState()
    conversations.value = []
    conversationsError.value = ''
    fileRoots.value = []
    fileRootsError.value = ''
    activeRootId.value = null
    pendingRootId.value = null
    rightTab.value = 'sessions'
    previewFile.value = null
    closeArtifact()
    conversationArtifacts.value = []
    await loadAgents()
    if (selectedAgent.value) {
      await loadConversations()
      loadWorkspaceSide()
    }
    await applyRouteSession()
    await restoreLastSession()
  },
)

watch(
  () => route.params.sessionId,
  async (next) => {
    const sessionId = String(next || '')
    if (sessionId === selectedConversationId.value) return
    await applyRouteSession()
  },
)

onMounted(async () => {
  void loadAvailableModels()
  await loadAgents()
  if (selectedAgent.value) {
    await loadConversations()
    loadWorkspaceSide()
  }
  await applyRouteSession()
  await restoreLastSession()
})
</script>

<template>
  <div class="workspace-page">
    <header class="immersive-bar">
      <el-button class="exit-btn" text @click="backToWorkspaces">
        <el-icon><ArrowLeft /></el-icon>
        退出工作区
      </el-button>
      <div class="immersive-identity">
        <span class="agent-name">{{ selectedAgent?.name || 'Agent 不可用' }}</span>
        <StatusTag v-if="selectedAgent" :status="selectedAgent.status" />
        <span class="workspace-chip">
          {{ previewFile ? previewFile.rootName : activeRootName }}
        </span>
        <StatusTag v-if="status" :status="status" />
      </div>
      <div class="immersive-actions">
        <el-button
          v-if="pendingApprovals.length"
          size="small"
          type="warning"
          plain
          @click="approvalDialogVisible = true"
        >
          待审批 {{ pendingApprovals.length }}
        </el-button>
        <el-button
          v-if="canCancel"
          link
          type="danger"
          :loading="cancelLoading"
          @click="cancelExecution"
        >
          取消执行
        </el-button>
        <el-button v-if="execution" link type="primary" @click="openDetail">
          <el-icon><Link /></el-icon>
          执行详情
        </el-button>
        <el-button
          :icon="Refresh"
          circle
          size="small"
          :loading="conversationsLoading || fileRootsLoading"
          title="刷新工作区"
          @click="refreshWorkspace"
        />
      </div>
    </header>

    <div
      class="workspace"
      :class="{ 'artifact-mode': artifactPanelOpen }"
      :style="workspaceStyle"
    >
      <aside class="workspace-left">
        <WorkspaceRootSidebar
          :agent-id="agentId"
          :roots="fileRoots"
          :sessions="conversations"
          :active-root-id="activeRootId"
          :active-session-id="selectedConversationId"
          :loading-sessions="conversationsLoading"
          @select-root="selectRoot"
          @new-session="newChat"
          @select-session="selectConversation"
          @refresh="refreshWorkspace"
        />
        <div v-if="fileRootsError" class="side-error">{{ fileRootsError }}</div>
        <div v-if="conversationsError" class="side-error">{{ conversationsError }}</div>
      </aside>

      <section class="pane chat-pane">
        <div class="chat-head">
          <div class="chat-title">
            <span class="session-title">
              {{ selectedConversation?.title || (pendingRootId ? `${activeRootName} · 新会话` : '新会话') }}
            </span>
            <span class="session-sub">{{ activeRootName }} · {{ selectedAgent?.name || 'Agent' }}</span>
          </div>
          <div class="chat-head-right">
            <StatusTag v-if="status" :status="status" />
            <el-button
              v-if="canUseCanvas"
              size="small"
              plain
              :type="canvasOpen ? 'primary' : undefined"
              @click="canvasOpen = !canvasOpen"
            >
              画布
            </el-button>
          </div>
        </div>

        <el-alert
          v-if="agentsError"
          type="error"
          :closable="false"
          show-icon
          :title="agentsError"
        />
        <el-alert
          v-if="chatError"
          type="error"
          :closable="false"
          show-icon
          :title="chatError"
        />
        <el-alert
          v-if="streamError && isActive"
          type="warning"
          :closable="false"
          show-icon
          :title="`事件流连接中断：${streamError}`"
        >
          <el-button size="small" type="warning" plain @click="reconnectStream">重新连接</el-button>
        </el-alert>
        <el-alert
          v-if="outputWarning"
          type="warning"
          :closable="true"
          show-icon
          title="模型输出被截断"
          @close="outputWarning = ''"
        >
          {{ outputWarning }}
        </el-alert>

        <div
          ref="chatScroll"
          v-loading="messagesLoading"
          class="chat-scroll"
          @scroll.passive="syncChatPosition"
        >
          <div v-if="agentUnavailable" class="empty-agents">
            <el-empty
              :description="
                agentsError || '该 Agent 不存在、已停用或当前账号无权访问'
              "
            >
              <el-button type="primary" @click="backToWorkspaces">返回 Agent 选择</el-button>
            </el-empty>
          </div>

          <template v-else>
            <div v-if="!messages.length && !isActive" class="empty-conversation">
              <div class="empty-title">
                {{
                  selectedAgent
                    ? `与 ${selectedAgent.name} 开始对话`
                    : agentsLoading
                      ? '正在加载 Agent'
                      : 'Agent 不可用'
                }}
              </div>
              <div class="empty-sub">
                左侧按文件根目录划分工作区；发送消息即可在当前工作区创建会话。
              </div>
            </div>

            <template v-for="message in messages" :key="message.id">
              <AgentThinkingPanel
                v-if="thinkingAnchorId === message.id"
                :steps="thinkingSteps"
                :running="isActive"
                :hint="thinkingHint"
                :usage="liveUsage"
                :reasoning="reasoning"
                :answering="answering"
              />

            <MessageBubble
              :role="message.role"
              :content="message.content"
              :created-at="message.created_at"
              :streaming="message.streaming"
              :pending="message.pending"
            >
              <template #artifacts>
                <div v-if="message.artifacts?.length" class="message-artifacts">
                  <ArtifactCard
                    v-for="artifact in message.artifacts"
                    :key="artifact.id"
                    :artifact="artifact"
                    @open="openArtifact"
                  />
                </div>
              </template>
              <template v-if="canBranchMessage(message)" #actions>
                <el-button
                  v-if="message.role === 'user'"
                  link
                  size="small"
                  :disabled="messageActionsDisabled"
                  @click="openEditDialog(message)"
                >
                  编辑并分支
                </el-button>
                <el-button
                  v-else-if="message.role === 'assistant'"
                  link
                  size="small"
                  :loading="branchLoadingMessageId === message.id"
                  :disabled="messageActionsDisabled"
                  @click="regenerate(message)"
                >
                  重新生成
                </el-button>
              </template>
            </MessageBubble>
            </template>

            <AgentThinkingPanel
              v-if="hasThinking && !thinkingAnchorId"
              :steps="thinkingSteps"
              :running="isActive"
              :hint="thinkingHint"
              :usage="liveUsage"
              :reasoning="reasoning"
              :answering="answering"
            />

            <div
              v-if="knowledgeCitations.length || memoryReport"
              class="context-summary"
            >
              <button
                v-if="knowledgeCitations.length"
                type="button"
                class="context-toggle"
                :aria-expanded="citationsOpen"
                @click="citationsOpen = !citationsOpen"
              >
                <span class="context-title">知识引用</span>
                <span class="context-count">{{ knowledgeCitations.length }}</span>
                <el-icon class="context-arrow" :class="{ open: citationsOpen }">
                  <ArrowRight />
                </el-icon>
              </button>
              <MemoryReferences v-if="memoryReport" :report="memoryReport" />
            </div>

            <KnowledgeCitations
              v-if="knowledgeCitations.length && citationsOpen"
              :citations="knowledgeCitations"
              title="知识引用"
              compact
              hide-header
            />

            <WebCitations
              v-if="webCitations.length"
              :citations="webCitations"
              title="网页引用"
              compact
            />

            <div v-if="dialogApproval && !approvalDialogVisible" class="approval-prompt">
              <div>
                <strong>{{ toolLabel(dialogApproval.tool_name) }}</strong> 等待审批
                <StatusTag v-if="dialogApproval.risk_level" :status="dialogApproval.risk_level" />
              </div>
              <el-button
                v-if="canDecide"
                size="small"
                type="warning"
                @click="approvalDialogVisible = true"
              >
                处理审批
              </el-button>
              <span v-else class="muted">当前账号无审批权限</span>
            </div>
          </template>
        </div>

        <div class="composer">
          <div v-if="attachments.length" class="attachments">
            <el-tag
              v-for="(artifact, index) in attachments"
              :key="artifact.id"
              closable
              type="info"
              @close="removeAttachment(index)"
            >
              {{ artifact.filename }} · {{ formatBytes(artifact.size) }}
            </el-tag>
          </div>
          <el-input
            v-model="draft"
            type="textarea"
            :autosize="{ minRows: 2, maxRows: 6 }"
            resize="none"
            :disabled="composerDisabled"
            placeholder="描述要执行的任务，Enter 发送，Shift+Enter 换行"
            @keydown.enter.exact="onEnter"
          />
          <div class="composer-actions">
            <div class="composer-left">
              <el-select
                v-if="availableModels.length"
                v-model="selectedModelId"
                class="model-select"
                size="small"
                clearable
                placeholder="Agent 默认模型"
                :disabled="isActive || sending"
              >
                <el-option
                  v-for="model in availableModels"
                  :key="model.id"
                  :label="availableModelLabel(model)"
                  :value="model.id"
                >
                  <span>{{ availableModelLabel(model) }}</span>
                  <span
                    v-if="model.display_name && model.display_name !== model.model_name"
                    class="model-option-meta"
                  >
                    {{ model.display_name }}
                  </span>
                </el-option>
              </el-select>
              <input
                ref="fileInput"
                type="file"
                class="hidden-input"
                multiple
                @change="onFilesChange"
              />
              <el-button
                size="small"
                :loading="uploading"
                :disabled="isActive || sending"
                @click="pickFile"
              >
                <el-icon><Upload /></el-icon>
                附件
              </el-button>
              <span class="hint">
                <template v-if="rootUnavailable">当前工作区已不可用，请选择其他工作区</template>
                <template v-else-if="conversationAgentMismatch">当前对话属于其他 Agent，请新建对话</template>
                <template v-else-if="isActive">当前会话执行中；可切换到其他会话继续</template>
                <template v-else>Enter 发送 · Shift+Enter 换行</template>
              </span>
            </div>
            <el-button
              type="primary"
              :loading="sending"
              :disabled="!canSend || branching"
              @click="send"
            >
              <el-icon><Promotion /></el-icon>
              发送
            </el-button>
          </div>
        </div>
      </section>

      <aside v-if="canvasOpen && canUseCanvas" class="workspace-right canvas-open">
        <CanvasPanel @close="canvasOpen = false" />
      </aside>

      <aside v-else-if="artifactPanelOpen && activeArtifact" class="workspace-right artifact-panel">
        <div
          class="artifact-resizer"
          title="拖动调整宽度"
          @pointerdown="startResize"
          @pointermove="onResize"
          @pointerup="stopResize"
          @pointercancel="stopResize"
        />
        <div v-if="conversationArtifacts.length > 1" class="artifact-switchbar">
          <el-select
            :model-value="activeArtifact.id"
            size="small"
            style="width: 100%"
            @change="selectArtifactById"
          >
            <el-option
              v-for="artifact in conversationArtifacts"
              :key="artifact.id"
              :label="`${artifact.filename} · ${artifact.status}`"
              :value="artifact.id"
              :disabled="artifact.status !== 'ready'"
            />
          </el-select>
        </div>
        <ArtifactViewer :artifact="activeArtifact" @close="closeArtifact" />
      </aside>

      <aside v-else class="workspace-right">
        <div class="right-head">
          <div class="right-tabs" role="tablist" aria-label="右侧面板">
            <button
              type="button"
              role="tab"
              class="right-tab"
              :class="{ active: rightTab === 'files' }"
              :aria-selected="rightTab === 'files'"
              :disabled="!activeRoot"
              @click="rightTab = 'files'"
            >
              目录
            </button>
            <button
              type="button"
              role="tab"
              class="right-tab"
              :class="{ active: rightTab === 'sessions' }"
              :aria-selected="rightTab === 'sessions'"
              @click="rightTab = 'sessions'"
            >
              最近会话
            </button>
            <button
              type="button"
              role="tab"
              :aria-selected="false"
              :disabled="!readyArtifacts.length"
              :title="readyArtifacts.length ? '打开成果预览' : '暂无成果文件'"
              @click="openFirstArtifact"
            >
              成果<span v-if="conversationArtifacts.length"> {{ conversationArtifacts.length }}</span>
            </button>
          </div>
          <el-button
            v-if="rightTab === 'sessions'"
            link
            size="small"
            :icon="Refresh"
            :loading="conversationsLoading"
            title="刷新会话"
            @click="refreshWorkspace"
          />
          </div>

          <div v-if="rightTab === 'files' && activeRoot" class="right-files">
            <div class="right-tree">
              <WorkspaceFileTree
                :agent-id="agentId"
                :root-id="activeRoot.id"
                :root-name="activeRoot.name"
                @select-file="selectTreeFile"
              />
            </div>
            <div class="right-preview">
              <WorkspaceFilePreview
                v-if="previewFile"
                :agent-id="agentId"
                :root-id="previewFile.rootId"
                :root-name="previewFile.rootName"
                :file="previewFile.entry"
                @close="previewFile = null"
              />
              <div v-else class="preview-empty">
                点击上方文件查看内容，支持下载。
              </div>
            </div>
          </div>

          <div v-else class="right-body">
            <div v-if="!recentSessions.length" class="empty-hint">
              该 Agent 还没有会话，发送第一条消息即可创建。
            </div>
            <button
              v-for="session in recentSessions"
              :key="session.id"
              type="button"
              class="recent-session"
              :class="{ active: session.id === selectedConversationId }"
              @click="selectConversation(session)"
            >
              <span class="recent-title">
                {{ session.title || '未命名会话' }}
                <span v-if="session.parent_conversation_id" class="branch-tag">分支</span>
              </span>
              <span class="recent-meta">
                <span class="recent-root">{{ rootLabel(session.root_id) }}</span>
                <span>{{ formatDate(session.updated_at) }}</span>
              </span>
            </button>
          </div>
      </aside>
    </div>

    <ApprovalDialog
      v-model="approvalDialogVisible"
      :approval="dialogApproval"
      :loading="decisionLoading"
      @decide="decide"
    />

    <el-dialog
      v-model="editVisible"
      title="编辑消息并创建分支"
      width="min(600px, 92vw)"
      append-to-body
      :close-on-click-modal="false"
      @closed="resetEditDialog"
    >
      <p class="edit-hint">
        将基于这条消息之前的历史创建分支，原会话保持不变；确认后会把修改后的内容作为新消息发送。
      </p>
      <el-input
        ref="editInput"
        v-model="editDraft"
        type="textarea"
        :autosize="{ minRows: 4, maxRows: 10 }"
        resize="vertical"
        maxlength="8000"
        show-word-limit
        placeholder="修改这条消息后发送"
        @keydown.ctrl.enter.prevent="submitEdit"
        @keydown.meta.enter.prevent="submitEdit"
      />
      <template #footer>
        <el-button :disabled="branching" @click="editVisible = false">取消</el-button>
        <el-button
          type="primary"
          :loading="branching"
          :disabled="!editDraft.trim()"
          @click="submitEdit"
        >
          发送修改并分支
        </el-button>
      </template>
    </el-dialog>
  </div>
</template>

<style scoped>
.workspace-page {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.workspace {
  display: grid;
  grid-template-columns: 264px minmax(0, 1fr) 320px;
  gap: 14px;
  height: calc(100vh - 148px);
  min-height: 560px;
}

.pane {
  background: var(--app-surface);
  border: 1px solid var(--app-border);
  border-radius: 14px;
  display: flex;
  flex-direction: column;
  min-height: 0;
  overflow: hidden;
  box-shadow: 0 1px 2px rgba(23, 32, 51, 0.03);
}

.pane-head {
  padding: 14px 16px;
  border-bottom: 1px solid var(--app-border);
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 10px;
}

.pane-title {
  font-size: 14px;
  font-weight: 660;
}

.pane-sub {
  margin-top: 4px;
  font-size: 11.5px;
  color: var(--app-muted);
  display: flex;
  align-items: center;
  gap: 6px;
}

.pane-actions {
  display: flex;
  gap: 6px;
}

.pane-body {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  padding: 12px;
}

.conversation-list {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.conversation-item {
  padding: 10px 12px;
  border-radius: 10px;
  cursor: pointer;
  border: 1px solid transparent;
  transition: background 0.12s ease;
}

.conversation-item:hover {
  background: rgba(47, 107, 255, 0.06);
}

.conversation-item.active {
  background: rgba(47, 107, 255, 0.1);
  border-color: rgba(47, 107, 255, 0.24);
}

.conversation-title {
  font-size: 12.5px;
  font-weight: 600;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.conversation-meta {
  display: flex;
  justify-content: space-between;
  gap: 8px;
  margin-top: 5px;
  font-size: 10.5px;
  color: var(--app-muted);
}

.empty-hint {
  color: var(--app-muted);
  font-size: 12px;
  line-height: 1.6;
  padding: 8px 2px;
}

.empty-hint.small {
  font-size: 11.5px;
  padding: 4px 0;
}

.chat-pane {
  background: linear-gradient(180deg, #ffffff 0%, #fbfcff 100%);
}

.chat-head {
  padding: 12px 16px;
  border-bottom: 1px solid var(--app-border);
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
}

.agent-head {
  display: flex;
  align-items: center;
  gap: 12px;
  min-width: 0;
  flex-wrap: wrap;
}

.back-link {
  flex: 0 0 auto;
}

.agent-identity {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
  flex-wrap: wrap;
}

.agent-name {
  font-size: 14px;
  font-weight: 660;
  white-space: nowrap;
}

.agent-version {
  font-size: 11px;
  color: var(--app-muted);
}

.agent-desc {
  font-size: 11.5px;
  color: var(--app-muted);
  max-width: 360px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.chat-head-right {
  display: flex;
  align-items: center;
  gap: 10px;
}

.chat-scroll {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  padding: 18px 18px 8px;
}

.empty-agents,
.empty-conversation {
  height: 100%;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  text-align: center;
}

.empty-title {
  font-size: 15px;
  font-weight: 650;
}

.empty-sub {
  margin-top: 6px;
  font-size: 12px;
  color: var(--app-muted);
  max-width: 420px;
}

.approval-prompt {
  margin-top: 12px;
  border: 1px solid #f3d19e;
  background: #fff8ec;
  border-radius: 10px;
  padding: 10px 12px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  font-size: 12.5px;
}

.composer {
  border-top: 1px solid var(--app-border);
  padding: 12px 16px 14px;
  background: #fff;
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.attachments {
  display: flex;
  gap: 6px;
  flex-wrap: wrap;
}

.composer-actions {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
}

.composer-left {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
}

.model-select {
  width: 240px;
}

.model-option-meta {
  float: right;
  margin-left: 18px;
  color: var(--app-muted);
  font-size: 11px;
}

.hidden-input {
  display: none;
}

.hint {
  font-size: 11px;
  color: var(--app-muted);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.live-body {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.meta-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  font-size: 12px;
}

.meta-label {
  color: var(--app-muted);
}

.meta-value {
  font-weight: 550;
  text-align: right;
  word-break: break-all;
}

.token-breakdown {
  display: flex;
  gap: 14px;
  font-size: 11px;
  color: var(--app-muted);
  padding-bottom: 6px;
  border-bottom: 1px dashed var(--app-border);
}

.section-label {
  margin-top: 4px;
  font-size: 11.5px;
  font-weight: 650;
  color: var(--app-muted);
  letter-spacing: 0.4px;
  display: flex;
  gap: 6px;
}

.approval-item {
  border: 1px solid var(--app-border);
  border-radius: 10px;
  padding: 8px 10px;
  background: #fbfcfe;
}

.approval-top {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.approval-name {
  font-size: 12.5px;
  font-weight: 600;
  word-break: break-all;
}

.approval-comment {
  margin-top: 4px;
  font-size: 11px;
  color: var(--app-muted);
  word-break: break-word;
}

.live-actions {
  display: flex;
  gap: 8px;
  flex-wrap: wrap;
  margin-top: 4px;
}

.file-roots-wrap {
  min-height: 48px;
}

.task-item {
  display: flex;
  flex-direction: column;
  gap: 4px;
  width: 100%;
  padding: 7px 9px;
  border: 1px solid var(--app-border);
  border-radius: 9px;
  background: var(--app-surface);
  text-align: left;
  font: inherit;
  cursor: pointer;
  transition: border-color 0.12s ease;
}

.task-item:hover,
.task-item.active {
  border-color: rgba(47, 107, 255, 0.4);
  background: rgba(47, 107, 255, 0.04);
}

.task-goal {
  font-size: 12px;
  font-weight: 550;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.task-meta {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  font-size: 10.5px;
}

.state-dot {
  width: 7px;
  height: 7px;
  border-radius: 50%;
  background: #cbd5e1;
  display: inline-block;
}

.state-dot.live {
  background: #22c55e;
  box-shadow: 0 0 0 3px rgba(34, 197, 94, 0.16);
}

.state-dot.err {
  background: #ef4444;
}

@media (max-width: 1360px) {
  .workspace {
    grid-template-columns: 236px minmax(0, 1fr) 280px;
  }
}

@media (max-width: 1180px) {
  .workspace {
    grid-template-columns: 220px minmax(0, 1fr);
    height: auto;
  }

  .live-pane {
    grid-column: 1 / -1;
    min-height: 280px;
    max-height: 420px;
  }
}

@media (max-width: 820px) {
  .workspace {
    grid-template-columns: 1fr;
  }

  .conversations-pane {
    min-height: 220px;
    max-height: 260px;
  }

  .chat-pane {
    min-height: 600px;
  }

  .agent-head {
    flex-wrap: wrap;
  }

  .agent-desc {
    max-width: 100%;
    white-space: normal;
  }
}

/* Immersive workspace layout */
.workspace-page {
  height: 100vh;
  min-height: 0;
  gap: 0;
  background: var(--app-bg);
  overflow: hidden;
}

.immersive-bar {
  height: 54px;
  flex: none;
  display: flex;
  align-items: center;
  gap: 16px;
  padding: 0 16px;
  background: var(--app-surface);
  border-bottom: 1px solid var(--app-border);
}

.exit-btn {
  flex: none;
  font-size: 12.5px;
  color: var(--app-muted);
}

.immersive-identity {
  display: flex;
  align-items: center;
  gap: 10px;
  min-width: 0;
  flex: 1 1 auto;
}

.immersive-identity .agent-name {
  font-size: 15px;
  font-weight: 680;
  letter-spacing: -0.2px;
  white-space: nowrap;
}

.workspace-chip {
  max-width: 240px;
  padding: 3px 9px;
  border-radius: 999px;
  background: rgba(47, 107, 255, 0.09);
  color: var(--el-color-primary);
  font-size: 11.5px;
  font-weight: 600;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.immersive-actions {
  display: flex;
  align-items: center;
  gap: 8px;
  flex: none;
}

.workspace {
  height: calc(100vh - 54px);
  min-height: 0;
  grid-template-columns: 280px minmax(0, 1fr) 360px;
  gap: 12px;
  padding: 12px;
}

.workspace-left,
.workspace-right {
  background: var(--app-surface);
  border: 1px solid var(--app-border);
  border-radius: 14px;
  min-height: 0;
  overflow: hidden;
  display: flex;
  flex-direction: column;
  box-shadow: 0 1px 2px rgba(23, 32, 51, 0.03);
}

.workspace-left {
  overflow-y: auto;
}

.side-error {
  padding: 8px 14px 12px;
  color: var(--el-color-danger);
  font-size: 11.5px;
  line-height: 1.5;
  word-break: break-word;
}

.chat-title {
  display: flex;
  flex-direction: column;
  gap: 3px;
  min-width: 0;
}

.session-title {
  font-size: 14px;
  font-weight: 650;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.session-sub {
  font-size: 11px;
  color: var(--app-muted);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.right-head {
  flex: none;
  padding: 10px 12px;
  border-bottom: 1px solid var(--app-border);
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.right-tabs {
  display: flex;
  align-items: center;
  gap: 3px;
}

.right-tab {
  padding: 5px 9px;
  border: 0;
  border-radius: 7px;
  background: transparent;
  color: var(--app-muted);
  font: inherit;
  font-size: 12px;
  cursor: pointer;
}

.right-tab:hover:not(:disabled) {
  background: var(--app-bg);
}

.right-tab.active {
  background: var(--el-color-primary-light-9);
  color: var(--el-color-primary);
  font-weight: 600;
}

.right-tab:disabled {
  opacity: 0.4;
  cursor: default;
}

.right-files {
  flex: 1;
  min-height: 0;
  display: flex;
  flex-direction: column;
}

.right-tree {
  flex: 1 1 auto;
  min-height: 0;
  overflow: hidden;
}

.right-tree > * {
  height: 100%;
}

.right-preview {
  flex: 0 0 42%;
  min-height: 160px;
  border-top: 1px solid var(--app-border);
  display: flex;
  min-width: 0;
  overflow: hidden;
}

.right-preview > * {
  flex: 1 1 auto;
  min-width: 0;
}

.preview-empty {
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 20px;
  color: var(--app-muted);
  font-size: 12px;
  text-align: center;
}

.right-title {
  font-size: 13px;
  font-weight: 660;
}

.right-sub {
  margin-top: 3px;
  font-size: 11px;
  color: var(--app-muted);
}

.right-body {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  padding: 10px;
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.recent-session {
  display: flex;
  flex-direction: column;
  gap: 5px;
  width: 100%;
  padding: 10px 11px;
  border: 1px solid transparent;
  border-radius: 10px;
  background: transparent;
  font: inherit;
  text-align: left;
  cursor: pointer;
  transition:
    background 0.12s ease,
    border-color 0.12s ease;
}

.recent-session:hover {
  background: rgba(47, 107, 255, 0.05);
}

.recent-session.active {
  background: rgba(47, 107, 255, 0.09);
  border-color: rgba(47, 107, 255, 0.24);
}

.recent-title {
  font-size: 12.5px;
  font-weight: 600;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.branch-tag {
  display: inline-block;
  margin-left: 4px;
  padding: 0 5px;
  border-radius: 5px;
  background: var(--el-color-primary-light-9);
  color: var(--el-color-primary);
  font-size: 10px;
  font-weight: 550;
  line-height: 16px;
  vertical-align: 1px;
}

.edit-hint {
  margin: 0 0 12px;
  color: var(--app-muted);
  font-size: 12px;
  line-height: 1.6;
}

.recent-meta {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  font-size: 10.5px;
  color: var(--app-muted);
}

.recent-root {
  max-width: 60%;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

@media (max-width: 1320px) {
  .workspace {
    grid-template-columns: 250px minmax(0, 1fr) 310px;
  }
}

@media (max-width: 1180px) {
  .workspace {
    grid-template-columns: 230px minmax(0, 1fr);
    height: calc(100vh - 54px);
  }

  .workspace-right {
    display: none;
  }

  .workspace-right.canvas-open {
    display: flex;
    position: fixed;
    top: 64px;
    right: 12px;
    bottom: 12px;
    width: min(420px, calc(100vw - 24px));
    z-index: 40;
    background: var(--app-surface);
    box-shadow: 0 18px 50px rgba(15, 23, 42, 0.22);
  }
}

@media (max-width: 780px) {
  .workspace {
    grid-template-columns: 1fr;
    height: auto;
    overflow-y: auto;
  }

  .workspace-left {
    max-height: 300px;
  }

  .chat-pane {
    min-height: 560px;
  }

  .immersive-identity .agent-name {
    font-size: 13px;
  }

  .workspace-chip {
    max-width: 120px;
  }
}

.message-artifacts {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.context-summary {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  margin: 8px 0;
}

.context-toggle {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  height: 24px;
  padding: 0 8px;
  border: 1px solid var(--app-border);
  border-radius: 999px;
  background: var(--app-surface);
  color: inherit;
  font: inherit;
  font-size: 12px;
  cursor: pointer;
}

.context-toggle:hover {
  border-color: var(--app-accent, #1f6fa8);
}

.context-title {
  font-weight: 600;
}

.context-count {
  display: inline-grid;
  place-items: center;
  min-width: 18px;
  height: 17px;
  padding: 0 5px;
  border-radius: 9px;
  background: rgba(13, 148, 136, 0.12);
  color: #0f766e;
  font-size: 10.5px;
  font-weight: 650;
}

.context-arrow {
  font-size: 11px;
  color: var(--app-muted);
  transition: transform 0.15s ease;
}

.context-arrow.open {
  transform: rotate(90deg);
}

.artifact-panel {
  display: flex;
  flex-direction: column;
  position: relative;
  min-width: 0;
}

.artifact-panel > :deep(.artifact-viewer) {
  flex: 1 1 auto;
  min-height: 0;
}

.artifact-resizer {
  position: absolute;
  left: -5px;
  top: 0;
  bottom: 0;
  width: 10px;
  cursor: col-resize;
  z-index: 5;
}

.artifact-resizer:hover {
  background: rgba(47, 107, 255, 0.18);
}

.artifact-switchbar {
  padding: 6px 8px;
  border-bottom: 1px solid var(--app-border);
  background: #f8fafc;
  flex: 0 0 auto;
}

.workspace.artifact-mode .workspace-right {
  padding: 0;
}

@media (max-width: 1180px) {
  .workspace.artifact-mode {
    grid-template-columns: 230px minmax(0, 1fr) !important;
  }

  .workspace.artifact-mode .workspace-right.artifact-panel {
    display: flex;
    position: fixed;
    top: 54px;
    right: 0;
    bottom: 0;
    width: min(100vw, 620px);
    z-index: 2500;
    background: #fff;
    border-left: 1px solid var(--app-border);
    border-radius: 0;
    box-shadow: -8px 0 30px rgba(15, 23, 42, 0.16);
  }
}

@media (max-width: 780px) {
  .workspace.artifact-mode {
    grid-template-columns: 1fr !important;
    height: auto;
    overflow-y: auto;
  }

  .workspace.artifact-mode .workspace-right.artifact-panel {
    top: 0;
    width: 100vw;
  }
}
</style>
