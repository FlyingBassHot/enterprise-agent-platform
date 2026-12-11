<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { Plus, Refresh } from '@element-plus/icons-vue'
import PageHeader from '@/components/PageHeader.vue'
import PageGuide from '@/components/PageGuide.vue'
import StatusTag from '@/components/StatusTag.vue'
import ModelRolesPanel from '@/components/model/ModelRolesPanel.vue'
import { modelsApi } from '@/api/platform'
import { useAuthStore } from '@/stores/auth'
import type {
  ModelCatalogLookup,
  ModelConfig,
  ModelProvider,
  ProviderProbe,
  RagModelRoleName,
} from '@/types/api'
import { formatDate } from '@/utils/format'

const auth = useAuthStore()

const MODEL_ROLE_OPTIONS: Array<{
  value: RagModelRoleName
  label: string
  hint: string
}> = [
  { value: 'chat', label: 'Chat', hint: '普通对话与 Agent 执行' },
  { value: 'vision', label: 'Vision', hint: '图片/扫描件解析' },
  { value: 'embedding', label: 'Embedding', hint: '知识与记忆向量化' },
  { value: 'memory', label: 'Memory', hint: '长期记忆抽取' },
  { value: 'reranker', label: 'Reranker', hint: '检索结果重排' },
]

const activeTab = ref<'providers' | 'configs' | 'roles'>('providers')
const providers = ref<ModelProvider[]>([])
const configs = ref<ModelConfig[]>([])
const loading = ref(false)
const error = ref('')
const healthLoadingId = ref('')
const probing = ref(false)
const probeResult = ref<ProviderProbe | null>(null)
const probeLoadingId = ref('')
const configModels = ref<string[]>([])
const configModelsLoading = ref(false)
const providerDetailVisible = ref(false)
const detailProvider = ref<ModelProvider | null>(null)
const configDetailVisible = ref(false)
const detailConfig = ref<ModelConfig | null>(null)
const modelPickerVisible = ref(false)
const pickerProvider = ref<ModelProvider | null>(null)
const pickerResult = ref<ProviderProbe | null>(null)
const pickerLoading = ref(false)
const pickerSelected = ref<string[]>([])
const pickerFilter = ref('')
const pickerSaving = ref(false)

const canWrite = computed(() => auth.has('models:write'))
const canManageProviders = computed(() => auth.user?.is_superuser === true || auth.has('*'))

const configsByProvider = computed(() => {
  const map = new Map<string, ModelConfig[]>()
  for (const config of configs.value) {
    const list = map.get(config.provider_id) || []
    list.push(config)
    map.set(config.provider_id, list)
  }
  return map
})

const pickerModels = computed(() => {
  const keyword = pickerFilter.value.trim().toLowerCase()
  const models = pickerResult.value?.models || []
  if (!keyword) return models
  return models.filter((item) => item.id.toLowerCase().includes(keyword))
})

const providerVisible = ref(false)
const editingProvider = ref<ModelProvider | null>(null)
const savingProvider = ref(false)
const providerForm = ref({
  name: '',
  provider_type: 'mock',
  base_url: '',
  api_key: '',
  description: '',
  enabled: true,
})

const configVisible = ref(false)
const editingConfig = ref<ModelConfig | null>(null)
const savingConfig = ref(false)
const catalogLookup = ref<ModelCatalogLookup | null>(null)
const catalogLoading = ref(false)
const advancedOverride = ref(false)

const catalogLocked = computed(
  () => !advancedOverride.value && Boolean(catalogLookup.value?.entry),
)
const catalogContext = computed(() => catalogLookup.value?.entry?.context_window || 0)
const configForm = ref({
  name: '',
  display_name: '',
  provider_id: '',
  model_name: '',
  roles: ['chat'] as RagModelRoleName[],
  temperature: 0.2,
  max_tokens: 8192,
  top_p: 1,
  supports_tools: true,
  supports_streaming: true,
  supports_vision: false,
  vision_formats: ['png', 'jpeg', 'webp', 'gif'] as string[],
  supports_json: true,
  context_window: 32768,
  max_output_tokens: null as number | null,
  auto_output_limit: true,
  reserve_tokens: 16384,
  supports_reasoning: false,
  reasoning_efforts: [] as string[],
  reasoning_field: 'reasoning_content',
  thinking_format: 'none' as
    | 'none'
    | 'reasoning_content'
    | 'think_tags'
    | 'anthropic_thinking',
  thinking_budget_field: '',
  enabled: true,
  is_default: false,
  description: '',
  extraText: '{}',
})

function describeError(value: unknown): string {
  if (typeof value === 'object' && value !== null && 'response' in value) {
    const response = (value as { response?: { data?: { message?: string } } }).response
    if (response?.data?.message) return response.data.message
  }
  return value instanceof Error && /[\u4e00-\u9fff]/.test(value.message) ? value.message : '请求失败'
}

function providerTypeLabel(type: string): string {
  if (type === 'mock') return 'Mock'
  if (type === 'local') return '本地（OpenAI 兼容）'
  if (type === 'openai_compatible') return 'OpenAI 兼容'
  return type
}

function modelRoleLabel(role: RagModelRoleName): string {
  return MODEL_ROLE_OPTIONS.find((item) => item.value === role)?.label || role
}

function onRolesChange(value: Array<string | number | boolean>): void {
  if (value.includes('vision')) configForm.value.supports_vision = true
}

function capabilityLabels(config: ModelConfig): string[] {
  const capabilities = config.capabilities
  const labels: string[] = []
  if (capabilities.supports_tools) labels.push('工具')
  if (capabilities.supports_streaming) labels.push('流式')
  if (capabilities.supports_vision) labels.push('视觉')
  if (capabilities.supports_json) labels.push('JSON')
  if (capabilities.supports_reasoning) labels.push('推理')
  return labels
}

function paramsLabel(config: ModelConfig): string {
  const context = config.capabilities?.context_window
  return `T ${config.params.temperature} · ${config.params.max_tokens} tokens${
    context ? ` · ctx ${context}` : ''
  } · P ${config.params.top_p}`
}

async function load() {
  loading.value = true
  error.value = ''
  const [providerResult, configResult] = await Promise.allSettled([
    modelsApi.providers(),
    modelsApi.configs(),
  ])
  if (providerResult.status === 'fulfilled') {
    providers.value = providerResult.value
  } else {
    providers.value = []
    error.value = describeError(providerResult.reason)
  }
  if (configResult.status === 'fulfilled') {
    configs.value = configResult.value
  } else {
    configs.value = []
    if (!error.value) error.value = describeError(configResult.reason)
  }
  loading.value = false
}

function openProviderDialog(provider?: ModelProvider) {
  editingProvider.value = provider || null
  providerForm.value = provider
    ? {
        name: provider.name,
        provider_type: provider.provider_type,
        base_url: provider.base_url || '',
        api_key: '',
        description: provider.description,
        enabled: provider.enabled,
      }
    : {
        name: '',
        provider_type: 'mock',
        base_url: '',
        api_key: '',
        description: '',
        enabled: true,
      }
  probeResult.value = null
  providerVisible.value = true
}

