<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { Refresh, Search } from '@element-plus/icons-vue'
import PageHeader from '@/components/PageHeader.vue'
import PageGuide from '@/components/PageGuide.vue'
import { agentsApi, capabilitiesApi, executionsApi } from '@/api/platform'
import type {
  AgentInfo,
  CapabilityCategory,
  CapabilityCategorySummary,
  CapabilityDescriptor,
  CapabilityStatus,
  ExecutionInfo,
} from '@/types/api'
import { formatDate, shortId } from '@/utils/format'

interface CategoryMeta {
  value: CapabilityCategory
  label: string
}

const CATEGORIES: CategoryMeta[] = [
  { value: 'document', label: '文档' },
  { value: 'tool', label: '工具' },
  { value: 'skill', label: 'Skill' },
  { value: 'knowledge', label: '知识库' },
  { value: 'workspace', label: '工作区' },
  { value: 'runtime', label: '运行时' },
  { value: 'model', label: '模型' },
  { value: 'memory', label: '记忆' },
]

const STATUS_META: Record<CapabilityStatus, { label: string; type: string }> = {
  available: { label: '可用', type: 'success' },
  degraded: { label: '降级', type: 'warning' },
  unavailable: { label: '不可用', type: 'danger' },
}

const loading = ref(false)
const error = ref('')
const category = ref<CapabilityCategory | ''>('')
const keyword = ref('')
const appliedQuery = ref('')
const agentId = ref('')
const executionId = ref('')
const agents = ref<AgentInfo[]>([])
const executions = ref<ExecutionInfo[]>([])
const capabilities = ref<CapabilityDescriptor[]>([])
const categories = ref<CapabilityCategorySummary[]>([])
const providerErrors = ref<Record<string, string>>({})
const truncated = ref(false)
const observedAt = ref('')
const queried = ref(false)

const categoryOptions = computed(() => {
  const known = new Set(CATEGORIES.map((item) => item.value))
  const extra = categories.value
    .map((item) => item.category)
    .filter((item) => !known.has(item))
    .map((item) => ({ value: item, label: item }))
  return [...CATEGORIES, ...extra]
})

const statusCounts = computed(() => {
  const counts = { available: 0, degraded: 0, unavailable: 0 }
  for (const item of capabilities.value) counts[item.status] += 1
  return counts
})

const hasCapabilityList = computed(() => capabilities.value.length > 0)

const providerErrorEntries = computed(() => Object.entries(providerErrors.value))

function agentName(id: string): string {
  return agents.value.find((item) => item.id === id)?.name || shortId(id)
}

function executionLabel(item: ExecutionInfo): string {
  return `${agentName(item.agent_id)} · ${shortId(item.id, 10)} · ${item.status}`
}

async function loadAgents() {
  try {
    agents.value = await agentsApi.list()
  } catch {
    agents.value = []
  }
}

async function loadExecutions() {
  try {
    executions.value = await executionsApi.list({
      agent_id: agentId.value || undefined,
      limit: 100,
    })
  } catch {
    executions.value = []
  }
}

function onAgentChange() {
  executionId.value = ''
  void loadExecutions()
  void load()
}

function onExecutionChange() {
  const selected = executions.value.find((item) => item.id === executionId.value)
  if (selected) agentId.value = selected.agent_id
  else void loadExecutions()
  void load()
}

function categoryLabel(value: string): string {
  return CATEGORIES.find((item) => item.value === value)?.label || value
}

function statusLabel(value: CapabilityStatus): string {
  return STATUS_META[value]?.label || value
}

function statusType(value: CapabilityStatus): string {
  return STATUS_META[value]?.type || 'info'
}

function describeError(value: unknown): string {
  if (typeof value === 'object' && value !== null && 'response' in value) {
    const response = (value as { response?: { data?: { message?: string } } }).response
    if (response?.data?.message) return response.data.message
  }
  return value instanceof Error && /[\u4e00-\u9fff]/.test(value.message) ? value.message : '请求失败'
}

function formatConstraint(value: unknown): string {
  if (value === null || value === undefined) return '-'
  if (typeof value === 'string') return value
  if (typeof value === 'number' || typeof value === 'boolean') return String(value)
  if (Array.isArray(value)) return value.map((item) => formatConstraint(item)).join(', ')
  return JSON.stringify(value)
}

