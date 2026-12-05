<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'
import {
  Back,
  ChatDotRound,
  Close,
  Files,
  Plus,
  Promotion,
  Refresh,
  Upload,
  VideoPause,
} from '@element-plus/icons-vue'
import MessageBubble from '@shared/components/MessageBubble.vue'
import ArtifactCard from '@shared/components/artifacts/ArtifactCard.vue'
import ToolCallCard from '@shared/components/ToolCallCard.vue'
import { useExecutionStream, type ExecutionEventDto } from '@shared/composables/useExecutionStream'
import AgentCard from '@own/components/AgentCard.vue'
import ArtifactPanel from '@own/components/ArtifactPanel.vue'
import { describeError } from '@own/api/client'
import { artifactsApi, executionsApi, userAgentsApi } from '@own/api/user'
import { useAgentsStore } from '@own/stores/agents'
import { useAuthStore } from '@own/stores/auth'
import type {
  AgentView,
  ArtifactInfo,
  ConversationInfo,
  ExecutionInfo,
  MessageInfo,
} from '@own/types'
import { formatBytes, formatDate, formatDuration } from '@shared/utils/format'

interface ChatMessage {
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

interface LiveToolCall {
  id: string
  name: string
  status: string
  ok?: boolean | null
  durationMs?: number | null
  arguments?: Record<string, unknown> | null
  error?: string | null
}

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

const route = useRoute()
const router = useRouter()
const auth = useAuthStore()
const agentsStore = useAgentsStore()

const agentId = computed(() => String(route.params.agentId || ''))
const selectedAgent = computed<AgentView | null>(() => agentsStore.byId(agentId.value))

const conversations = ref<ConversationInfo[]>([])
const conversationsLoading = ref(false)
const conversationsError = ref('')
const visibleConversations = ref(20)
const shownConversations = computed(() => conversations.value.slice(0, visibleConversations.value))

const selectedConversationId = ref('')
const selectedConversation = computed(
  () => conversations.value.find((item) => item.id === selectedConversationId.value) || null,
)

const messages = ref<ChatMessage[]>([])
const messagesLoading = ref(false)
const messagesError = ref('')
const chatScroll = ref<HTMLElement | null>(null)

const draft = ref('')
const attachments = ref<ArtifactInfo[]>([])
const uploading = ref(false)
const sending = ref(false)
const fileInput = ref<HTMLInputElement | null>(null)

const execution = ref<ExecutionInfo | null>(null)
const liveStatus = ref('')
const liveToolCalls = ref<LiveToolCall[]>([])
const streamSeq = ref(0)
const assistantDraftId = ref('')
const cancelLoading = ref(false)
const chatError = ref('')

const artifacts = ref<ArtifactInfo[]>([])
const activeArtifact = ref<ArtifactInfo | null>(null)
const rightVisible = ref(false)
const queuePosition = ref<number | null>(null)

let messagesToken = 0
let appliedSeq = 0
let autoSelectPending = true
let queueTimer: number | null = null

const {
  connected,
  error: streamError,
  start: startStream,
  stop: stopStream,
} = useExecutionStream({ onEvent: handleStreamEvent })

const status = computed(() => liveStatus.value || execution.value?.status || '')

const statusLabel = computed(() => STATUS_LABELS[status.value] || status.value || '空闲')
const isActive = computed(() => ACTIVE_STATUSES.has(status.value))
const canStop = computed(() => isActive.value && Boolean(execution.value) && !cancelLoading.value)

const canSend = computed(
  () =>
    Boolean(selectedAgent.value) &&
    !isActive.value &&
    !sending.value &&
    !uploading.value &&
    draft.value.trim().length > 0,
)

const composerDisabled = computed(() => !selectedAgent.value || isActive.value || sending.value)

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

const readyCount = computed(() => panelArtifacts.value.filter((item) => item.status === 'ready').length)

const agentMetricsLine = computed(() => {
  const agent = selectedAgent.value
  if (!agent) return ''
  const running =
    agent.running === null
      ? '未知'
      : `${agent.running}${agent.maxConcurrency !== null ? `/${agent.maxConcurrency}` : ''}`
  const queued =
    agent.queued === null
      ? '未知'
      : `${agent.queued}${agent.maxQueueSize !== null ? `/${agent.maxQueueSize}` : ''}`
  return `运行 ${running} · 排队 ${queued}`
})

const queueLabel = computed(() =>
  queuePosition.value !== null ? `排队第 ${queuePosition.value} 位` : '排队中',
)

const realtimeLine = computed(() => {
  const agent = selectedAgent.value
  if (!agent) return ''
  const parts: string[] = []
  if (agent.utilization !== null) parts.push(`占用 ${agent.utilization.toFixed(0)}%`)
  if (agent.avgDurationMs !== null) parts.push(`均耗 ${formatDuration(agent.avgDurationMs)}`)
  if (agent.successRate !== null) parts.push(`成功率 ${agent.successRate.toFixed(0)}%`)
  return parts.join(' · ')
})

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

function scrollToBottom() {
  void nextTick(() => {
    const el = chatScroll.value
    if (el) el.scrollTop = el.scrollHeight
  })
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
    scrollToBottom()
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

function switchAgent(next: string) {
  if (!next || next === agentId.value) return
  if (isActive.value) {
    ElMessage.warning('当前会话正在生成，请先停止生成或等待完成')
    return
  }
  void router.push({ name: 'chat', params: { agentId: next } })
}

function openPicker() {
  if (isActive.value) {
    ElMessage.warning('当前会话正在生成，请先停止生成或等待完成')
    return
  }
  void router.push({ name: 'chat' })
}

function pickAgent(agent: AgentView) {
  if (isActive.value) {
    ElMessage.warning('当前会话正在生成，请先停止生成或等待完成')
    return
  }
  void router.push({ name: 'chat', params: { agentId: agent.id } })
}

function findArtifact(id: string): ArtifactInfo | null {
  return (
    panelArtifacts.value.find((item) => item.id === id) ||
    messages.value.flatMap((item) => item.artifacts || []).find((item) => item.id === id) ||
    null
  )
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
  if (artifact.status !== 'ready') return
  activeArtifact.value = artifact
  rightVisible.value = true
}

function closeArtifact() {
  activeArtifact.value = null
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
  const next: LiveToolCall = {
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
      scrollToBottom()
      break
    }
    case 'message_completed':
      finalizeAssistant(payload)
      scrollToBottom()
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
    scrollToBottom()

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
  const input = event.target as HTMLInputElement
  const files = Array.from(input.files || [])
  input.value = ''
  if (!files.length) return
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

function openArtifactCard(artifact: ArtifactInfo) {
  openArtifact(artifact)
}

function toggleRight() {
  rightVisible.value = !rightVisible.value
}

watch(
  () => agentId.value,
  async (next, previous) => {
    if (next === previous) return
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
  await agentsStore.load()
  if (agentId.value) {
    await loadConversations(autoSelectPending)
    autoSelectPending = false
  }
})

onBeforeUnmount(() => {
  clearQueuePolling()
  stopStream()
})

</script>

<template>
  <div v-if="!agentId" class="picker-page">
    <div class="picker-inner">
      <header class="picker-head">
        <div>
          <h1>选择 Agent</h1>
          <p>以下为你获授权且已发布的 Agent。指标约每 15 秒刷新一次。</p>
        </div>
        <div class="picker-actions">
          <span class="online-summary">
            <i class="status-dot" />
            在线 {{ agentsStore.onlineCount }} / {{ agentsStore.agents.length }}
          </span>
          <el-button :icon="Refresh" :loading="agentsStore.loading" @click="agentsStore.load(true)">
            刷新
          </el-button>
        </div>
      </header>

      <el-alert
        v-if="agentsStore.error"
        type="error"
        show-icon
        :closable="false"
        :title="agentsStore.error"
        class="picker-alert"
      />

      <div v-loading="agentsStore.loading" class="picker-grid">
        <AgentCard
          v-for="agent in agentsStore.agents"
          :key="agent.id"
          :agent="agent"
          :active="agent.id === agentId"
          @select="pickAgent"
        />
      </div>

      <el-empty
        v-if="!agentsStore.loading && !agentsStore.agents.length"
        description="暂无可用 Agent，请联系管理员发布并授权"
      />
    </div>
  </div>

  <div v-else class="chat-page">
    <aside class="chat-side">
      <div class="side-agent">
        <el-select
          :model-value="agentId"
          size="default"
          class="agent-select"
          placeholder="选择 Agent"
          @change="switchAgent"
        >
          <el-option
            v-for="agent in agentsStore.agents"
            :key="agent.id"
            :label="agent.displayName"
            :value="agent.id"
          />
        </el-select>
        <div class="side-agent-meta">
          <span class="status-inline">
            <i class="status-dot" :class="{ online: selectedAgent?.online }" />
            {{ selectedAgent?.online ? '在线' : '离线' }}
          </span>
          <span>{{ agentMetricsLine }}</span>
        </div>
        <div v-if="realtimeLine" class="side-agent-realtime">{{ realtimeLine }}</div>
        <el-button link size="small" :icon="Back" @click="openPicker">全部 Agent</el-button>
      </div>

      <el-button class="new-chat" type="primary" plain :icon="Plus" @click="newChat">
        新对话
      </el-button>

      <div class="side-head">
        <span>会话</span>
        <el-button
          link
          size="small"
          :icon="Refresh"
          :loading="conversationsLoading"
          title="刷新会话"
          @click="loadConversations(false)"
        />
      </div>

      <el-alert
        v-if="conversationsError"
        type="error"
        :closable="false"
        show-icon
        :title="conversationsError"
        class="side-error"
      />

      <div v-loading="conversationsLoading" class="conversation-scroll">
        <button
          v-for="conversation in shownConversations"
          :key="conversation.id"
          type="button"
          class="conversation-item"
          :class="{ active: conversation.id === selectedConversationId }"
          @click="selectConversation(conversation)"
        >
          <span class="conversation-title">{{ conversation.title || '未命名会话' }}</span>
          <span class="conversation-meta">{{ formatDate(conversation.updated_at) }}</span>
        </button>
        <div v-if="!conversationsLoading && !conversations.length" class="side-empty">
          还没有会话，发送第一条消息即可开始。
        </div>
        <el-button
          v-if="conversations.length > visibleConversations"
          text
          size="small"
          class="more-button"
          @click="visibleConversations += 20"
        >
          加载更多（{{ conversations.length - visibleConversations }}）
        </el-button>
      </div>
    </aside>

    <section class="chat-main">
      <header class="chat-head">
        <div class="chat-title">
          <div class="chat-title-row">
            <el-icon><ChatDotRound /></el-icon>
            <span class="session-title">
              {{ selectedConversation?.title || (selectedAgent?.displayName ?? '对话') }}
            </span>
            <span class="status-pill" :class="statusClass(status)">{{ statusLabel }}</span>
            <span v-if="status === 'queued'" class="status-pill queue">{{ queueLabel }}</span>
            <span v-if="connected" class="stream-dot" title="流式连接已建立" />
          </div>
          <div class="session-sub">
            {{ selectedAgent?.displayName || '' }}
            <template v-if="execution?.id"> · 执行 {{ execution.id.slice(0, 8) }}</template>
          </div>
        </div>
        <div class="chat-actions">
          <el-button
            v-if="canStop"
            size="small"
            type="warning"
            plain
            :icon="VideoPause"
            :loading="cancelLoading"
            @click="cancelGeneration"
          >
            停止生成
          </el-button>
          <el-button
            size="small"
            :icon="Files"
            :type="rightVisible ? 'primary' : 'default'"
            plain
            @click="toggleRight"
          >
            文件<span v-if="panelArtifacts.length"> {{ panelArtifacts.length }}</span>
          </el-button>
        </div>
      </header>

      <div ref="chatScroll" v-loading="messagesLoading" class="chat-scroll">
        <el-alert
          v-if="chatError"
          class="chat-error"
          type="error"
          show-icon
          :title="chatError"
          @close="chatError = ''"
        />
        <el-alert
          v-if="streamError"
          class="chat-error"
          type="warning"
          show-icon
          :closable="false"
          :title="`流式连接中断：${streamError}，正在自动重连`"
        />
        <el-alert
          v-if="messagesError"
          class="chat-error"
          type="error"
          show-icon
          :closable="false"
          :title="messagesError"
        />

        <div v-if="!messages.length && !isActive && !messagesLoading" class="empty-chat">
          <div class="empty-title">
            {{ selectedAgent ? `与 ${selectedAgent.displayName} 开始对话` : 'Agent 不可用' }}
          </div>
          <div class="empty-sub">
            描述你的任务，可附带文件；生成结果会在右侧预览，支持 Markdown、HTML、PDF、Word、Excel。
          </div>
        </div>

        <MessageBubble
          v-for="message in messages"
          :key="message.id"
          :role="message.role"
          :content="message.content"
          :created-at="message.created_at"
          :streaming="message.streaming"
          :error="message.error"
        >
          <template #artifacts>
            <div v-if="message.artifacts?.length" class="message-artifacts">
              <ArtifactCard
                v-for="artifact in message.artifacts"
                :key="artifact.id"
                :artifact="artifact"
                @open="openArtifactCard"
              />
            </div>
          </template>
        </MessageBubble>

        <div v-if="liveToolCalls.length" class="tool-stack">
          <div class="tool-stack-title">工具调用</div>
          <ToolCallCard
            v-for="call in liveToolCalls"
            :key="call.id"
            :name="call.name"
            :status="call.status"
            :ok="call.ok"
            :duration-ms="call.durationMs"
            :arguments="call.arguments"
            :error="call.error"
          />
        </div>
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
            <input
              ref="fileInput"
              type="file"
              class="hidden-input"
              multiple
              @change="onFilesChange"
            />
            <el-button size="small" :loading="uploading" :disabled="sending" @click="pickFile">
              <el-icon><Upload /></el-icon>
              附件
            </el-button>
            <span class="hint">
              <template v-if="isActive">当前会话执行中，可停止生成</template>
              <template v-else>Enter 发送 · Shift+Enter 换行</template>
            </span>
          </div>
          <el-button type="primary" :loading="sending" :disabled="!canSend" @click="send">
            <el-icon><Promotion /></el-icon>
            发送
          </el-button>
        </div>
      </div>
    </section>

    <aside class="chat-right" :class="{ open: rightVisible }">
      <template v-if="activeArtifact">
        <ArtifactPanel :artifact="activeArtifact" @close="closeArtifact" />
      </template>
      <template v-else>
        <div class="right-head">
          <span class="right-title">文件与产物</span>
          <div class="right-head-actions">
            <span class="right-count">{{ readyCount }} 可预览</span>
            <el-button link size="small" :icon="Close" title="关闭" @click="rightVisible = false" />
          </div>
        </div>
        <div class="right-body">
          <ArtifactCard
            v-for="artifact in panelArtifacts"
            :key="artifact.id"
            :artifact="artifact"
            @open="openArtifactCard"
          />
          <div v-if="!panelArtifacts.length" class="right-empty">
            执行生成的产物与上传的附件会出现在这里，点击后在右侧预览。
          </div>
          <div v-else class="right-hint">点击文件卡片预览，支持 HTML / PDF / Word / Excel / Markdown。</div>
        </div>
      </template>
    </aside>
  </div>
</template>

<style scoped>
.picker-page {
  flex: 1 1 auto;
  overflow-y: auto;
  padding: 26px 24px 40px;
}

.picker-inner {
  max-width: 1180px;
  margin: 0 auto;
}

.picker-head {
  display: flex;
  align-items: flex-end;
  justify-content: space-between;
  gap: 16px;
  flex-wrap: wrap;
  margin-bottom: 18px;
}

.picker-head h1 {
  margin: 0 0 6px;
  font-size: 22px;
  letter-spacing: -0.3px;
}

.picker-head p {
  margin: 0;
  color: var(--app-muted);
  font-size: 12.5px;
}

.picker-actions {
  display: flex;
  align-items: center;
  gap: 12px;
}

.online-summary {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 12px;
  color: var(--app-muted);
}

.status-dot {
  display: inline-block;
  width: 7px;
  height: 7px;
  border-radius: 50%;
  background: #cbd5e1;
}

.status-dot.online {
  background: #22c55e;
  box-shadow: 0 0 0 3px rgba(34, 197, 94, 0.16);
}

.picker-alert {
  margin-bottom: 14px;
}

.picker-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(320px, 1fr));
  gap: 14px;
  min-height: 80px;
}

.chat-page {
  flex: 1 1 auto;
  min-height: 0;
  height: calc(100vh - 56px);
  display: grid;
  grid-template-columns: 272px minmax(0, 1fr) 348px;
  gap: 12px;
  padding: 12px;
}

.chat-side,
.chat-main,
.chat-right {
  background: var(--app-surface);
  border: 1px solid var(--app-border);
  border-radius: 14px;
  min-height: 0;
  display: flex;
  flex-direction: column;
  overflow: hidden;
  box-shadow: 0 1px 2px rgba(23, 32, 51, 0.03);
}

.chat-side {
  padding: 12px;
  gap: 10px;
}

.side-agent {
  border: 1px solid var(--app-border);
  border-radius: 12px;
  padding: 10px;
  display: flex;
  flex-direction: column;
  gap: 7px;
  background: #fbfcff;
}

.agent-select {
  width: 100%;
}

.side-agent-meta,
.side-agent-realtime {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  font-size: 10.5px;
  color: var(--app-muted);
}

.side-agent-realtime {
  color: var(--el-color-primary);
}

.status-inline {
  display: inline-flex;
  align-items: center;
  gap: 5px;
}

.new-chat {
  width: 100%;
}

.side-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  font-size: 11.5px;
  font-weight: 650;
  color: var(--app-muted);
  letter-spacing: 0.4px;
  padding: 2px 2px 0;
}

