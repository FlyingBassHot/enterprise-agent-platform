<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue'
import { useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import { ArrowLeft, Clock, Delete, EditPen, Plus, Refresh, Search } from '@element-plus/icons-vue'
import PageHeader from '@shared/components/PageHeader.vue'
import { formatDate, shortId } from '@shared/utils/format'
import { describeError, httpStatus } from '@own/api/client'
import { memoryApi } from '@own/api/user'
import type {
  MemoryConsolidationRun,
  MemoryDetail,
  MemoryInfo,
  MemoryKind,
  MemoryScope,
  MemorySettings,
  MemorySource,
  MemoryStats,
  MemoryVersion,
} from '@own/types'

type TagType = 'success' | 'warning' | 'danger' | 'info'

const KIND_OPTIONS: Array<{ value: MemoryKind; label: string; type: TagType }> = [
  { value: 'fact', label: '事实', type: 'info' },
  { value: 'preference', label: '偏好', type: 'success' },
  { value: 'goal', label: '目标', type: 'warning' },
  { value: 'profile', label: '画像', type: 'danger' },
]

const SCOPE_OPTIONS: Array<{
  value: MemoryScope
  label: string
  type: TagType
  hint: string
}> = [
  {
    value: 'user',
    label: '用户级',
    type: 'success',
    hint: '该用户的所有 Agent 可读',
  },
  {
    value: 'workspace',
    label: '工作区级',
    type: 'warning',
    hint: '该工作区中获授权的 Agent 可读',
  },
  {
    value: 'agent',
    label: 'Agent 级',
    type: 'info',
    hint: '仅该 Agent 可读',
  },
]

const SCOPE_RANK: Record<MemoryScope, number> = { agent: 0, workspace: 1, user: 2 }

const router = useRouter()

const memories = ref<MemoryInfo[]>([])
const stats = ref<MemoryStats | null>(null)
const settings = ref<MemorySettings>({
  read_enabled: true,
  write_enabled: true,
  share_user: false,
  share_workspace: false,
})
const filters = reactive<{
  query: string
  kind: MemoryKind | ''
  scope: MemoryScope | ''
  status: '' | 'active' | 'conflicted' | 'archived' | 'deleted'
}>({
  query: '',
  kind: '',
  scope: '',
  status: '',
})

const STATUS_OPTIONS = [
  { value: '', label: '全部状态' },
  { value: 'active', label: '正常' },
  { value: 'conflicted', label: '待确认冲突' },
  { value: 'archived', label: '已归档' },
  { value: 'deleted', label: '已删除' },
] as const

const STATUS_LABELS: Record<string, string> = {
  active: '正常',
  conflicted: '冲突待确认',
  archived: '已归档',
  deleted: '已删除',
}

const loading = ref(false)
const statsLoading = ref(false)
const settingsSaving = ref(false)
const error = ref('')
const metaError = ref('')
const deletingId = ref('')
const clearing = ref(false)

const versionsDrawerVisible = ref(false)
const versionMemory = ref<MemoryInfo | null>(null)
const versionDetail = ref<MemoryDetail | null>(null)
const conflictMemories = ref<MemoryDetail[]>([])
const versions = ref<MemoryVersion[]>([])
const sources = ref<MemorySource[]>([])
const historyLoading = ref(false)
const historyError = ref('')

const resolveVisible = ref(false)
const resolveMemoryTarget = ref<MemoryInfo | null>(null)
const resolveAction = ref<'accept' | 'reject' | 'merge'>('accept')
const resolveSupersedes = ref('')
const resolveMergedContent = ref('')
const resolving = ref(false)

const consolidating = ref(false)
const consolidationVisible = ref(false)
const consolidationRuns = ref<MemoryConsolidationRun[]>([])
const consolidationLoading = ref(false)
const consolidationError = ref('')

const dialogVisible = ref(false)
const editingId = ref('')
const editingScope = ref<MemoryScope>('user')
const saving = ref(false)
const form = reactive<{
  content: string
  kind: MemoryKind
  confidence: number
  scope: MemoryScope
  workspace_id: string
  agent_id: string
}>({
  content: '',
  kind: 'fact',
  confidence: 0.8,
  scope: 'user',
  workspace_id: '',
  agent_id: '',
})

const total = computed(() => stats.value?.total ?? memories.value.length)
const hasFilters = computed(() =>
  Boolean(filters.query.trim() || filters.kind || filters.scope || filters.status),
)

const filteredMemories = computed(() => {
  if (!filters.status) return memories.value
  return memories.value.filter((memory) => memoryStatus(memory) === filters.status)
})

const conflictCount = computed(() => conflictMemories.value.length)
const dialogTitle = computed(() => (editingId.value ? '编辑记忆' : '新增记忆'))
const widening = computed(
  () => Boolean(editingId.value) && isScopeWidening(editingScope.value, form.scope),
)
const scopeHint = computed(() => scopeOption(form.scope)?.hint || '')
const scopeShareRequirement = computed(() => {
  if (form.scope === 'user') {
    return { label: '跨 Agent 共享', enabled: settings.value.share_user }
  }
  if (form.scope === 'workspace') {
    return { label: '工作区共享', enabled: settings.value.share_workspace }
  }
  return null
})
const workspaceOptions = computed(() => {
  const ids = new Set<string>()
  for (const memory of memories.value) {
    if (memory.workspace_id) ids.add(memory.workspace_id)
  }
  if (form.workspace_id) ids.add(form.workspace_id)
  return Array.from(ids)
})
const agentOptions = computed(() => {
  const ids = new Set<string>()
  for (const memory of memories.value) {
    if (memory.agent_id) ids.add(memory.agent_id)
    if (memory.source_agent_id) ids.add(memory.source_agent_id)
  }
  if (form.agent_id) ids.add(form.agent_id)
  return Array.from(ids)
})

function kindOption(kind: string) {
  return KIND_OPTIONS.find((option) => option.value === kind)
}

function kindLabel(kind: string): string {
  return kindOption(kind)?.label || kind || '未知'
}

function kindTagType(kind: string): TagType {
  return kindOption(kind)?.type || 'info'
}

function scopeOption(scope: MemoryScope) {
  return SCOPE_OPTIONS.find((option) => option.value === scope)
}

function scopeLabel(scope: MemoryScope | null | undefined): string {
  return scopeOption(memoryScopeOf(scope))?.label || '用户级'
}

function scopeTagType(scope: MemoryScope | null | undefined): TagType {
  return scopeOption(memoryScopeOf(scope))?.type || 'success'
}

function memoryStatus(memory: MemoryInfo): string {
  return memory.status || 'active'
}

function statusLabel(status: string): string {
  return STATUS_LABELS[status] || status
}

function statusTagType(status: string): 'success' | 'warning' | 'danger' | 'info' {
  if (status === 'active') return 'success'
  if (status === 'conflicted') return 'warning'
  if (status === 'deleted') return 'danger'
  return 'info'
}

function memoryScopeOf(scope: MemoryScope | null | undefined): MemoryScope {
  return scope === 'workspace' || scope === 'agent' ? scope : 'user'
}

function memoryScope(memory: MemoryInfo): MemoryScope {
  return memoryScopeOf(memory.scope)
}

function scopeCount(scope: MemoryScope): number {
  const value = stats.value?.by_scope?.[scope]
  if (typeof value === 'number') return value
  return memories.value.filter((memory) => memoryScope(memory) === scope).length
}

function sourceAgentId(memory: MemoryInfo): string {
  if (memory.source_agent_id) return memory.source_agent_id
  return memoryScope(memory) === 'user' ? memory.agent_id || '' : ''
}

function sourceSessionId(memory: MemoryInfo): string {
  return memory.source_session_id || memory.conversation_id || ''
}

function scopeShareText(memory: MemoryInfo): string {
  const scope = memoryScope(memory)
  if (scope === 'user') return '该用户所有 Agent'
  if (scope === 'workspace') {
    return memory.workspace_id ? `工作区 ${shortId(memory.workspace_id)}` : '仅授权工作区'
  }
  return memory.agent_id ? `仅 Agent ${shortId(memory.agent_id)}` : '仅该 Agent'
}

function isScopeWidening(from: MemoryScope, to: MemoryScope): boolean {
  return SCOPE_RANK[to] > SCOPE_RANK[from]
}

function scopeImpact(scope: MemoryScope): string {
  if (scope === 'user') return '该用户的所有 Agent 都可以读取这条记忆。'
  if (scope === 'workspace') return '该工作区中获授权的 Agent 都可以读取这条记忆。'
  return '仅该 Agent 可以读取这条记忆。'
}

function clampConfidence(value: number): number {
  if (!Number.isFinite(value)) return 0
  return Math.min(1, Math.max(0, value))
}

function confidencePercent(value: number): number {
  return Math.round(clampConfidence(value) * 100)
}

function formatConfidence(value: number): string {
  return `${confidencePercent(value)}%`
}

function listParams() {
  return {
    query: filters.query.trim() || undefined,
    kind: filters.kind || undefined,
    scope: filters.scope || undefined,
  }
}

function backendDetail(err: unknown): string {
  if (typeof err !== 'object' || err === null || !('response' in err)) return ''
  const response = err.response
  if (typeof response !== 'object' || response === null || !('data' in response)) return ''
  const payload = response.data
  if (typeof payload === 'string') return payload
  if (!payload || typeof payload !== 'object') return ''
  let detail: unknown
  if ('detail' in payload) detail = payload.detail
  else if ('message' in payload) detail = payload.message
  else if ('error' in payload) detail = payload.error
  if (typeof detail === 'string') return detail
  if (Array.isArray(detail)) {
    return detail
      .map((item) => {
        if (typeof item === 'string') return item
        if (item && typeof item === 'object' && 'msg' in item) return String(item.msg || '')
        return ''
      })
      .filter(Boolean)
      .join('；')
  }
  return ''
}

function mutationFailed(err: unknown, action: string) {
  const status = httpStatus(err)
  const reason =
    status === 422
      ? '请求不符合作用域规则'
      : status === 403
        ? '没有权限在该作用域操作'
        : ''
  const detail = backendDetail(err) || describeError(err)
  ElMessage.error(`${action}失败${reason ? `（${reason}）` : ''}：${detail}`)
}

async function load() {
  loading.value = true
  error.value = ''
  try {
    memories.value = await memoryApi.list(listParams())
  } catch (err) {
    memories.value = []
    error.value = describeError(err)
  } finally {
    loading.value = false
  }
}

function mergeSettings(next: Partial<MemorySettings>, base = settings.value): MemorySettings {
  return {
    read_enabled: next.read_enabled ?? base.read_enabled,
    write_enabled: next.write_enabled ?? base.write_enabled,
    share_user: next.share_user ?? base.share_user,
    share_workspace: next.share_workspace ?? base.share_workspace,
  }
}

async function loadMeta() {
  statsLoading.value = true
  metaError.value = ''
  try {
    const [nextStats, nextSettings] = await Promise.all([
      memoryApi.stats(),
      memoryApi.getSettings(),
    ])
    stats.value = nextStats
    settings.value = mergeSettings(nextSettings)
  } catch (err) {
    metaError.value = describeError(err)
  } finally {
    statsLoading.value = false
  }
}

function refreshAll() {
  return Promise.all([load(), loadMeta(), loadConflicts()])
}

async function loadConflicts() {
  try {
    conflictMemories.value = await memoryApi.conflicts(200)
  } catch {
    conflictMemories.value = []
  }
}

function resetFilters() {
  filters.query = ''
  filters.kind = ''
  filters.scope = ''
  filters.status = ''
  void load()
}

function openCreate() {
  editingId.value = ''
  editingScope.value = 'user'
  form.content = ''
  form.kind = 'fact'
  form.confidence = 0.8
  form.scope = 'user'
  form.workspace_id = ''
  form.agent_id = ''
  dialogVisible.value = true
}

function openEdit(memory: MemoryInfo) {
  editingId.value = memory.id
  editingScope.value = memoryScope(memory)
  form.content = memory.content
  form.kind = memory.kind
  form.confidence = clampConfidence(memory.confidence)
  form.scope = memoryScope(memory)
  form.workspace_id = memory.workspace_id || ''
  form.agent_id = memory.agent_id || ''
  dialogVisible.value = true
}

async function ensureShareForScope(scope: MemoryScope): Promise<boolean> {
  if (scope === 'agent' || metaError.value) return true
  const key = scope === 'user' ? 'share_user' : 'share_workspace'
  if (settings.value[key]) return true
  const label = scope === 'user' ? '跨 Agent 共享' : '工作区共享'
  try {
    await ElMessageBox.confirm(
      `保存${scopeLabel(scope)}记忆需要开启「${label}」。是否开启并继续保存？`,
      `开启${label}`,
      {
        confirmButtonText: '开启并保存',
        cancelButtonText: '取消',
        type: 'warning',
      },
    )
  } catch {
    return false
  }
  settingsSaving.value = true
  const next = { ...settings.value, [key]: true }
  try {
    const saved = await memoryApi.updateSettings(next)
    settings.value = mergeSettings(saved, next)
    ElMessage.success(`已开启${label}`)
    return true
  } catch (err) {
    mutationFailed(err, `开启${label}`)
    return false
  } finally {
    settingsSaving.value = false
  }
}

async function saveMemory() {
  const content = form.content.trim()
  if (!content) {
    ElMessage.warning('请输入记忆内容')
    return
  }
  const workspaceId = form.workspace_id.trim()
  const agentId = form.agent_id.trim()
  if (form.scope === 'workspace' && !workspaceId) {
    ElMessage.warning('工作区级记忆需要填写文件根 ID')
    return
  }
  if (form.scope === 'agent' && !agentId) {
    ElMessage.warning('Agent 级记忆需要填写 Agent ID')
    return
  }
  if (widening.value) {
    try {
      await ElMessageBox.confirm(
        `当前作用域为「${scopeLabel(editingScope.value)}」，保存后将扩大为「${scopeLabel(form.scope)}」。` +
          `${scopeImpact(form.scope)}确定继续吗？`,
        '扩大记忆作用域',
        {
          confirmButtonText: '确认扩大',
          cancelButtonText: '取消',
          type: 'warning',
        },
      )
    } catch {
      return
    }
  }
  if (!(await ensureShareForScope(form.scope))) return

  const payload = {
    content,
    kind: form.kind,
    confidence: clampConfidence(form.confidence),
    scope: form.scope,
    workspace_id: form.scope === 'workspace' ? workspaceId : null,
    agent_id: form.scope === 'agent' ? agentId : null,
    confirm_scope: widening.value,
  }
  saving.value = true
  try {
    if (editingId.value) {
      await memoryApi.update(editingId.value, payload)
      ElMessage.success('记忆已更新')
    } else {
      await memoryApi.create(payload)
      ElMessage.success('记忆已新增')
    }
    dialogVisible.value = false
    await refreshAll()
  } catch (err) {
    mutationFailed(err, editingId.value ? '更新记忆' : '新增记忆')
  } finally {
    saving.value = false
  }
}

async function removeMemory(memory: MemoryInfo) {
  const preview = memory.content.length > 80 ? `${memory.content.slice(0, 80)}…` : memory.content
  try {
    await ElMessageBox.confirm(`确定删除这条记忆吗？\n\n「${preview}」`, '删除记忆', {
      confirmButtonText: '删除',
      cancelButtonText: '取消',
      type: 'warning',
    })
  } catch {
    return
  }
  deletingId.value = memory.id
  try {
    await memoryApi.remove(memory.id)
    memories.value = memories.value.filter((item) => item.id !== memory.id)
    conflictMemories.value = conflictMemories.value.filter((item) => item.id !== memory.id)
    ElMessage.success('记忆已删除')
    await loadMeta()
  } catch (err) {
    mutationFailed(err, '删除记忆')
  } finally {
    deletingId.value = ''
  }
}

async function clearMemories() {
  const scopeText = filters.scope ? `「${scopeLabel(filters.scope)}」范围` : '全部作用域'
  const condition = filters.query.trim() || filters.kind ? '（并匹配当前搜索与类型筛选）' : ''
  try {
    await ElMessageBox.confirm(
      `确定清空${scopeText}下${condition}的长期记忆吗？该操作不可撤销。`,
      '清空长期记忆',
      {
        confirmButtonText: '确认清空',
        cancelButtonText: '取消',
        type: 'warning',
      },
    )
  } catch {
    return
  }
  clearing.value = true
  try {
    await memoryApi.clear(listParams())
    await refreshAll()
    ElMessage.success('长期记忆已清空')
  } catch (err) {
    mutationFailed(err, '清空长期记忆')
  } finally {
    clearing.value = false
  }
}

async function archiveMemory(memory: MemoryInfo) {
  try {
    await ElMessageBox.confirm(
      `归档后该记忆将停止被召回，但历史版本会保留。确定归档吗？\n\n「${memory.content.slice(0, 80)}」`,
      '归档记忆',
      { confirmButtonText: '归档', cancelButtonText: '取消', type: 'warning' },
    )
  } catch {
    return
  }
  deletingId.value = memory.id
  try {
    const updated = await memoryApi.archive(memory.id)
    replaceMemory(updated)
    void loadConflicts()
    ElMessage.success('记忆已归档')
  } catch (err) {
    mutationFailed(err, '归档记忆')
  } finally {
    deletingId.value = ''
  }
}

function openResolve(memory: MemoryInfo) {
  resolveMemoryTarget.value = memory
  resolveAction.value = 'accept'
  resolveSupersedes.value = memory.superseded_by || ''
  resolveMergedContent.value = memory.content
  resolveVisible.value = true
}

async function submitResolve() {
  const memory = resolveMemoryTarget.value
  if (!memory || resolving.value) return
  resolving.value = true
  try {
    const payload: {
      resolution: 'accept' | 'reject' | 'merge'
      supersedes?: string
      merged_content?: string
    } = {
      resolution: resolveAction.value,
    }
    if (resolveAction.value === 'accept' && resolveSupersedes.value.trim()) {
      payload.supersedes = resolveSupersedes.value.trim()
    }
    if (resolveAction.value === 'merge') {
      const merged = resolveMergedContent.value.trim()
      if (merged.length < 3) {
        ElMessage.warning('合并内容至少需要 3 个字符')
        return
      }
      payload.merged_content = merged
    }
    const updated = await memoryApi.resolve(memory.id, payload)
    replaceMemory(updated)
    void loadConflicts()
    resolveVisible.value = false
    ElMessage.success('冲突已处理')
  } catch (err) {
    mutationFailed(err, '处理冲突')
  } finally {
    resolving.value = false
  }
}

function replaceMemory(updated: MemoryInfo) {
  const index = memories.value.findIndex((item) => item.id === updated.id)
  if (index >= 0) memories.value[index] = updated
  else memories.value.unshift(updated)
}

async function openHistory(memory: MemoryInfo) {
  versionMemory.value = memory
  versionDetail.value = null
  versionsDrawerVisible.value = true
  historyLoading.value = true
  historyError.value = ''
  versions.value = []
  sources.value = []
  const [detailResult, versionResult, sourceResult] = await Promise.allSettled([
    memoryApi.detail(memory.id),
    memoryApi.versions(memory.id),
    memoryApi.sources(memory.id),
  ])
  if (detailResult.status === 'fulfilled') versionDetail.value = detailResult.value
  if (versionResult.status === 'fulfilled') versions.value = versionResult.value
  else historyError.value = describeError(versionResult.reason)
  if (sourceResult.status === 'fulfilled') sources.value = sourceResult.value
  historyLoading.value = false
}

async function loadConsolidationRuns() {
  consolidationLoading.value = true
  consolidationError.value = ''
  try {
    consolidationRuns.value = await memoryApi.consolidationRuns({ limit: 20 })
  } catch (err) {
    consolidationRuns.value = []
    consolidationError.value = describeError(err)
  } finally {
    consolidationLoading.value = false
  }
}

function openConsolidation() {
  consolidationVisible.value = true
  void loadConsolidationRuns()
}

async function runConsolidation() {
  if (consolidating.value) return
  try {
    await ElMessageBox.confirm(
      '立即整理会召回当前用户的记忆候选，判断重复、补充、更新、归档与冲突。该过程会消耗模型额度。',
      '立即整理长期记忆',
      { confirmButtonText: '开始整理', cancelButtonText: '取消', type: 'warning' },
    )
  } catch {
    return
  }
  consolidating.value = true
  try {
    await memoryApi.consolidate(filters.scope ? { scope: filters.scope } : {})
    ElMessage.success('整理任务已创建，完成后可在整理记录中查看结果')
    await loadConsolidationRuns()
  } catch (err) {
    mutationFailed(err, '创建整理任务')
  } finally {
    consolidating.value = false
  }
}

async function persistSettings() {
  const previous = { ...settings.value }
  settingsSaving.value = true
  metaError.value = ''
  try {
    const next = await memoryApi.updateSettings({ ...settings.value })
    settings.value = mergeSettings(next, previous)
    ElMessage.success('记忆共享设置已更新')
  } catch (err) {
    settings.value = previous
    metaError.value = describeError(err)
    mutationFailed(err, '保存记忆设置')
  } finally {
    settingsSaving.value = false
  }
}

onMounted(() => {
  void refreshAll()
})
</script>

<template>
  <div class="memory-page">
    <div class="page-inner">
      <PageHeader
        title="长期记忆"
        subtitle="查看并管理 Agent 在后续对话中会引用的长期事实、偏好、目标与画像"
      >
        <template #actions>
          <el-button :icon="ArrowLeft" @click="router.push('/chat')">返回对话</el-button>
          <el-button :icon="Refresh" :loading="loading" @click="refreshAll">刷新</el-button>
          <el-button
            :icon="Clock"
            :loading="consolidating"
            @click="openConsolidation"
          >
            整理记录
          </el-button>
          <el-button type="primary" plain :icon="Refresh" :loading="consolidating" @click="runConsolidation">
            立即整理
          </el-button>
          <el-button type="primary" :icon="Plus" @click="openCreate">新增记忆</el-button>
          <el-button
            type="danger"
            plain
            :icon="Delete"
            :disabled="loading"
            :loading="clearing"
            @click="clearMemories"
          >
            清空
          </el-button>
        </template>
      </PageHeader>

      <el-alert
        type="info"
        :closable="false"
        show-icon
        title="用户级记忆仅对你可见；工作区级与 Agent 级记忆会在对应授权范围内共享。关闭读取或写入开关后立即生效。"
      />

      <el-alert v-if="metaError" type="warning" :closable="false" show-icon :title="`统计与设置加载失败：${metaError}`">
        <el-button link type="primary" @click="loadMeta">重试</el-button>
      </el-alert>

      <el-alert v-if="error" type="error" :closable="false" show-icon :title="error">
        <el-button link type="primary" @click="load">重试</el-button>
      </el-alert>

      <section v-loading="statsLoading" class="overview">
        <div class="stat-grid">
          <article class="card stat-card">
            <span class="stat-label">记忆总数</span>
            <strong class="stat-value">{{ total }}</strong>
          </article>
          <article v-for="option in SCOPE_OPTIONS" :key="option.value" class="card stat-card">
            <span class="stat-label">{{ option.label }}</span>
            <strong class="stat-value">{{ scopeCount(option.value) }}</strong>
          </article>
          <article class="card stat-card">
            <span class="stat-label">最近更新</span>
            <strong class="stat-value stat-time">{{ formatDate(stats?.last_updated_at) }}</strong>
          </article>
        </div>

        <div class="card settings-card">
          <div class="settings-head">
            <span class="settings-title">记忆开关与共享</span>
            <el-tag v-if="settingsSaving" size="small" type="info">保存中…</el-tag>
          </div>
          <div class="switch-row">
            <div class="switch-copy">
              <div class="switch-label">读取记忆</div>
              <div class="switch-hint muted">对话开始时注入相关记忆</div>
            </div>
            <el-switch
              v-model="settings.read_enabled"
              :loading="settingsSaving"
              :disabled="settingsSaving"
              @change="persistSettings"
            />
          </div>
          <div class="switch-row">
            <div class="switch-copy">
              <div class="switch-label">写入记忆</div>
              <div class="switch-hint muted">对话结束后自动提取新记忆</div>
            </div>
            <el-switch
              v-model="settings.write_enabled"
              :loading="settingsSaving"
              :disabled="settingsSaving"
              @change="persistSettings"
            />
          </div>
          <div class="switch-row">
            <div class="switch-copy">
              <div class="switch-label">跨 Agent 共享</div>
              <div class="switch-hint muted">允许该用户的所有 Agent 读取用户级记忆</div>
            </div>
            <el-switch
              v-model="settings.share_user"
              :loading="settingsSaving"
              :disabled="settingsSaving"
              @change="persistSettings"
            />
          </div>
          <div class="switch-row">
            <div class="switch-copy">
              <div class="switch-label">工作区共享</div>
              <div class="switch-hint muted">允许该工作区授权 Agent 读取工作区级记忆</div>
            </div>
            <el-switch
              v-model="settings.share_workspace"
              :loading="settingsSaving"
              :disabled="settingsSaving"
              @change="persistSettings"
            />
          </div>
        </div>
      </section>

      <div class="card filter-bar">
        <el-input
          v-model="filters.query"
          class="filter-search"
          placeholder="搜索记忆内容"
          clearable
          :prefix-icon="Search"
          @keyup.enter="load"
          @clear="load"
        />
        <el-select
          v-model="filters.scope"
          class="filter-scope"
          placeholder="全部作用域"
          clearable
          @change="load"
        >
          <el-option label="全部作用域" value="" />
          <el-option
            v-for="option in SCOPE_OPTIONS"
            :key="option.value"
            :label="option.label"
            :value="option.value"
          />
        </el-select>
        <el-select
          v-model="filters.status"
          class="filter-scope"
          placeholder="全部状态"
          @change="load"
        >
          <el-option
            v-for="option in STATUS_OPTIONS"
            :key="option.value"
            :label="option.label"
            :value="option.value"
          />
        </el-select>
        <el-select
          v-model="filters.kind"
          class="filter-kind"
          placeholder="全部类型"
          clearable
          @change="load"
        >
          <el-option
            v-for="option in KIND_OPTIONS"
            :key="option.value"
            :label="option.label"
            :value="option.value"
          />
        </el-select>
        <el-button type="primary" :icon="Search" :loading="loading" @click="load">查询</el-button>
        <el-button :disabled="!hasFilters" @click="resetFilters">重置</el-button>
      </div>

      <el-alert
        v-if="conflictCount"
        type="warning"
        :closable="false"
        show-icon
        :title="`有 ${conflictCount} 条记忆处于冲突待确认状态`"
        description="冲突不会自动合并；请在操作列处理，选择接受、驳回或归档。"
      >
        <el-button link type="primary" @click="filters.status = 'conflicted'; load()">
          只看冲突
        </el-button>
      </el-alert>

      <div class="card table-card">
        <el-table
          v-loading="loading"
          :data="filteredMemories"
          row-key="id"
          empty-text="暂无长期记忆"
        >
          <el-table-column label="状态" width="116">
            <template #default="{ row }">
              <el-tag size="small" effect="light" round :type="statusTagType(memoryStatus(row))">
                {{ statusLabel(memoryStatus(row)) }}
              </el-tag>
            </template>
          </el-table-column>

          <el-table-column label="作用域" width="96">
            <template #default="{ row }">
              <el-tag size="small" effect="light" round :type="scopeTagType(row.scope)">
                {{ scopeLabel(row.scope) }}
              </el-tag>
            </template>
          </el-table-column>

          <el-table-column label="类型" width="88">
            <template #default="{ row }">
              <el-tag size="small" effect="plain" round :type="kindTagType(row.kind)">
                {{ kindLabel(row.kind) }}
              </el-tag>
            </template>
          </el-table-column>

          <el-table-column label="内容" min-width="280">
            <template #default="{ row }">
              <div class="memory-content">{{ row.content }}</div>
              <div v-if="row.summary" class="memory-summary muted">{{ row.summary }}</div>
            </template>
          </el-table-column>

          <el-table-column label="置信度" width="104">
            <template #default="{ row }">
              <el-progress
                :percentage="confidencePercent(row.confidence)"
                :stroke-width="7"
                :show-text="false"
              />
              <span class="muted confidence">{{ confidencePercent(row.confidence) }}%</span>
            </template>
          </el-table-column>

          <el-table-column label="来源" width="190">
            <template #default="{ row }">
              <div
                v-if="sourceAgentId(row)"
                class="source-line mono"
                :title="sourceAgentId(row)"
              >
                来源 Agent {{ shortId(sourceAgentId(row)) }}
              </div>
              <div
                v-if="sourceSessionId(row)"
                class="source-line mono muted"
                :title="sourceSessionId(row)"
              >
                来源会话 {{ shortId(sourceSessionId(row)) }}
              </div>
              <span v-if="!sourceAgentId(row) && !sourceSessionId(row)" class="muted">—</span>
            </template>
          </el-table-column>

          <el-table-column label="共享范围" width="170">
            <template #default="{ row }">
              <div class="source-line">{{ scopeShareText(row) }}</div>
              <div
                v-if="memoryScope(row) === 'workspace' && row.workspace_id"
                class="source-line mono muted"
                :title="row.workspace_id"
              >
                文件根 {{ shortId(row.workspace_id) }}
              </div>
            </template>
          </el-table-column>

          <el-table-column label="更新时间" width="165">
            <template #default="{ row }">
              {{ formatDate(row.updated_at || row.created_at) }}
            </template>
          </el-table-column>

          <el-table-column label="操作" width="250" fixed="right">
            <template #default="{ row }">
              <el-button link type="primary" :icon="Clock" @click="openHistory(row)">
                历史
              </el-button>
              <el-button
                v-if="memoryStatus(row) === 'conflicted'"
                link
                type="warning"
                @click="openResolve(row)"
              >
                处理冲突
              </el-button>
              <el-button
                v-if="memoryStatus(row) === 'active'"
                link
                type="primary"
                :icon="EditPen"
                @click="openEdit(row)"
              >
                编辑
              </el-button>
              <el-button
                v-if="memoryStatus(row) === 'active'"
                link
                type="info"
                :loading="deletingId === row.id"
                @click="archiveMemory(row)"
              >
                归档
              </el-button>
              <el-button
                v-if="memoryStatus(row) !== 'deleted'"
                link
                type="danger"
                :loading="deletingId === row.id"
                @click="removeMemory(row)"
              >
                删除
              </el-button>
            </template>
          </el-table-column>

          <template #empty>
            <el-empty
              :image-size="90"
              :description="
                hasFilters
                  ? '没有符合筛选条件的记忆'
                  : '暂无长期记忆，新增一条或在对话中让 Agent 记住你的偏好'
              "
            >
              <el-button v-if="hasFilters" @click="resetFilters">清除筛选</el-button>
            </el-empty>
          </template>
        </el-table>
      </div>
    </div>

    <el-dialog v-model="dialogVisible" :title="dialogTitle" width="560px" append-to-body>
      <el-form label-position="top" @submit.prevent>
        <el-form-item label="记忆内容" required>
          <el-input
            v-model="form.content"
            type="textarea"
            :rows="4"
            maxlength="2000"
            show-word-limit
            placeholder="例如：用户偏好简洁、带示例的技术回答"
          />
        </el-form-item>
        <el-form-item label="类型">
          <el-select v-model="form.kind" class="dialog-kind">
            <el-option
              v-for="option in KIND_OPTIONS"
              :key="option.value"
              :label="option.label"
              :value="option.value"
            />
          </el-select>
        </el-form-item>
        <el-form-item label="作用域">
          <div class="scope-field">
            <el-radio-group v-model="form.scope">
              <el-radio-button
                v-for="option in SCOPE_OPTIONS"
                :key="option.value"
                :value="option.value"
              >
                {{ option.label }}
              </el-radio-button>
            </el-radio-group>
            <div class="scope-hint muted">{{ scopeHint }}</div>
          </div>
        </el-form-item>
        <el-form-item v-if="form.scope === 'workspace'" label="文件根 ID（管理员分配）">
          <el-select
            v-model="form.workspace_id"
            class="dialog-kind"
            filterable
            allow-create
            default-first-option
            clearable
            placeholder="选择已有工作区或输入文件根 ID"
          >
            <el-option v-for="id in workspaceOptions" :key="id" :label="id" :value="id" />
          </el-select>
          <div class="scope-hint muted">
            用户端暂无文件根列表接口，可从已有记忆选择或输入管理员分配的 ID。
          </div>
        </el-form-item>
        <el-form-item v-if="form.scope === 'agent'" label="Agent ID">
          <el-select
            v-model="form.agent_id"
            class="dialog-kind"
            filterable
            allow-create
            default-first-option
            clearable
            placeholder="选择已有 Agent 或输入 Agent ID"
          >
            <el-option v-for="id in agentOptions" :key="id" :label="id" :value="id" />
          </el-select>
        </el-form-item>
        <el-form-item label="置信度">
          <div class="confidence-field">
            <el-slider
              v-model="form.confidence"
              :min="0"
              :max="1"
              :step="0.05"
              :format-tooltip="formatConfidence"
            />
            <span class="confidence-value">{{ formatConfidence(form.confidence) }}</span>
          </div>
        </el-form-item>
        <el-alert
          v-if="widening"
          type="warning"
          :closable="false"
          show-icon
          :title="`扩大作用域后：${scopeImpact(form.scope)}`"
        />
        <el-alert
          v-else-if="scopeShareRequirement && !scopeShareRequirement.enabled"
          type="info"
          :closable="false"
          show-icon
          :title="`保存${scopeLabel(form.scope)}记忆需要开启「${scopeShareRequirement.label}」，保存时会提示开启。`"
        />
      </el-form>
      <template #footer>
        <el-button @click="dialogVisible = false">取消</el-button>
        <el-button type="primary" :loading="saving" @click="saveMemory">
          {{ editingId ? '保存' : '添加' }}
        </el-button>
      </template>
    </el-dialog>

    <el-drawer
      v-model="versionsDrawerVisible"
      :title="`记忆历史${versionMemory ? ' · ' + shortId(versionMemory.id) : ''}`"
      size="640px"
    >
      <div v-loading="historyLoading" class="history-stack">
        <el-descriptions v-if="versionDetail" :column="2" border size="small">
          <el-descriptions-item label="状态">{{ versionDetail.status }}</el-descriptions-item>
          <el-descriptions-item label="索引状态">{{ versionDetail.index_status || '-' }}</el-descriptions-item>
          <el-descriptions-item label="内容版本">{{ versionDetail.content_version ?? '-' }}</el-descriptions-item>
          <el-descriptions-item label="观察次数">{{ versionDetail.observation_count ?? '-' }}</el-descriptions-item>
          <el-descriptions-item label="主体">
            {{ versionDetail.subject_type || 'user' }}
            <template v-if="versionDetail.subject_key">:{{ versionDetail.subject_key }}</template>
          </el-descriptions-item>
          <el-descriptions-item label="属性">{{ versionDetail.attribute_key || '-' }}</el-descriptions-item>
          <el-descriptions-item label="召回次数">{{ versionDetail.access_count ?? 0 }}</el-descriptions-item>
          <el-descriptions-item label="最近召回">{{ formatDate(versionDetail.last_accessed_at) }}</el-descriptions-item>
          <el-descriptions-item v-if="versionDetail.superseded_by" label="被替代为" :span="2">
            <span class="mono">{{ versionDetail.superseded_by }}</span>
          </el-descriptions-item>
        </el-descriptions>
        <el-alert
          v-if="historyError"
          type="error"
          :closable="false"
          show-icon
          :title="historyError"
        />
        <div class="history-section">
          <h4>内容版本</h4>
          <el-timeline v-if="versions.length">
            <el-timeline-item
              v-for="version in versions"
              :key="version.id"
              :timestamp="formatDate(version.created_at)"
              placement="top"
            >
              <div class="version-head">
                <el-tag size="small" effect="plain" round>
                  {{ version.action }}
                </el-tag>
                <span class="muted mono">rev {{ version.revision }}</span>
                <el-tag size="small" effect="light" round>{{ version.kind }}</el-tag>
                <span class="muted">{{ version.actor_type }}</span>
              </div>
              <p class="version-content">{{ version.content }}</p>
            </el-timeline-item>
          </el-timeline>
          <el-empty v-else :image-size="70" description="暂无版本记录" />
        </div>
        <div class="history-section">
          <h4>来源</h4>
          <el-table :data="sources" row-key="id" size="small" empty-text="暂无来源记录">
            <el-table-column label="类型" width="110" prop="source_type" />
            <el-table-column label="来源 ID" min-width="150">
              <template #default="{ row }">
                <span class="mono">{{ row.source_id || row.conversation_id || row.message_id || '-' }}</span>
              </template>
            </el-table-column>
            <el-table-column label="已验证" width="90">
              <template #default="{ row }">
                <el-tag v-if="row.verified" size="small" type="success" effect="plain">是</el-tag>
                <span v-else class="muted">-</span>
              </template>
            </el-table-column>
            <el-table-column label="时间" width="150">
              <template #default="{ row }">{{ formatDate(row.created_at) }}</template>
            </el-table-column>
          </el-table>
        </div>
      </div>
    </el-drawer>

    <el-dialog v-model="resolveVisible" title="处理记忆冲突" width="520px">
      <el-alert
        type="warning"
        :closable="false"
        show-icon
        title="冲突不会自动合并"
        description="接受：保留当前内容并转为正常；驳回：归档当前内容；归档：直接归档。被替代记录只能通过明确操作移除。"
      />
      <el-form label-position="top" class="resolve-form">
        <el-form-item label="处理方式">
          <el-radio-group v-model="resolveAction">
            <el-radio-button value="accept">接受当前</el-radio-button>
            <el-radio-button value="reject">驳回归档</el-radio-button>
            <el-radio-button value="merge">合并为新内容</el-radio-button>
          </el-radio-group>
        </el-form-item>
        <el-form-item v-if="resolveAction === 'merge'" label="合并后的正文（3–300 字）">
          <el-input
            v-model="resolveMergedContent"
            type="textarea"
            :rows="3"
            maxlength="300"
            show-word-limit
          />
        </el-form-item>
        <el-form-item v-if="resolveAction === 'accept'" label="被替代记忆 ID（可选）">
          <el-input v-model="resolveSupersedes" placeholder="接受后归档此记忆，防止重复召回" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="resolveVisible = false">取消</el-button>
        <el-button type="primary" :loading="resolving" @click="submitResolve">提交</el-button>
      </template>
    </el-dialog>

    <el-dialog v-model="consolidationVisible" title="记忆整理记录" width="860px" top="6vh">
      <div class="consolidation-head">
        <span class="muted">
          手动整理会创建持久任务；周期整理按写前、累计 50 条或每 7 天触发（后端策略）。
        </span>
        <el-button :icon="Refresh" :loading="consolidationLoading" @click="loadConsolidationRuns">
          刷新
        </el-button>
      </div>
      <el-alert
        v-if="consolidationError"
        type="error"
        :closable="false"
        show-icon
        :title="consolidationError"
      />
      <el-table
        v-loading="consolidationLoading"
        :data="consolidationRuns"
        row-key="id"
        empty-text="暂无整理记录"
      >
        <el-table-column label="状态" width="100">
          <template #default="{ row }">
            <el-tag size="small" effect="light" round>{{ row.status }}</el-tag>
          </template>
        </el-table-column>
        <el-table-column label="触发" width="90" prop="trigger" />
        <el-table-column label="候选" width="70" prop="candidate_count" />
        <el-table-column label="新增" width="64" prop="added" />
        <el-table-column label="合并" width="64" prop="merged" />
        <el-table-column label="更新" width="64" prop="updated" />
        <el-table-column label="归档" width="64" prop="archived" />
        <el-table-column label="冲突" width="64" prop="conflicted" />
        <el-table-column label="开始" width="150">
          <template #default="{ row }">{{ formatDate(row.started_at || row.created_at) }}</template>
        </el-table-column>
        <el-table-column label="错误" min-width="140">
          <template #default="{ row }">
            <span v-if="row.error" class="muted">{{ row.error }}</span>
            <span v-else class="muted">-</span>
          </template>
        </el-table-column>
      </el-table>
    </el-dialog>
  </div>
</template>

<style scoped>
.memory-page {
  flex: 1 1 auto;
  width: 100%;
  min-width: 0;
  padding: 24px 28px 48px;
  overflow: auto;
  background: var(--bg);
}

.page-inner {
  display: flex;
  flex-direction: column;
  gap: 14px;
  max-width: 1180px;
  margin: 0 auto;
}

.overview {
  display: grid;
  grid-template-columns: minmax(0, 1fr) 280px;
  gap: 14px;
  align-items: stretch;
}

.stat-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(130px, 1fr));
  gap: 12px;
}