function constraintEntries(item: CapabilityDescriptor): Array<[string, string]> {
  return Object.entries(item.constraints || {}).map(([key, value]) => [
    key,
    formatConstraint(value),
  ])
}

function goCategory(value: CapabilityCategory) {
  category.value = value
  keyword.value = ''
  appliedQuery.value = ''
  void load()
}

async function load() {
  loading.value = true
  error.value = ''
  appliedQuery.value = keyword.value.trim()
  try {
    const data = await capabilitiesApi.query({
      category: category.value || undefined,
      query: appliedQuery.value || undefined,
      agent_id: agentId.value || undefined,
      execution_id: executionId.value || undefined,
      include_unavailable: true,
      limit: 50,
    })
    capabilities.value = data.capabilities || []
    categories.value = data.categories || []
    providerErrors.value = data.provider_errors || {}
    truncated.value = Boolean(data.truncated)
    observedAt.value = data.observed_at
    queried.value = true
  } catch (err) {
    capabilities.value = []
    categories.value = []
    providerErrors.value = {}
    truncated.value = false
    observedAt.value = ''
    queried.value = false
    error.value = describeError(err)
  } finally {
    loading.value = false
  }
}

function resetFilters() {
  category.value = ''
  keyword.value = ''
  appliedQuery.value = ''
  agentId.value = ''
  executionId.value = ''
  void loadExecutions()
  void load()
}

onMounted(() => {
  void loadAgents()
  void loadExecutions()
  void load()
})
</script>

