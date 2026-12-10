<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import { ArrowDown, Plus, Refresh } from '@element-plus/icons-vue'
import PageHeader from '@/components/PageHeader.vue'
import PageGuide from '@/components/PageGuide.vue'
import StatusTag from '@/components/StatusTag.vue'
import JsonBlock from '@/components/JsonBlock.vue'
import OverflowText from '@/components/OverflowText.vue'
import { agentsApi, usersApi } from '@/api/platform'
import { useAuthStore } from '@/stores/auth'
import type {
  AgentAccessInfo,
  AgentInfo,
  AgentPublishOptions,
  AgentValidation,
  AgentVersion,
  AgentVisibility,
  UserInfo,
} from '@/types/api'
import { formatDate, shortId } from '@/utils/format'

const router = useRouter()
const auth = useAuthStore()

const agents = ref<AgentInfo[]>([])
const loading = ref(false)
const error = ref('')
const statusFilter = ref('all')

const validatingId = ref('')
const publishingId = ref('')
const deletingId = ref('')
const validation = ref<AgentValidation | null>(null)
const validationVisible = ref(false)

const publishVisible = ref(false)
const publishTarget = ref<AgentInfo | null>(null)
const publishForm = ref({
  visibility: 'all' as AgentVisibility,
  max_concurrency: 4,
  max_queue_size: 20,
})

const accessVisible = ref(false)
const accessAgent = ref<AgentInfo | null>(null)
const accessLoading = ref(false)
const accessError = ref('')
const accessGrants = ref<AgentAccessInfo[]>([])
const accessUsers = ref<UserInfo[]>([])
const accessUserId = ref('')
const accessSaving = ref(false)

const versionsVisible = ref(false)
const versionsLoading = ref(false)
const versionsError = ref('')
const versionsAgent = ref<AgentInfo | null>(null)
const versions = ref<AgentVersion[]>([])
const selectedVersionId = ref('')

const canWrite = computed(() => auth.has('agents:write'))
const canPublish = computed(() => auth.has('agents:publish'))

// Every data column shares one width; only the actions column keeps its own.
const DATA_COLUMN_COUNT = 5
const ACTION_COLUMN_WIDTH = 300
const MIN_DATA_COLUMN_WIDTH = 96
const tableWrap = ref<HTMLElement | null>(null)
const dataColumnWidth = ref(120)
const columnVars = computed(() => ({
  '--data-column-width': `${dataColumnWidth.value}px`,
  '--action-column-width': `${ACTION_COLUMN_WIDTH}px`,
}))
let tableObserver: ResizeObserver | undefined

function measureColumns() {
  const width = tableWrap.value?.clientWidth ?? 0
  if (width <= 0) return
  dataColumnWidth.value = Math.max(
    MIN_DATA_COLUMN_WIDTH,
    Math.floor((width - ACTION_COLUMN_WIDTH) / DATA_COLUMN_COUNT),
  )
}

const filteredAgents = computed(() =>
  statusFilter.value === 'all'
    ? agents.value
    : agents.value.filter((agent) => agent.status === statusFilter.value),
)

const selectedVersion = computed(
  () => versions.value.find((item) => item.id === selectedVersionId.value) || null,
)

const statusOptions = computed(() => [
  { value: 'all', label: '全部', count: agents.value.length },
  {
    value: 'draft',
    label: '草稿',
    count: agents.value.filter((item) => item.status === 'draft').length,
  },
  {
    value: 'published',
    label: '已发布',
    count: agents.value.filter((item) => item.status === 'published').length,
  },
  {
    value: 'disabled',
    label: '已停用',
    count: agents.value.filter((item) => item.status === 'disabled').length,
  },
])

function describeError(value: unknown): string {
  if (typeof value === 'object' && value !== null && 'response' in value) {
    const response = (value as { response?: { data?: { message?: string } } }).response
    if (response?.data?.message) return response.data.message
  }
  return value instanceof Error && /[\u4e00-\u9fff]/.test(value.message) ? value.message : '请求失败'
}

async function load() {
  loading.value = true
  error.value = ''
  try {
    agents.value = await agentsApi.list()
  } catch (err) {
    agents.value = []
    error.value = describeError(err)
  } finally {
    loading.value = false
  }
}

function goCreate() {
  void router.push('/agents/new')
}