.stat-card {
  display: flex;
  flex-direction: column;
  justify-content: center;
  gap: 4px;
  min-height: 78px;
  padding: 14px 16px;
}

.stat-label {
  color: var(--muted);
  font-size: 12px;
}

.stat-value {
  font-size: 22px;
  font-weight: 650;
  line-height: 1.25;
  font-variant-numeric: tabular-nums;
}

.stat-time {
  overflow: hidden;
  font-size: 13px;
  font-weight: 600;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.settings-card {
  display: flex;
  flex-direction: column;
  gap: 10px;
  padding: 14px 16px;
}

.settings-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.settings-title {
  font-size: 13px;
  font-weight: 620;
}

.switch-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
}

.switch-copy {
  min-width: 0;
}

.switch-label {
  font-size: 13px;
  line-height: 1.4;
}

.switch-hint {
  font-size: 11px;
  line-height: 1.5;
}

.filter-bar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 10px;
  padding: 12px 14px;
}

.filter-search {
  width: min(300px, 100%);
}

.filter-scope {
  width: 140px;
}

.filter-kind {
  width: 140px;
}

.table-card {
  padding: 4px 4px 8px;
  overflow: hidden;
}

.memory-content {
  font-size: 13.5px;
  line-height: 1.6;
  color: var(--app-text);
  white-space: pre-wrap;
  word-break: break-word;
}

