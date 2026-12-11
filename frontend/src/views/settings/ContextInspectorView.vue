<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { ElMessage } from 'element-plus'
import { DataLine, Refresh, Search } from '@element-plus/icons-vue'
import PageHeader from '@/components/PageHeader.vue'
import { contextInspectorApi } from '@/api/platform'
import type { ContextBudgetItem, ContextBudgetReport, ContextInspectorSummary } from '@/types/api'
import { formatDate, formatDuration } from '@/utils/format'

const summary = ref<ContextInspectorSummary | null>(null)
const summaryLoading = ref(false)
const summaryError = ref('')

const recent = ref<ContextBudgetReport[]>([])
const recentLoading = ref(false)
const recentError = ref('')
const recentLimit = ref(20)

const executionId = ref('')
const detail = ref<ContextBudgetReport | null>(null)
const detailLoading = ref(false)
const detailError = ref('')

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
  return value instanceof Error && /[\u4e00-\u9fff]/.test(value.message) ? value.message : '请求失败'
}

function formatNumber(value?: number | null): string {
  return value === null || value === undefined ? '-' : value.toLocaleString('zh-CN')
}

function formatAverage(value?: number | null): string {
  if (value === null || value === undefined) return '-'
  return Number.isInteger(value) ? String(value) : value.toFixed(1)
}

function reportId(report: ContextBudgetReport): string {
  return report.execution_id || report.id || ''
}

function warningsOf(report: ContextBudgetReport): string[] {
  return report.warnings || []
}

function compressionSaving(report: ContextBudgetReport): string {
  if (!report.compressed_before_tokens) return '-'
  const ratio = 1 - report.compressed_after_tokens / report.compressed_before_tokens
  return `${Math.round(ratio * 100)}%`
}

function itemId(item: ContextBudgetItem): string {
  return typeof item.id === 'string' && item.id ? item.id : '-'
}

function itemSource(item: ContextBudgetItem): string {
  const value = item.source ?? item.title ?? item.name
  return typeof value === 'string' && value ? value : '-'
}

function itemTokens(item: ContextBudgetItem): string {
  const value = item.tokens ?? item.token_count
  return typeof value === 'number' ? value.toLocaleString('zh-CN') : '-'
}

function itemScore(item: ContextBudgetItem): string {
  const value = item.score ?? item.relevance
  return typeof value === 'number' ? value.toFixed(3) : '-'
}

function itemPriority(item: ContextBudgetItem): string {
  const value = item.priority
  return typeof value === 'number' ? String(value) : '-'
}

function itemInjected(item: ContextBudgetItem): string {
  const value = item.injected
  if (typeof value === 'boolean') return value ? '是' : '否'
  return '-'
}

const metaReserved = new Set([
  'id',
  'kind',
  'type',
  'source',
  'title',
  'name',
  'tokens',
  'token_count',
  'score',
  'relevance',
  'priority',
  'injected',
  'content',
  'text',
  'prompt',
  'body',
  'raw',
  'payload',
])

function itemMeta(item: ContextBudgetItem): string {
  return Object.entries(item)
    .filter(
      ([key, value]) =>
        !metaReserved.has(key) &&
        (typeof value === 'string' || typeof value === 'number' || typeof value === 'boolean'),
    )
    .map(([key, value]) => `${key}=${String(value)}`)
    .join(' · ')
}

async function loadSummary() {
  summaryLoading.value = true
  summaryError.value = ''
  try {
    summary.value = await contextInspectorApi.summary()
  } catch (err) {
    summary.value = null
    summaryError.value = describeError(err)
  } finally {
    summaryLoading.value = false
  }
}

async function loadRecent() {
  recentLoading.value = true
  recentError.value = ''
  try {
    recent.value = await contextInspectorApi.recent(recentLimit.value)
  } catch (err) {
    recent.value = []
    recentError.value = describeError(err)
  } finally {
    recentLoading.value = false
  }
}

async function queryDetail() {
  const id = executionId.value.trim()
  if (!id) {
    ElMessage.warning('请输入 execution_id')
    return
  }
  detailLoading.value = true
  detailError.value = ''
  detail.value = null
  try {
    detail.value = await contextInspectorApi.get(id)
  } catch (err) {
    detailError.value = describeError(err)
  } finally {
    detailLoading.value = false
  }
}

function openReport(report: ContextBudgetReport) {
  const id = reportId(report)
  if (!id) {
    ElMessage.warning('该报告没有可查询的 execution_id')
    return
  }
  executionId.value = id
  void queryDetail()
}