function goEdit(agent: AgentInfo) {
  void router.push(`/agents/${agent.id}/edit`)
}

function goWorkspace(agent: AgentInfo) {
  void router.push(`/workspaces/${agent.id}`)
}

async function validateAgent(agent: AgentInfo) {
  validatingId.value = agent.id
  try {
    validation.value = await agentsApi.validate(agent.id)
    validationVisible.value = true
  } catch {
    // interceptor surfaces the backend message
  } finally {
    validatingId.value = ''
  }
}

function accessUserLabel(userId: string): string {
  const user = accessUsers.value.find((item) => item.id === userId)
  if (!user) return userId
  return user.display_name ? `${user.display_name} (${user.username})` : user.username
}

function openPublish(agent: AgentInfo) {
  publishTarget.value = agent
  publishForm.value = {
    visibility: agent.visibility || 'all',
    max_concurrency: agent.max_concurrency || 4,
    max_queue_size: agent.max_queue_size ?? 20,
  }
  publishVisible.value = true
}

async function submitPublish() {
  const agent = publishTarget.value
  if (!agent) return
  publishingId.value = agent.id
  try {
    let result: AgentValidation
    try {
      result = await agentsApi.validate(agent.id)
    } catch {
      return
    }
    if (!result.valid) {
      validation.value = result
      validationVisible.value = true
      return
    }
    if (result.warnings.length) {
      try {
        await ElMessageBox.confirm(result.warnings.join('\n'), '发布前提示', {
          confirmButtonText: '仍然发布',
          cancelButtonText: '取消',
          type: 'warning',
        })
      } catch {
        return
      }
    }
    const payload: AgentPublishOptions = {
      visibility: publishForm.value.visibility,
      max_concurrency: publishForm.value.max_concurrency,
      max_queue_size: publishForm.value.max_queue_size,
    }
    let published: AgentInfo
    try {
      published = await agentsApi.publish(agent.id, payload)
    } catch {
      // interceptor surfaces the backend message
      return
    }
    ElMessage.success('Agent 已发布')
    publishVisible.value = false
    await load()
    if (payload.visibility === 'selected') await openAccess(published)
  } finally {
    publishingId.value = ''
  }
}

function rowBusy(agent: AgentInfo): boolean {
  return validatingId.value === agent.id || deletingId.value === agent.id
}

async function runRowAction(command: string, agent: AgentInfo) {
  switch (command) {
    case 'validate':
      await validateAgent(agent)
      break
    case 'access':
      await openAccess(agent)
      break
    case 'disable':
      await disableAgent(agent)
      break
    case 'versions':
      await openVersions(agent)
      break
  }
}

async function deleteAgent(agent: AgentInfo) {
  try {
    await ElMessageBox.confirm(
      `确定删除 Agent「${agent.name}」吗？删除后不可恢复，其版本、使用授权与文件根目录挂载将一并删除；正在运行的任务可能失败。`,
      '删除确认',
      { confirmButtonText: '删除', cancelButtonText: '取消', type: 'error' },
    )
  } catch {
    return
  }
  deletingId.value = agent.id
  try {
    await agentsApi.remove(agent.id)
    ElMessage.success('Agent 已删除')
    await load()
  } catch {
    // interceptor surfaces the backend message
  } finally {
    deletingId.value = ''
  }
}

async function openAccess(agent: AgentInfo) {
  accessAgent.value = agent
  accessVisible.value = true
  accessError.value = ''
  accessUserId.value = ''
  await loadAccess()
  if (!accessUsers.value.length) {
    try {
      accessUsers.value = await usersApi.list()
    } catch {
      // Manual user_id entry still works without the user directory.
    }
  }
}

async function loadAccess() {
  const agent = accessAgent.value
  if (!agent) return
  accessLoading.value = true
  accessError.value = ''
  try {
    accessGrants.value = await agentsApi.access(agent.id)
  } catch (err) {
    accessGrants.value = []
    accessError.value = describeError(err)
  } finally {
    accessLoading.value = false
  }
}

async function grantAccess() {
  const agent = accessAgent.value
  const userId = accessUserId.value.trim()
  if (!agent || !userId) return
  accessSaving.value = true
  try {
    await agentsApi.grantAccess(agent.id, userId)
    ElMessage.success('已授权')
    accessUserId.value = ''
    await loadAccess()
  } catch {
    // interceptor surfaces the backend message
  } finally {
    accessSaving.value = false
  }
}

