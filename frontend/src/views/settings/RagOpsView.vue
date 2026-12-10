<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { Refresh } from '@element-plus/icons-vue'
import PageHeader from '@/components/PageHeader.vue'
import {
  adminJobsApi,
  adminKnowledgeApi,
  adminMemoriesApi,
  retrievalAdminApi,
} from '@/api/platform'
import { useAuthStore } from '@/stores/auth'
import type {
  AdminKnowledgeStats,
  AdminMemoryStats,
  JobInfo,
  JobStats,
  RetrievalStatusInfo,
} from '@/types/api'
import { formatDate } from '@/utils/format'

const auth = useAuthStore()
const isSuperuser = computed(() => auth.user?.is_superuser === true)

const purpose = ref('')
const purposeReady = ref(false)

const jobsStats = ref<JobStats | null>(null)
const jobs = ref<JobInfo[]>([])
const jobsLoading = ref(false)
const jobsError = ref('')
const statusFilter = ref('')
const typeFilter = ref('')
const offset = ref(0)
const PAGE_SIZE = 50

const knowledgeStats = ref<AdminKnowledgeStats | null>(null)
const memoryStats = ref<AdminMemoryStats | null>(null)
const contentLoading = ref(false)
const contentError = ref('')

const busyJobId = ref('')

const retrieval = ref<RetrievalStatusInfo | null>(null)
const retrievalLoading = ref(false)
const retrievalError = ref('')
const retrievalBusy = ref('')

const JOB_STATUS_OPTIONS = [
  { value: '', label: '全部状态' },
  { value: 'pending', label: '等待领取' },
  { value: 'running', label: '执行中' },
  { value: 'retry_waiting', label: '等待重试' },
  { value: 'succeeded', label: '成功' },
  { value: 'failed', label: '失败' },
  { value: 'cancelled', label: '已取消' },
]
const JOB_TYPES = [
  'document_parse',
  'image_parse',
  'document_index',
  'memory_extract',
  'memory_index',
  'memory_consolidate',
  'index_rebuild',
  'index_delete',
  'storage_migrate',
  'storage_cleanup',
]

const backlog = computed(() => {
  const stats = jobsStats.value
  if (!stats) return null
  return (stats.by_status.pending ?? 0) + (stats.by_status.retry_waiting ?? 0)
})

const running = computed(() => jobsStats.value?.by_status.running ?? 0)
const failed = computed(() => jobsStats.value?.by_status.failed ?? 0)
const hasNextPage = computed(() => jobs.value.length === PAGE_SIZE)

function describeError(value: unknown): string {
  if (typeof value === 'object' && value !== null && 'response' in value) {
    const response = value.response
    if (typeof response === 'object' && response !== null && 'data' in response) {
      const data = response.data
      if (typeof data === 'string') return data
      if (data && typeof data === 'object') {
        if ('detail' in data && typeof data.detail === 'string') return data.detail
        if ('message' in data && typeof data.message === 'string') return data.message
      }
    }
  }
  return value instanceof Error && /[\u4e00-\u9fff]/.test(value.message) ? value.message : '请求失败'
}

function statusType(status: string): 'success' | 'warning' | 'danger' | 'info' | 'primary' {
  if (status === 'succeeded') return 'success'
  if (status === 'failed') return 'danger'
  if (status === 'running') return 'primary'
  if (status === 'pending' || status === 'retry_waiting') return 'warning'
  return 'info'
}

function entries(value: Record<string, number> | undefined): Array<[string, number]> {
  if (!value) return []
  return Object.entries(value).filter(([, count]) => count > 0)
}

async function loadRetrieval() {
  if (!isSuperuser.value) return
  retrievalLoading.value = true
  retrievalError.value = ''
  try {
    retrieval.value = await retrievalAdminApi.status(true)
  } catch (error) {
    retrieval.value = null
    retrievalError.value = describeError(error)
  } finally {
    retrievalLoading.value = false
  }
}

async function createGeneration(kind: 'knowledge' | 'memory') {
  if (retrievalBusy.value) return
  try {
    await ElMessageBox.confirm(
      `为 ${kind} 集合新建一个 indexing generation？激活前不会影响在线检索。`,
      '新建索引 generation',
      { confirmButtonText: '创建', cancelButtonText: '取消', type: 'info' },
    )
  } catch {
    return
  }
  retrievalBusy.value = `${kind}:create`
  try {
    await retrievalAdminApi.createGeneration({ kind })
    ElMessage.success('已创建 generation，可执行重建后激活')
    await loadRetrieval()
  } catch (error) {
    ElMessage.error(`创建失败：${describeError(error)}`)
  } finally {
    retrievalBusy.value = ''
  }
}