async function saveProvider() {
  const name = providerForm.value.name.trim()
  if (name.length < 2) {
    ElMessage.warning('供应商名称至少需要 2 个字符')
    return
  }
  if (
    providerForm.value.provider_type === 'openai_compatible' &&
    providerForm.value.api_key.trim() &&
    !providerForm.value.base_url.trim()
  ) {
    ElMessage.warning('OpenAI 兼容供应商需要填写 Base URL')
    return
  }
  savingProvider.value = true
  try {
    const payload: Record<string, unknown> = {
      name,
      base_url: providerForm.value.base_url.trim() || null,
      description: providerForm.value.description,
      enabled: providerForm.value.enabled,
    }
    if (providerForm.value.api_key.trim()) {
      payload.api_key = providerForm.value.api_key.trim()
    }
    if (editingProvider.value) {
      await modelsApi.updateProvider(editingProvider.value.id, payload)
      ElMessage.success('供应商已更新')
    } else {
      payload.provider_type = providerForm.value.provider_type
      await modelsApi.createProvider(payload)
      ElMessage.success('供应商已创建')
    }
    providerVisible.value = false
    await load()
  } catch {
    // interceptor surfaces the backend message
  } finally {
    savingProvider.value = false
  }
}

async function removeProvider(provider: ModelProvider) {
  try {
    await ElMessageBox.confirm(
      `确定删除供应商「${provider.name}」吗？存在关联模型配置时无法删除。`,
      '删除确认',
      { confirmButtonText: '删除', cancelButtonText: '取消', type: 'warning' },
    )
  } catch {
    return
  }
  try {
    await modelsApi.removeProvider(provider.id)
    ElMessage.success('供应商已删除')
    await load()
  } catch {
    // interceptor surfaces the backend message
  }
}

async function testProviderForm(): Promise<void> {
  const form = providerForm.value
  const baseUrl = form.base_url.trim()
  if (form.provider_type !== 'mock' && !baseUrl) {
    ElMessage.warning('请先填写 Base URL')
    return
  }
  probing.value = true
  probeResult.value = null
  try {
    probeResult.value = await modelsApi.probeProvider({
      provider_id: editingProvider.value?.id,
      provider_type: form.provider_type,
      base_url: baseUrl || null,
      api_key: form.api_key.trim() || null,
    })
    if (!probeResult.value.ok) ElMessage.error(probeResult.value.message || '连接失败')
  } catch {
    // interceptor surfaces the backend message
  } finally {
    probing.value = false
  }
}

async function testProviderRow(provider: ModelProvider): Promise<void> {
  probeLoadingId.value = provider.id
  try {
    const result = await modelsApi.probeProvider({ provider_id: provider.id })
    const names = result.models.map((item) => item.id)
    const detail = names.length
      ? `发现 ${names.length} 个模型：\n${names.slice(0, 40).join('\n')}${
          names.length > 40 ? `\n… 还有 ${names.length - 40} 个` : ''
        }`
      : '连接成功，但 /v1/models 没有返回模型。'
    await ElMessageBox.alert(
      [
        `${result.message || '无返回信息'}${result.latency_ms ? ` · ${result.latency_ms} ms` : ''}`,
        detail,
      ]
        .filter(Boolean)
        .join('\n\n'),
      result.ok ? '连接成功' : '连接失败',
      { type: result.ok ? 'success' : 'error', confirmButtonText: '关闭' },
    )
  } catch {
    // interceptor surfaces the backend message
  } finally {
    probeLoadingId.value = ''
  }
}

function configNameFromModel(modelName: string): string {
  return modelName
    .toLowerCase()
    .replace(/[^a-z0-9\u4e00-\u9fa5]+/g, '-')
    .replace(/^-+|-+$/g, '')
    .slice(0, 80)
}

function createConfigFromModel(modelName: string): void {
  const provider = editingProvider.value
  if (!provider) return
  providerVisible.value = false
  openConfigDialog()
  configForm.value.provider_id = provider.id
  configForm.value.model_name = modelName
  configForm.value.name = configNameFromModel(modelName)
  void detectCatalog()
}

async function discoverConfigModels(): Promise<void> {
  if (!configForm.value.provider_id) {
    ElMessage.warning('请先选择供应商')
    return
  }
  configModelsLoading.value = true
  try {
    const result = await modelsApi.probeProvider({
      provider_id: configForm.value.provider_id,
    })
    configModels.value = result.models.map((item) => item.id)
    if (!result.ok) ElMessage.warning(result.message || '连接失败')
    else if (!configModels.value.length) ElMessage.info('连接成功，但供应商没有返回模型列表')
  } catch {
    configModels.value = []
  } finally {
    configModelsLoading.value = false
  }
}

function pickModel(modelName: string): void {
  configForm.value.model_name = modelName
  void detectCatalog()
}

function providerConfigs(providerId: string): ModelConfig[] {
  return configsByProvider.value.get(providerId) || []
}

function pickerState(modelId: string): 'enabled' | 'disabled' | 'none' {
  const provider = pickerProvider.value
  if (!provider) return 'none'
  const existing = providerConfigs(provider.id).filter(
    (item) => item.model_name === modelId,
  )
  if (existing.some((item) => item.enabled)) return 'enabled'
  if (existing.length) return 'disabled'
  return 'none'
}

async function openModelPicker(provider: ModelProvider): Promise<void> {
  pickerProvider.value = provider
  pickerResult.value = null
  pickerSelected.value = []
  pickerFilter.value = ''
  modelPickerVisible.value = true
  pickerLoading.value = true
  try {
    const result = await modelsApi.probeProvider({ provider_id: provider.id })
    pickerResult.value = result
    const enabled = new Set(
      providerConfigs(provider.id)
        .filter((item) => item.enabled)
        .map((item) => item.model_name),
    )
    pickerSelected.value = result.models
      .map((item) => item.id)
      .filter((id) => enabled.has(id))
  } catch {
    pickerResult.value = null
  } finally {
    pickerLoading.value = false
  }
}

function selectAllModels(): void {
  const visible = pickerModels.value.map((item) => item.id)
  pickerSelected.value = Array.from(new Set([...pickerSelected.value, ...visible]))
}

function uniqueConfigName(base: string): string {
  const taken = new Set(configs.value.map((item) => item.name))
  const fallback = base || 'model'
  if (!taken.has(fallback)) return fallback
  let index = 2
  while (taken.has(`${fallback}-${index}`)) index += 1
  return `${fallback}-${index}`
}

async function saveModelSelection(): Promise<void> {
  const provider = pickerProvider.value
  const result = pickerResult.value
  if (!provider || !result?.ok) return
  pickerSaving.value = true
  let created = 0
  let enabled = 0
  let disabled = 0
  const failures: string[] = []
  try {
    for (const model of result.models) {
      const selected = pickerSelected.value.includes(model.id)
      const existing = providerConfigs(provider.id).filter(
        (item) => item.model_name === model.id,
      )
      if (selected) {
        if (!existing.length) {
          try {
            await modelsApi.createConfig({
              name: uniqueConfigName(
                configNameFromModel(model.id) || `${provider.name}-model`,
              ),
              display_name: model.id,
              provider_id: provider.id,
              model_name: model.id,
              description: '',
            })
            created += 1
          } catch (error) {
            failures.push(`${model.id}: ${describeError(error)}`)
          }
          continue
        }
        for (const item of existing.filter((entry) => !entry.enabled)) {
          try {
            await modelsApi.updateConfig(item.id, { enabled: true })
            enabled += 1
          } catch (error) {
            failures.push(`${item.name}: ${describeError(error)}`)
          }
        }
      } else if (existing.some((item) => item.enabled)) {
        for (const item of existing.filter((entry) => entry.enabled)) {
          try {
            await modelsApi.updateConfig(item.id, { enabled: false })
            disabled += 1
          } catch (error) {
            failures.push(`${item.name}: ${describeError(error)}`)
          }
        }
      }
    }
    await load()
    const parts = [
      created ? `新建 ${created}` : '',
      enabled ? `启用 ${enabled}` : '',
      disabled ? `停用 ${disabled}` : '',
    ].filter(Boolean)
    if (failures.length) {
      ElMessage.warning(
        `部分完成：${parts.join('、') || '无变更'}；失败 ${failures.length} 项（${failures[0]}）`,
      )
    } else {
      ElMessage.success(parts.length ? `已${parts.join('，')}` : '选择未变化')
    }
    modelPickerVisible.value = false
  } finally {
    pickerSaving.value = false
  }
}

