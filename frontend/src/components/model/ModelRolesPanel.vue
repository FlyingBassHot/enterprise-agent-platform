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
  embeddingDimensions: number | string | null
  maxInputTokens: number | string | null
  batchSize: number | string | null
}

// Only the embedding role consumes these parameters (retrieval/roles.py);
// other roles take their context limits from the model config capabilities.
const EMBEDDING_DIMENSION_OPTIONS = [512, 768, 1024, 1536, 2048, 3072, 4096]
const MAX_INPUT_TOKEN_OPTIONS = [2048, 4096, 8192, 16384, 32768]
const BATCH_SIZE_OPTIONS = [8, 16, 20, 32, 64, 128]
const DEFAULT_MAX_INPUT_TOKENS = 8192
const DEFAULT_BATCH_SIZE = 32
// Dimensions are model facts: guessing one (historically 1536) silently broke
// every ingestion with "维度不匹配". Unknown models must be probed instead.
const DIMENSION_BY_MODEL: Array<[string, number]> = [
  ['qwen3.7-text-embedding-flash', 1024],
  ['qwen3.7-text-embedding', 1024],
  ['text-embedding-3-large', 3072],
  ['text-embedding-3-small', 1536],
  ['qwen3-embedding-8b', 4096],
  ['qwen3-embedding-4b', 2560],
  ['qwen3-embedding-0.6b', 1024],
  ['bge-m3', 1024],
  ['bge-large', 1024],
  ['nomic-embed', 768],
  ['gemini-embedding', 3072],
]

function positiveInt(value: number | string | null | undefined): number | null {
  const parsed = Number(value)
  return Number.isFinite(parsed) && parsed > 0 ? Math.floor(parsed) : null
}

function numericOptions(base: number[], current: number | string | null): number[] {
  const options = [...base]
  const value = positiveInt(current)
  if (value !== null && !options.includes(value)) options.push(value)
  return options.sort((a, b) => a - b)
}

function recommendedDimension(configId: string): number | null {
  const config = configs.value.find((item) => item.id === configId)
  if (!config) return null
  const sources = [
    config.extra as Record<string, unknown>,
    config.capabilities as unknown as Record<string, unknown>,
  ]
  for (const source of sources) {
    const declared = positiveInt(source?.embedding_dimensions as number | undefined)
    if (declared !== null) return declared
  }
  const name = `${config.model_name} ${config.name}`.toLowerCase()
  const matched = DIMENSION_BY_MODEL.find(([needle]) => name.includes(needle))
  return matched ? matched[1] : null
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

function configsForRole(role: ModelRoleInfo): ModelConfig[] {
  return configs.value.filter(
    (config) =>
      config.enabled && (config.roles || []).includes(role.role as RagModelRoleName),
  )
}

function configMismatch(role: ModelRoleInfo): boolean {
  const bound = role.direct_config_id
  if (!bound) return false
  return !configsForRole(role).some((config) => config.id === bound)
}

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
  const embedding = role.role === 'embedding'
  drafts[role.role] = {
    configId: role.direct_config_id || '',
    enabled: role.enabled,
    embeddingDimensions: embedding
      ? positiveInt(role.embedding_dimensions) ??
        recommendedDimension(role.direct_config_id || '')
      : null,
    maxInputTokens: embedding
      ? positiveInt(role.max_input_tokens) ?? DEFAULT_MAX_INPUT_TOKENS
      : null,
    batchSize: embedding
      ? positiveInt(role.batch_size) ?? DEFAULT_BATCH_SIZE
      : null,
  }
}

function onConfigChange(role: ModelRoleInfo) {
  if (role.role !== 'embedding') return
  draftFor(role).embeddingDimensions = recommendedDimension(draftFor(role).configId)
  probes[role.role] = null
}

function draftFor(role: ModelRoleInfo): RoleDraft {
  if (!drafts[role.role]) initDraft(role)
  return drafts[role.role]
}

function sameNumber(
  value: number | string | null,
  server: number | null,
  fallback = 0,
): boolean {
  return (positiveInt(value) ?? 0) === (server ?? fallback)
}

function isDirty(role: ModelRoleInfo): boolean {
  const draft = draftFor(role)
  if (role.role !== 'embedding') {
    return (
      draft.configId !== (role.direct_config_id || '') ||
      draft.enabled !== role.enabled
    )
  }
  return (
    draft.configId !== (role.direct_config_id || '') ||
    draft.enabled !== role.enabled ||
    !sameNumber(draft.embeddingDimensions, role.embedding_dimensions) ||
    !sameNumber(draft.maxInputTokens, role.max_input_tokens, DEFAULT_MAX_INPUT_TOKENS) ||
    !sameNumber(draft.batchSize, role.batch_size, DEFAULT_BATCH_SIZE)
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
    error.value = err instanceof Error && /[\u4e00-\u9fff]/.test(err.message) ? err.message : '加载模型角色失败'
  } finally {
    loading.value = false
  }
}