function clearDetail() {
  executionId.value = ''
  detail.value = null
  detailError.value = ''
}

onMounted(() => {
  void loadSummary()
  void loadRecent()
})
</script>

<template>
  <div class="page-stack">
    <PageHeader
      title="上下文检查器"
      subtitle="观察每次执行前的上下文预算分配、检索压缩与注入情况，用于排查上下文膨胀和缓存命中问题"
    >
      <template #actions>
        <el-button :loading="summaryLoading || recentLoading" @click="loadSummary(); loadRecent()">
          <el-icon><Refresh /></el-icon>
          刷新
        </el-button>
      </template>
    </PageHeader>

    <el-alert
      type="info"
      :closable="false"
      show-icon
      title="这里只展示预算与检索元数据，报告本身不包含消息正文；详情按 execution_id 实时读取。"
    />

    <el-alert
      v-if="summaryError"
      type="error"
      :closable="false"
      show-icon
      :title="`概览加载失败：${summaryError}`"
    >
      <el-button link type="primary" @click="loadSummary">重试</el-button>
    </el-alert>

    <div class="stat-grid" v-loading="summaryLoading">
      <div class="card stat-card">
        <span class="stat-label">报告总数</span>
        <strong class="stat-value">{{ formatNumber(summary?.executions) }}</strong>
        <small class="muted">最近更新 {{ formatDate(summary?.last_updated_at) }}</small>
      </div>
      <div class="card stat-card">
        <span class="stat-label">累计输入 tokens</span>
        <strong class="stat-value">{{ formatNumber(summary?.total_input_tokens) }}</strong>
      </div>
      <div class="card stat-card">
        <span class="stat-label">累计节省 tokens</span>
        <strong class="stat-value">{{ formatNumber(summary?.total_saved_tokens) }}</strong>
      </div>
      <div class="card stat-card">
        <span class="stat-label">平均候选条目</span>
        <strong class="stat-value">{{ formatAverage(summary?.avg_candidates) }}</strong>
      </div>
      <div class="card stat-card">
        <span class="stat-label">平均注入条目</span>
        <strong class="stat-value">{{ formatAverage(summary?.avg_injected) }}</strong>
      </div>
    </div>

    <div class="card query-card" v-loading="detailLoading">
      <div class="query-head">
        <div>
          <h3>按 execution_id 查询</h3>
          <p class="muted">输入执行 ID 读取该次执行的上下文预算报告，不会展示消息正文。</p>
        </div>
        <div class="query-actions">
          <el-input
            v-model="executionId"
            placeholder="execution_id"
            clearable
            class="query-input"
            @keyup.enter="queryDetail"
          >
            <template #prefix>
              <el-icon><Search /></el-icon>
            </template>
          </el-input>
          <el-button type="primary" :loading="detailLoading" @click="queryDetail">查询</el-button>
          <el-button :disabled="!detail && !detailError && !executionId" @click="clearDetail">
            清空
          </el-button>
        </div>
      </div>

      <el-alert
        v-if="detailError"
        type="error"
        :closable="false"
        show-icon
        :title="detailError"
      />

      <el-empty
        v-else-if="!detail"
        :image-size="80"
        description="输入 execution_id 或从下方最近报告中选择一条查看详情"
      />

      <template v-else>
        <div class="detail-head">
          <div>
            <span class="detail-title">{{ detail.model }}</span>
            <span class="muted mono detail-id">
              {{ detail.execution_id || detail.id || executionId }}
            </span>
          </div>
          <div class="detail-tags">
            <el-tag v-if="detail.cache_hit" type="success" effect="light" size="small">
              缓存命中
            </el-tag>
            <el-tag v-else type="info" effect="light" size="small">缓存未命中</el-tag>
            <el-tag
              v-if="warningsOf(detail).length"
              type="warning"
              effect="light"
              size="small"
            >
              {{ warningsOf(detail).length }} 条告警
            </el-tag>
          </div>
        </div>

        <el-descriptions :column="3" border size="small" class="detail-desc">
          <el-descriptions-item label="模型">{{ detail.model }}</el-descriptions-item>
          <el-descriptions-item label="上下文窗口">
            {{ formatNumber(detail.context_window) }}
          </el-descriptions-item>
          <el-descriptions-item label="输入目标">
            {{ formatNumber(detail.input_target) }}
          </el-descriptions-item>
          <el-descriptions-item label="必选 tokens">
            {{ formatNumber(detail.mandatory_tokens) }}
          </el-descriptions-item>
          <el-descriptions-item label="剩余预算">
            {{ formatNumber(detail.remaining) }}
          </el-descriptions-item>
          <el-descriptions-item label="候选 / 注入">
            {{ detail.candidate_items }} / {{ detail.injected_items }}
          </el-descriptions-item>
          <el-descriptions-item label="压缩前 tokens">
            {{ formatNumber(detail.compressed_before_tokens) }}
          </el-descriptions-item>
          <el-descriptions-item label="压缩后 tokens">
            {{ formatNumber(detail.compressed_after_tokens) }}
          </el-descriptions-item>
          <el-descriptions-item label="压缩节省">
            {{ compressionSaving(detail) }}
          </el-descriptions-item>
          <el-descriptions-item label="检索延迟">
            {{ formatDuration(detail.retrieval_latency_ms) }}
          </el-descriptions-item>
          <el-descriptions-item label="缓存命中">
            {{ detail.cache_hit ? '是' : '否' }}
          </el-descriptions-item>
          <el-descriptions-item label="生成时间">
            {{ formatDate(detail.created_at) }}
          </el-descriptions-item>
        </el-descriptions>

        <el-alert
          v-if="warningsOf(detail).length"
          type="warning"
          :closable="false"
          show-icon
          title="预算告警"
        >
          <ul class="warning-list">
            <li v-for="(warning, index) in warningsOf(detail)" :key="index">{{ warning }}</li>
          </ul>
        </el-alert>

        <div class="items-head">
          <span>候选条目</span>
          <span class="muted">{{ detail.items?.length || 0 }} 条</span>
        </div>
        <el-table :data="detail.items || []" size="small" empty-text="没有候选条目">
          <el-table-column label="ID" min-width="150">
            <template #default="{ row }">
              <span class="mono item-id">{{ itemId(row) }}</span>
            </template>
          </el-table-column>
          <el-table-column label="来源" width="130">
            <template #default="{ row }">
              <el-tag size="small" effect="plain">{{ itemSource(row) }}</el-tag>
            </template>
          </el-table-column>
          <el-table-column label="tokens" width="100">
            <template #default="{ row }">{{ itemTokens(row) }}</template>
          </el-table-column>
          <el-table-column label="优先级" width="90">
            <template #default="{ row }">{{ itemPriority(row) }}</template>
          </el-table-column>
          <el-table-column label="相关性" width="90">
            <template #default="{ row }">{{ itemScore(row) }}</template>
          </el-table-column>
          <el-table-column label="已注入" width="90">
            <template #default="{ row }">{{ itemInjected(row) }}</template>
          </el-table-column>
          <el-table-column label="其他元数据" min-width="220">
            <template #default="{ row }">
              <span class="muted meta-text">{{ itemMeta(row) || '-' }}</span>
            </template>
          </el-table-column>
        </el-table>
      </template>
    </div>

    <div class="card table-card">
      <div class="table-head">
        <div>
          <h3>最近报告</h3>
          <p class="muted">按最近执行时间展示上下文预算报告，不包含消息正文。</p>
        </div>
        <el-select v-model="recentLimit" class="limit-select" @change="loadRecent">
          <el-option label="最近 20 条" :value="20" />
          <el-option label="最近 50 条" :value="50" />
          <el-option label="最近 100 条" :value="100" />
        </el-select>
      </div>

      <el-alert
        v-if="recentError"
        type="error"
        :closable="false"
        show-icon
        :title="recentError"
      >
        <el-button link type="primary" @click="loadRecent">重试</el-button>
      </el-alert>

      <el-table
        v-loading="recentLoading"
        :data="recent"
        row-key="execution_id"
        class="report-table"
        empty-text="暂无上下文报告"
      >
        <el-table-column label="执行 ID" min-width="150">
          <template #default="{ row }">
            <el-button
              v-if="reportId(row)"
              link
              type="primary"
              class="mono"
              @click="openReport(row)"
            >
              {{ reportId(row) }}
            </el-button>
            <span v-else class="muted">-</span>
          </template>
        </el-table-column>
        <el-table-column label="模型" min-width="160">
          <template #default="{ row }">{{ row.model }}</template>
        </el-table-column>
        <el-table-column label="预算" min-width="190">
          <template #default="{ row }">
            <div>窗口 {{ formatNumber(row.context_window) }} · 目标 {{ formatNumber(row.input_target) }}</div>
            <div class="muted sub-line">
              必选 {{ formatNumber(row.mandatory_tokens) }} · 剩余 {{ formatNumber(row.remaining) }}
            </div>
          </template>
        </el-table-column>
        <el-table-column label="候选 / 注入" width="120">
          <template #default="{ row }">{{ row.candidate_items }} / {{ row.injected_items }}</template>
        </el-table-column>
        <el-table-column label="压缩前后" min-width="180">
          <template #default="{ row }">
            <div>
              {{ formatNumber(row.compressed_before_tokens) }} →
              {{ formatNumber(row.compressed_after_tokens) }}
            </div>
            <div class="muted sub-line">节省 {{ compressionSaving(row) }}</div>
          </template>
        </el-table-column>
        <el-table-column label="检索延迟" width="110">
          <template #default="{ row }">{{ formatDuration(row.retrieval_latency_ms) }}</template>
        </el-table-column>
        <el-table-column label="缓存" width="90">
          <template #default="{ row }">
            <el-tag v-if="row.cache_hit" type="success" effect="light" size="small">命中</el-tag>
            <el-tag v-else type="info" effect="light" size="small">未命中</el-tag>
          </template>
        </el-table-column>
        <el-table-column label="告警" min-width="160">
          <template #default="{ row }">
            <el-tooltip
              v-if="warningsOf(row).length"
              :content="warningsOf(row).join('; ')"
              placement="top"
            >
              <el-tag type="warning" effect="light" size="small">
                {{ warningsOf(row).length }} 条
              </el-tag>
            </el-tooltip>
            <span v-else class="muted">无</span>
          </template>
        </el-table-column>
        <el-table-column label="生成时间" width="168">
          <template #default="{ row }">{{ formatDate(row.created_at) }}</template>
        </el-table-column>
        <template #empty>
          <el-empty :image-size="90" description="暂无上下文报告" />
        </template>
      </el-table>
    </div>

    <div class="card hint-card">
      <div class="hint-icon">
        <el-icon><DataLine /></el-icon>
      </div>
      <div>
        <div class="hint-title">如何解读</div>
        <p class="muted">
          候选条目在注入前会经过预算裁剪与压缩。若「候选 / 注入」差距大或告警频繁，通常意味着上下文预算偏紧或检索范围过宽；缓存命中则说明该次请求复用了近期构建结果。
        </p>
      </div>
    </div>
  </div>