async function revokeAccess(userId: string) {
  const agent = accessAgent.value
  if (!agent) return
  try {
    await ElMessageBox.confirm(`确定撤销用户 ${accessUserLabel(userId)} 的使用授权吗？`, '撤销授权', {
      confirmButtonText: '撤销',
      cancelButtonText: '取消',
      type: 'warning',
    })
  } catch {
    return
  }
  try {
    await agentsApi.revokeAccess(agent.id, userId)
    ElMessage.success('授权已撤销')
    await loadAccess()
  } catch {
    // interceptor surfaces the backend message
  }
}

async function disableAgent(agent: AgentInfo) {
  try {
    await ElMessageBox.confirm(`确定停用 Agent「${agent.name}」吗？`, '停用确认', {
      confirmButtonText: '停用',
      cancelButtonText: '取消',
      type: 'warning',
    })
  } catch {
    return
  }
  try {
    await agentsApi.disable(agent.id)
    ElMessage.success('Agent 已停用')
    await load()
  } catch {
    // interceptor surfaces the backend message
  }
}

async function openVersions(agent: AgentInfo) {
  versionsAgent.value = agent
  versionsVisible.value = true
  versionsLoading.value = true
  versionsError.value = ''
  versions.value = []
  selectedVersionId.value = ''
  try {
    versions.value = await agentsApi.versions(agent.id)
    selectedVersionId.value = versions.value[0]?.id || ''
  } catch (err) {
    versionsError.value = describeError(err)
  } finally {
    versionsLoading.value = false
  }
}

onMounted(() => {
  void load()
  measureColumns()
  if (typeof ResizeObserver !== 'undefined' && tableWrap.value) {
    tableObserver = new ResizeObserver(measureColumns)
    tableObserver.observe(tableWrap.value)
  }
})

onBeforeUnmount(() => tableObserver?.disconnect())
</script>