function openProviderDetail(provider: ModelProvider): void {
  detailProvider.value = provider
  providerDetailVisible.value = true
}

function openConfigDetail(config: ModelConfig): void {
  detailConfig.value = config
  configDetailVisible.value = true
}

function configExtraText(config: ModelConfig): string {
  return JSON.stringify(config.extra || {}, null, 2)
}

function openConfigDialog(config?: ModelConfig) {
  configModels.value = []
  editingConfig.value = config || null
  if (config) {
    configForm.value = {
      name: config.name,
      display_name: config.display_name,
      provider_id: config.provider_id,
      model_name: config.model_name,
      roles: config.roles?.length
        ? [...config.roles]
        : (['chat'] as RagModelRoleName[]),
      temperature: config.params.temperature,
      max_tokens: config.params.max_tokens,
      top_p: config.params.top_p,
      supports_tools: config.capabilities.supports_tools,
      supports_streaming: config.capabilities.supports_streaming,
      supports_vision: config.capabilities.supports_vision ?? false,
      vision_formats: [...(config.capabilities.vision_formats || ['png', 'jpeg', 'webp', 'gif'])],
      supports_json: config.capabilities.supports_json,
      context_window: config.capabilities.context_window ?? 32768,
      max_output_tokens: config.capabilities.max_output_tokens ?? null,
      auto_output_limit: config.capabilities.auto_output_limit !== false,
      reserve_tokens: config.capabilities.reserve_tokens ?? 16384,
      supports_reasoning: config.capabilities.supports_reasoning ?? false,
      reasoning_efforts: [...(config.capabilities.reasoning_efforts || [])],
      reasoning_field: config.capabilities.reasoning_field || 'reasoning_content',
      thinking_format: config.capabilities.thinking_format || 'none',
      thinking_budget_field: config.capabilities.thinking_budget_field || '',
      enabled: config.enabled,
      is_default: config.is_default,
      description: config.description,
      extraText: JSON.stringify(config.extra || {}, null, 2),
    }
  } else {
    const preferred = providers.value.find((item) => item.enabled) || providers.value[0]
    configForm.value = {
      name: '',
      display_name: '',
      provider_id: preferred?.id || '',
      model_name: '',
      roles: ['chat'],
      temperature: 0.2,
      max_tokens: 8192,
      top_p: 1,
      supports_tools: true,
      supports_streaming: true,
      supports_vision: false,
      vision_formats: ['png', 'jpeg', 'webp', 'gif'],
      supports_json: true,
      context_window: 32768,
      max_output_tokens: null,
      auto_output_limit: true,
      reserve_tokens: 16384,
      supports_reasoning: false,
      reasoning_efforts: [],
      reasoning_field: 'reasoning_content',
      thinking_format: 'none',
      thinking_budget_field: '',
      enabled: true,
      is_default: false,
      description: '',
      extraText: '{}',
    }
  }
  catalogLookup.value = config?.catalog
    ? { model_name: config.model_name, entry: config.catalog, probe: null }
    : null
  advancedOverride.value = Boolean(config)
  configVisible.value = true
}

function applyCatalogValues(lookup: ModelCatalogLookup): void {
  const entry = lookup.entry
  if (!entry) return
  const context = lookup.probe?.context_window || entry.context_window
  const reserve = Math.min(entry.reserve_tokens, Math.max(0, context - 1024))
  configForm.value.context_window = context
  configForm.value.reserve_tokens = reserve
  configForm.value.max_tokens = Math.min(
    entry.max_tokens,
    Math.max(1, context - reserve - 1),
  )
  configForm.value.supports_tools = entry.supports_tools
  configForm.value.supports_streaming = entry.supports_streaming
  configForm.value.supports_json = entry.supports_json
  configForm.value.supports_reasoning = entry.supports_reasoning
  configForm.value.supports_vision =
    entry.supports_vision || configForm.value.roles.includes('vision')
  configForm.value.reasoning_field = entry.reasoning_field
  configForm.value.thinking_format = entry.thinking_format
}

async function detectCatalog(): Promise<void> {
  const modelName = configForm.value.model_name.trim()
  if (!modelName) {
    catalogLookup.value = null
    return
  }
  catalogLoading.value = true
  try {
    const result = await modelsApi.lookupCatalog(
      modelName,
      configForm.value.provider_id || undefined,
    )
    catalogLookup.value = result
    if (!advancedOverride.value) applyCatalogValues(result)
  } catch {
    catalogLookup.value = null
  } finally {
    catalogLoading.value = false
  }
}

function onAdvancedOverrideChange(value: boolean): void {
  if (!value) void detectCatalog()
}

function applyModelPreset(
  kind: 'deepseek_api' | 'qwen_api' | 'qwen_vl_api' | 'qwen_local' | 'qwen_vl_local',
) {
  configForm.value.supports_tools = true
  configForm.value.supports_streaming = true
  configForm.value.supports_json = true
  configForm.value.supports_reasoning = true
  configForm.value.reasoning_field = 'reasoning_content'
  configForm.value.thinking_format = 'reasoning_content'
  configForm.value.reasoning_efforts = ['low', 'medium', 'high']
  if (kind === 'qwen_vl_api' || kind === 'qwen_vl_local') {
    configForm.value.supports_vision = true
    configForm.value.vision_formats = ['png', 'jpeg', 'webp', 'gif']
  }
  const extra = parseExtra(configForm.value.extraText)
  if (!extra) return
  // chat_template_kwargs is a vLLM/local-serving field, not a hosted API
  // parameter. Only add it for the explicitly local presets.
  if (kind === 'qwen_local' || kind === 'qwen_vl_local') {
    const body = (
      typeof extra.request_body === 'object' && extra.request_body !== null
        ? { ...(extra.request_body as Record<string, unknown>) }
        : {}
    )
    const template = (
      typeof body.chat_template_kwargs === 'object' &&
      body.chat_template_kwargs !== null
        ? { ...(body.chat_template_kwargs as Record<string, unknown>) }
        : {}
    )
    body.chat_template_kwargs = { ...template, enable_thinking: true }
    extra.request_body = body
  }
  configForm.value.extraText = JSON.stringify(extra, null, 2)
  const labels: Record<typeof kind, string> = {
    deepseek_api: 'DeepSeek API',
    qwen_api: 'Qwen API',
    qwen_vl_api: 'Qwen-VL API',
    qwen_local: 'Qwen3 本地（vLLM）',
    qwen_vl_local: 'Qwen-VL 本地（vLLM）',
  }
  ElMessage.success(`已应用 ${labels[kind]} 预设`)
}

