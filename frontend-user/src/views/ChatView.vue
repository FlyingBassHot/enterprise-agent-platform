<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'
import { useExecutionStream, type ExecutionEventDto } from '@shared/composables/useExecutionStream'
import { formatBytes } from '@shared/utils/format'
import AgentHeader from '@own/components/layout/AgentHeader.vue'
import AgentSelector from '@own/components/layout/AgentSelector.vue'
import AppSidebar from '@own/components/layout/AppSidebar.vue'
import Composer from '@own/components/chat/Composer.vue'
import EmptyState from '@own/components/chat/EmptyState.vue'
import MessageList from '@own/components/chat/MessageList.vue'
import ArtifactPanel from '@own/components/ArtifactPanel.vue'
import FileBrowser from '@own/components/FileBrowser.vue'
import FilePreviewDialog from '@own/components/FilePreviewDialog.vue'
import QuotaBar from '@own/components/QuotaBar.vue'
import { describeError } from '@own/api/client'
import { artifactsApi, executionsApi, filesApi, storageApi, userAgentsApi } from '@own/api/user'
import { useAgentsStore } from '@own/stores/agents'
import { useAuthStore } from '@own/stores/auth'
import type {
  AgentSuggestion,
  AgentView,
  ArtifactInfo,
  ChatMessage,
  ConversationInfo,
  ExecutionInfo,
  MessageInfo,
  SessionItem,
  StorageQuota,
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
const conversationsError = ref('')

const selectedConversationId = ref('')
const selectedConversation = computed(
  () => conversations.value.find((item) => item.id === selectedConversationId.value) || null,
)

const sessions = computed<SessionItem[]>(() =>
  conversations.value.map((conversation) => ({
    id: conversation.id,
    title: conversation.title || '未命名会话',
    updated_at: conversation.updated_at,
  })),
)

const messages = ref<ChatMessage[]>([])
const messagesLoading = ref(false)
const messagesError = ref('')

const draft = ref('')
const attachments = ref<ArtifactInfo[]>([])
const uploading = ref(false)
const sending = ref(false)

const execution = ref<ExecutionInfo | null>(null)
const liveStatus = ref('')
const liveToolCalls = ref<ToolCallView[]>([])
const streamSeq = ref(0)
const assistantDraftId = ref('')
const cancelLoading = ref(false)
const chatError = ref('')

const artifacts = ref<ArtifactInfo[]>([])
const activeArtifact = ref<ArtifactInfo | null>(null)
const rightVisible = ref(false)
const queuePosition = ref<number | null>(null)

const sidebarCollapsed = ref(localStorage.getItem(SIDEBAR_STORAGE_KEY) === '1')
const mobileOpen = ref(false)

const accountOpen = ref(false)
const agentsOpen = ref(false)
const accountQuota = ref<StorageQuota | null>(null)
const accountQuotaLoading = ref(false)

const fileTab = ref<'files' | 'artifacts'>('files')
const browserPath = ref('')
const browserRefreshKey = ref(0)
const browserUploading = ref(false)
const previewVisible = ref(false)
const previewFile = ref<UserFileEntry | null>(null)

const previewRatio = ref(0.42)
const resizing = ref(false)
const contentRow = ref<HTMLElement | null>(null)

let messagesToken = 0
let appliedSeq = 0
let autoSelectPending = true
let queueTimer: number | null = null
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
    draft.value.trim().length > 0,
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

const previewStyle = computed(() => ({ width: `${(previewRatio.value * 100).toFixed(2)}%` }))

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
  assistantDraftId.value = ''
  liveStatus.value = ''
  clearQueuePolling()
  queuePosition.value = null
}

function clearChat() {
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
}

