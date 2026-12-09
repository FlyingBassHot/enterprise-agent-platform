<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { Collection, Delete, Refresh, Search } from '@element-plus/icons-vue'
import PageHeader from '@/components/PageHeader.vue'
import { adminMemoriesApi, memoriesApi } from '@/api/platform'
import { useAuthStore } from '@/stores/auth'
import type {
  AdminMemoryStats,
  AdminMemoryUser,
  MemoryConsolidationRun,
  MemoryInfo,
  MemoryScope,
  MemoryStats,
} from '@/types/api'
import { formatDate } from '@/utils/format'

const auth = useAuthStore()
const isAdmin = computed(() => auth.user?.is_superuser === true)

const memories = ref<MemoryInfo[]>([])
const loading = ref(false)
const error = ref('')
const deletingId = ref('')
const clearing = ref(false)

const stats = ref<MemoryStats | null>(null)
const statsError = ref('')

const filters = reactive({
  query: '',
  kind: '',
  scope: '' as MemoryScope | '',
  limit: 50,
})

const adminStats = ref<AdminMemoryStats | null>(null)
const adminUsers = ref<AdminMemoryUser[]>([])
const adminLoading = ref(false)
const adminError = ref('')

const adminDrawerVisible = ref(false)
const adminSelectedUser = ref<AdminMemoryUser | null>(null)
const adminPurpose = ref('')
const adminMemories = ref<MemoryInfo[]>([])
const adminRuns = ref<MemoryConsolidationRun[]>([])
const adminRunsVisible = ref(false)
const adminRunsLoading = ref(false)
const adminRunsError = ref('')
const adminMemoriesLoading = ref(false)
const adminMemoriesError = ref('')
const adminDeletingId = ref('')

const kindLabels: Record<string, string> = {
  fact: '事实',
  preference: '偏好',
  goal: '目标',
  profile: '画像',
}

const kindTagTypes: Record<string, 'success' | 'warning' | 'danger' | 'info'> = {
  fact: 'info',
  preference: 'success',
  goal: 'warning',
  profile: 'danger',
}

const scopeLabels: Record<MemoryScope, string> = {
  user: '用户级',
  workspace: '工作区级',
  agent: 'Agent 级',
}

const scopeTagTypes: Record<MemoryScope, 'success' | 'warning' | 'danger' | 'info'> = {
  user: 'info',
  workspace: 'success',
  agent: 'warning',
}

const activeFilters = computed(() =>
  Boolean(filters.query.trim() || filters.kind || filters.scope),
)

const clearNarrowed = computed(() => Boolean(filters.query.trim() || filters.kind))

const clearAllowed = computed(() => !filters.scope || clearNarrowed.value)

const summary = computed(() => {
  if (!memories.value.length) return ''
  const confidence =
    memories.value.reduce((total, item) => total + item.confidence, 0) / memories.value.length
  return `共 ${memories.value.length} 条 · 平均置信度 ${(confidence * 100).toFixed(0)}%`
})

const kindOptions = computed(() => {
  const kinds = new Set(Object.keys(kindLabels))
  for (const kind of Object.keys(stats.value?.by_kind || {})) kinds.add(kind)
  for (const kind of Object.keys(adminStats.value?.by_kind || {})) kinds.add(kind)
  return Array.from(kinds)
})

const adminDrawerTitle = computed(() => {
  const user = adminSelectedUser.value
  if (!user) return '用户长期记忆'
  return `用户长期记忆 · ${adminUserLabel(user)}`
})

function describeError(value: unknown): string {
  if (typeof value === 'object' && value !== null && 'response' in value) {
    const response = (value as {
      response?: { data?: { message?: string; detail?: string; error?: string } }
    }).response
    const data = response?.data
    if (data?.message) return data.message
    if (data?.detail) return data.detail
    if (data?.error) return data.error
  }
  return value instanceof Error ? value.message : '请求失败'
}

function kindLabel(kind: string): string {
  return kindLabels[kind] || kind || '未知'
}

function kindTagType(kind: string): 'success' | 'warning' | 'danger' | 'info' {
  return kindTagTypes[kind] || 'info'
}

function kindEntries(byKind?: Record<string, number>): Array<[string, number]> {
  return Object.entries(byKind || {}).sort((a, b) => b[1] - a[1])
}