async function activateGeneration(generationId: string) {
  retrievalBusy.value = generationId
  try {
    await retrievalAdminApi.activate(generationId)
    ElMessage.success('已切换检索 generation')
    await loadRetrieval()
  } catch (error) {
    ElMessage.error(`激活失败：${describeError(error)}`)
  } finally {
    retrievalBusy.value = ''
  }
}

async function rebuildGeneration(generationId: string) {
  retrievalBusy.value = generationId
  try {
    await retrievalAdminApi.rebuild(generationId, false)
    ElMessage.success('已调度重建，完成后可激活')
    await loadRetrieval()
  } catch (error) {
    ElMessage.error(`重建失败：${describeError(error)}`)
  } finally {
    retrievalBusy.value = ''
  }
}

async function rollback(kind: 'knowledge' | 'memory') {
  try {
    await ElMessageBox.confirm(
      `回滚 ${kind} 集合到上一个可用 generation？`,
      '回滚索引',
      { confirmButtonText: '回滚', cancelButtonText: '取消', type: 'warning' },
    )
  } catch {
    return
  }
  retrievalBusy.value = `${kind}:rollback`
  try {
    await retrievalAdminApi.rollback(kind)
    ElMessage.success('已回滚')
    await loadRetrieval()
  } catch (error) {
    ElMessage.error(`回滚失败：${describeError(error)}`)
  } finally {
    retrievalBusy.value = ''
  }
}

async function healthCheck() {
  retrievalBusy.value = 'health'
  try {
    const result = await retrievalAdminApi.healthCheck()
    const embedding = result.embedding
    const ok =
      typeof embedding === 'object' && embedding !== null && 'ok' in embedding
        ? Boolean(embedding.ok)
        : null
    if (ok === false) ElMessage.error('Embedding 健康检查失败')
    else ElMessage.success('Embedding 健康检查通过')
    await loadRetrieval()
  } catch (error) {
    ElMessage.error(`健康检查失败：${describeError(error)}`)
  } finally {
    retrievalBusy.value = ''
  }
}

async function loadContentStats() {
  contentLoading.value = true
  contentError.value = ''
  const [knowledgeResult, memoryResult] = await Promise.allSettled([
    adminKnowledgeApi.stats(),
    adminMemoriesApi.stats(),
  ])
  if (knowledgeResult.status === 'fulfilled') knowledgeStats.value = knowledgeResult.value
  else knowledgeStats.value = null
  if (memoryResult.status === 'fulfilled') memoryStats.value = memoryResult.value
  else memoryStats.value = null
  if (knowledgeResult.status === 'rejected' || memoryResult.status === 'rejected') {
    contentError.value = describeError(
      knowledgeResult.status === 'rejected' ? knowledgeResult.reason : memoryResult.status === 'rejected' ? memoryResult.reason : null,
    )
  }
  contentLoading.value = false
}

async function loadJobs() {
  if (!purposeReady.value) return
  jobsLoading.value = true
  jobsError.value = ''
  const params = {
    purpose: purpose.value,
    status: statusFilter.value || undefined,
    job_type: typeFilter.value || undefined,
    limit: PAGE_SIZE,
    offset: offset.value,
  }
  try {
    const [statsResult, listResult] = await Promise.all([
      adminJobsApi.stats({ purpose: purpose.value }),
      adminJobsApi.list(params),
    ])
    jobsStats.value = statsResult
    jobs.value = listResult
  } catch (error) {
    jobsError.value = describeError(error)
  } finally {
    jobsLoading.value = false
  }
}

async function askPurpose(reason?: string) {
  if (reason) {
    purpose.value = reason
    purposeReady.value = true
    await loadJobs()
    return
  }
  let value = ''
  try {
    const result = await ElMessageBox.prompt(
      '读取跨用户任务队列需要填写审计用途；每次查看与操作都会写入 job.admin.* 审计。',
      'RAG 运维审计用途',
      {
        confirmButtonText: '进入',
        cancelButtonText: '取消',
        inputPlaceholder: '例如：索引积压排查 / 失败任务处置',
        inputValidator: (input) => (input && input.trim() ? true : '请填写审计用途'),
      },
    )
    value = result.value.trim()
  } catch {
    return
  }
  await askPurpose(value)
}