async function loadConversations(autoSelect = false) {
  const currentAgentId = agentId.value
  if (!currentAgentId) return
  conversationsLoading.value = true
  conversationsError.value = ''
  try {
    const list = await userAgentsApi.conversations(currentAgentId, { limit: 100 })
    if (currentAgentId !== agentId.value) return
    conversations.value = list
      .filter((item) => !item.agent_id || item.agent_id === currentAgentId)
      .sort((a, b) => Date.parse(b.updated_at) - Date.parse(a.updated_at))
    if (autoSelect && !selectedConversationId.value && conversations.value.length) {
      await selectConversation(conversations.value[0])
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
  }))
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
  } catch (err) {
    if (token === messagesToken) messagesError.value = describeError(err)
  } finally {
    if (token === messagesToken) messagesLoading.value = false
  }
}

async function selectConversation(conversation: ConversationInfo) {
  if (sending.value) {
    ElMessage.warning('正在提交消息，请稍后切换会话')
    return
  }
  if (isActive.value && conversation.id !== selectedConversationId.value) {
    ElMessage.warning('当前会话正在生成，请先停止生成或等待完成')
    return
  }
  selectedConversationId.value = conversation.id
  execution.value = null
  artifacts.value = []
  activeArtifact.value = null
  chatError.value = ''
  draft.value = ''
  attachments.value = []
  resetLiveState()
  stopStream()
  await loadMessages(conversation.id)
}

function newChat() {
  if (sending.value) return
  if (isActive.value) {
    ElMessage.warning('当前会话正在生成，请先停止生成或等待完成')
    return
  }
  clearChat()
  autoSelectPending = false
}

function handleNewChat() {
  newChat()
  mobileOpen.value = false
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

function handleSettings(command: 'account' | 'agents') {
  if (command === 'account') void openAccount()
  if (command === 'agents') void openAgents()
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

function openFileManager() {
  mobileOpen.value = false
  void router.push({ name: 'files' })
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
  if (tab === 'artifacts' && !activeArtifact.value) {
    const preferred =
      panelArtifacts.value.find((item) => item.status === 'ready') || panelArtifacts.value[0]
    if (preferred) activeArtifact.value = preferred
  }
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
  rightVisible.value = true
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
    })
  }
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
  }
  if (existing) Object.assign(existing, next)
  else liveToolCalls.value.push(next)
}

async function finalizeRun(nextStatus: string) {
  liveStatus.value = nextStatus
  clearQueuePolling()
  queuePosition.value = null
  if (execution.value) execution.value = { ...execution.value, status: nextStatus }
  const conversationId = selectedConversationId.value
  await Promise.all([loadConversations(false), conversationId ? loadMessages(conversationId) : null])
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
      const position = Number(payload.position)
      if (Number.isFinite(position) && position > 0) queuePosition.value = position
      startQueuePolling(activeId)
      break
    }
    case 'execution_started':
      liveStatus.value = 'running'
      clearQueuePolling()
      queuePosition.value = null
      break
    case 'message_delta': {
      const delta = String(payload.delta ?? payload.content ?? '')
      if (!delta) break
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
    case 'tool_call_started':
      liveStatus.value = 'running'
      upsertTool(payload, false)
      break
    case 'tool_call_completed':
      upsertTool(payload, true)
      break
    case 'approval_required':
      liveStatus.value = 'waiting_approval'
      break
    case 'approval_resolved':
      liveStatus.value = 'running'
      break
    case 'execution_completed': {
      stopDraftStreaming()
      const output = String(payload.output ?? '')
      if (output && !messages.value.some((item) => item.role === 'assistant' && item.content)) {
        messages.value.push({
          id: `local-assistant-${Date.now()}`,
          role: 'assistant',
          content: output,
          created_at: new Date().toISOString(),
        })
      }
      void finalizeRun('completed')
      break
    }
    case 'execution_incomplete':
      stopDraftStreaming()
      void finalizeRun('incomplete')
      break
    case 'execution_failed':
      stopDraftStreaming()
      chatError.value = String(payload.error || '执行失败')
      void finalizeRun('failed')
      break
    case 'execution_cancelled':
      stopDraftStreaming()
      void finalizeRun('cancelled')
      break
    default:
      break
  }
}