function normalizeScope(scope?: string | null): MemoryScope {
  return scope === 'workspace' || scope === 'agent' ? scope : 'user'
}

function scopeLabel(scope?: string | null): string {
  return scopeLabels[normalizeScope(scope)]
}

function scopeTagType(scope?: string | null): 'success' | 'warning' | 'danger' | 'info' {
  return scopeTagTypes[normalizeScope(scope)]
}

function scopeBreakdown(byScope?: Record<string, number>): Array<[MemoryScope, number]> {
  return (['user', 'workspace', 'agent'] as MemoryScope[]).map((scope) => [
    scope,
    byScope?.[scope] ?? 0,
  ])
}

function scopeEntries(byScope?: Record<string, number>): Array<[MemoryScope, number]> {
  return scopeBreakdown(byScope).filter(([, count]) => count > 0)
}

function memoryContext(memory: MemoryInfo): string {
  const scope = normalizeScope(memory.scope)
  if (scope === 'workspace') {
    return memory.workspace_id ? `工作区 ${memory.workspace_id}` : ''
  }
  if (scope === 'agent') {
    return memory.agent_id ? `Agent ${memory.agent_id}` : ''
  }
  return ''
}

function memorySource(memory: MemoryInfo): string {
  const parts: string[] = []
  if (memory.source_session_id) {
    parts.push(`来源会话 ${memory.source_session_id}`)
  } else if (memory.source_agent_id) {
    parts.push(`来源 Agent ${memory.source_agent_id}`)
  } else if (memory.conversation_id) {
    parts.push(`来源对话 ${memory.conversation_id}`)
  }
  const context = memoryContext(memory)
  if (context) parts.push(context)
  return parts.join(' · ')
}

function confidencePercent(value: number): number {
  return Math.min(100, Math.max(0, Math.round(value * 100)))
}

function adminUserLabel(user: AdminMemoryUser): string {
  return user.display_name || user.username || user.user_id
}

function currentQuery(): {
  query?: string
  kind?: string
  scope?: MemoryScope
  limit?: number
} {
  const query = filters.query.trim()
  return {
    query: query || undefined,
    kind: filters.kind || undefined,
    scope: filters.scope || undefined,
    limit: filters.limit,
  }
}

async function loadStats() {
  statsError.value = ''
  try {
    stats.value = await memoriesApi.stats()
  } catch (err) {
    stats.value = null
    statsError.value = describeError(err)
  }
}

async function load() {
  loading.value = true
  error.value = ''
  try {
    memories.value = await memoriesApi.list(currentQuery())
  } catch (err) {
    memories.value = []
    error.value = describeError(err)
  } finally {
    loading.value = false
  }
}

function applyFilters() {
  void load()
}

function resetFilters() {
  filters.query = ''
  filters.kind = ''
  filters.scope = ''
  filters.limit = 50
  void load()
}

async function loadAdmin() {
  if (!isAdmin.value) return
  adminLoading.value = true
  adminError.value = ''
  const [statsResult, usersResult] = await Promise.allSettled([
    adminMemoriesApi.stats(),
    adminMemoriesApi.users(200),
  ])
  if (statsResult.status === 'fulfilled') {
    adminStats.value = statsResult.value
  } else {
    adminStats.value = null
    adminError.value = describeError(statsResult.reason)
  }
  if (usersResult.status === 'fulfilled') {
    adminUsers.value = usersResult.value
  } else {
    adminUsers.value = []
    if (!adminError.value) adminError.value = describeError(usersResult.reason)
  }
  adminLoading.value = false
}

async function removeMemory(memory: MemoryInfo) {
  try {
    await ElMessageBox.confirm(
      `确定删除这条记忆吗？\n\n「${memory.content}」\n\n删除后该记忆将不再用于后续对话。`,
      '删除记忆',
      {
        confirmButtonText: '删除',
        cancelButtonText: '取消',
        type: 'warning',
      },
    )
  } catch {
    return
  }
  deletingId.value = memory.id
  try {
    await memoriesApi.remove(memory.id)
    memories.value = memories.value.filter((item) => item.id !== memory.id)
    void loadStats()
    ElMessage.success('记忆已删除')
  } catch {
    // interceptor surfaces the backend message
  } finally {
    deletingId.value = ''
  }
}