<template>
  <div class="page-stack">
    <PageHeader title="Agent 管理" subtitle="配置化 Agent、版本发布与生命周期管理">
      <template #actions>
        <el-button :loading="loading" @click="load">
          <el-icon><Refresh /></el-icon>
          刷新
        </el-button>
        <el-button v-if="canWrite" type="primary" :icon="Plus" @click="goCreate">
          新建 Agent
        </el-button>
      </template>
    </PageHeader>

    <PageGuide title="使用说明：Agent 发布、可见范围与并发">
      <ul>
        <li>
          草稿配置可随时修改；<strong>发布</strong>会生成不可变版本快照，普通用户运行的是已发布版本。
          再次发布产生新版本，不会改写历史版本。
        </li>
        <li>
          可见范围 <code>all</code> 对所有普通用户开放；<code>selected</code> 需要发布后到“授权”抽屉按用户逐个授予，
          未授权用户既看不到也无法提交任务。
        </li>
        <li>
          停用只阻止新任务，已在运行的任务按平台策略继续或取消；停用后仍可直接删除，再次启用需要重新发布。
          <strong>删除</strong>会永久移除 Agent 及其版本、授权和文件根目录挂载，不可恢复。
        </li>
        <li>
          <code>max_concurrency</code> 控制该 Agent 的并行执行数，<code>max_queue_size</code> 控制排队上限；
          平台级与用户级并发限制仍会叠加生效，超出后提交会被拒绝或排队。
        </li>
        <li>
          Agent 的工具列表决定模型“看得到”哪些工具，基础工具由平台自动附加；
          工具实际执行时还会再次检查工具权限范围与审批。
        </li>
      </ul>
    </PageGuide>

    <el-alert v-if="error" type="error" :closable="false" show-icon :title="error">
      <el-button link type="primary" @click="load">重试</el-button>
    </el-alert>

    <div class="card">
      <div class="toolbar filter-bar">
        <el-radio-group v-model="statusFilter" size="small">
          <el-radio-button
            v-for="option in statusOptions"
            :key="option.value"
            :value="option.value"
          >
            {{ option.label }} ({{ option.count }})
          </el-radio-button>
        </el-radio-group>
        <span class="muted">共 {{ filteredAgents.length }} 个 Agent</span>
      </div>

      <div ref="tableWrap" class="table-wrap" :style="columnVars">
        <el-table
          v-loading="loading"
          :data="filteredAgents"
          row-key="id"
          size="small"
          class="agent-table"
        >
          <el-table-column label="名称" :width="dataColumnWidth">
            <template #default="{ row }">
              <div class="cell-stack">
                <OverflowText :text="row.name" strong />
                <OverflowText :text="shortId(row.id, 10)" muted mono small />
              </div>
            </template>
          </el-table-column>
          <el-table-column label="描述" :width="dataColumnWidth">
            <template #default="{ row }">
              <OverflowText :text="row.description || '-'" muted small />
            </template>
          </el-table-column>
          <el-table-column label="状态" :width="dataColumnWidth">
            <template #default="{ row }">
              <StatusTag :status="row.status" />
            </template>
          </el-table-column>
          <el-table-column label="当前版本" :width="dataColumnWidth">
            <template #default="{ row }">
              <OverflowText
                v-if="row.current_version"
                :text="`v${row.current_version}`"
                mono
              />
              <OverflowText v-else text="未发布" muted small />
            </template>
          </el-table-column>
          <el-table-column label="更新时间" :width="dataColumnWidth">
            <template #default="{ row }">
              <OverflowText :text="formatDate(row.updated_at)" small />
            </template>
          </el-table-column>
          <el-table-column label="操作" :width="ACTION_COLUMN_WIDTH" fixed="right">
            <template #default="{ row }">
              <div class="row-actions">
                <el-button
                  v-if="auth.has('executions:write') && row.status === 'published'"
                  link
                  type="primary"
                  @click="goWorkspace(row)"
                >
                  进入工作区
                </el-button>
                <el-button v-if="canWrite" link type="primary" @click="goEdit(row)">编辑</el-button>
                <el-button
                  v-if="canPublish"
                  link
                  type="success"
                  :loading="publishingId === row.id"
                  @click="openPublish(row)"
                >
                  {{ row.status === 'published' ? '重新发布' : '发布' }}
                </el-button>
                <el-dropdown trigger="click" @command="(command: string) => runRowAction(command, row)">
                  <el-button link type="primary" :loading="rowBusy(row)">
                    更多
                    <el-icon class="el-icon--right"><ArrowDown /></el-icon>
                  </el-button>
                  <template #dropdown>
                    <el-dropdown-menu>
                      <el-dropdown-item command="validate">校验</el-dropdown-item>
                      <el-dropdown-item
                        v-if="canPublish && row.status === 'published'"
                        command="access"
                      >
                        授权
                      </el-dropdown-item>
                      <el-dropdown-item
                        v-if="canPublish && row.status === 'published'"
                        command="disable"
                      >
                        停用
                      </el-dropdown-item>
                      <el-dropdown-item command="versions" divided>版本</el-dropdown-item>
                    </el-dropdown-menu>
                  </template>
                </el-dropdown>
                <el-button
                  v-if="canWrite"
                  link
                  type="danger"
                  :loading="deletingId === row.id"
                  @click="deleteAgent(row)"
                >
                  删除
                </el-button>
              </div>
            </template>
          </el-table-column>
          <template #empty>
            <el-empty
              :description="statusFilter === 'all' ? '暂无 Agent，点击右上角新建' : '当前筛选条件下没有 Agent'"
              :image-size="80"
            />
          </template>
        </el-table>
      </div>

    </div>

    <el-dialog v-model="validationVisible" title="校验结果" width="560px">
      <template v-if="validation">
        <div class="validation-head">
          <StatusTag :status="validation.valid ? 'success' : 'failed'" />
          <span class="muted">
            {{ validation.valid ? '配置校验通过' : '配置存在错误，请修复后重试' }}
          </span>
        </div>
        <el-alert
          v-if="validation.errors.length"
          type="error"
          :closable="false"
          title="错误"
          class="validation-alert"
        >
          <ul class="check-list">
            <li v-for="item in validation.errors" :key="item">{{ item }}</li>
          </ul>
        </el-alert>
        <el-alert
          v-if="validation.warnings.length"
          type="warning"
          :closable="false"
          title="警告"
          class="validation-alert"
        >
          <ul class="check-list">
            <li v-for="item in validation.warnings" :key="item">{{ item }}</li>
          </ul>
        </el-alert>
        <el-empty
          v-if="!validation.errors.length && !validation.warnings.length"
          description="无错误或警告"
          :image-size="50"
        />
      </template>
      <template #footer>
        <el-button @click="validationVisible = false">关闭</el-button>
      </template>
    </el-dialog>

    <el-dialog
      v-model="publishVisible"
      :title="publishTarget?.status === 'published' ? '重新发布 Agent' : '发布 Agent'"
      width="560px"
    >
      <div v-if="publishTarget" class="publish-head">
        <div>
          <div class="drawer-title">{{ publishTarget.name }}</div>
          <div class="muted mono">{{ publishTarget.id }}</div>
        </div>
        <StatusTag :status="publishTarget.status" />
      </div>
      <el-form label-position="top" @submit.prevent="submitPublish">
        <el-form-item label="可见范围">
          <el-radio-group v-model="publishForm.visibility">
            <el-radio-button value="all">全部用户</el-radio-button>
            <el-radio-button value="selected">指定用户</el-radio-button>
          </el-radio-group>
          <div class="inline-hint muted">
            全部用户无需逐人授权；指定用户发布后需在「授权」中按 user_id 授予。
          </div>
        </el-form-item>
        <div class="publish-grid">
          <el-form-item label="最大并发（max_concurrency）">
            <el-input-number
              v-model="publishForm.max_concurrency"
              :min="1"
              :max="64"
              controls-position="right"
              class="full"
            />
            <div class="inline-hint muted">单 Agent 同时运行的任务上限，1–64。</div>
          </el-form-item>
          <el-form-item label="队列上限（max_queue_size）">
            <el-input-number
              v-model="publishForm.max_queue_size"
              :min="0"
              :max="1000"
              controls-position="right"
              class="full"
            />
            <div class="inline-hint muted">超过并发后等待的任务数，0 表示不排队。</div>
          </el-form-item>
        </div>
      </el-form>
      <template #footer>
        <el-button @click="publishVisible = false">取消</el-button>
        <el-button
          type="primary"
          :loading="publishingId === publishTarget?.id"
          @click="submitPublish"
        >
          校验并发布
        </el-button>
      </template>
    </el-dialog>

    <el-drawer
      v-model="accessVisible"
      :title="`使用授权 · ${accessAgent?.name || ''}`"
      size="560px"
    >
      <el-alert
        v-if="accessError"
        type="error"
        :closable="false"
        show-icon
        :title="accessError"
        class="validation-alert"
      >
        <el-button link type="primary" @click="loadAccess">重试</el-button>
      </el-alert>
      <el-alert
        v-if="accessAgent && accessAgent.visibility !== 'selected'"
        type="info"
        :closable="false"
        show-icon
        title="当前可见范围为“全部用户”；单独授权只在切换为“指定用户”后决定可见性。"
        class="validation-alert"
      />

      <div class="access-grant">
        <el-select
          v-model="accessUserId"
          filterable
          allow-create
          default-first-option
          clearable
          class="access-user"
          placeholder="选择用户，或直接输入 user_id"
        >
          <el-option
            v-for="user in accessUsers"
            :key="user.id"
            :label="`${user.username}${user.display_name ? ` · ${user.display_name}` : ''}`"
            :value="user.id"
          />
        </el-select>
        <el-button
          type="primary"
          :loading="accessSaving"
          :disabled="!accessUserId"
          @click="grantAccess"
        >
          授权
        </el-button>
      </div>
      <div class="inline-hint muted">
        授权按用户 ID 持久保存；撤销后该用户无法再看到或提交此 Agent。
      </div>

      <el-table
        v-loading="accessLoading"
        :data="accessGrants"
        row-key="id"
        size="small"
        class="access-table"
      >
        <el-table-column label="用户" min-width="190">
          <template #default="{ row }">
            <div class="name-cell">
              <span>{{ accessUserLabel(row.user_id) }}</span>
              <span class="muted mono">{{ row.user_id }}</span>
            </div>
          </template>
        </el-table-column>
        <el-table-column label="授权时间" width="168">
          <template #default="{ row }">{{ formatDate(row.created_at) }}</template>
        </el-table-column>
        <el-table-column label="操作" width="80">
          <template #default="{ row }">
            <el-button link type="danger" @click="revokeAccess(row.user_id)">撤销</el-button>
          </template>
        </el-table-column>
        <template #empty>
          <el-empty description="暂无单独授权" :image-size="70" />
        </template>
      </el-table>
    </el-drawer>

    <el-drawer v-model="versionsVisible" title="版本记录" size="560px">
      <div v-if="versionsAgent" class="drawer-head">
        <div>
          <div class="drawer-title">{{ versionsAgent.name }}</div>
          <div class="muted mono">{{ versionsAgent.id }}</div>
        </div>
        <StatusTag :status="versionsAgent.status" />
      </div>

      <el-alert
        v-if="versionsError"
        type="error"
        :closable="false"
        show-icon
        :title="versionsError"
        class="validation-alert"
      />

      <el-skeleton v-if="versionsLoading" :rows="6" animated />
      <template v-else-if="versions.length">
        <el-select v-model="selectedVersionId" placeholder="选择版本" class="version-select">
          <el-option
            v-for="version in versions"
            :key="version.id"
            :label="`v${version.version} · ${formatDate(version.published_at || version.created_at)}`"
            :value="version.id"
          />
        </el-select>
        <template v-if="selectedVersion">
          <div class="version-meta">
            <div><span class="muted">状态</span><StatusTag :status="selectedVersion.status" /></div>
            <div>
              <span class="muted">发布时间</span>
              <span>{{ formatDate(selectedVersion.published_at || selectedVersion.created_at) }}</span>
            </div>
            <div>
              <span class="muted">发布人</span>
              <span class="mono">{{ shortId(selectedVersion.published_by, 12) }}</span>
            </div>
          </div>
          <div class="json-title">快照</div>
          <JsonBlock :value="selectedVersion.snapshot" max-height="420px" />
        </template>
      </template>
      <el-empty v-else-if="!versionsError" description="暂无发布版本" :image-size="80" />
    </el-drawer>
  </div>