async function send() {
  if (!canSend.value || !selectedAgent.value) return
  const requestAgentId = agentId.value
  const text = draft.value.trim()
  const uploaded = [...attachments.value]
  const artifactIds = uploaded.map((item) => item.id)
  chatError.value = ''
  sending.value = true
  try {
    let conversationId = selectedConversationId.value
    if (!conversationId) {
      const createdConversation = await userAgentsApi.createConversation(requestAgentId, {
        title: text.slice(0, 40),
      })
      if (requestAgentId !== agentId.value) return
      conversationId = createdConversation.id
      selectedConversationId.value = conversationId
      conversations.value = [
        createdConversation,
        ...conversations.value.filter((item) => item.id !== createdConversation.id),
      ]
      autoSelectPending = false
    }

    messages.value.push({
      id: `local-user-${Date.now()}`,
      role: 'user',
      content: text,
      created_at: new Date().toISOString(),
    })
    draft.value = ''
    attachments.value = []
    messagesToken += 1
    execution.value = null
    resetLiveState()
    liveStatus.value = 'pending'

    const created = await executionsApi.create({
      agent_id: requestAgentId,
      conversation_id: conversationId,
      input: text,
      artifact_ids: artifactIds,
    })
    if (requestAgentId !== agentId.value) return
    execution.value = created
    liveStatus.value = created.status
    startStream(created.id, 0)
    if (created.status === 'queued' || created.status === 'pending') {
      startQueuePolling(created.id)
    }
    void loadConversations(false)
  } catch (err) {
    messages.value = messages.value.filter((item) => !item.id.startsWith('local-user-'))
    draft.value = text
    attachments.value = uploaded
    chatError.value = describeError(err)
  } finally {
    sending.value = false
  }
}