function parseExtra(text: string): Record<string, unknown> | null {
  try {
    const parsed: unknown = JSON.parse(text || '{}')
    if (typeof parsed !== 'object' || parsed === null || Array.isArray(parsed)) {
      ElMessage.error('extra 必须是 JSON 对象')
      return null
    }
    return parsed as Record<string, unknown>
  } catch {
    ElMessage.error('extra 不是合法 JSON')
    return null
  }
}

async function saveConfig() {
  const name = configForm.value.name.trim()
  if (name.length < 2) {
    ElMessage.warning('配置名称至少需要 2 个字符')
    return
  }
  if (!configForm.value.provider_id) {
    ElMessage.warning('请选择模型供应商')
    return
  }
  if (!configForm.value.model_name.trim()) {
    ElMessage.warning('请填写模型名称')
    return
  }
  if (!configForm.value.roles.length) {
    ElMessage.warning('请至少选择一个模型类别')
    return
  }
  if (configForm.value.is_default && !configForm.value.roles.includes('chat')) {
    ElMessage.warning('默认模型必须勾选 Chat 类别')
    return
  }
  if (!advancedOverride.value) {
    // A click can reach Save before the input blur handler finishes; make sure
    // the detected catalog values are applied before validating the budget.
    await detectCatalog()
  }
  if (configForm.value.max_tokens >= configForm.value.context_window) {
    ElMessage.warning('Max Tokens 必须小于上下文窗口')
    return
  }
  if (
    configForm.value.max_output_tokens !== null &&
    configForm.value.max_output_tokens >= configForm.value.context_window
  ) {
    ElMessage.warning('最大输出 Token 必须小于上下文窗口')
    return
  }
  const extra = parseExtra(configForm.value.extraText)
  if (!extra) return
  const payload: Record<string, unknown> = {
    display_name: configForm.value.display_name,
    provider_id: configForm.value.provider_id,
    model_name: configForm.value.model_name.trim(),
    roles: [...configForm.value.roles],
    params: {
      temperature: configForm.value.temperature,
      max_tokens: configForm.value.max_tokens,
      top_p: configForm.value.top_p,
    },
    capabilities: {
      supports_tools: configForm.value.supports_tools,
      supports_streaming: configForm.value.supports_streaming,
      supports_vision: configForm.value.supports_vision,
      vision_formats: configForm.value.vision_formats,
      supports_json: configForm.value.supports_json,
      context_window: configForm.value.context_window,
      max_output_tokens: configForm.value.max_output_tokens,
      auto_output_limit: configForm.value.auto_output_limit,
      reserve_tokens: configForm.value.reserve_tokens,
      supports_reasoning: configForm.value.supports_reasoning,
      reasoning_efforts: configForm.value.reasoning_efforts,
      reasoning_field: configForm.value.reasoning_field,
      thinking_format: configForm.value.thinking_format,
      thinking_budget_field: configForm.value.thinking_budget_field,
    },
    enabled: configForm.value.enabled,
    is_default: configForm.value.is_default,
    description: configForm.value.description,
    extra,
    apply_catalog: !advancedOverride.value,
  }
  savingConfig.value = true
  try {
    if (editingConfig.value) {
      await modelsApi.updateConfig(editingConfig.value.id, payload)
      ElMessage.success('模型配置已更新')
    } else {
      await modelsApi.createConfig({ ...payload, name })
      ElMessage.success('模型配置已创建')
    }
    configVisible.value = false
    await load()
  } catch {
    // interceptor surfaces the backend message
  } finally {
    savingConfig.value = false
  }
}

async function removeConfig(config: ModelConfig) {
  try {
    await ElMessageBox.confirm(`确定删除模型配置「${config.name}」吗？`, '删除确认', {
      confirmButtonText: '删除',
      cancelButtonText: '取消',
      type: 'warning',
    })
  } catch {
    return
  }
  try {
    await modelsApi.removeConfig(config.id)
    ElMessage.success('模型配置已删除')
    await load()
  } catch {
    // interceptor surfaces the backend message
  }
}

async function checkHealth(config: ModelConfig) {
  healthLoadingId.value = config.id
  try {
    const result = await modelsApi.health(config.id)
    await ElMessageBox.alert(
      `${result.message || '无返回信息'}${result.latency_ms ? ` · ${result.latency_ms} ms` : ''}`,
      result.ok ? '健康检查通过' : '健康检查失败',
      { type: result.ok ? 'success' : 'error', confirmButtonText: '关闭' },
    )
  } catch {
    // interceptor surfaces the backend message
  } finally {
    healthLoadingId.value = ''
  }
}

onMounted(load)
</script>