async function save(role: ModelRoleInfo) {
  const draft = draftFor(role)
  if (
    draft.configId &&
    !configsForRole(role).some((config) => config.id === draft.configId)
  ) {
    ElMessage.warning(
      `所选模型配置未在“模型配置”中勾选 ${roleLabel(role)} 类别，或已停用`,
    )
    return
  }
  if (role.role === 'embedding' && !draft.configId) {
    ElMessage.warning('Embedding 必须显式绑定模型配置')
    return
  }
  if (role.role === 'vision' && !draft.configId) {
    ElMessage.warning('Vision 必须显式绑定支持视觉的模型配置')
    return
  }
  if (role.role === 'embedding') {
    const entered =
      positiveInt(draft.embeddingDimensions) ?? recommendedDimension(draft.configId)
    if (!entered) {
      ElMessage.warning(
        '请先填写向量维度：未知模型请点击“测试”探测实际维度，避免索引时报维度不匹配',
      )
      return
    }
    const probed = probes[role.role]?.dimension
    if (probingRole.value !== role.role && probed && probed !== entered) {
      ElMessage.warning(
        `配置的维度 ${entered} 与模型实测 ${probed} 不一致，请点击“使用实测维度”后再保存`,
      )
      return
    }
  }
  savingRole.value = role.role
  try {
    const embedding = role.role === 'embedding'
    const dimension = embedding
      ? positiveInt(draft.embeddingDimensions) ?? recommendedDimension(draft.configId)
      : null
    const maxInputTokens = embedding
      ? positiveInt(draft.maxInputTokens) ?? DEFAULT_MAX_INPUT_TOKENS
      : null
    const batchSize = embedding
      ? positiveInt(draft.batchSize) ?? DEFAULT_BATCH_SIZE
      : null
    const updated = await modelRolesApi.set(role.role, {
      config_id: draft.configId || null,
      enabled: draft.enabled,
      embedding_dimensions: dimension,
      max_input_tokens: maxInputTokens,
      batch_size: batchSize,
    })
    draft.embeddingDimensions = dimension
    draft.maxInputTokens = maxInputTokens
    draft.batchSize = batchSize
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

function probeDimensionMismatch(role: ModelRoleInfo): boolean {
  if (role.role !== 'embedding') return false
  const probed = probes[role.role]?.dimension
  if (!probed) return false
  return probed !== positiveInt(draftFor(role).embeddingDimensions)
}

function adoptProbedDimension(role: ModelRoleInfo) {
  const probed = probes[role.role]?.dimension
  if (!probed) return
  draftFor(role).embeddingDimensions = probed
  ElMessage.success(`已填入实测维度 ${probed}，保存后生效`)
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
          每个角色只列出在“模型配置”中勾选了对应类别的启用配置。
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

    <div v-loading="loading" class="record-list">
      <div v-for="row in sortedRoles" :key="row.role" class="record-row">
        <div class="record-main">
          <div class="record-title">
            <strong>{{ roleLabel(row) }}</strong>
            <el-tag v-if="row.optional" size="small" effect="plain" round>可选</el-tag>
            <span class="muted mono role-key">{{ row.role }}</span>
            <el-tag
              size="small"
              effect="light"
              round
              :type="row.available ? 'success' : row.optional ? 'info' : 'danger'"
            >
              {{ row.available ? '可用' : row.optional ? '未启用' : '不可用' }}
            </el-tag>
          </div>

          <div class="role-binding">
            <el-select
              v-model="draftFor(row).configId"
              clearable
              filterable
              :disabled="!canWrite"
              :placeholder="emptyConfigLabel(row)"
              class="config-select"
              @change="onConfigChange(row)"
            >
              <el-option
                v-if="isEmptyConfigAllowed(row)"
                :label="emptyConfigLabel(row)"
                value=""
              />
              <el-option
                v-for="config in configsForRole(row)"
                :key="config.id"
                :label="configLabel(config)"
                :value="config.id"
              />
            </el-select>
            <div class="muted role-hint">{{ roleHint(row) }}</div>
            <div v-if="configMismatch(row)" class="issue">
              当前绑定的配置未勾选 {{ roleLabel(row) }} 类别或已停用；请重新选择，或在“模型配置”中补充该类别。
            </div>
            <div v-else-if="!configsForRole(row).length" class="muted role-hint">
              没有已启用且勾选 {{ roleLabel(row) }} 类别的模型配置。
            </div>
            <div v-if="row.inherited_from" class="muted inherited">
              继承自 {{ row.inherited_from }}：{{ row.config_name || '-' }}
            </div>
          </div>

          <div class="record-attrs">
            <span class="record-attr">
              <span class="muted">模型</span>
              <span class="mono">{{ row.provider_type || '-' }} / {{ row.model_name || '-' }}</span>
            </span>
            <span v-if="row.issues.length" class="issue">{{ row.issues.join('；') }}</span>
          </div>

          <div v-if="row.role === 'embedding'" class="role-params">
            <div class="param-row">
              <span class="param-label muted">维度</span>
              <el-select
                v-model="draftFor(row).embeddingDimensions"
                filterable
                allow-create
                default-first-option
                :disabled="!canWrite"
                size="small"
                class="param-input"
                placeholder="必填"
              >
                <el-option
                  v-for="dim in numericOptions(
                    EMBEDDING_DIMENSION_OPTIONS,
                    draftFor(row).embeddingDimensions,
                  )"
                  :key="dim"
                  :label="`${dim}`"
                  :value="dim"
                />
              </el-select>
              <span class="param-help muted">
                向量维度，必须与模型实际输出一致；影响索引与查询向量是否兼容。
              </span>
            </div>
            <div class="param-row">
              <span class="param-label muted">输入上限</span>
              <el-select
                v-model="draftFor(row).maxInputTokens"
                filterable
                allow-create
                default-first-option
                :disabled="!canWrite"
                size="small"
                class="param-input"
              >
                <el-option
                  v-for="tokens in numericOptions(
                    MAX_INPUT_TOKEN_OPTIONS,
                    draftFor(row).maxInputTokens,
                  )"
                  :key="tokens"
                  :label="`${tokens} tokens`"
                  :value="tokens"
                />
              </el-select>
              <span class="param-help muted">
                单条文本送模型前的 token 截断阈值（按 1 token ≈ 4 字符换算），防止超长报错和额外计费。
              </span>
            </div>
            <div class="param-row">
              <span class="param-label muted">批量</span>
              <el-select
                v-model="draftFor(row).batchSize"
                filterable
                allow-create
                default-first-option
                :disabled="!canWrite"
                size="small"
                class="param-input"
              >
                <el-option
                  v-for="size in numericOptions(
                    BATCH_SIZE_OPTIONS,
                    draftFor(row).batchSize,
                  )"
                  :key="size"
                  :label="`${size}`"
                  :value="size"
                />
              </el-select>
              <span class="param-help muted">
                单次 /embeddings 请求携带的文本条数；越大越快，过大容易触发限流或超时。
              </span>
            </div>
          </div>

          <div v-if="probes[row.role]" class="probe-result">
            <span :class="probes[row.role]?.ok ? 'ok' : 'fail'">
              {{ probes[row.role]?.ok ? '连接成功' : '连接失败' }}
            </span>
            <span class="muted mono"> {{ probes[row.role]?.latency_ms }}ms</span>
            <span v-if="probes[row.role]?.dimension" class="muted mono">
              dim {{ probes[row.role]?.dimension }}
            </span>
            <span v-if="probes[row.role]?.message" class="muted probe-message">
              {{ probes[row.role]?.message }}
            </span>
            <template v-if="probeDimensionMismatch(row)">
              <span class="fail">配置维度与实测不一致</span>
              <el-button link type="warning" size="small" @click="adoptProbedDimension(row)">
                使用实测维度 {{ probes[row.role]?.dimension }}
              </el-button>
            </template>
          </div>
        </div>

        <div class="record-actions role-actions">
          <span class="muted">启用</span>
          <el-switch v-model="draftFor(row).enabled" :disabled="!canWrite" />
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
        </div>
      </div>
      <el-empty
        v-if="!loading && !sortedRoles.length"
        description="暂无模型角色"
        :image-size="80"
      />
    </div>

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

.role-key {
  font-size: 11px;
}

.role-binding {
  display: flex;
  flex-direction: column;
  gap: 4px;
  min-width: 0;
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

.issue {
  font-size: 11px;
  color: var(--danger);
  overflow-wrap: anywhere;
}

.role-params {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.param-row {
  display: grid;
  grid-template-columns: 60px 140px minmax(0, 1fr);
  align-items: center;
  gap: 8px;
  margin: 0;
  font-size: 11.5px;
}

.param-label {
  white-space: nowrap;
}

.param-help {
  font-size: 11px;
  line-height: 1.4;
}

.param-input {
  width: 140px;
}

.role-actions {
  justify-content: flex-end;
}

.probe-result {
  display: flex;
  flex-wrap: wrap;
  gap: 4px 8px;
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
