<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { Connection, Refresh } from '@element-plus/icons-vue'
import { modelRolesApi, modelsApi } from '@/api/platform'
import { useAuthStore } from '@/stores/auth'
import type {
  ModelConfig,
  ModelRoleInfo,
  ModelRoleProbeResult,
  RagModelRoleName,
} from '@/types/api'

const ROLE_ORDER: RagModelRoleName[] = [
  'chat',
  'vision',
  'embedding',
  'memory',
  'reranker',
]
const ROLE_LABELS: Record<string, string> = {
  chat: 'Chat',
  vision: 'Vision',
  embedding: 'Embedding',
  memory: 'Memory',
  reranker: 'Reranker',
}
const ROLE_HINTS: Record<string, string> = {
  chat: '普通对话与工具调用；未绑定时使用默认启用模型配置。',
  vision: '图片/扫描件转 Markdown；必须显式绑定支持视觉的模型。',
  embedding: '知识与记忆向量化；禁止静默回退到 hash 向量。',
  memory: '长期记忆抽取与整理；未绑定时继承 Chat。',
  reranker: '可选的检索重排；未绑定表示停用，不阻断检索。',
}

interface RoleDraft {
  configId: string
  enabled: boolean
  embeddingDimensions: number | null
  maxInputTokens: number | null
  batchSize: number | null
}

const roles = ref<ModelRoleInfo[]>([])
const configs = ref<ModelConfig[]>([])
const drafts = reactive<Record<string, RoleDraft>>({})
const loading = ref(false)
const error = ref('')
const savingRole = ref('')
const probingRole = ref('')
const probes = reactive<Record<string, ModelRoleProbeResult | null>>({})

const auth = useAuthStore()
const canWrite = computed(() => auth.user?.is_superuser === true || auth.has('models:write'))

const sortedRoles = computed(() =>
  [...roles.value].sort(
    (a, b) => ROLE_ORDER.indexOf(a.role) - ROLE_ORDER.indexOf(b.role),
  ),
)

const enabledConfigs = computed(() => configs.value.filter((config) => config.enabled))

function configLabel(config: ModelConfig): string {
  const provider = config.provider_name || config.provider_type
  return `${config.display_name || config.name} · ${provider} / ${config.model_name}`
}

function roleLabel(role: ModelRoleInfo): string {
  return role.label || ROLE_LABELS[role.role] || role.role
}

function roleHint(role: ModelRoleInfo): string {
  return ROLE_HINTS[role.role] || ''
}

function isEmptyConfigAllowed(role: ModelRoleInfo): boolean {
  return role.role === 'chat' || role.role === 'memory' || role.role === 'reranker'
}

function emptyConfigLabel(role: ModelRoleInfo): string {
  if (role.role === 'chat') return '使用默认启用模型'
  if (role.role === 'memory') return '继承 Chat'
  if (role.role === 'reranker') return '停用（可选）'
  return '未绑定'
}

function initDraft(role: ModelRoleInfo) {
  drafts[role.role] = {
    configId: role.direct_config_id || '',
    enabled: role.enabled,
    embeddingDimensions: role.embedding_dimensions,
    maxInputTokens: role.max_input_tokens,
    batchSize: role.batch_size,
  }
}

function draftFor(role: ModelRoleInfo): RoleDraft {
  if (!drafts[role.role]) initDraft(role)
  return drafts[role.role]
}

function isDirty(role: ModelRoleInfo): boolean {
  const draft = draftFor(role)
  return (
    draft.configId !== (role.direct_config_id || '') ||
    draft.enabled !== role.enabled ||
    draft.embeddingDimensions !== role.embedding_dimensions ||
    draft.maxInputTokens !== role.max_input_tokens ||
    draft.batchSize !== role.batch_size
  )
}

async function load() {
  loading.value = true
  error.value = ''
  try {
    const [roleList, configList] = await Promise.all([
      modelRolesApi.list(),
      modelsApi.configs(),
    ])
    roles.value = roleList
    configs.value = configList
    for (const role of roleList) initDraft(role)
  } catch (err) {
    error.value = err instanceof Error ? err.message : '加载模型角色失败'
  } finally {
    loading.value = false
  }
}