async function refreshAll() {
  await Promise.all([loadContentStats(), loadJobs()])
}

async function applyFilters() {
  offset.value = 0
  await loadJobs()
}

async function resetFilters() {
  statusFilter.value = ''
  typeFilter.value = ''
  offset.value = 0
  await loadJobs()
}

async function prevPage() {
  if (offset.value === 0) return
  offset.value = Math.max(0, offset.value - PAGE_SIZE)
  await loadJobs()
}

async function nextPage() {
  if (!hasNextPage.value) return
  offset.value += PAGE_SIZE
  await loadJobs()
}

async function cancelJob(job: JobInfo) {
  if (!purposeReady.value) return
  try {
    await ElMessageBox.confirm(
      `确定取消任务 ${job.job_type}（${job.id.slice(0, 8)}）吗？`,
      '取消任务',
      { confirmButtonText: '取消任务', cancelButtonText: '返回', type: 'warning' },
    )
  } catch {
    return
  }
  busyJobId.value = job.id
  try {
    const updated = await adminJobsApi.cancel(job.id, purpose.value)
    replaceJob(updated)
    ElMessage.success('任务已取消')
    await loadJobs()
  } catch (error) {
    ElMessage.error(`取消失败：${describeError(error)}`)
  } finally {
    busyJobId.value = ''
  }
}

async function retryJob(job: JobInfo) {
  if (!purposeReady.value) return
  busyJobId.value = job.id
  try {
    const updated = await adminJobsApi.retry(job.id, purpose.value)
    replaceJob(updated)
    ElMessage.success('已重新入队')
    await loadJobs()
  } catch (error) {
    ElMessage.error(`重试失败：${describeError(error)}`)
  } finally {
    busyJobId.value = ''
  }
}

function replaceJob(updated: JobInfo) {
  const index = jobs.value.findIndex((job) => job.id === updated.id)
  if (index >= 0) jobs.value[index] = updated
}

onMounted(async () => {
  await Promise.all([loadContentStats(), loadRetrieval()])
  if (isSuperuser.value) await askPurpose()
})
</script>