<template>
  <div class="page-stack">
    <PageHeader
      title="平台能力"
      subtitle="只读视图：按需查询平台当前真实可用的能力、约束与降级原因"
    >
      <template #actions>
        <el-button :loading="loading" @click="load">
          <el-icon><Refresh /></el-icon>
          刷新
        </el-button>
      </template>
    </PageHeader>

    <PageGuide title="使用说明：能力状态怎么读">
      <ul>
        <li>
          每条能力展示依赖项、所需权限、审批策略和当前状态；状态在查询时实时解析，不是启动时缓存。
        </li>
        <li>
          “可用”只代表依赖满足，<strong>不授予权限</strong>；实际调用仍会检查角色权限、Agent 绑定、配额与审批。
        </li>
        <li>
          显示不可用时查看“降级原因”（缺二进制、缺配置、服务未启用等）；本页只读，不能直接修改配置。
        </li>
        <li>
          模型、知识库、工具和 Skill 依赖 Agent 上下文，工作区依赖具体执行：选择 Agent 或执行后按该上下文重新解析；都不选时只能看到平台级能力。
        </li>
      </ul>
    </PageGuide>

    <el-alert
      type="info"
      :closable="false"
      show-icon
      title="能力状态在查询时实时解析，不会在启动或执行前预先快照。此页面只读，不会修改任何能力配置。"
    />

    <el-alert
      v-if="error"
      type="error"
      :closable="false"
      show-icon
      :title="error"
    >
      <el-button link type="primary" @click="load">重试</el-button>
    </el-alert>

    <div class="card">
      <div class="toolbar filter-bar">
        <div class="filter-group">
          <el-select
            v-model="agentId"
            size="small"
            class="filter-select context-select"
            placeholder="全部 Agent（平台视图）"
            clearable
            filterable
            :disabled="Boolean(executionId)"
            @change="onAgentChange"
          >
            <el-option
              v-for="item in agents"
              :key="item.id"
              :label="item.display_name || item.name"
              :value="item.id"
            />
          </el-select>
          <el-select
            v-model="executionId"
            size="small"
            class="filter-select execution-select"
            placeholder="按执行查看（含工作区）"
            clearable
            filterable
            @change="onExecutionChange"
          >
            <el-option
              v-for="item in executions"
              :key="item.id"
              :label="executionLabel(item)"
              :value="item.id"
            />
          </el-select>
          <el-select
            v-model="category"
            size="small"
            class="filter-select"
            placeholder="全部类别"
            clearable
            @change="load"
          >
            <el-option
              v-for="item in categoryOptions"
              :key="item.value"
              :label="item.label"
              :value="item.value"
            />
          </el-select>
          <el-input
            v-model="keyword"
            size="small"
            class="search-input"
            clearable
            placeholder="搜索能力名称、描述或用途"
            @keyup.enter="load"
            @clear="load"
          >
            <template #prefix>
              <el-icon><Search /></el-icon>
            </template>
          </el-input>
          <el-button size="small" type="primary" :loading="loading" @click="load">
            查询
          </el-button>
          <el-button
            v-if="category || keyword || agentId || executionId"
            size="small"
            link
            @click="resetFilters"
          >
            重置
          </el-button>
        </div>
        <span class="muted">
          <template v-if="observedAt">观测时间 {{ formatDate(observedAt) }}</template>
          <template v-else>尚未查询</template>
        </span>
      </div>

      <div v-if="hasCapabilityList" class="status-strip">
        <span class="status-pill available">可用 {{ statusCounts.available }}</span>
        <span class="status-pill degraded">降级 {{ statusCounts.degraded }}</span>
        <span class="status-pill unavailable">不可用 {{ statusCounts.unavailable }}</span>
        <span class="muted">共 {{ capabilities.length }} 项</span>
        <el-tag v-if="truncated" size="small" type="warning" effect="light">
          结果已截断，请缩小查询范围
        </el-tag>
      </div>

      <el-alert
        v-if="providerErrorEntries.length"
        type="warning"
        :closable="false"
        show-icon
        class="provider-errors"
        title="部分能力提供方查询失败"
      >
        <ul class="error-list">
          <li v-for="[name, message] in providerErrorEntries" :key="name">
            <span class="mono">{{ categoryLabel(name) }}</span>：{{ message }}
          </li>
        </ul>
      </el-alert>

      <el-skeleton v-if="loading && !capabilities.length" :rows="4" animated />

      <div v-else-if="hasCapabilityList" class="capability-grid">
        <div
          v-for="item in capabilities"
          :key="`${item.category}:${item.id}`"
          class="capability-card"
        >
          <div class="capability-head">
            <div class="capability-title">
              <strong>{{ item.title || item.id }}</strong>
              <span class="mono muted">{{ item.id }}</span>
            </div>
            <div class="capability-tags">
              <el-tag size="small" effect="plain">{{ categoryLabel(item.category) }}</el-tag>
              <el-tag size="small" :type="statusType(item.status) as any" effect="light" round>
                {{ statusLabel(item.status) }}
              </el-tag>
            </div>
          </div>

          <p v-if="item.description" class="capability-desc">{{ item.description }}</p>

          <div v-if="item.reason" class="reason-block" :class="item.status">
            <span class="reason-label">{{ item.status === 'degraded' ? '降级原因' : '不可用原因' }}</span>
            <span>{{ item.reason }}</span>
          </div>

          <div v-if="constraintEntries(item).length" class="constraint-block">
            <div class="sub-label">约束</div>
            <div class="constraint-list">
              <span
                v-for="[key, value] in constraintEntries(item)"
                :key="key"
                class="constraint-item"
              >
                <span class="constraint-key">{{ key }}</span>
                <span class="mono">{{ value }}</span>
              </span>
            </div>
          </div>

          <div v-if="item.usage || item.source || item.scope" class="capability-meta">
            <span v-if="item.scope" class="muted">范围 {{ item.scope }}</span>
            <span v-if="item.source" class="muted">来源 {{ item.source }}</span>
            <span v-if="item.usage" class="usage-text">用法：{{ item.usage }}</span>
          </div>
        </div>
      </div>

      <template v-else-if="categories.length">
        <div class="summary-title">
          <span>按类别查看</span>
          <span class="muted">共 {{ categories.length }} 个类别，选择类别或输入关键词以列出能力</span>
        </div>
        <div class="category-grid">
          <button
            v-for="item in categories"
            :key="item.category"
            type="button"
            class="category-card"
            @click="goCategory(item.category)"
          >
            <div class="category-head">
              <strong>{{ categoryLabel(item.category) }}</strong>
              <span class="mono muted">{{ item.count }}</span>
            </div>
            <div class="category-counts">
              <span class="count available">可用 {{ item.available }}</span>
              <span class="count degraded">降级 {{ item.degraded }}</span>
              <span class="count unavailable">不可用 {{ item.unavailable }}</span>
            </div>
          </button>
        </div>
      </template>

      <el-empty
        v-else-if="!loading && queried"
        :description="appliedQuery || category ? '没有匹配的平台能力' : '暂无可查询的能力信息'"
        :image-size="80"
      />
      <div v-else-if="!loading" class="muted">暂无数据</div>
    </div>
  </div>
</template>

<style scoped>
.filter-bar {
  margin-bottom: 14px;
}