async function save(role: ModelRoleInfo) {
  const draft = draftFor(role)
  if (role.role === 'embedding' && !draft.configId) {
    ElMessage.warning('Embedding 必须显式绑定模型配置')
    return
  }
  if (role.role === 'vision' && !draft.configId) {
    ElMessage.warning('Vision 必须显式绑定支持视觉的模型配置')
    return
  }
  savingRole.value = role.role
  try {
    const updated = await modelRolesApi.set(role.role, {
      config_id: draft.configId || null,
      enabled: draft.enabled,
      embedding_dimensions: draft.embeddingDimensions,
      max_input_tokens: draft.maxInputTokens,
      batch_size: draft.batchSize,
    })
    const index = roles.value.findIndex((item) => item.role === role.role)
    if (index >= 0) roles.value[index] = updated
    initDraft(updated)
    ElMessage.success(`${roleLabel(updated)} 已保存`)
  } catch (err) {
    const detail =
      typeof err === 'object' && err !== null && 'response' in err
        ? unwrapError(err)
        : err instanceof Error
          ? err.message
          : '保存失败'
    ElMessage.error(detail)
  } finally {
    savingRole.value = ''
  }
}

function unwrapError(err: unknown): string {
  if (typeof err !== 'object' || err === null || !('response' in err)) return '保存失败'
  const response = err.response
  if (typeof response !== 'object' || response === null || !('data' in response)) {
    return '保存失败'
  }
  const data = response.data
  if (typeof data === 'string') return data
  if (data && typeof data === 'object') {
    if ('detail' in data && typeof data.detail === 'string') return data.detail
    if ('message' in data && typeof data.message === 'string') return data.message
  }
  return '保存失败'
}

async function reset(role: ModelRoleInfo) {
  try {
    await ElMessageBox.confirm(
      `恢复 ${roleLabel(role)} 的默认绑定（等同于解除显式配置）？`,
      '重置模型角色',
      { confirmButtonText: '重置', cancelButtonText: '取消', type: 'warning' },
    )
  } catch {
    return
  }
  savingRole.value = role.role
  try {
    await modelRolesApi.reset(role.role)
    await load()
    ElMessage.success(`${roleLabel(role)} 已重置`)
  } catch (err) {
    ElMessage.error(unwrapError(err))
  } finally {
    savingRole.value = ''
  }
}

async function probe(role: ModelRoleInfo) {
  probingRole.value = role.role
  probes[role.role] = null
  try {
    probes[role.role] = await modelRolesApi.probe(role.role, 15)
  } catch (err) {
    ElMessage.error(`连通性测试失败：${unwrapError(err)}`)
  } finally {
    probingRole.value = ''
  }
}

onMounted(load)
</script>