<template>
  <div class="page-stack">
    <PageHeader title="模型管理" subtitle="供应商接入与模型配置：Mock、云端 OpenAI 兼容 API、本地 vLLM / Ollama / LM Studio">
      <template #actions>
        <el-button :loading="loading" @click="load">
          <el-icon><Refresh /></el-icon>
          刷新
        </el-button>
        <el-button
          v-if="
            (activeTab === 'providers' && canManageProviders) ||
            (activeTab === 'configs' && canWrite)
          "
          type="primary"
          :icon="Plus"
          @click="activeTab === 'providers' ? openProviderDialog() : openConfigDialog()"
        >
          {{ activeTab === 'providers' ? '新建供应商' : '新建模型配置' }}
        </el-button>
      </template>
    </PageHeader>

    <PageGuide title="使用说明：供应商、模型配置与能力">
      <ul>
        <li>
          两级结构：<strong>供应商</strong>保存协议、Base URL 与加密后的 API Key；
          <strong>模型配置</strong>引用供应商，定义模型名、采样参数与能力。一个供应商可被多个模型配置复用。
        </li>
        <li>
          每个模型配置需要勾选<strong>模型类别</strong>（Chat / Vision / Embedding / Memory / Reranker，可多选）：
          RAG 角色下拉只显示勾选对应类别的配置，普通用户的模型选择只显示 Chat 类别；
          默认模型也必须包含 Chat。
        </li>
        <li>
          推荐流程：<strong>供应商先“测试连接”</strong>，成功后点“选择模型”，勾选该连接下要开放的模型；
          每个勾选的模型都会生成一条启用中的模型配置，<strong>普通用户只能使用这里勾选的模型</strong>。
          取消勾选只会停用对应配置，不会删除，避免影响已绑定的 Agent。
        </li>
        <li>
          <code>supports_tools</code> 关闭时，使用该配置的 Agent 无法进行工具调用；
          需要文件生成、检索、业务工具时必须开启，否则运行时会拒绝带工具的模型。
        </li>
        <li>
          “设为默认模型”同一时间只有一个；Agent 未显式选择配置时使用默认配置，
          没有默认则取第一个启用配置，再没有才回退到内置 Mock。
        </li>
        <li>
          编辑供应商时 API Key 留空表示保持原值；<strong>修改 Base URL 且不填新 Key 会清空旧凭据</strong>，
          防止把已保存的密钥发往新主机。
        </li>
        <li>
          “能力”勾选只是声明，运行时仍以真实调用结果为准；停用供应商或配置会让引用它的执行在解析阶段失败。
        </li>
      </ul>
    </PageGuide>

    <el-alert v-if="error" type="error" :closable="false" show-icon :title="error">
      <el-button link type="primary" @click="load">重试</el-button>
    </el-alert>

    <div class="card">
      <el-tabs v-model="activeTab">
        <el-tab-pane label="供应商" name="providers">
          <div v-loading="loading" class="provider-grid">
            <div v-for="provider in providers" :key="provider.id" class="provider-card">
              <div class="provider-head">
                <div class="name-cell">
                  <span class="name">{{ provider.name }}</span>
                  <span class="muted mono provider-url">{{ provider.base_url || '—' }}</span>
                </div>
                <StatusTag :status="provider.enabled ? 'enabled' : 'disabled'" />
              </div>
              <div class="provider-meta">
                <el-tag size="small" effect="plain">{{ providerTypeLabel(provider.provider_type) }}</el-tag>
                <span class="muted">{{ providerConfigs(provider.id).length }} 个模型配置</span>
                <el-tag v-if="provider.has_api_key" size="small" type="success" effect="plain">
                  已配置密钥
                </el-tag>
                <span v-else class="muted">无密钥</span>
              </div>
              <div class="provider-desc muted">{{ provider.description || '—' }}</div>
              <div class="provider-actions">
                <el-button
                  size="small"
                  :loading="probeLoadingId === provider.id"
                  @click="testProviderRow(provider)"
                >
                  测试连接
                </el-button>
                <el-button
                  size="small"
                  type="primary"
                  :disabled="!canManageProviders || provider.provider_type === 'mock'"
                  @click="openModelPicker(provider)"
                >
                  选择模型
                </el-button>
                <el-button size="small" link @click="openProviderDetail(provider)">详情</el-button>
                <el-button
                  v-if="canManageProviders"
                  size="small"
                  link
                  type="primary"
                  @click="openProviderDialog(provider)"
                >
                  编辑
                </el-button>
                <el-button
                  v-if="canManageProviders"
                  size="small"
                  link
                  type="danger"
                  @click="removeProvider(provider)"
                >
                  删除
                </el-button>
              </div>
            </div>
            <el-empty
              v-if="!providers.length && !loading"
              description="暂无模型供应商"
              :image-size="80"
            />
          </div>
        </el-tab-pane>

        <el-tab-pane label="模型配置" name="configs">
          <div v-loading="loading" class="record-list">
            <div v-for="row in configs" :key="row.id" class="record-row">
              <div class="record-main">
                <div class="record-title">
                  <span class="name">{{ row.display_name || row.name }}</span>
                  <span class="muted mono">{{ row.model_name }}</span>
                  <StatusTag :status="row.enabled ? 'enabled' : 'disabled'" />
                  <el-tag v-if="row.is_default" size="small" type="success" effect="dark">
                    默认
                  </el-tag>
                </div>
                <div class="record-attrs">
                  <span class="record-attr">
                    <span class="muted">类别</span>
                    <el-tag
                      v-for="role in row.roles"
                      :key="role"
                      size="small"
                      type="warning"
                      effect="plain"
                    >
                      {{ modelRoleLabel(role) }}
                    </el-tag>
                    <span v-if="!row.roles?.length" class="muted">未声明</span>
                  </span>
                  <span class="record-attr">
                    <span class="muted">供应商</span>
                    <span>{{ row.provider_name }}</span>
                  </span>
                  <span class="record-attr">
                    <span class="muted">类型</span>
                    <span>{{ providerTypeLabel(row.provider_type) }}</span>
                  </span>
                  <span class="muted">能力</span>
                  <el-tag
                    v-for="label in capabilityLabels(row)"
                    :key="label"
                    size="small"
                    effect="plain"
                  >
                    {{ label }}
                  </el-tag>
                  <span v-if="!capabilityLabels(row).length" class="muted">无</span>
                </div>
              </div>
              <div class="record-actions">
                <el-button link @click="openConfigDetail(row)">详情</el-button>
                <el-button link :loading="healthLoadingId === row.id" @click="checkHealth(row)">
                  检查
                </el-button>
                <el-button v-if="canWrite" link type="primary" @click="openConfigDialog(row)">
                  编辑
                </el-button>
                <el-button v-if="canWrite" link type="danger" @click="removeConfig(row)">
                  删除
                </el-button>
              </div>
            </div>
            <el-empty
              v-if="!loading && !configs.length"
              description="暂无模型配置"
              :image-size="80"
            />
          </div>
        </el-tab-pane>

        <el-tab-pane label="RAG 角色" name="roles">
          <ModelRolesPanel />
        </el-tab-pane>
      </el-tabs>
    </div>

    <el-dialog
      v-model="providerVisible"
      :title="editingProvider ? '编辑供应商' : '新建供应商'"
      width="560px"
    >
      <el-form label-position="top" @submit.prevent="saveProvider">
        <el-form-item label="名称" required>
          <el-input v-model="providerForm.name" maxlength="120" show-word-limit placeholder="如：本地 Mock" />
        </el-form-item>
        <el-form-item label="类型" required>
          <el-select
            v-model="providerForm.provider_type"
            :disabled="Boolean(editingProvider)"
            class="full"
            @change="probeResult = null"
          >
            <el-option label="Mock（本地模拟）" value="mock" />
            <el-option label="OpenAI 兼容（云端 API）" value="openai_compatible" />
            <el-option label="本地（vLLM / Ollama / LM Studio）" value="local" />
          </el-select>
          <div v-if="editingProvider" class="inline-hint muted">供应商类型创建后不可修改。</div>
        </el-form-item>
        <el-form-item label="Base URL">
          <el-input
            v-model="providerForm.base_url"
            :placeholder="providerForm.provider_type === 'local' ? 'http://host.docker.internal:8080/v1' : 'https://api.example.com/v1'"
          />
          <div v-if="providerForm.provider_type !== 'mock'" class="inline-hint muted">
            OpenAI 兼容接口的根路径，通常以 <code>/v1</code> 结尾。容器内访问宿主机上的本地模型请用
            <code>host.docker.internal</code> 或宿主机局域网 IP；<code>localhost</code> 指向容器自身。
          </div>
        </el-form-item>
        <el-form-item label="API Key">
          <el-input
            v-model="providerForm.api_key"
            type="password"
            show-password
            :placeholder="
              providerForm.provider_type === 'local'
                ? '本地服务通常留空；需要时填写 vLLM --api-key 的值'
                : editingProvider?.has_api_key
                  ? '留空则保持现有密钥'
                  : '可选，服务端加密存储'
            "
          />
        </el-form-item>
        <el-form-item label="连接测试">
          <div class="probe-actions">
            <el-button :loading="probing" @click="testProviderForm">测试连接</el-button>
            <span class="muted">读取 /v1/models，验证地址与密钥，并列出该连接下的模型</span>
          </div>
          <div v-if="probeResult" class="probe-result">
            <el-tag size="small" :type="probeResult.ok ? 'success' : 'danger'" effect="plain">
              {{ probeResult.ok ? '连接成功' : '连接失败' }}
            </el-tag>
            <span class="muted">{{ probeResult.message || '无返回信息' }}</span>
            <span v-if="probeResult.latency_ms" class="muted mono">{{ probeResult.latency_ms }} ms</span>
          </div>
          <div v-if="probeResult?.models.length" class="model-tags">
            <el-tag
              v-for="model in probeResult.models"
              :key="model.id"
              size="small"
              effect="plain"
              :class="{ 'model-tag-clickable': Boolean(editingProvider) }"
              @click="createConfigFromModel(model.id)"
            >
              {{ model.id }}
            </el-tag>
          </div>
          <div v-if="probeResult?.ok && !probeResult.models.length" class="inline-hint muted">
            连接成功，但 /v1/models 没有返回模型；请确认 Base URL 指向 OpenAI 兼容服务的 /v1 根路径。
          </div>
          <div v-if="probeResult?.models.length" class="inline-hint muted">
            {{
              editingProvider
                ? '点击模型即可创建引用该供应商的模型配置。'
                : '供应商保存后才能用这些模型创建配置。'
            }}
          </div>
        </el-form-item>
        <el-form-item label="描述">
          <el-input v-model="providerForm.description" type="textarea" :rows="2" />
        </el-form-item>
        <el-form-item label="启用">
          <el-switch v-model="providerForm.enabled" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="providerVisible = false">取消</el-button>
        <el-button type="primary" :loading="savingProvider" @click="saveProvider">保存</el-button>
      </template>
    </el-dialog>

    <el-dialog
      v-model="configVisible"
      :title="editingConfig ? '编辑模型配置' : '新建模型配置'"
      width="640px"
    >
      <el-form label-position="top" @submit.prevent="saveConfig">
        <el-form-item label="模型类别（可多选）" required>
          <el-checkbox-group
            v-model="configForm.roles"
            class="role-options"
            @change="onRolesChange"
          >
            <el-checkbox
              v-for="option in MODEL_ROLE_OPTIONS"
              :key="option.value"
              :value="option.value"
            >
              <span class="role-option-label">{{ option.label }}</span>
              <span class="muted role-option-hint">{{ option.hint }}</span>
            </el-checkbox>
          </el-checkbox-group>
          <div class="inline-hint muted">
            只有勾选对应类别的模型配置，才会出现在 RAG 角色的模型列表和普通用户的模型选择中；
            Vision 会自动开启“支持图片输入”，Embedding 仍需在 RAG 角色里填写向量维度。
          </div>
        </el-form-item>
        <div class="grid-2">
          <el-form-item label="配置名称" required>
            <el-input
              v-model="configForm.name"
              maxlength="120"
              show-word-limit
              :disabled="Boolean(editingConfig)"
              placeholder="唯一标识，如 audit-gpt"
            />
            <div v-if="editingConfig" class="inline-hint muted">配置名称不可修改。</div>
          </el-form-item>
          <el-form-item label="显示名称">
            <el-input v-model="configForm.display_name" placeholder="用于界面展示" />
          </el-form-item>
        </div>
        <el-form-item label="模型预设">
          <div class="preset-row">
            <span class="muted">API</span>
            <el-button size="small" @click="applyModelPreset('deepseek_api')">DeepSeek</el-button>
            <el-button size="small" @click="applyModelPreset('qwen_api')">Qwen</el-button>
            <el-button size="small" @click="applyModelPreset('qwen_vl_api')">Qwen-VL</el-button>
          </div>
          <div class="preset-row">
            <span class="muted">本地</span>
            <el-button size="small" @click="applyModelPreset('qwen_local')">Qwen3 vLLM</el-button>
            <el-button size="small" @click="applyModelPreset('qwen_vl_local')">Qwen-VL vLLM</el-button>
          </div>
          <div class="inline-hint muted">
            第一版优先使用 API；本地 vLLM 预设会额外写入 `chat_template_kwargs`。
            在模型名中填写已知 Qwen/DeepSeek 型号会自动匹配目录。
          </div>
        </el-form-item>
        <div class="grid-2">
          <el-form-item label="供应商" required>
            <el-select
              v-model="configForm.provider_id"
              class="full"
              placeholder="选择供应商"
              @change="detectCatalog"
            >
              <el-option
                v-for="provider in providers"
                :key="provider.id"
                :label="`${provider.name}（${providerTypeLabel(provider.provider_type)}）`"
                :value="provider.id"
              />
            </el-select>
            <div v-if="!providers.length" class="inline-hint muted">暂无供应商，请先创建供应商。</div>
          </el-form-item>
          <el-form-item label="模型名称" required>
            <el-input
              v-model="configForm.model_name"
              placeholder="如 gpt-4o-mini / Qwen/Qwen3.5-397B-A17B"
              @blur="detectCatalog"
            >
              <template #append>
                <el-button :loading="configModelsLoading" @click="discoverConfigModels">
                  拉取模型
                </el-button>
              </template>
            </el-input>
            <div v-if="configModels.length" class="model-tags">
              <el-tag
                v-for="model in configModels"
                :key="model"
                size="small"
                effect="plain"
                class="model-tag-clickable"
                @click="pickModel(model)"
              >
                {{ model }}
              </el-tag>
            </div>
            <div v-else class="inline-hint muted">
              点击“拉取模型”从所选供应商读取 /v1/models；也可直接输入模型名。
            </div>
          </el-form-item>
        </div>
        <div class="catalog-line">
          <el-tag
            v-if="catalogLookup?.entry"
            size="small"
            type="success"
            effect="plain"
          >
            目录 · {{ catalogLookup.entry.label }}
          </el-tag>
          <el-tag v-else-if="catalogLookup" size="small" effect="plain">
            自定义模型
          </el-tag>
          <span v-if="catalogContext" class="muted mono">
            目录 ctx {{ catalogContext.toLocaleString('zh-CN') }}
          </span>
          <span
            v-if="catalogLookup?.probe?.context_window"
            class="muted"
            :title="catalogLookup.probe.message"
          >
            vLLM 探测 {{ catalogLookup.probe.context_window.toLocaleString('zh-CN') }}
          </span>
          <span v-else-if="catalogLookup?.probe && !catalogLookup.probe.ok" class="muted">
            探测不可用，已回退目录/默认值
          </span>
          <el-button
            link
            type="primary"
            :loading="catalogLoading"
            @click="detectCatalog"
          >
            自动识别
          </el-button>
          <el-switch
            v-model="advancedOverride"
            active-text="高级覆盖"
            @change="onAdvancedOverrideChange"
          />
        </div>
        <div v-if="catalogLookup?.entry" class="inline-hint muted">
          {{ advancedOverride ? '高级覆盖已开启：手动值优先，保存时不再自动套用目录。' : '已自动填充目录值；需要自定义上下文参数时请开启高级覆盖。' }}
        </div>
        <div v-else-if="catalogLookup" class="inline-hint muted">
          未命中内置目录，将使用当前值或保守默认值；本地 vLLM 仍会尝试读取 /v1/models。
        </div>
        <div class="grid-3">
          <el-form-item label="Temperature">
            <el-input-number
              v-model="configForm.temperature"
              :min="0"
              :max="2"
              :step="0.1"
              :precision="2"
              class="full"
            />
          </el-form-item>
          <el-form-item label="Max Tokens（兼容）">
            <el-input-number
              v-model="configForm.max_tokens"
              :min="1"
              :max="131072"
              :step="256"
              :disabled="catalogLocked || configForm.auto_output_limit"
              class="full"
            />
            <div class="inline-hint muted">自动拟合开启时不作为单次请求上限。</div>
          </el-form-item>
          <el-form-item label="Top P">
            <el-input-number
              v-model="configForm.top_p"
              :min="0.01"
              :max="1"
              :step="0.05"
              :precision="2"
              class="full"
            />
          </el-form-item>
        </div>
        <div class="grid-3">
          <el-form-item label="上下文窗口">
            <el-input-number
              v-model="configForm.context_window"
              :min="1024"
              :max="10000000"
              :step="1024"
              :disabled="catalogLocked"
              class="full"
            />
          </el-form-item>
          <el-form-item label="预留 Token">
            <el-input-number
              v-model="configForm.reserve_tokens"
              :min="0"
              :max="1000000"
              :step="1024"
              :disabled="catalogLocked"
              class="full"
            />
          </el-form-item>
          <el-form-item label="最大输出 Token">
            <el-input-number
              v-model="configForm.max_output_tokens"
              :min="1"
              :max="131072"
              :step="256"
              :disabled="catalogLocked"
              class="full"
              placeholder="未知时回退 32000"
            />
          </el-form-item>
        </div>
        <el-form-item label="输出预算">
          <el-switch
            v-model="configForm.auto_output_limit"
            active-text="按上下文自动拟合"
            inactive-text="使用 Max Tokens"
          />
          <div class="inline-hint muted">
            开启后每次请求按提示词占用从上下文窗口中计算输出上限；未声明最大输出时回退 32000。
          </div>
        </el-form-item>
        <el-form-item label="能力">
          <el-checkbox v-model="configForm.supports_tools">支持工具调用</el-checkbox>
          <el-checkbox v-model="configForm.supports_streaming">支持流式输出</el-checkbox>
          <el-checkbox v-model="configForm.supports_vision">支持图片输入（视觉）</el-checkbox>
          <el-checkbox v-model="configForm.supports_json">支持 JSON 输出</el-checkbox>
          <el-checkbox v-model="configForm.supports_reasoning">支持推理内容</el-checkbox>
        </el-form-item>
        <div v-if="configForm.supports_reasoning" class="grid-3">
          <el-form-item label="推理档位">
            <el-select
              v-model="configForm.reasoning_efforts"
              multiple
              collapse-tags
              class="full"
              placeholder="默认不限制"
            >
              <el-option label="default" value="default" />
              <el-option label="low" value="low" />
              <el-option label="medium" value="medium" />
              <el-option label="high" value="high" />
              <el-option label="max" value="max" />
            </el-select>
          </el-form-item>
          <el-form-item label="推理字段">
            <el-input v-model="configForm.reasoning_field" placeholder="reasoning_content" />
          </el-form-item>
          <el-form-item label="推理格式">
            <el-select v-model="configForm.thinking_format" class="full">
              <el-option label="不启用" value="none" />
              <el-option label="reasoning_content" value="reasoning_content" />
              <el-option label="think 标签" value="think_tags" />
              <el-option label="Anthropic thinking block" value="anthropic_thinking" />
            </el-select>
          </el-form-item>
          <el-form-item label="Thinking Budget 字段">
            <el-input
              v-model="configForm.thinking_budget_field"
              placeholder="例如 thinking_budget；留空不发送"
            />
          </el-form-item>
        </div>
        <el-form-item label="描述">
          <el-input v-model="configForm.description" type="textarea" :rows="2" />
        </el-form-item>
        <el-form-item label="Extra JSON">
          <el-input
            v-model="configForm.extraText"
            type="textarea"
            :rows="4"
            class="mono-input"
            placeholder="{}"
          />
        </el-form-item>
        <div class="switch-row">
          <el-switch v-model="configForm.enabled" active-text="启用" />
          <el-switch v-model="configForm.is_default" active-text="设为默认模型" />
        </div>
      </el-form>
      <template #footer>
        <el-button @click="configVisible = false">取消</el-button>
        <el-button type="primary" :loading="savingConfig" @click="saveConfig">保存</el-button>
      </template>
    </el-dialog>

    <el-dialog v-model="providerDetailVisible" title="供应商详情" width="560px">
      <el-descriptions v-if="detailProvider" :column="1" border size="small">
        <el-descriptions-item label="名称">{{ detailProvider.name }}</el-descriptions-item>
        <el-descriptions-item label="类型">{{ providerTypeLabel(detailProvider.provider_type) }}</el-descriptions-item>
        <el-descriptions-item label="Base URL">
          <span class="mono">{{ detailProvider.base_url || '—' }}</span>
        </el-descriptions-item>
        <el-descriptions-item label="API Key">
          {{ detailProvider.has_api_key ? detailProvider.masked_api_key || '已配置' : '未配置' }}
        </el-descriptions-item>
        <el-descriptions-item label="状态">
          <StatusTag :status="detailProvider.enabled ? 'enabled' : 'disabled'" />
        </el-descriptions-item>
        <el-descriptions-item label="模型配置">{{ providerConfigs(detailProvider.id).length }} 个</el-descriptions-item>
        <el-descriptions-item label="描述">{{ detailProvider.description || '—' }}</el-descriptions-item>
        <el-descriptions-item label="供应商 ID">
          <span class="mono">{{ detailProvider.id }}</span>
        </el-descriptions-item>
        <el-descriptions-item label="创建时间">{{ formatDate(detailProvider.created_at) }}</el-descriptions-item>
      </el-descriptions>
    </el-dialog>

    <el-dialog v-model="configDetailVisible" title="模型配置详情" width="640px">
      <el-descriptions v-if="detailConfig" :column="2" border size="small">
        <el-descriptions-item label="名称">{{ detailConfig.name }}</el-descriptions-item>
        <el-descriptions-item label="显示名称">{{ detailConfig.display_name || '—' }}</el-descriptions-item>
        <el-descriptions-item label="供应商">
          {{ detailConfig.provider_name }}（{{ providerTypeLabel(detailConfig.provider_type) }}）
        </el-descriptions-item>
        <el-descriptions-item label="模型名">
          <span class="mono">{{ detailConfig.model_name }}</span>
        </el-descriptions-item>
        <el-descriptions-item label="内置目录">
          {{ detailConfig.catalog ? `${detailConfig.catalog.label} · ${detailConfig.catalog.id}` : '自定义' }}
        </el-descriptions-item>
        <el-descriptions-item label="采样参数">{{ paramsLabel(detailConfig) }}</el-descriptions-item>
        <el-descriptions-item label="上下文窗口">
          {{ detailConfig.capabilities.context_window.toLocaleString('zh-CN') }}
        </el-descriptions-item>
        <el-descriptions-item label="预留 Token">
          {{ detailConfig.capabilities.reserve_tokens.toLocaleString('zh-CN') }}
        </el-descriptions-item>
        <el-descriptions-item label="最大输出">
          {{
            detailConfig.capabilities.auto_output_limit
              ? '按上下文自动拟合'
              : detailConfig.capabilities.max_output_tokens ?? '未设置'
          }}
        </el-descriptions-item>
        <el-descriptions-item label="状态">
          <StatusTag :status="detailConfig.enabled ? 'enabled' : 'disabled'" />
          <el-tag
            v-if="detailConfig.is_default"
            size="small"
            type="success"
            effect="dark"
            class="detail-tag"
          >
            默认
          </el-tag>
        </el-descriptions-item>
        <el-descriptions-item label="模型类别" :span="2">
          <div class="cap-tags">
            <el-tag
              v-for="role in detailConfig.roles"
              :key="role"
              size="small"
              type="warning"
              effect="plain"
            >
              {{ modelRoleLabel(role) }}
            </el-tag>
            <span v-if="!detailConfig.roles?.length" class="muted">未声明</span>
          </div>
        </el-descriptions-item>
        <el-descriptions-item label="能力" :span="2">
          <div class="cap-tags">
            <el-tag v-if="detailConfig.capabilities.supports_tools" size="small" effect="plain">工具</el-tag>
            <el-tag v-if="detailConfig.capabilities.supports_streaming" size="small" effect="plain">流式</el-tag>
            <el-tag v-if="detailConfig.capabilities.supports_vision" size="small" effect="plain">视觉</el-tag>
            <el-tag v-if="detailConfig.capabilities.supports_json" size="small" effect="plain">JSON</el-tag>
            <el-tag v-if="detailConfig.capabilities.supports_reasoning" size="small" effect="plain">推理</el-tag>
            <span
              v-if="!detailConfig.capabilities.supports_tools && !detailConfig.capabilities.supports_streaming && !detailConfig.capabilities.supports_vision && !detailConfig.capabilities.supports_json && !detailConfig.capabilities.supports_reasoning"
              class="muted"
            >
              仅文本
            </span>
          </div>
        </el-descriptions-item>
        <el-descriptions-item label="描述" :span="2">{{ detailConfig.description || '—' }}</el-descriptions-item>
        <el-descriptions-item label="Extra" :span="2">
          <pre class="detail-json">{{ configExtraText(detailConfig) }}</pre>
        </el-descriptions-item>
        <el-descriptions-item label="配置 ID" :span="2">
          <span class="mono">{{ detailConfig.id }}</span>
        </el-descriptions-item>
        <el-descriptions-item label="创建时间" :span="2">{{ formatDate(detailConfig.created_at) }}</el-descriptions-item>
      </el-descriptions>
    </el-dialog>

    <el-dialog
      v-model="modelPickerVisible"
      :title="pickerProvider ? `选择模型 · ${pickerProvider.name}` : '选择模型'"
      width="600px"
    >
      <div v-loading="pickerLoading" class="picker-body">
        <el-alert
          v-if="pickerResult && !pickerResult.ok"
          type="error"
          :closable="false"
          show-icon
          :title="pickerResult.message || '连接失败'"
        />
        <template v-else-if="pickerResult">
          <div class="picker-toolbar">
            <span class="muted">已选 {{ pickerSelected.length }} / {{ pickerResult.models.length }}</span>
            <div class="picker-actions">
              <el-button size="small" link type="primary" @click="selectAllModels">全选</el-button>
              <el-button size="small" link @click="pickerSelected = []">清空</el-button>
            </div>
          </div>
          <el-input
            v-if="pickerResult.models.length > 8"
            v-model="pickerFilter"
            size="small"
            clearable
            placeholder="搜索模型"
            class="picker-search"
          />
          <el-checkbox-group v-if="pickerModels.length" v-model="pickerSelected" class="picker-list">
            <el-checkbox
              v-for="model in pickerModels"
              :key="model.id"
              :value="model.id"
              class="picker-item"
            >
              <span class="mono">{{ model.id }}</span>
              <el-tag v-if="pickerState(model.id) === 'enabled'" size="small" type="success" effect="plain">
                已启用
              </el-tag>
              <el-tag v-else-if="pickerState(model.id) === 'disabled'" size="small" type="info" effect="plain">
                已停用
              </el-tag>
            </el-checkbox>
          </el-checkbox-group>
          <el-empty
            v-else
            :description="pickerResult.models.length ? '没有匹配的模型' : '该连接没有返回模型'"
            :image-size="70"
          />
          <div class="inline-hint muted">
            勾选的模型会创建为模型配置并对普通用户可见；取消勾选会停用对应配置（不删除，避免影响已绑定的 Agent）。
          </div>
        </template>
        <el-empty v-else description="正在读取模型列表" :image-size="70" />
      </div>
      <template #footer>
        <el-button @click="modelPickerVisible = false">取消</el-button>
        <el-button
          type="primary"
          :loading="pickerSaving"
          :disabled="!pickerResult?.ok"
          @click="saveModelSelection"
        >
          保存选择
        </el-button>
      </template>
    </el-dialog>
  </div>