async function onAttach(files: File[]) {
  if (!files.length || uploading.value || isActive.value) return
  uploading.value = true
  try {
    for (const file of files) {
      const artifact = await artifactsApi.upload(file, selectedConversationId.value || null)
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
  cancelLoading.value = true
  try {
    await executionsApi.cancel(id)
    liveStatus.value = 'cancelling'
    ElMessage.success('已请求停止生成')
  } catch (err) {
    ElMessage.error(`停止失败：${describeError(err)}`)
  } finally {
    cancelLoading.value = false
  }
}

function openPreviewFile(entry: UserFileEntry) {
  previewFile.value = entry
  previewVisible.value = true
}

async function uploadToBrowser(files: File[]) {
  if (!files.length || browserUploading.value) return
  browserUploading.value = true
  try {
    for (const file of files) {
      const target = browserPath.value ? `${browserPath.value}/${file.name}` : file.name
      await filesApi.upload(file, { path: target })
    }
    browserRefreshKey.value += 1
    ElMessage.success(`已上传 ${files.length} 个文件`)
  } catch (err) {
    ElMessage.error(`上传失败：${describeError(err)}`)
  } finally {
    browserUploading.value = false
  }
}

async function downloadFromBrowser(entry: UserFileEntry) {
  if (entry.type !== 'file') return
  try {
    const blob = await filesApi.download(entry.path || entry.name)
    const url = URL.createObjectURL(blob)
    const link = document.createElement('a')
    link.href = url
    link.download = entry.name
    link.rel = 'noopener'
    document.body.appendChild(link)
    link.click()
    link.remove()
    window.setTimeout(() => URL.revokeObjectURL(url), 4000)
  } catch (err) {
    ElMessage.error(`下载失败：${describeError(err)}`)
  }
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

function startResize(event: PointerEvent) {
  if (isCompactViewport()) return
  const row = contentRow.value
  if (!row) return
  event.preventDefault()
  resizing.value = true
  document.body.style.userSelect = 'none'
  const rect = row.getBoundingClientRect()
  const minRatio = Math.min(0.6, 360 / rect.width)
  const move = (pointer: PointerEvent) => {
    const ratio = (rect.right - pointer.clientX) / rect.width
    previewRatio.value = Math.min(0.6, Math.max(minRatio, ratio))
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
  const minRatio = Math.min(0.6, 360 / row.getBoundingClientRect().width)
  const step = event.key === 'ArrowLeft' ? 0.02 : -0.02
  previewRatio.value = Math.min(0.6, Math.max(minRatio, previewRatio.value + step))
}

function handleViewportChange(event: MediaQueryListEvent) {
  if (!event.matches) mobileOpen.value = false
}

function handleGlobalKeydown(event: KeyboardEvent) {
  if (event.key !== 'Escape' || event.defaultPrevented) return
  if (accountOpen.value || agentsOpen.value || previewVisible.value) return
  if (document.querySelector('.artifact-panel.is-fullscreen')) return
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
    clearChat()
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
  await ensureDefaultAgent()
  if (agentId.value) {
    await loadConversations(autoSelectPending)
    autoSelectPending = false
  }
})

onBeforeUnmount(() => {
  clearQueuePolling()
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
      :sessions="sessions"
      :active-session-id="selectedConversationId"
      :loading="conversationsLoading"
      :error="conversationsError"
      :agent-name="selectedAgent?.displayName || ''"
      :user="auth.user"
      @toggle="toggleSidebar"
      @new-chat="handleNewChat"
      @select-session="handleSelectSession"
      @open-files="openFileManager"
      @open-settings="handleSettings"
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
          :connected="streamConnected"
          :can-stop="canStop"
          :artifact-count="panelArtifacts.length"
          :right-open="rightVisible"
          :conversation-title="selectedConversation?.title || ''"
          :loading="agentsStore.loading"
          @open-agents="openAgents"
          @toggle-files="togglePreview"
          @stop="cancelGeneration"
          @open-settings="handleSettings"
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
                :sending="sending"
                :uploading="uploading"
                :can-send="canSend"
                :can-stop="canStop"
                :disabled="composerDisabled"
                :hint="isActive ? '当前会话执行中，可停止生成' : 'Enter 发送 · Shift + Enter 换行'"
                @send="send"
                @stop="cancelGeneration"
                @attach="onAttach"
                @remove-attachment="removeAttachment"
              />
            </div>
          </div>

          <template v-else>
            <MessageList
              class="messages"
              :messages="messages"
              :loading="messagesLoading"
              :streaming="isActive"
              :tool-calls="liveToolCalls"
              :error="chatAlert"
              @open-artifact="openArtifact"
              @copy="notifyCopied"
            />
            <div class="composer-dock">
              <Composer
                v-model="draft"
                :attachments="attachments"
                :sending="sending"
                :uploading="uploading"
                :can-send="canSend"
                :can-stop="canStop"
                :disabled="composerDisabled"
                :hint="isActive ? '当前会话执行中，可停止生成' : 'Enter 发送 · Shift + Enter 换行'"
                @send="send"
                @stop="cancelGeneration"
                @attach="onAttach"
                @remove-attachment="removeAttachment"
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

            <ArtifactPanel
              v-if="activeArtifact"
              :artifact="activeArtifact"
              :siblings="panelArtifacts"
              :open="true"
              @close="closeArtifact"
              @select="selectArtifact"
            />

            <template v-else>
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
              </header>

              <div v-if="fileTab === 'files'" class="preview-body">
                <FileBrowser
                  class="preview-browser"
                  :path="browserPath"
                  :refresh-key="browserRefreshKey"
                  @update:path="browserPath = $event"
                  @open="openPreviewFile"
                  @upload="uploadToBrowser"
                  @download="downloadFromBrowser"
                  @open-manager="openFileManager"
                />
              </div>

              <div v-else class="preview-body">
                <div v-if="panelArtifacts.length" class="artifact-list">
                  <button
                    v-for="artifact in panelArtifacts"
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
                </div>
                <div v-else class="preview-empty">
                  执行生成的产物与上传的附件会出现在这里，点击后在右侧预览。
                </div>
              </div>
            </template>
          </aside>
        </Transition>
      </div>
    </div>

    <div v-if="rightVisible" class="preview-backdrop" aria-hidden="true" @click="closePreview" />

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

    <FilePreviewDialog v-model="previewVisible" :file="previewFile" />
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
  min-width: 360px;
  max-width: 60%;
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
  gap: 6px;
  padding: 10px;
  overflow-y: auto;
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