.side-error {
  padding: 0;
}

.conversation-scroll {
  flex: 1 1 auto;
  min-height: 0;
  overflow-y: auto;
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.conversation-item {
  display: flex;
  flex-direction: column;
  gap: 4px;
  width: 100%;
  padding: 9px 10px;
  border: 1px solid transparent;
  border-radius: 10px;
  background: transparent;
  text-align: left;
  font: inherit;
  color: inherit;
  cursor: pointer;
}

.conversation-item:hover {
  background: rgba(47, 107, 255, 0.05);
}

.conversation-item.active {
  background: rgba(47, 107, 255, 0.09);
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
  font-size: 10.5px;
  color: var(--app-muted);
}

.side-empty {
  padding: 10px 4px;
  font-size: 11.5px;
  color: var(--app-muted);
  line-height: 1.6;
}

.more-button {
  margin: 4px 0;
}

.chat-head {
  flex: 0 0 auto;
  padding: 10px 14px;
  border-bottom: 1px solid var(--app-border);
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  flex-wrap: wrap;
}

.chat-title {
  min-width: 0;
}

.chat-title-row {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
}

.session-title {
  font-size: 13.5px;
  font-weight: 650;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  max-width: 420px;
}

.session-sub {
  margin-top: 3px;
  font-size: 10.5px;
  color: var(--app-muted);
}

.status-pill {
  font-size: 10px;
  padding: 2px 8px;
  border-radius: 999px;
  background: #f1f4f9;
  color: var(--app-muted);
  flex: 0 0 auto;
}

.status-pill.live {
  background: rgba(47, 107, 255, 0.1);
  color: var(--el-color-primary);
}

.status-pill.done {
  background: rgba(34, 197, 94, 0.12);
  color: #15803d;
}

.status-pill.error {
  background: rgba(220, 68, 70, 0.1);
  color: var(--el-color-danger);
}

.status-pill.queue {
  background: rgba(230, 162, 60, 0.14);
  color: #b45309;
}

.stream-dot {
  width: 7px;
  height: 7px;
  border-radius: 50%;
  background: #22c55e;
  box-shadow: 0 0 0 3px rgba(34, 197, 94, 0.16);
}

.chat-actions {
  display: flex;
  align-items: center;
  gap: 8px;
}

.chat-scroll {
  flex: 1 1 auto;
  min-height: 0;
  overflow-y: auto;
  padding: 16px 16px 8px;
  background: linear-gradient(180deg, #ffffff 0%, #fbfcff 100%);
}

.chat-error {
  margin-bottom: 10px;
}

.empty-chat {
  height: 100%;
  min-height: 220px;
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
  max-width: 430px;
  font-size: 12px;
  color: var(--app-muted);
  line-height: 1.7;
}

.message-artifacts {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.tool-stack {
  margin-top: 10px;
  padding-top: 10px;
  border-top: 1px dashed var(--app-border);
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.tool-stack-title {
  font-size: 11px;
  font-weight: 650;
  color: var(--app-muted);
  letter-spacing: 0.4px;
}

.composer {
  flex: 0 0 auto;
  border-top: 1px solid var(--app-border);
  padding: 10px 14px 12px;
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
  gap: 10px;
}

.composer-left {
  display: flex;
  align-items: center;
  gap: 10px;
  min-width: 0;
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

.chat-right {
  min-width: 0;
}

.right-head {
  flex: 0 0 auto;
  padding: 10px 12px;
  border-bottom: 1px solid var(--app-border);
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.right-title {
  font-size: 13px;
  font-weight: 650;
}

.right-head-actions {
  display: flex;
  align-items: center;
  gap: 6px;
}

.right-count {
  font-size: 10.5px;
  color: var(--app-muted);
}

.right-body {
  flex: 1 1 auto;
  min-height: 0;
  overflow-y: auto;
  padding: 12px;
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.right-empty {
  padding: 18px 6px;
  font-size: 12px;
  color: var(--app-muted);
  line-height: 1.7;
  text-align: center;
}

.right-hint {
  font-size: 10.5px;
  color: var(--app-muted);
  padding: 2px 2px 0;
  line-height: 1.6;
}

@media (max-width: 1320px) {
  .chat-page {
    grid-template-columns: 244px minmax(0, 1fr) 310px;
  }
}

@media (max-width: 1180px) {
  .chat-page {
    grid-template-columns: 230px minmax(0, 1fr);
  }

  .chat-right {
    display: none;
    position: fixed;
    top: 56px;
    right: 0;
    bottom: 0;
    width: min(100vw, 560px);
    z-index: 400;
    border-radius: 0;
    border-left: 1px solid var(--app-border);
    box-shadow: -8px 0 30px rgba(15, 23, 42, 0.16);
  }

  .chat-right.open {
    display: flex;
  }
}

@media (max-width: 780px) {
  .chat-page {
    grid-template-columns: 1fr;
    height: auto;
    min-height: calc(100vh - 56px);
    overflow-y: auto;
  }

  .chat-side {
    max-height: 300px;
  }

  .chat-main {
    min-height: 620px;
  }

  .session-title {
    max-width: 210px;
  }

  .chat-right {
    top: 0;
    width: 100vw;
  }
}
</style>