async function clearMemories() {
  const narrowed = clearNarrowed.value
  const target = narrowed
    ? `当前搜索/类型条件下的 ${memories.value.length} 条长期记忆`
    : `全部 ${memories.value.length} 条长期记忆`
  const note = filters.scope
    ? '\n\n作用域筛选只影响列表，不会缩小清空范围。'
    : ''
  try {
    await ElMessageBox.confirm(`确定清空${target}吗？该操作不可撤销。${note}`, '清空长期记忆', {
      confirmButtonText: '全部清空',
      cancelButtonText: '取消',
      type: 'warning',
    })
  } catch {
    return
  }
  clearing.value = true
  try {
    const params = currentQuery()
    await memoriesApi.clear(
      narrowed ? { query: params.query, kind: params.kind } : undefined,
    )
    ElMessage.success(narrowed ? '筛选范围内的记忆已清空' : '长期记忆已清空')
    await Promise.all([load(), loadStats()])
  } catch {
    // interceptor surfaces the backend message
  } finally {
    clearing.value = false
  }
}

async function inspectUser(user: AdminMemoryUser) {
  let purpose = ''
  try {
    const { value } = await ElMessageBox.prompt(
      `查看用户「${adminUserLabel(user)}」的长期记忆正文需要填写审计用途，该用途会随访问写入审计日志。`,
      '查看用户记忆',
      {
        confirmButtonText: '继续查看',
        cancelButtonText: '取消',
        inputPlaceholder: '例如：工单 #123 用户数据排查',
        inputValidator: (input) =>
          input && input.trim() ? true : '请填写审计用途',
      },
    )
    purpose = value.trim()
  } catch {
    return
  }
  adminSelectedUser.value = user
  adminPurpose.value = purpose
  adminMemories.value = []
  adminMemoriesError.value = ''
  adminDrawerVisible.value = true
  await loadAdminUserMemories()
}

async function openAdminRuns() {
  const user = adminSelectedUser.value
  if (!user) return
  adminRunsVisible.value = true
  adminRunsLoading.value = true
  adminRunsError.value = ''
  try {
    adminRuns.value = await adminMemoriesApi.consolidationRuns(user.user_id, 100)
  } catch (err) {
    adminRuns.value = []
    adminRunsError.value = describeError(err)
  } finally {
    adminRunsLoading.value = false
  }
}

async function loadAdminUserMemories() {
  const user = adminSelectedUser.value
  if (!user || !adminPurpose.value) return
  adminMemoriesLoading.value = true
  adminMemoriesError.value = ''
  try {
    adminMemories.value = await adminMemoriesApi.list(user.user_id, adminPurpose.value)
  } catch (err) {
    adminMemories.value = []
    adminMemoriesError.value = describeError(err)
  } finally {
    adminMemoriesLoading.value = false
  }
}

async function removeAdminMemory(memory: MemoryInfo) {
  const user = adminSelectedUser.value
  if (!user) return
  try {
    await ElMessageBox.confirm(
      `确定删除用户「${adminUserLabel(user)}」的这条记忆吗？\n\n「${memory.content}」\n\n删除后该记忆将不再用于该用户后续对话。`,
      '删除用户记忆',
      {
        confirmButtonText: '删除',
        cancelButtonText: '取消',
        type: 'warning',
      },
    )
  } catch {
    return
  }
  adminDeletingId.value = memory.id
  try {
    await adminMemoriesApi.remove(user.user_id, memory.id)
    adminMemories.value = adminMemories.value.filter((item) => item.id !== memory.id)
    void loadAdmin()
    ElMessage.success('记忆已删除')
  } catch {
    // interceptor surfaces the backend message
  } finally {
    adminDeletingId.value = ''
  }
}

function resetAdminDrawer() {
  adminSelectedUser.value = null
  adminPurpose.value = ''
  adminMemories.value = []
  adminMemoriesError.value = ''
}

onMounted(() => {
  void load()
  void loadStats()
  void loadAdmin()
})
</script>