</template>

<style scoped>
.card {
  background: var(--app-surface);
  border: 1px solid var(--app-border);
  border-radius: 14px;
  padding: 18px 20px;
}

.filter-bar {
  margin-bottom: 14px;
}

.table-wrap {
  width: 100%;
}

.agent-table :deep(col:not(:last-child)) {
  width: var(--data-column-width) !important;
}

.agent-table :deep(col:last-child) {
  width: var(--action-column-width) !important;
}

.agent-table :deep(.cell) {
  white-space: nowrap !important;
}

.cell-stack {
  display: flex;
  flex-direction: column;
  gap: 1px;
  min-width: 0;
  line-height: 1.4;
}

.cell-stack > * {
  min-width: 0;
}

.name-cell {
  display: flex;
  flex-direction: column;
  gap: 2px;
  line-height: 1.35;
}

.row-actions {
  display: flex;
  align-items: center;
  flex-wrap: nowrap;
  gap: 2px;
  white-space: nowrap;
}

.row-actions :deep(.el-button + .el-button) {
  margin-left: 0;
}

.row-actions :deep(.el-dropdown) {
  line-height: 1;
}

.validation-head {
  display: flex;
  align-items: center;
  gap: 10px;
  margin-bottom: 12px;
}

.validation-alert {
  margin-bottom: 10px;
}