<template>
  <section class="model-roles">
    <div class="section-heading">
      <div>
        <h3>RAG 模型角色</h3>
        <p class="muted">
          将 Chat、Vision、Embedding、Memory、Reranker 绑定到已有模型配置；凭据仍由供应商统一加密保存。
          未绑定 Chat 时使用默认启用模型；Memory 默认继承 Chat；Reranker 可选。
        </p>
      </div>
      <el-button :loading="loading" @click="load">
        <el-icon><Refresh /></el-icon>
        刷新
      </el-button>
    </div>

    <el-alert v-if="error" type="error" :closable="false" show-icon :title="error">
      <el-button link type="primary" @click="load">重试</el-button>
    </el-alert>

    <el-table v-loading="loading" :data="sortedRoles" row-key="role" class="role-table">
      <el-table-column label="角色" width="130">
        <template #default="{ row }">
          <div class="role-name">
            <strong>{{ roleLabel(row) }}</strong>
            <el-tag v-if="row.optional" size="small" effect="plain" round>可选</el-tag>
          </div>
          <div class="muted role-key mono">{{ row.role }}</div>
        </template>
      </el-table-column>

      <el-table-column label="绑定模型配置" min-width="260">
        <template #default="{ row }">
          <el-select
            v-model="draftFor(row).configId"
            clearable
            filterable
            :disabled="!canWrite"
            :placeholder="emptyConfigLabel(row)"
            class="config-select"
          >
            <el-option
              v-if="isEmptyConfigAllowed(row)"
              :label="emptyConfigLabel(row)"
              value=""
            />
            <el-option
              v-for="config in enabledConfigs"
              :key="config.id"
              :label="configLabel(config)"
              :value="config.id"
            />
          </el-select>
          <div class="muted role-hint">{{ roleHint(row) }}</div>
          <div v-if="row.inherited_from" class="muted inherited">
            继承自 {{ row.inherited_from }}：{{ row.config_name || '-' }}
          </div>
        </template>
      </el-table-column>

      <el-table-column label="状态" width="150">
        <template #default="{ row }">
          <el-tag
            size="small"
            effect="light"
            round
            :type="row.available ? 'success' : row.optional ? 'info' : 'danger'"
          >
            {{ row.available ? '可用' : row.optional ? '未启用' : '不可用' }}
          </el-tag>
          <div class="muted mono small">
            {{ row.provider_type || '-' }} / {{ row.model_name || '-' }}
          </div>
          <div v-if="row.issues.length" class="issues">
            <div v-for="issue in row.issues" :key="issue" class="issue">{{ issue }}</div>
          </div>
        </template>
      </el-table-column>

      <el-table-column label="参数" width="190">
        <template #default="{ row }">
          <div class="param-row">
            <span class="muted">维度</span>
            <el-input-number
              v-model="draftFor(row).embeddingDimensions"
              :min="1"
              :max="65536"
              :controls="false"
              size="small"
              class="param-input"
            />
          </div>
          <div class="param-row">
            <span class="muted">输入上限</span>
            <el-input-number
              v-model="draftFor(row).maxInputTokens"
              :min="1"
              :max="10000000"
              :controls="false"
              size="small"
              class="param-input"
            />
          </div>
          <div class="param-row">
            <span class="muted">批量</span>
            <el-input-number
              v-model="draftFor(row).batchSize"
              :min="1"
              :max="4096"
              :controls="false"
              size="small"
              class="param-input"
            />
          </div>
        </template>
      </el-table-column>

      <el-table-column label="启用" width="70">
        <template #default="{ row }">
          <el-switch v-model="draftFor(row).enabled" :disabled="!canWrite" />
        </template>
      </el-table-column>

      <el-table-column label="操作" width="170" fixed="right">
        <template #default="{ row }">
          <el-button
            link
            type="primary"
            :disabled="!isDirty(row)"
            :loading="savingRole === row.role"
            @click="save(row)"
          >
            保存
          </el-button>
          <el-button link type="info" @click="reset(row)">重置</el-button>
          <el-button
            link
            type="primary"
            :icon="Connection"
            :loading="probingRole === row.role"
            @click="probe(row)"
          >
            测试
          </el-button>
          <div v-if="probes[row.role]" class="probe-result">
            <span :class="probes[row.role]?.ok ? 'ok' : 'fail'">
              {{ probes[row.role]?.ok ? '连接成功' : '连接失败' }}
            </span>
            <span class="muted mono"> {{ probes[row.role]?.latency_ms }}ms</span>
            <div v-if="probes[row.role]?.dimension" class="muted mono">
              dim {{ probes[row.role]?.dimension }}
            </div>
            <div v-if="probes[row.role]?.message" class="muted probe-message">
              {{ probes[row.role]?.message }}
            </div>
          </div>
        </template>
      </el-table-column>
    </el-table>

    <div class="role-notes muted">
      <p>Chat 未绑定：回退到默认启用配置，保持既有部署兼容。</p>
      <p>Embedding/Vision 必须显式绑定：不会静默借用 Chat 模型或 hash 向量。</p>
      <p>探测仅发送合成输入，不读取业务正文，也不返回 API Key。</p>
    </div>
  </section>
</template>

<style scoped>
.model-roles {
  display: flex;
  flex-direction: column;
  gap: 14px;
  padding-top: 8px;
}

.section-heading {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
}

.section-heading h3 {
  margin: 0 0 4px;
  font-size: 16px;
}

.section-heading p {
  margin: 0;
  font-size: 12.5px;
  max-width: 720px;
}

.role-name {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
}

.role-key {
  font-size: 11px;
}

.config-select {
  width: 100%;
}

.role-hint {
  font-size: 11.5px;
  margin-top: 3px;
}

.inherited {
  font-size: 11.5px;
  margin-top: 2px;
}

.small {
  font-size: 11px;
  margin-top: 2px;
}

.issues {
  margin-top: 4px;
}

.issue {
  font-size: 11px;
  color: var(--danger);
  overflow-wrap: anywhere;
}

.param-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
  font-size: 11.5px;
  margin-bottom: 2px;
}

.param-input {
  width: 92px;
}

.probe-result {
  margin-top: 4px;
  font-size: 11.5px;
}

.probe-result .ok {
  color: var(--success);
}

.probe-result .fail {
  color: var(--danger);
}

.probe-message {
  overflow-wrap: anywhere;
}

.role-notes {
  font-size: 12px;
}

.role-notes p {
  margin: 2px 0;
}
</style>