.filter-group {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.filter-select {
  width: 150px;
}

.context-select {
  width: 200px;
}

.execution-select {
  width: 260px;
}

.search-input {
  width: 280px;
}

.status-strip {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
  margin-bottom: 14px;
  padding-bottom: 12px;
  border-bottom: 1px solid var(--app-border);
}

.status-pill {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 2px 10px;
  border-radius: 999px;
  font-size: 11.5px;
  line-height: 20px;
}

.status-pill.available,
.count.available {
  color: var(--el-color-success);
  background: var(--el-color-success-light-9);
}

.status-pill.degraded,
.count.degraded {
  color: var(--el-color-warning);
  background: var(--el-color-warning-light-9);
}

.status-pill.unavailable,
.count.unavailable {
  color: var(--el-color-danger);
  background: var(--el-color-danger-light-9);
}

.provider-errors {
  margin-bottom: 14px;
}

.error-list {
  margin: 6px 0 0;
  padding-left: 18px;
}

.capability-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(340px, 1fr));
  gap: 14px;
}

.capability-card {
  display: flex;
  flex-direction: column;
  gap: 10px;
  padding: 14px 16px;
  border: 1px solid var(--app-border);
  border-radius: 12px;
  background: #fbfcfe;
  min-width: 0;
}

.capability-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 10px;
  flex-wrap: wrap;
}

.capability-title {
  display: flex;
  flex-direction: column;
  gap: 2px;
  min-width: 0;
}

.capability-title strong {
  font-size: 13.5px;
  word-break: break-word;
}

.capability-tags {
  display: flex;
  gap: 6px;
  flex-wrap: wrap;
}

.capability-desc {
  margin: 0;
  font-size: 12.5px;
  line-height: 1.65;
  color: var(--el-text-color-regular);
}

.reason-block {
  display: flex;
  flex-direction: column;
  gap: 3px;
  padding: 8px 10px;
  border-radius: 8px;
  font-size: 12px;
  line-height: 1.6;
}

.reason-block.degraded {
  background: var(--el-color-warning-light-9);
  color: var(--el-color-warning-dark-2);
}

.reason-block.unavailable {
  background: var(--el-color-danger-light-9);
  color: var(--el-color-danger-dark-2);
}

.reason-block.available {
  background: var(--el-color-success-light-9);
  color: var(--el-color-success-dark-2);
}

.reason-label {
  font-size: 10.5px;
  font-weight: 600;
  text-transform: uppercase;
  letter-spacing: 0.4px;
  opacity: 0.85;
}

.sub-label {
  font-size: 11px;
  color: var(--app-muted);
  margin-bottom: 5px;
}

.constraint-list {
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.constraint-item {
  display: flex;
  align-items: baseline;
  gap: 8px;
  font-size: 12px;
  word-break: break-word;
}

.constraint-key {
  flex: 0 0 auto;
  padding: 0 6px;
  border-radius: 4px;
  font-size: 10.5px;
  color: var(--app-muted);
  background: var(--el-fill-color-light);
}

.capability-meta {
  display: flex;
  flex-direction: column;
  gap: 3px;
  font-size: 11.5px;
  border-top: 1px dashed var(--app-border);
  padding-top: 8px;
}

.usage-text {
  color: var(--el-text-color-regular);
  word-break: break-word;
}

.summary-title {
  display: flex;
  align-items: baseline;
  gap: 10px;
  flex-wrap: wrap;
  margin-bottom: 12px;
  font-size: 13px;
  font-weight: 600;
}

.summary-title .muted {
  font-weight: 400;
  font-size: 11.5px;
}

.category-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(220px, 1fr));
  gap: 12px;
}

.category-card {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 12px 14px;
  border: 1px solid var(--app-border);
  border-radius: 10px;
  background: #fbfcfe;
  cursor: pointer;
  text-align: left;
  font: inherit;
  color: inherit;
  transition: border-color 0.15s ease, box-shadow 0.15s ease;
}

.category-card:hover {
  border-color: var(--el-color-primary-light-5);
  box-shadow: 0 2px 8px rgba(47, 107, 255, 0.08);
}

.category-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.category-counts {
  display: flex;
  gap: 6px;
  flex-wrap: wrap;
}

.count {
  padding: 1px 8px;
  border-radius: 999px;
  font-size: 11px;
  line-height: 18px;
}
</style>