</template>

<style scoped>
.card {
  background: var(--app-surface);
  border: 1px solid var(--app-border);
  border-radius: 14px;
  padding: 10px 20px 18px;
}

.catalog-line {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  margin: -4px 0 10px;
  font-size: 12px;
}

.preset-row {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  margin-bottom: 6px;
}

.preset-row .muted {
  min-width: 28px;
  font-size: 12px;
}

.name-cell {
  display: flex;
  flex-direction: column;
  gap: 2px;
  line-height: 1.35;
}

.name {
  font-weight: 560;
}

.cap-tags {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
}

.full {
  width: 100%;
}

.probe-actions {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  font-size: 12px;
}

.probe-result {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  margin-top: 8px;
  font-size: 12px;
}

.model-tags {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin-top: 8px;
  max-height: 168px;
  overflow-y: auto;
}

.model-tag-clickable {
  cursor: pointer;
}

.model-tag-clickable:hover {
  color: var(--el-color-primary);
  border-color: var(--el-color-primary);
}

.provider-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(min(320px, 100%), 1fr));
  gap: 12px;
  padding: 4px 0 8px;
}

.provider-card {
  display: flex;
  flex-direction: column;
  gap: 8px;
  min-width: 0;
  padding: 12px 14px;
  border: 1px solid var(--app-border);
  border-radius: 12px;
  background: var(--app-surface);
}