<template>
  <div class="page-stack">
    <PageHeader
      title="长期记忆"
      subtitle="查看个人长期记忆与读写状态，并提供管理员侧的全局统计和用户记忆审计入口"
    >
      <template #actions>
        <span v-if="summary" class="muted summary">{{ summary }}</span>
        <el-button :loading="loading" @click="load">
          <el-icon><Refresh /></el-icon>
          刷新
        </el-button>
        <el-button
          type="danger"
          plain
          :icon="Delete"
          :disabled="!clearAllowed || (!memories.length && !activeFilters) || loading"
          :loading="clearing"
          @click="clearMemories"
        >
          {{ clearNarrowed ? '清空筛选结果' : '清空全部' }}
        </el-button>
      </template>
    </PageHeader>

    <el-alert
      type="info"
      :closable="false"
      show-icon
      title="个人记忆仅对你本人可见；管理员只有填写审计用途后才能查看指定用户的记忆正文。"
    />

    <div class="stat-grid">
      <div class="card stat-card">
        <span class="stat-label">记忆总数</span>
        <strong class="stat-value">{{ stats?.total ?? memories.length }}</strong>
        <small class="muted">当前筛选结果 {{ memories.length }} 条</small>
      </div>
      <div class="card stat-card stat-card-wide">
        <span class="stat-label">类型分布</span>
        <div class="kind-chips">
          <el-tag
            v-for="[kind, count] in kindEntries(stats?.by_kind)"
            :key="kind"
            size="small"
            effect="light"
            round
            :type="kindTagType(kind)"
          >
            {{ kindLabel(kind) }} {{ count }}
          </el-tag>
          <span v-if="!kindEntries(stats?.by_kind).length" class="muted">暂无数据</span>
        </div>
        <small class="muted">最近更新 {{ formatDate(stats?.last_updated_at) }}</small>
      </div>
      <div class="card stat-card">
        <span class="stat-label">读取开关</span>
        <el-tag
          v-if="stats"
          size="small"
          effect="light"
          :type="stats.read_enabled ? 'success' : 'danger'"
        >
          {{ stats.read_enabled ? '已启用' : '已禁用' }}
        </el-tag>
        <span v-else class="muted">-</span>
        <small class="muted">对话读取个人记忆</small>
      </div>
      <div class="card stat-card">
        <span class="stat-label">写入开关</span>
        <el-tag
          v-if="stats"
          size="small"
          effect="light"
          :type="stats.write_enabled ? 'success' : 'danger'"
        >
          {{ stats.write_enabled ? '已启用' : '已禁用' }}
        </el-tag>
        <span v-else class="muted">-</span>
        <small class="muted">对话自动抽取记忆</small>
      </div>
    </div>

    <el-alert
      v-if="statsError"
      type="warning"
      :closable="false"
      show-icon
      :title="`记忆统计加载失败：${statsError}`"
    >
      <el-button link type="primary" @click="loadStats">重试</el-button>
    </el-alert>

    <div class="card filter-card">
      <el-input
        v-model="filters.query"
        placeholder="搜索记忆内容"
        clearable
        class="filter-query"
        @keyup.enter="applyFilters"
        @clear="applyFilters"
      >
        <template #prefix>
          <el-icon><Search /></el-icon>
        </template>
      </el-input>
      <el-select v-model="filters.kind" placeholder="全部类型" clearable class="filter-kind">
        <el-option
          v-for="kind in kindOptions"
          :key="kind"
          :label="kindLabel(kind)"
          :value="kind"
        />
      </el-select>
      <el-select
        v-model="filters.scope"
        placeholder="全部作用域"
        clearable
        class="filter-scope"
        @change="applyFilters"
      >
        <el-option label="全部作用域" value="" />
        <el-option label="用户级" value="user" />
        <el-option label="工作区级" value="workspace" />
        <el-option label="Agent 级" value="agent" />
      </el-select>
      <el-select v-model="filters.limit" class="filter-limit">
        <el-option label="最多 50 条" :value="50" />
        <el-option label="最多 100 条" :value="100" />
        <el-option label="最多 200 条" :value="200" />
      </el-select>
      <el-button type="primary" :loading="loading" @click="applyFilters">查询</el-button>
      <el-button :disabled="!activeFilters && filters.limit === 50" @click="resetFilters">
        重置
      </el-button>
    </div>

    <el-alert v-if="error" type="error" :closable="false" show-icon :title="error">
      <el-button link type="primary" @click="load">重试</el-button>
    </el-alert>

    <div class="card table-card">
      <el-table
        v-loading="loading"
        :data="memories"
        row-key="id"
        class="memory-table"
        empty-text="暂时没有长期记忆"
      >
        <el-table-column label="类型" width="96">
          <template #default="{ row }">
            <el-tag size="small" effect="light" round :type="kindTagType(row.kind)">
              {{ kindLabel(row.kind) }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column label="作用域" width="104">
          <template #default="{ row }">
            <el-tag size="small" effect="plain" round :type="scopeTagType(row.scope)">
              {{ scopeLabel(row.scope) }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column label="记忆内容" min-width="320">
          <template #default="{ row }">
            <div class="memory-content">{{ row.content }}</div>
            <div v-if="memorySource(row)" class="muted mono memory-source">
              {{ memorySource(row) }}
            </div>
          </template>
        </el-table-column>
        <el-table-column label="置信度" width="120">
          <template #default="{ row }">
            <el-progress
              :percentage="confidencePercent(row.confidence)"
              :stroke-width="7"
              :show-text="false"
            />
            <span class="muted confidence">{{ confidencePercent(row.confidence) }}%</span>
          </template>
        </el-table-column>
        <el-table-column label="更新时间" width="168">
          <template #default="{ row }">
            {{ formatDate(row.updated_at) }}
          </template>
        </el-table-column>
        <el-table-column label="操作" width="80" fixed="right">
          <template #default="{ row }">
            <el-button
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
              activeFilters ? '没有匹配当前筛选条件的记忆' : '暂时没有长期记忆，持续对话后平台会自动积累'
            "
          />
        </template>
      </el-table>
    </div>

    <template v-if="isAdmin">
      <div class="section-heading">
        <div>
          <h3>管理员统计</h3>
          <p class="muted">
            全局记忆概况与用户分布。默认只展示统计，查看某个用户的正文需要填写审计用途。
          </p>
        </div>
        <el-button :loading="adminLoading" @click="loadAdmin">
          <el-icon><Refresh /></el-icon>
          刷新
        </el-button>
      </div>

      <el-alert v-if="adminError" type="error" :closable="false" show-icon :title="adminError">
        <el-button link type="primary" @click="loadAdmin">重试</el-button>
      </el-alert>

      <div class="stat-grid" v-loading="adminLoading">
        <div class="card stat-card">
          <span class="stat-label">拥有记忆的用户</span>
          <strong class="stat-value">{{ adminStats?.users ?? '-' }}</strong>
        </div>
        <div class="card stat-card">
          <span class="stat-label">全局记忆总数</span>
          <strong class="stat-value">{{ adminStats?.total_memories ?? '-' }}</strong>
        </div>
        <div class="card stat-card">
          <span class="stat-label">禁用读取的用户</span>
          <strong class="stat-value">{{ adminStats?.disabled_read ?? '-' }}</strong>
        </div>
        <div class="card stat-card">
          <span class="stat-label">禁用写入的用户</span>
          <strong class="stat-value">{{ adminStats?.disabled_write ?? '-' }}</strong>
        </div>
        <div class="card stat-card stat-card-wide">
          <span class="stat-label">全局类型分布</span>
          <div class="kind-chips">
            <el-tag
              v-for="[kind, count] in kindEntries(adminStats?.by_kind)"
              :key="kind"
              size="small"
              effect="light"
              round
              :type="kindTagType(kind)"
            >
              {{ kindLabel(kind) }} {{ count }}
            </el-tag>
            <span v-if="!kindEntries(adminStats?.by_kind).length" class="muted">暂无数据</span>
          </div>
        </div>
        <div class="card stat-card stat-card-wide">
          <span class="stat-label">作用域分布</span>
          <div v-if="adminStats" class="kind-chips">
            <el-tag
              v-for="[scope, count] in scopeBreakdown(adminStats.by_scope)"
              :key="scope"
              size="small"
              effect="plain"
              round
              :type="scopeTagType(scope)"
            >
              {{ scopeLabel(scope) }} {{ count }}
            </el-tag>
          </div>
          <span v-else class="muted">暂无数据</span>
          <small class="muted">按用户级 / 工作区级 / Agent 级统计，不含记忆正文</small>
        </div>
      </div>

      <div class="card table-card">
        <el-table
          v-loading="adminLoading"
          :data="adminUsers"
          row-key="user_id"
          class="admin-table"
          empty-text="暂无用户记忆数据"
          @row-click="inspectUser"
        >
          <el-table-column label="用户" min-width="240">
            <template #default="{ row }">
              <div class="user-name">
                {{ row.display_name || row.username || row.user_id }}
              </div>
              <div class="muted mono user-id">{{ row.user_id }}</div>
            </template>
          </el-table-column>
          <el-table-column label="记忆数" width="100">
            <template #default="{ row }">{{ row.total }}</template>
          </el-table-column>
          <el-table-column label="类型分布" min-width="240">
            <template #default="{ row }">
              <div class="kind-chips">
                <el-tag
                  v-for="[kind, count] in kindEntries(row.by_kind)"
                  :key="kind"
                  size="small"
                  effect="plain"
                  round
                  :type="kindTagType(kind)"
                >
                  {{ kindLabel(kind) }} {{ count }}
                </el-tag>
                <span v-if="!kindEntries(row.by_kind).length" class="muted">-</span>
              </div>
            </template>
          </el-table-column>
          <el-table-column label="作用域分布" min-width="200">
            <template #default="{ row }">
              <div class="kind-chips">
                <el-tag
                  v-for="[scope, count] in scopeEntries(row.by_scope)"
                  :key="scope"
                  size="small"
                  effect="light"
                  round
                  :type="scopeTagType(scope)"
                >
                  {{ scopeLabel(scope) }} {{ count }}
                </el-tag>
                <span v-if="!scopeEntries(row.by_scope).length" class="muted">-</span>
              </div>
            </template>
          </el-table-column>
          <el-table-column label="最近更新" width="168">
            <template #default="{ row }">{{ formatDate(row.updated_at) }}</template>
          </el-table-column>
          <el-table-column label="操作" width="110" fixed="right">
            <template #default="{ row }">
              <el-button link type="primary" @click.stop="inspectUser(row)">
                查看正文
              </el-button>
            </template>
          </el-table-column>
          <template #empty>
            <el-empty :image-size="90" description="暂无用户记忆数据" />
          </template>
        </el-table>
      </div>
    </template>

    <div class="card hint-card">
      <div class="hint-icon">
        <el-icon><Collection /></el-icon>
      </div>
      <div>
        <div class="hint-title">关于长期记忆</div>
        <p class="muted">
          记忆由对话自动抽取并按内容去重，不会记录一次性任务细节或密钥等敏感信息。删除后立即生效，后续对话将不再引用；管理员每次查看用户正文都会记录用途。
        </p>
      </div>
    </div>

    <el-drawer
      v-model="adminDrawerVisible"
      :title="adminDrawerTitle"
      size="720px"
      @closed="resetAdminDrawer"
    >
      <div class="drawer-stack">
        <el-alert
          type="warning"
          :closable="false"
          show-icon
          :title="`审计用途：${adminPurpose}`"
          description="本次查看会写入审计日志；关闭抽屉后正文不会被前端缓存。"
        />
        <div class="drawer-toolbar">
          <span class="muted">{{ adminMemories.length }} 条记忆</span>
          <div class="drawer-toolbar-actions">
            <el-button @click="openAdminRuns">整理记录</el-button>
            <el-button
              :loading="adminMemoriesLoading"
              @click="loadAdminUserMemories"
            >
              <el-icon><Refresh /></el-icon>
              重新加载
            </el-button>
          </div>
        </div>
        <el-alert
          v-if="adminMemoriesError"
          type="error"
          :closable="false"
          show-icon
          :title="adminMemoriesError"
        >
          <el-button link type="primary" @click="loadAdminUserMemories">重试</el-button>
        </el-alert>
        <el-table
          v-loading="adminMemoriesLoading"
          :data="adminMemories"
          row-key="id"
          empty-text="该用户暂无长期记忆"
        >
          <el-table-column label="类型" width="90">
            <template #default="{ row }">
              <el-tag size="small" effect="light" round :type="kindTagType(row.kind)">
                {{ kindLabel(row.kind) }}
              </el-tag>
            </template>
          </el-table-column>
          <el-table-column label="作用域" width="100">
            <template #default="{ row }">
              <el-tag size="small" effect="plain" round :type="scopeTagType(row.scope)">
                {{ scopeLabel(row.scope) }}
              </el-tag>
            </template>
          </el-table-column>
          <el-table-column label="状态" width="110">
            <template #default="{ row }">
              <el-tag
                size="small"
                effect="light"
                round
                :type="
                  row.status === 'active'
                    ? 'success'
                    : row.status === 'conflicted'
                      ? 'warning'
                      : row.status === 'deleted'
                        ? 'danger'
                        : 'info'
                "
              >
                {{ row.status || 'active' }}
              </el-tag>
            </template>
          </el-table-column>
          <el-table-column label="记忆内容" min-width="300">
            <template #default="{ row }">
              <div class="memory-content">{{ row.content }}</div>
              <div v-if="memorySource(row)" class="muted mono memory-source">
                {{ memorySource(row) }}
              </div>
            </template>
          </el-table-column>
          <el-table-column label="置信度" width="90">
            <template #default="{ row }">{{ confidencePercent(row.confidence) }}%</template>
          </el-table-column>
          <el-table-column label="更新时间" width="160">
            <template #default="{ row }">{{ formatDate(row.updated_at) }}</template>
          </el-table-column>
          <el-table-column label="操作" width="80" fixed="right">
            <template #default="{ row }">
              <el-button
                link
                type="danger"
                :loading="adminDeletingId === row.id"
                @click="removeAdminMemory(row)"
              >
                删除
              </el-button>
            </template>
          </el-table-column>
          <template #empty>
            <el-empty :image-size="90" description="该用户暂无长期记忆" />
          </template>
        </el-table>
      </div>
    </el-drawer>

    <el-dialog v-model="adminRunsVisible" title="用户记忆整理记录" width="860px" top="6vh">
      <el-alert
        v-if="adminRunsError"
        type="error"
        :closable="false"
        show-icon
        :title="adminRunsError"
      />
      <el-table
        v-loading="adminRunsLoading"
        :data="adminRuns"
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
.summary {
  align-self: center;
  font-size: 12px;
  margin-right: 4px;
}

.stat-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(180px, 1fr));
  gap: 12px;
}