<template>
  <div class="page-stack">
    <PageHeader
      title="RAG 运维"
      subtitle="任务队列积压、失败与重试；知识/记忆存量。数据来自真实后端，不使用演示数据"
    >
      <template #actions>
        <el-button :loading="contentLoading || jobsLoading" @click="refreshAll">
          <el-icon><Refresh /></el-icon>
          刷新
        </el-button>
        <el-button v-if="isSuperuser && !purposeReady" type="primary" @click="askPurpose()">
          填写审计用途
        </el-button>
      </template>
    </PageHeader>

    <el-alert
      v-if="!isSuperuser"
      type="warning"
      :closable="false"
      show-icon
      title="任务队列与跨用户运维仅超级管理员可见。"
    />

    <el-alert
      v-if="purposeReady"
      type="warning"
      :closable="false"
      show-icon
      :title="`审计用途：${purpose}`"
      description="查看与操作任务都会写入审计；页面不展示任务 payload 中的业务正文。"
    >
      <el-button link type="primary" @click="askPurpose()">更换用途</el-button>
    </el-alert>

    <el-alert
      v-if="contentError"
      type="error"
      :closable="false"
      show-icon
      :title="`存量统计加载失败：${contentError}`"
    >
      <el-button link type="primary" @click="loadContentStats">重试</el-button>
    </el-alert>

    <div class="stat-grid">
      <div class="card stat-card">
        <span class="stat-label">任务总数</span>
        <strong>{{ jobsStats?.total ?? '-' }}</strong>
      </div>
      <div class="card stat-card">
        <span class="stat-label">积压</span>
        <strong :class="{ warn: (backlog ?? 0) > 0 }">{{ backlog ?? '-' }}</strong>
      </div>
      <div class="card stat-card">
        <span class="stat-label">执行中</span>
        <strong>{{ running }}</strong>
      </div>
      <div class="card stat-card">
        <span class="stat-label">失败</span>
        <strong :class="{ danger: failed > 0 }">{{ failed }}</strong>
      </div>
      <div class="card stat-card">
        <span class="stat-label">知识库 / 文档</span>
        <strong>
          {{ knowledgeStats ? `${knowledgeStats.knowledge_bases} / ${knowledgeStats.documents}` : '-' }}
        </strong>
      </div>
      <div class="card stat-card">
        <span class="stat-label">切片 / 失败文档</span>
        <strong>
          {{ knowledgeStats ? `${knowledgeStats.chunks} / ${knowledgeStats.failed_documents}` : '-' }}
        </strong>
      </div>
      <div class="card stat-card">
        <span class="stat-label">记忆总数</span>
        <strong>{{ memoryStats?.total_memories ?? '-' }}</strong>
      </div>
      <div class="card stat-card">
        <span class="stat-label">拥有记忆用户</span>
        <strong>{{ memoryStats?.users ?? '-' }}</strong>
      </div>
    </div>

    <div v-if="jobsStats" class="card distribution">
      <div class="dist-block">
        <span class="stat-label">按状态</span>
        <div class="chips">
          <el-tag
            v-for="[status, count] in entries(jobsStats.by_status)"
            :key="status"
            size="small"
            effect="light"
            round
            :type="statusType(status)"
          >
            {{ status }} {{ count }}
          </el-tag>
          <span v-if="!entries(jobsStats.by_status).length" class="muted">暂无任务</span>
        </div>
      </div>
      <div class="dist-block">
        <span class="stat-label">按类型</span>
        <div class="chips">
          <el-tag
            v-for="[type, count] in entries(jobsStats.by_type)"
            :key="type"
            size="small"
            effect="plain"
            round
          >
            {{ type }} {{ count }}
          </el-tag>
          <span v-if="!entries(jobsStats.by_type).length" class="muted">暂无任务</span>
        </div>
      </div>
    </div>

    <div class="card filter-card">
      <el-select v-model="statusFilter" size="small" class="filter-select" placeholder="全部状态">
        <el-option
          v-for="option in JOB_STATUS_OPTIONS"
          :key="option.value"
          :label="option.label"
          :value="option.value"
        />
      </el-select>
      <el-select v-model="typeFilter" size="small" clearable placeholder="全部类型" class="filter-select">
        <el-option v-for="type in JOB_TYPES" :key="type" :label="type" :value="type" />
      </el-select>
      <el-button size="small" type="primary" @click="applyFilters">查询</el-button>
      <el-button size="small" @click="resetFilters">重置</el-button>
    </div>

    <el-alert
      v-if="jobsError"
      type="error"
      :closable="false"
      show-icon
      :title="jobsError"
    >
      <el-button link type="primary" @click="loadJobs">重试</el-button>
    </el-alert>

    <div class="card">
      <el-table
        v-loading="jobsLoading"
        :data="jobs"
        row-key="id"
        size="small"
        empty-text="暂无任务"
      >
        <el-table-column label="任务" min-width="180">
          <template #default="{ row }">
            <div class="mono">{{ row.job_type }}</div>
            <div class="muted mono">{{ row.id.slice(0, 8) }}</div>
          </template>
        </el-table-column>
        <el-table-column label="用户" width="110">
          <template #default="{ row }">
            <span class="mono muted">{{ row.user_id.slice(0, 8) }}</span>
          </template>
        </el-table-column>
        <el-table-column label="状态" width="110">
          <template #default="{ row }">
            <el-tag size="small" effect="light" round :type="statusType(row.status)">
              {{ row.status }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column label="尝试" width="80">
          <template #default="{ row }">{{ row.attempts }}/{{ row.max_attempts }}</template>
        </el-table-column>
        <el-table-column label="资源" width="110">
          <template #default="{ row }">
            <span class="mono muted">{{ (row.resource_id || '-').slice(0, 8) }}</span>
          </template>
        </el-table-column>
        <el-table-column label="错误" min-width="180">
          <template #default="{ row }">
            <span v-if="row.error_message" class="mono error-text">
              {{ row.error_code || '' }} {{ row.error_message }}
            </span>
            <span v-else class="muted">-</span>
          </template>
        </el-table-column>
        <el-table-column label="创建时间" width="168">
          <template #default="{ row }">{{ formatDate(row.created_at) }}</template>
        </el-table-column>
        <el-table-column label="操作" width="130" fixed="right">
          <template #default="{ row }">
            <el-button
              v-if="row.status === 'pending' || row.status === 'retry_waiting' || row.status === 'running'"
              link
              type="danger"
              :loading="busyJobId === row.id"
              @click="cancelJob(row)"
            >
              取消
            </el-button>
            <el-button
              v-if="row.status === 'failed' || row.status === 'cancelled'"
              link
              type="primary"
              :loading="busyJobId === row.id"
              @click="retryJob(row)"
            >
              重试
            </el-button>
          </template>
        </el-table-column>
      </el-table>

      <div class="pager">
        <span class="muted">第 {{ Math.floor(offset / PAGE_SIZE) + 1 }} 页</span>
        <el-button size="small" :disabled="offset === 0 || jobsLoading" @click="prevPage">
          上一页
        </el-button>
        <el-button size="small" :disabled="!hasNextPage || jobsLoading" @click="nextPage">
          下一页
        </el-button>
      </div>
    </div>

    <template v-if="isSuperuser">
      <div class="section-heading">
        <div>
          <h3>向量索引与检索指标</h3>
          <p class="muted">
            数据来自 /admin/retrieval/status、/metrics 与 /health-check；Qdrant 未配置时明确显示降级状态。
          </p>
        </div>
        <div class="retrieval-actions">
          <el-button :loading="retrievalLoading" @click="loadRetrieval">
            <el-icon><Refresh /></el-icon>
            刷新
          </el-button>
          <el-button :loading="retrievalBusy === 'health'" @click="healthCheck">
            健康检查
          </el-button>
        </div>
      </div>

      <el-alert
        v-if="retrievalError"
        type="error"
        :closable="false"
        show-icon
        :title="retrievalError"
      >
        <el-button link type="primary" @click="loadRetrieval">重试</el-button>
      </el-alert>

      <div v-if="retrieval" v-loading="retrievalLoading" class="card retrieval-config">
        <div class="config-grid">
          <div>
            <span class="stat-label">Qdrant</span>
            <strong :class="{ danger: !retrieval.config.qdrant_configured }">
              {{ retrieval.config.qdrant_configured ? '已配置' : '未配置' }}
            </strong>
            <span
              v-if="retrieval.health?.qdrant"
              class="muted mono block"
            >
              {{ retrieval.health.qdrant.ok ? 'connected' : 'unreachable' }}
            </span>
          </div>
          <div>
            <span class="stat-label">向量检索</span>
            <strong>{{ retrieval.config.vector_enabled ? '启用' : '关键词降级' }}</strong>
            <span class="muted block">RRF k={{ retrieval.config.rrf_k }}</span>
          </div>
          <div>
            <span class="stat-label">Embedding</span>
            <strong>{{ retrieval.config.embedding_model || '-' }}</strong>
            <span class="muted block">
              {{ retrieval.config.embedding_provider }} · dim
              {{ retrieval.config.embedding_dimension }} · v{{ retrieval.config.embedding_index_version }}
            </span>
          </div>
          <div>
            <span class="stat-label">集合别名</span>
            <span class="mono small block">
              {{ retrieval.config.aliases.knowledge || '-' }} /
              {{ retrieval.config.aliases.memory || '-' }}
            </span>
            <span class="muted small block">
              hash 生产环境 {{ retrieval.config.production_hash_allowed ? '允许' : '禁止' }}
            </span>
          </div>
        </div>
      </div>

      <div v-for="group in retrieval?.generations || []" :key="group.kind" class="card generation-card">
        <div class="generation-head">
          <div>
            <strong>{{ group.kind }}</strong>
            <span class="muted mono"> · {{ group.alias }}</span>
            <div class="muted small">
              当前：
              <template v-if="group.active">
                {{ group.active.generation }} · {{ group.active.model }} ·
                dim {{ group.active.dimension }} · {{ group.active.status }}
              </template>
              <template v-else>无可用 generation（关键词降级）</template>
            </div>
          </div>
          <div class="retrieval-actions">
            <el-button
              size="small"
              :loading="retrievalBusy === `${group.kind}:create`"
              @click="createGeneration(group.kind === 'memory' ? 'memory' : 'knowledge')"
            >
              新建 generation
            </el-button>
            <el-button
              size="small"
              :disabled="!group.active"
              :loading="retrievalBusy === `${group.kind}:rollback`"
              @click="rollback(group.kind === 'memory' ? 'memory' : 'knowledge')"
            >
              回滚
            </el-button>
          </div>
        </div>
        <el-table :data="group.recent" row-key="id" size="small" empty-text="暂无 generation 记录">
          <el-table-column label="generation" min-width="180">
            <template #default="{ row }">
              <span class="mono">{{ row.generation }}</span>
            </template>
          </el-table-column>
          <el-table-column label="模型" min-width="150">
            <template #default="{ row }">
              {{ row.model }}
              <span class="muted"> · {{ row.provider }}</span>
            </template>
          </el-table-column>
          <el-table-column label="维度" width="70" prop="dimension" />
          <el-table-column label="状态" width="110">
            <template #default="{ row }">
              <el-tag
                size="small"
                effect="light"
                round
                :type="
                  row.status === 'active'
                    ? 'success'
                    : row.status === 'failed'
                      ? 'danger'
                      : 'info'
                "
              >
                {{ row.status }}
              </el-tag>
            </template>
          </el-table-column>
          <el-table-column label="创建时间" width="160">
            <template #default="{ row }">{{ formatDate(row.created_at) }}</template>
          </el-table-column>
          <el-table-column label="操作" width="150" fixed="right">
            <template #default="{ row }">
              <el-button
                link
                type="primary"
                :loading="retrievalBusy === row.id"
                @click="rebuildGeneration(row.id)"
              >
                重建
              </el-button>
              <el-button
                link
                type="primary"
                :disabled="row.status === 'active'"
                :loading="retrievalBusy === row.id"
                @click="activateGeneration(row.id)"
              >
                激活
              </el-button>
            </template>
          </el-table-column>
        </el-table>
      </div>

      <div v-if="retrieval" class="card">
        <div class="distribution-head">
          <strong>检索指标（近 {{ retrieval.metrics.since_minutes }} 分钟）</strong>
          <el-button size="small" :loading="retrievalLoading" @click="loadRetrieval">
            刷新
          </el-button>
        </div>
        <el-table :data="retrieval.metrics.groups" size="small" empty-text="窗口内暂无召回调用">
          <el-table-column label="集合" width="100" prop="kind" />
          <el-table-column label="模式" width="120" prop="mode" />
          <el-table-column label="调用" width="80" prop="count" />
          <el-table-column label="平均耗时" width="110">
            <template #default="{ row }">{{ row.avg_latency_ms }} ms</template>
          </el-table-column>
          <el-table-column label="最大耗时" width="110">
            <template #default="{ row }">{{ row.max_latency_ms }} ms</template>
          </el-table-column>
          <el-table-column label="降级" width="80" prop="degraded" />
        </el-table>
        <div v-if="retrieval.metrics.errors.length" class="error-chips">
          <el-tag
            v-for="item in retrieval.metrics.errors"
            :key="`${item.kind}-${item.error_code}`"
            size="small"
            type="danger"
            effect="plain"
          >
            {{ item.kind }} / {{ item.error_code || 'error' }} × {{ item.count }}
          </el-tag>
        </div>
      </div>
    </template>
  </div>
</template>

<style scoped>
.retrieval-actions {
  display: flex;
  gap: 6px;
  flex-wrap: wrap;
}

.retrieval-config {
  padding: 14px 16px;
}

.config-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(200px, 1fr));
  gap: 14px;
}

.config-grid div {
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.block {
  display: block;
}

.small {
  font-size: 11.5px;
}

.generation-card {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.generation-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
}

.distribution-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  margin-bottom: 8px;
}

.error-chips {
  display: flex;
  gap: 6px;
  flex-wrap: wrap;
  margin-top: 8px;
}

.stat-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(140px, 1fr));
  gap: 10px;
}

.stat-card {
  display: flex;
  flex-direction: column;
  gap: 4px;
  padding: 12px 14px;
}

.stat-label {
  color: var(--muted);
  font-size: 12px;
}

.stat-card strong {
  font-size: 19px;
}

.warn {
  color: var(--warning);
}

.danger {
  color: var(--danger);
}

.distribution {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.dist-block {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.chips {
  display: flex;
  gap: 6px;
  flex-wrap: wrap;
}

.filter-card {
  display: flex;
  gap: 8px;
  align-items: center;
  flex-wrap: wrap;
  padding: 12px 14px;
}

.filter-select {
  width: 160px;
}

.error-text {
  font-size: 11.5px;
  overflow-wrap: anywhere;
}

.pager {
  display: flex;
  align-items: center;
  justify-content: flex-end;
  gap: 8px;
  padding-top: 8px;
  font-size: 12px;
}
</style>