.provider-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 10px;
}

.provider-url {
  max-width: 100%;
  overflow: hidden;
  font-size: 11.5px;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.provider-meta {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
  font-size: 12px;
}

.provider-desc {
  display: -webkit-box;
  overflow: hidden;
  font-size: 12px;
  line-height: 1.5;
  -webkit-box-orient: vertical;
  -webkit-line-clamp: 2;
}

.provider-actions {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
  margin-top: auto;
}

.name-cell {
  min-width: 0;
}

.name-cell .name,
.name-cell .mono {
  overflow-wrap: anywhere;
}

.picker-body {
  min-height: 120px;
}

.picker-toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin-bottom: 8px;
  font-size: 12px;
}

.picker-actions {
  display: flex;
  gap: 4px;
}

.picker-search {
  margin-bottom: 8px;
}

.picker-list {
  display: flex;
  flex-direction: column;
  gap: 2px;
  max-height: 320px;
  padding-right: 4px;
  overflow-y: auto;
}

.picker-item {
  height: auto;
  margin-right: 0;
}

.picker-item :deep(.el-checkbox__label) {
  display: inline-flex;
  align-items: center;
  gap: 8px;
}

.detail-json {
  margin: 0;
  font-family: 'JetBrains Mono', 'SFMono-Regular', Consolas, monospace;
  font-size: 11.5px;
  white-space: pre-wrap;
  word-break: break-all;
}

.detail-tag {
  margin-left: 8px;
}

.role-options {
  display: flex;
  flex-wrap: wrap;
  gap: 4px 20px;
  width: 100%;
}

.role-options :deep(.el-checkbox) {
  height: auto;
  margin-right: 0;
}

.role-options :deep(.el-checkbox__label) {
  display: inline-flex;
  flex-direction: column;
  line-height: 1.35;
}

.role-option-label {
  font-size: 12.5px;
  font-weight: 600;
}

.role-option-hint {
  font-size: 10.5px;
}

.grid-2 {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(240px, 1fr));
  gap: 0 16px;
}

.grid-3 {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(160px, 1fr));
  gap: 0 16px;
}

.inline-hint {
  font-size: 11.5px;
  line-height: 1.5;
  margin-top: 4px;
}

.switch-row {
  display: flex;
  gap: 24px;
  flex-wrap: wrap;
}

.mono-input :deep(textarea) {
  font-family: 'JetBrains Mono', 'SFMono-Regular', Consolas, monospace;
  font-size: 12px;
}
</style>