.stat-card {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 16px 18px;
}

.stat-card-wide {
  grid-column: span 2;
}

.stat-label {
  font-size: 12px;
  color: var(--app-muted);
}

.stat-value {
  font-size: 24px;
  font-weight: 680;
  line-height: 1.1;
}

.stat-card small {
  font-size: 11px;
}

.kind-chips {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  align-items: center;
}

.filter-card {
  display: flex;
  flex-wrap: wrap;
  gap: 10px;
  align-items: center;
  padding: 14px 16px;
}

.filter-query {
  flex: 1 1 240px;
  min-width: 200px;
}

.filter-kind {
  width: 150px;
}

.filter-scope {
  width: 140px;
}

.filter-limit {
  width: 130px;
}

.table-card {
  padding: 4px 4px 8px;
}

.memory-content {
  font-size: 13.5px;
  line-height: 1.6;
  color: var(--app-text);
  white-space: pre-wrap;
  word-break: break-word;
}

.memory-source {
  font-size: 11px;
  margin-top: 4px;
}

.confidence {
  display: block;
  font-size: 11px;
  margin-top: 2px;
}

.section-heading {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  gap: 16px;
  margin-top: 8px;
}

.section-heading h3 {
  margin: 0;
  font-size: 17px;
  font-weight: 650;
}

.section-heading p {
  margin: 6px 0 0;
  font-size: 12.5px;
}

.admin-table :deep(.el-table__row) {
  cursor: pointer;
}

.user-name {
  font-size: 13px;
  font-weight: 600;
}

.user-id {
  font-size: 11px;
  margin-top: 3px;
}

.drawer-stack {
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.drawer-toolbar-actions {
  display: flex;
  gap: 6px;
}

.drawer-toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
}

.hint-card {
  display: flex;
  gap: 14px;
  align-items: flex-start;
  padding: 16px 18px;
}

.hint-icon {
  width: 34px;
  height: 34px;
  flex: none;
  border-radius: 10px;
  display: grid;
  place-items: center;
  color: var(--el-color-primary);
  background: rgba(47, 107, 255, 0.1);
  font-size: 17px;
}

.hint-title {
  font-size: 13px;
  font-weight: 620;
  margin-bottom: 6px;
}

.hint-card p {
  margin: 0;
  font-size: 12.5px;
  line-height: 1.7;
}

@media (max-width: 720px) {
  .stat-card-wide {
    grid-column: span 1;
  }
}
</style>