</template>

<style scoped>
.stat-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(170px, 1fr));
  gap: 12px;
}

.stat-card {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 16px 18px;
}

.stat-label {
  font-size: 12px;
  color: var(--app-muted);
}

.stat-value {
  font-size: 23px;
  font-weight: 680;
  line-height: 1.1;
}

.stat-card small {
  font-size: 11px;
}

.query-card {
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.query-head {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  gap: 16px;
  flex-wrap: wrap;
}

.query-head h3,
.table-head h3 {
  margin: 0;
  font-size: 15px;
  font-weight: 650;
}

.query-head p,
.table-head p {
  margin: 5px 0 0;
  font-size: 12.5px;
}

.query-actions {
  display: flex;
  gap: 8px;
  align-items: center;
  flex-wrap: wrap;
}

.query-input {
  width: 300px;
}

.detail-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 12px;
  flex-wrap: wrap;
}

.detail-title {
  font-size: 15px;
  font-weight: 650;
  margin-right: 10px;
}

.detail-id {
  font-size: 12px;
}

.detail-tags {
  display: flex;
  gap: 6px;
}

.detail-desc {
  margin-top: 2px;
}

.warning-list {
  margin: 6px 0 0;
  padding-left: 18px;
  font-size: 12.5px;
  line-height: 1.7;
}

.items-head {
  display: flex;
  justify-content: space-between;
  font-size: 13px;
  font-weight: 600;
}

.meta-text {
  font-size: 11.5px;
  word-break: break-word;
}

.item-id {
  font-size: 11px;
}

.table-card {
  padding: 16px 16px 10px;
}

.table-head {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  gap: 16px;
  margin-bottom: 12px;
}

.limit-select {
  width: 140px;
}

.sub-line {
  font-size: 11px;
  margin-top: 2px;
}

.report-table :deep(.mono) {
  font-family: 'JetBrains Mono', 'SFMono-Regular', Consolas, monospace;
  font-size: 12px;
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
</style>