.check-list {
  margin: 4px 0 0;
  padding-left: 18px;
  font-size: 12px;
  line-height: 1.7;
}

.drawer-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
  padding-bottom: 14px;
  border-bottom: 1px solid var(--app-border);
  margin-bottom: 14px;
}

.drawer-title {
  font-size: 16px;
  font-weight: 650;
  margin-bottom: 4px;
}

.version-select {
  width: 100%;
  margin-bottom: 14px;
}

.version-meta {
  display: flex;
  flex-wrap: wrap;
  gap: 18px;
  margin-bottom: 14px;
  font-size: 12px;
}

.version-meta > div {
  display: flex;
  align-items: center;
  gap: 6px;
}

.json-title {
  font-size: 12px;
  font-weight: 600;
  margin-bottom: 8px;
}

.publish-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
  padding-bottom: 12px;
  border-bottom: 1px solid var(--app-border);
  margin-bottom: 14px;
}

.publish-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 14px;
}

.access-grant {
  display: flex;
  gap: 8px;
  margin-bottom: 8px;
}

.access-user {
  flex: 1;
}

.access-table {
  margin-top: 12px;
}

.full {
  width: 100%;
}

.inline-hint {
  font-size: 12px;
  line-height: 1.6;
  margin-top: 4px;
}
</style>