.memory-summary {
  margin-top: 4px;
  font-size: 11.5px;
  line-height: 1.5;
  word-break: break-word;
}

.confidence {
  display: block;
  margin-top: 2px;
  font-size: 11px;
}

.source-line {
  overflow: hidden;
  font-size: 11.5px;
  line-height: 1.5;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.dialog-kind {
  width: 100%;
}

.scope-field {
  width: 100%;
}

.scope-hint {
  margin-top: 6px;
  font-size: 11.5px;
  line-height: 1.5;
}

.confidence-field {
  display: flex;
  align-items: center;
  gap: 14px;
  width: 100%;
}

.confidence-field :deep(.el-slider) {
  flex: 1 1 auto;
}

.memory-lifecycle {
  margin-top: 2px;
  font-size: 11.5px;
}

.history-stack {
  display: flex;
  flex-direction: column;
  gap: 20px;
}

.history-section h4 {
  margin: 0 0 10px;
  font-size: 13.5px;
}

.version-head {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.version-content {
  margin: 6px 0 0;
  font-size: 13px;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}

.resolve-form {
  margin-top: 12px;
}

.consolidation-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  margin-bottom: 10px;
}

.confidence-value {
  flex: 0 0 auto;
  min-width: 44px;
  color: var(--muted);
  font-size: 12px;
  text-align: right;
  font-variant-numeric: tabular-nums;
}

@media (max-width: 900px) {
  .memory-page {
    padding: 16px 16px 32px;
  }

  .overview {
    grid-template-columns: 1fr;
  }
}
</style>
