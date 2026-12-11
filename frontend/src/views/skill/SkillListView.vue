<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { Refresh, Search, Upload } from '@element-plus/icons-vue'
import PageHeader from '@/components/PageHeader.vue'
import PageGuide from '@/components/PageGuide.vue'
import StatusTag from '@/components/StatusTag.vue'
import JsonBlock from '@/components/JsonBlock.vue'
import { skillsApi } from '@/api/platform'
import { useAuthStore } from '@/stores/auth'
import type {
  SkillBindingInfo,
  SkillCandidateInfo,
  SkillImportJobInfo,
  SkillInfo,
  SkillVersionInfo,
} from '@/types/api'
import { formatDate, shortId } from '@/utils/format'

interface SkillDetail extends SkillInfo {
  instructions?: string
}

const auth = useAuthStore()

const skills = ref<SkillInfo[]>([])
const loading = ref(false)
const error = ref('')
const syncing = ref(false)
const togglingId = ref('')
const renamingId = ref('')
const deletingId = ref('')

const keyword = ref('')
const enabledFilter = ref('all')

const detailVisible = ref(false)
const detailSkill = ref<SkillInfo | null>(null)
const detailInstructions = ref('')
const versions = ref<SkillVersionInfo[]>([])
const versionsLoading = ref(false)
const versionsError = ref('')
const selectedVersionId = ref('')
const bindings = ref<SkillBindingInfo[]>([])
const bindingsLoading = ref(false)

const importVisible = ref(false)
const importMode = ref<'command' | 'github' | 'zip'>('command')
const importCommand = ref('')
const importRepo = ref('')
const importRef = ref('')
const importSubpath = ref('')
const importSelected = ref('')
const importFile = ref<File | null>(null)
const importJob = ref<SkillImportJobInfo | null>(null)
const scanning = ref(false)
const installing = ref(false)
const selectedCandidates = ref<string[]>([])
let pollTimer: number | undefined

const terminalStatuses = new Set(['awaiting_confirmation', 'completed', 'failed', 'cancelled'])

const jobStatusText = computed(() => {
  const status = importJob.value?.status
  if (!status) return ''
  return (
    {
      queued: '排队中',
      fetching: '获取仓库',
      scanning: '扫描候选',
      awaiting_confirmation: '等待确认',
      installing: '安装中',
      completed: '已完成',
      failed: '失败',
      cancelled: '已取消',
    } as Record<string, string>
  )[status] || status
})

const canWrite = computed(() => auth.has('skills:write'))

const filteredSkills = computed(() => {
  const text = keyword.value.trim().toLowerCase()
  return skills.value.filter((skill) => {
    if (enabledFilter.value === 'enabled' && !skill.enabled) return false
    if (enabledFilter.value === 'disabled' && skill.enabled) return false
    if (!text) return true
    return (
      skill.name.toLowerCase().includes(text) ||
      (skill.display_name || '').toLowerCase().includes(text) ||
      skill.description.toLowerCase().includes(text)
    )
  })
})

const selectedVersion = computed(
  () => versions.value.find((item) => item.id === selectedVersionId.value) || null,
)

const enabledCount = computed(() => skills.value.filter((skill) => skill.enabled).length)

function describeError(value: unknown): string {
  if (typeof value === 'object' && value !== null && 'response' in value) {
    const response = (value as { response?: { data?: { message?: string } } }).response
    if (response?.data?.message) return response.data.message
  }
  return value instanceof Error && /[\u4e00-\u9fff]/.test(value.message) ? value.message : '请求失败'
}

function skillLabel(skill: Pick<SkillInfo, 'name' | 'display_name'>): string {
  return (skill.display_name || '').trim() || skill.name
}

function isRenamed(skill: Pick<SkillInfo, 'name' | 'display_name'>): boolean {
  const display = (skill.display_name || '').trim()
  return Boolean(display) && display !== skill.name
}

function applySkillUpdate(updated: SkillInfo) {
  const index = skills.value.findIndex((item) => item.id === updated.id)
  if (index >= 0) skills.value[index] = { ...skills.value[index], ...updated }
  if (detailSkill.value?.id === updated.id) {
    detailSkill.value = { ...detailSkill.value, ...updated }
  }
}

function bindingConflictAgentIds(err: unknown): string[] | null {
  const response = (
    err as {
      response?: { status?: number; data?: { details?: { agent_ids?: unknown } } }
    }
  )?.response
  if (response?.status !== 409) return null
  const ids = response.data?.details?.agent_ids
  return Array.isArray(ids) ? ids.map(String) : []
}

async function guideUnbind(skill: SkillInfo, agentIds: string[]) {
  const agents = agentIds.length ? agentIds.join('、') : '其他 Agent'
  try {
    await ElMessageBox.confirm(
      `Skill「${skillLabel(skill)}」仍被 ${agents} 使用。请在对应的 Agent 编辑器中移除该 Skill 并重新发布，然后再删除。`,
      '仍有 Agent 绑定',
      {
        type: 'warning',
        confirmButtonText: '查看绑定',
        cancelButtonText: '取消',
      },
    )
  } catch {
    return
  }
  await openDetail(skill)
}

async function load() {
  loading.value = true
  error.value = ''
  try {
    skills.value = await skillsApi.list()
  } catch (err) {
    skills.value = []
    error.value = describeError(err)
  } finally {
    loading.value = false
  }
}

async function syncSkills() {
  if (!canWrite.value) {
    ElMessage.warning('当前账号没有 Skill 同步权限')
    return
  }
  syncing.value = true
  try {
    const synced = await skillsApi.sync()
    ElMessage.success(`同步完成，共 ${synced.length} 个 Skill`)
    await load()
  } catch {
    // interceptor surfaces the backend message
  } finally {
    syncing.value = false
  }
}

function selectedSkillNames(): string[] {
  return importSelected.value
    .split(',')
    .map((item) => item.trim())
    .filter(Boolean)
}

function stopPolling() {
  if (pollTimer !== undefined) {
    window.clearTimeout(pollTimer)
    pollTimer = undefined
  }
}

async function pollJob(id: string) {
  try {
    const current = await skillsApi.job(id)
    importJob.value = current
    if (terminalStatuses.has(current.status)) {
      if (current.status === 'completed') await load()
      return
    }
    pollTimer = window.setTimeout(() => pollJob(id), 1200)
  } catch {
    stopPolling()
  }
}

async function scanSource() {
  scanning.value = true
  selectedCandidates.value = []
  importJob.value = null
  try {
    let created: SkillImportJobInfo
    if (importMode.value === 'command') {
      if (!importCommand.value.trim()) {
        ElMessage.warning('请粘贴 npx skills add 命令')
        return
      }
      created = await skillsApi.scan({ command: importCommand.value.trim() })
    } else if (importMode.value === 'github') {
      if (!importRepo.value.trim()) {
        ElMessage.warning('请填写 GitHub 仓库地址')
        return
      }
      created = await skillsApi.scan({
        url: importRepo.value.trim(),
        ref: importRef.value.trim() || null,
        subpath: importSubpath.value.trim() || null,
        selected_skills: selectedSkillNames(),
      })
    } else {
      if (!importFile.value) {
        ElMessage.warning('请选择 ZIP 文件')
        return
      }
      created = await skillsApi.upload(importFile.value, selectedSkillNames().join(','))
    }
    importJob.value = created
    stopPolling()
    await pollJob(created.id)
  } catch {
    // interceptor surfaces the backend message
  } finally {
    scanning.value = false
  }
}

function onCandidateSelection(rows: SkillCandidateInfo[]) {
  selectedCandidates.value = rows.map((row) => row.id)
}

async function installSelected() {
  if (!importJob.value || !selectedCandidates.value.length) {
    ElMessage.warning('请选择至少一个候选 Skill')
    return
  }
  installing.value = true
  try {
    const result = await skillsApi.install({
      job_id: importJob.value.id,
      candidate_ids: selectedCandidates.value,
    })
    const installed = Array.isArray(result?.installed) ? result.installed.length : 0
    ElMessage.success(`已安装 ${installed} 个 Skill，默认禁用`)
    importVisible.value = false
    await load()
  } catch {
    // interceptor surfaces the backend message
  } finally {
    installing.value = false
  }
}

async function cancelImport() {
  if (!importJob.value) return
  try {
    importJob.value = await skillsApi.cancelJob(importJob.value.id)
    stopPolling()
  } catch {
    // interceptor surfaces the backend message
  }
}

function resetImport() {
  stopPolling()
  importJob.value = null
  selectedCandidates.value = []
  importFile.value = null
  importSelected.value = ''
}

function onFileChange(file: { raw?: File }) {
  importFile.value = file.raw || null
}

function onFileRemove() {
  importFile.value = null
}

function riskTagType(level: string): 'danger' | 'warning' | 'success' {
  if (level === 'high') return 'danger'
  if (level === 'medium') return 'warning'
  return 'success'
}

function conflictText(conflict: Record<string, unknown> | null): string {
  if (!conflict) return '-'
  return String(conflict.message || 'exists')
}

async function renameSkill(skill: SkillInfo) {
  if (!canWrite.value) {
    ElMessage.warning('当前账号没有 Skill 重命名权限')
    return
  }
  let input = ''
  try {
    const result = await ElMessageBox.prompt(
      `留空并确认将恢复为包名「${skill.name}」。显示名称最长 120 个字符。`,
      `重命名「${skillLabel(skill)}」`,
      {
        confirmButtonText: '保存',
        cancelButtonText: '取消',
        inputValue: skill.display_name || '',
        inputPlaceholder: skill.name,
        inputValidator: (value: string) => {
          if (Array.from(value.trim()).length > 120) return '显示名称不能超过 120 个字符'
          return true
        },
      },
    )
    input = result.value.trim()
  } catch {
    return
  }
  if (input === skillLabel(skill)) return
  renamingId.value = skill.id
  try {
    const updated = await skillsApi.rename(skill.id, input)
    applySkillUpdate(updated)
    ElMessage.success(input ? '已重命名' : '已恢复为包名')
  } catch {
    // interceptor surfaces the backend message
  } finally {
    renamingId.value = ''
  }
}

async function deleteSkill(skill: SkillInfo) {
  if (!canWrite.value) {
    ElMessage.warning('当前账号没有 Skill 删除权限')
    return
  }
  let bound: SkillBindingInfo[] = []
  try {
    bound = await skillsApi.bindings(skill.id)
  } catch {
    // Fall through to the confirmation; the server still enforces bindings.
  }
  if (bound.length) {
    await guideUnbind(skill, bound.map((item) => item.agent_id))
    return
  }
  try {
    await ElMessageBox.confirm(
      `删除「${skillLabel(skill)}」及其所有版本？删除后无法撤销。`,
      '删除 Skill',
      {
        type: 'warning',
        confirmButtonText: '删除',
        cancelButtonText: '取消',
        confirmButtonClass: 'el-button--danger',
      },
    )
  } catch {
    return
  }
  deletingId.value = skill.id
  try {
    await skillsApi.uninstall(skill.id)
    ElMessage.success('Skill 已删除')
    if (detailSkill.value?.id === skill.id) detailVisible.value = false
    await load()
  } catch (err) {
    const agentIds = bindingConflictAgentIds(err)
    if (agentIds !== null) await guideUnbind(skill, agentIds)
  } finally {
    deletingId.value = ''
  }
}

async function updateSkill(skill: SkillInfo) {
  if (!canWrite.value) return
  try {
    const updated = await skillsApi.update(skill.id)
    ElMessage.success(`已更新到 v${updated.current_version}`)
    await load()
    await openDetail(updated)
  } catch {
    // interceptor surfaces the backend message
  }
}

async function rollbackVersion(skill: SkillInfo, version: SkillVersionInfo) {
  if (!canWrite.value || version.version === skill.current_version) return
  try {
    await skillsApi.rollback(skill.id, version.version)
    ElMessage.success(`已回滚到 v${version.version}`)
    await load()
    await openDetail(skill)
  } catch {
    // interceptor surfaces the backend message
  }
}

async function unbindAgent(skill: SkillInfo, binding: SkillBindingInfo) {
  if (!canWrite.value) return
  try {
    await skillsApi.unbind(skill.id, binding.agent_id)
    bindings.value = bindings.value.filter((item) => item.id !== binding.id)
    ElMessage({
      type: 'success',
      message: '已解除绑定。请到 Agent 编辑器移除该 Skill 并重新发布，避免已发布版本仍引用它。',
      duration: 6000,
      showClose: true,
    })
  } catch {
    // interceptor surfaces the backend message
  }
}

async function toggleEnabled(skill: SkillInfo) {
  if (!canWrite.value) {
    ElMessage.warning('当前账号没有 Skill 启停权限')
    return
  }
  togglingId.value = skill.id
  try {
    const updated = skill.enabled
      ? await skillsApi.disable(skill.id)
      : await skillsApi.enable(skill.id)
    applySkillUpdate(updated)
    ElMessage.success(updated.enabled ? 'Skill 已启用' : 'Skill 已停用')
  } catch {
    // interceptor surfaces the backend message
  } finally {
    togglingId.value = ''
  }
}

async function openDetail(skill: SkillInfo) {
  detailSkill.value = skill
  detailVisible.value = true
  detailInstructions.value = ''
  versions.value = []
  versionsError.value = ''
  selectedVersionId.value = ''
  versionsLoading.value = true
  bindingsLoading.value = true
  bindings.value = []
  const [detailResult, versionResult, bindingResult] = await Promise.allSettled([
    skillsApi.get(skill.id).then((data) => data as SkillDetail),
    skillsApi.versions(skill.id),
    skillsApi.bindings(skill.id),
  ])
  if (bindingResult.status === 'fulfilled') bindings.value = bindingResult.value
  bindingsLoading.value = false
  if (detailResult.status === 'fulfilled') {
    detailSkill.value = detailResult.value
    detailInstructions.value = detailResult.value.instructions || ''
  }
  if (versionResult.status === 'fulfilled') {
    versions.value = versionResult.value
    selectedVersionId.value =
      [...versionResult.value].sort((a, b) => b.version - a.version)[0]?.id || ''
  } else {
    versionsError.value = describeError(versionResult.reason)
  }
  versionsLoading.value = false
}

onMounted(load)
</script>

<template>
  <div class="page-stack">
    <PageHeader title="Skill 管理" subtitle="从代码/插件目录同步 Skill，治理依赖与启停">
      <template #actions>
        <el-button :loading="loading" @click="load">
          <el-icon><Refresh /></el-icon>
          刷新
        </el-button>
        <el-button v-if="canWrite" :loading="syncing" @click="syncSkills">
          同步 Skill
        </el-button>
        <el-button v-if="canWrite" type="primary" @click="importVisible = true">
          <el-icon><Upload /></el-icon>
          导入 Skill
        </el-button>
      </template>
    </PageHeader>

    <PageGuide title="使用说明：Skill 同步、依赖与版本">
      <ul>
        <li>
          Skill 来自代码/插件目录或导入包；点“同步 Skill”把磁盘内容登记为版本，只有内容变化才产生新版本。
        </li>
        <li>
          “依赖工具”与“所需权限”是运行前提：Agent 必须同时绑定这些工具并具备对应权限，
          否则 Skill 的指令会引用到不可用的能力。
        </li>
        <li>
          Agent 在<strong>发布时固定 Skill 版本</strong>，后续同步不会改变已发布 Agent 的行为；
          升级 Skill 后需要重新发布 Agent 才会生效。
        </li>
        <li>
          启用/停用控制 Skill 是否可被绑定与加载；详情页可回滚到历史版本，或解绑不再使用的 Agent。
        </li>
      </ul>
    </PageGuide>

    <el-alert v-if="error" type="error" :closable="false" show-icon :title="error">
      <el-button link type="primary" @click="load">重试</el-button>
    </el-alert>

    <div class="card">
      <div class="toolbar filter-bar">
        <div class="filter-group">
          <el-input
            v-model="keyword"
            size="small"
            :prefix-icon="Search"
            placeholder="搜索名称或描述"
            clearable
            class="keyword-input"
          />
          <el-select v-model="enabledFilter" size="small" class="filter-select">
            <el-option label="全部状态" value="all" />
            <el-option label="已启用" value="enabled" />
            <el-option label="已停用" value="disabled" />
          </el-select>
        </div>
        <span class="muted">共 {{ filteredSkills.length }} 个 Skill · 启用 {{ enabledCount }}</span>
      </div>

      <el-table v-loading="loading" :data="filteredSkills" row-key="id" size="small">
        <el-table-column label="名称" min-width="160">
          <template #default="{ row }">
            <div class="name-cell">
              <span class="name">{{ skillLabel(row) }}</span>
              <span class="muted mono">
                {{ isRenamed(row) ? `包名 ${row.name}` : shortId(row.id, 12) }}
              </span>
            </div>
          </template>
        </el-table-column>
        <el-table-column label="描述" min-width="220">
          <template #default="{ row }">
            <span class="muted desc">{{ row.description || '-' }}</span>
          </template>
        </el-table-column>
        <el-table-column label="来源 / 作用域" min-width="150">
          <template #default="{ row }">
            <div class="name-cell">
              <span class="mono">{{ row.source }}</span>
              <span class="muted mono">{{ row.scope_id }}</span>
            </div>
          </template>
        </el-table-column>
        <el-table-column label="版本" width="80">
          <template #default="{ row }">
            <span class="mono">v{{ row.current_version }}</span>
          </template>
        </el-table-column>
        <el-table-column label="状态" width="94">
          <template #default="{ row }">
            <StatusTag :status="row.enabled ? 'enabled' : 'disabled'" />
          </template>
        </el-table-column>
        <el-table-column label="依赖工具" min-width="180">
          <template #default="{ row }">
            <div v-if="row.required_tools.length" class="tag-row">
              <el-tag
                v-for="tool in row.required_tools"
                :key="tool"
                size="small"
                effect="plain"
                class="mono"
              >
                {{ tool }}
              </el-tag>
            </div>
            <span v-else class="muted">-</span>
          </template>
        </el-table-column>
        <el-table-column label="所需权限" min-width="180">
          <template #default="{ row }">
            <div v-if="row.required_permissions.length" class="tag-row">
              <el-tag
                v-for="permission in row.required_permissions"
                :key="permission"
                size="small"
                effect="plain"
                class="mono"
              >
                {{ permission }}
              </el-tag>
            </div>
            <span v-else class="muted">-</span>
          </template>
        </el-table-column>
        <el-table-column label="更新时间" width="166">
          <template #default="{ row }">{{ formatDate(row.updated_at) }}</template>
        </el-table-column>
        <el-table-column label="操作" width="248" fixed="right">
          <template #default="{ row }">
            <div class="row-actions">
              <el-button link type="primary" @click="openDetail(row)">详情</el-button>
              <el-button
                v-if="canWrite"
                link
                type="primary"
                :loading="renamingId === row.id"
                @click="renameSkill(row)"
              >
                改名
              </el-button>
              <el-button
                v-if="canWrite"
                link
                :loading="togglingId === row.id"
                @click="toggleEnabled(row)"
              >
                {{ row.enabled ? '停用' : '启用' }}
              </el-button>
              <el-button v-if="canWrite" link type="primary" @click="updateSkill(row)">
                更新
              </el-button>
              <el-button
                v-if="canWrite"
                link
                type="danger"
                :loading="deletingId === row.id"
                @click="deleteSkill(row)"
              >
                删除
              </el-button>
            </div>
          </template>
        </el-table-column>
        <template #empty>
          <el-empty description="暂无 Skill，点击同步从代码目录导入" :image-size="80" />
        </template>
      </el-table>
    </div>

    <el-drawer
      v-model="detailVisible"
      size="640px"
      :title="detailSkill ? skillLabel(detailSkill) : 'Skill 详情'"
    >
      <template v-if="detailSkill">
        <div class="detail-head">
          <div>
            <div class="detail-sub muted">{{ detailSkill.description || '暂无描述' }}</div>
            <div v-if="isRenamed(detailSkill)" class="detail-sub muted mono">
              包名：{{ detailSkill.name }}
            </div>
            <div class="detail-meta">
              <span class="mono">v{{ detailSkill.current_version }}</span>
              <StatusTag :status="detailSkill.enabled ? 'enabled' : 'disabled'" />
              <el-tag size="small" effect="plain" class="mono">{{ detailSkill.source }}</el-tag>
              <el-tag size="small" effect="plain" class="mono">{{ detailSkill.scope_id }}</el-tag>
              <el-button
                v-if="canWrite"
                link
                type="primary"
                :loading="renamingId === detailSkill.id"
                @click="renameSkill(detailSkill)"
              >
                改名
              </el-button>
              <span v-if="detailSkill.package_path" class="muted mono path">
                {{ detailSkill.package_path }}
              </span>
            </div>
            <div v-if="detailSkill.content_hash" class="detail-sub muted mono hash">
              sha256: {{ detailSkill.content_hash }}
            </div>
          </div>
        </div>

        <div class="block">
          <div class="block-label">依赖工具</div>
          <div v-if="detailSkill.required_tools.length" class="tag-row">
            <el-tag
              v-for="tool in detailSkill.required_tools"
              :key="tool"
              size="small"
              effect="plain"
              class="mono"
            >
              {{ tool }}
            </el-tag>
          </div>
          <span v-else class="muted">无</span>
        </div>

        <div class="block">
          <div class="block-label">所需权限</div>
          <div v-if="detailSkill.required_permissions.length" class="tag-row">
            <el-tag
              v-for="permission in detailSkill.required_permissions"
              :key="permission"
              size="small"
              type="warning"
              effect="plain"
              class="mono"
            >
              {{ permission }}
            </el-tag>
          </div>
          <span v-else class="muted">无</span>
        </div>

        <div v-if="detailSkill.inputs.length || detailSkill.outputs.length" class="block">
          <div class="block-label">输入 / 输出</div>
          <div class="io-grid">
            <div>
              <span class="muted">输入</span>
              <div class="tag-row">
                <el-tag v-for="item in detailSkill.inputs" :key="item" size="small" effect="plain">
                  {{ item }}
                </el-tag>
                <span v-if="!detailSkill.inputs.length" class="muted">-</span>
              </div>
            </div>
            <div>
              <span class="muted">输出</span>
              <div class="tag-row">
                <el-tag v-for="item in detailSkill.outputs" :key="item" size="small" effect="plain">
                  {{ item }}
                </el-tag>
                <span v-if="!detailSkill.outputs.length" class="muted">-</span>
              </div>
            </div>
          </div>
        </div>

        <el-alert
          v-if="versionsError"
          type="error"
          :closable="false"
          show-icon
          :title="versionsError"
          class="gap"
        />

        <div v-if="!versionsLoading" class="block">
          <div class="block-label">指令</div>
          <pre v-if="detailInstructions" class="instructions">{{ detailInstructions }}</pre>
          <span v-else class="muted">暂无指令内容</span>
        </div>

        <el-skeleton v-if="versionsLoading" :rows="6" animated />

        <div class="block">
          <div class="block-label">Agent 绑定（{{ bindings.length }}）</div>
          <el-skeleton v-if="bindingsLoading" :rows="2" animated />
          <el-table v-else-if="bindings.length" :data="bindings" size="small">
            <el-table-column label="Agent" min-width="160">
              <template #default="{ row }">
                <span class="mono">{{ row.agent_id }}</span>
              </template>
            </el-table-column>
            <el-table-column label="固定版本" width="110">
              <template #default="{ row }">
                <span class="mono">v{{ row.version ?? '-' }}</span>
              </template>
            </el-table-column>
            <el-table-column label="状态" width="90">
              <template #default="{ row }">
                <StatusTag :status="row.enabled ? 'enabled' : 'disabled'" />
              </template>
            </el-table-column>
            <el-table-column v-if="canWrite" label="操作" width="90">
              <template #default="{ row }">
                <el-button link type="danger" @click="unbindAgent(detailSkill, row)">
                  解绑
                </el-button>
              </template>
            </el-table-column>
          </el-table>
          <span v-else class="muted">暂无 Agent 绑定；在 Agent 发布时自动固定版本。</span>
        </div>

        <template v-if="versions.length">
          <div class="block-label">版本</div>
          <div class="version-list">
            <button
              v-for="version in versions"
              :key="version.id"
              type="button"
              class="version-item"
              :class="{ active: version.id === selectedVersionId }"
              @click="selectedVersionId = version.id"
            >
              <span class="version-no">v{{ version.version }}</span>
              <span class="muted">{{ formatDate(version.created_at) }}</span>
            </button>
          </div>

          <template v-if="selectedVersion">
            <div class="version-actions">
              <el-button
                v-if="canWrite && selectedVersion.version !== detailSkill.current_version"
                size="small"
                type="warning"
                plain
                @click="rollbackVersion(detailSkill, selectedVersion)"
              >
                回滚到此版本
              </el-button>
              <span class="muted mono">
                {{ selectedVersion.content_hash ? `sha256:${selectedVersion.content_hash.slice(0, 12)}` : '' }}
              </span>
            </div>
            <div class="block-label">版本内容</div>
            <pre class="instructions">{{ selectedVersion.content || '（空）' }}</pre>
            <div class="block-label">快照</div>
            <JsonBlock :value="selectedVersion.snapshot" max-height="240px" />
          </template>
        </template>

        <el-empty
          v-if="!versionsLoading && !versions.length && !versionsError"
          description="暂无版本，点击同步生成"
          :image-size="70"
        />

        <div v-if="canWrite" class="detail-danger">
          <el-button
            type="danger"
            plain
            size="small"
            :loading="deletingId === detailSkill.id"
            @click="deleteSkill(detailSkill)"
          >
            删除此 Skill
          </el-button>
          <span class="muted">如有绑定，请先在对应的 Agent 中移除该 Skill 并重新发布。</span>
        </div>
      </template>
    </el-drawer>

    <el-dialog
      v-model="importVisible"
      title="导入 Skill"
      width="760px"
      @closed="resetImport"
    >
      <el-tabs v-model="importMode">
        <el-tab-pane label="npx 命令" name="command">
          <el-input
            v-model="importCommand"
            type="textarea"
            :rows="3"
            placeholder="npx skills add vercel-labs/agent-skills --skill web-design-guidelines"
          />
          <div class="muted hint">
            只接受明确允许的 <code>npx skills add</code> 前缀；未知参数和 shell 操作符会被拒绝，命令不会交给 shell 执行。
          </div>
        </el-tab-pane>
        <el-tab-pane label="GitHub 地址" name="github">
          <el-form label-width="92px" label-position="left">
            <el-form-item label="仓库/地址">
              <el-input
                v-model="importRepo"
                placeholder="owner/repo 或 https://github.com/owner/repo[/tree/ref/subpath]"
                clearable
              />
            </el-form-item>
            <el-form-item label="ref">
              <el-input v-model="importRef" placeholder="分支 / 标签 / commit SHA（可留空）" clearable />
            </el-form-item>
            <el-form-item label="子目录">
              <el-input v-model="importSubpath" placeholder="例如 skills/demo（可留空）" clearable />
            </el-form-item>
            <el-form-item label="指定 Skill">
              <el-input v-model="importSelected" placeholder="逗号分隔；留空展示全部候选" clearable />
            </el-form-item>
          </el-form>
        </el-tab-pane>
        <el-tab-pane label="本地 ZIP" name="zip">
          <el-upload
            :auto-upload="false"
            :limit="1"
            accept=".zip"
            :on-change="onFileChange"
            :on-remove="onFileRemove"
          >
            <el-button>选择 ZIP</el-button>
          </el-upload>
          <div class="muted hint">
            离线导入，最大 20 MB；ZIP Slip、绝对路径、符号链接和超限条目会被拒绝。安装不会执行包内脚本。
          </div>
        </el-tab-pane>
      </el-tabs>

      <div class="dialog-actions">
        <el-button type="primary" :loading="scanning" @click="scanSource">扫描候选</el-button>
        <el-button
          v-if="importJob && !['completed', 'failed', 'cancelled'].includes(importJob.status)"
          @click="cancelImport"
        >
          取消任务
        </el-button>
        <el-tag v-if="importJob" :type="importJob.status === 'failed' ? 'danger' : 'info'">
          {{ jobStatusText }}
        </el-tag>
      </div>

      <div v-if="importJob?.commit_sha" class="muted mono commit">
        commit {{ importJob.commit_sha }}
        <span v-if="importJob.subpath"> · subpath {{ importJob.subpath }}</span>
      </div>

      <el-alert
        v-if="importJob?.error"
        type="error"
        :closable="false"
        show-icon
        :title="importJob.error"
        class="gap"
      />

      <el-table
        v-if="importJob?.candidates.length"
        :data="importJob.candidates"
        size="small"
        class="preview-table"
        @selection-change="onCandidateSelection"
      >
        <el-table-column type="selection" width="42" />
        <el-table-column label="名称" min-width="140">
          <template #default="{ row }">
            <div class="name-cell">
              <span class="name">{{ row.name }}</span>
              <span class="muted mono">{{ row.content_hash.slice(0, 10) }}</span>
            </div>
          </template>
        </el-table-column>
        <el-table-column prop="declared_version" label="版本" width="80" />
        <el-table-column label="风险" width="88">
          <template #default="{ row }">
            <el-tag :type="riskTagType(row.risk_level)" size="small" effect="plain">
              {{ row.risk_level }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column label="文件/脚本" width="96">
          <template #default="{ row }">
            <span class="mono">{{ row.files.length }} / {{ row.scripts.length }}</span>
          </template>
        </el-table-column>
        <el-table-column label="冲突" min-width="180">
          <template #default="{ row }">
            <span class="muted">{{ conflictText(row.conflict) }}</span>
          </template>
        </el-table-column>
      </el-table>

      <template #footer>
        <el-button @click="importVisible = false">关闭</el-button>
        <el-button
          type="primary"
          :loading="installing"
          :disabled="!selectedCandidates.length || importJob?.status !== 'awaiting_confirmation'"
          @click="installSelected"
        >
          安装选中（默认禁用）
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
  padding: 18px 20px;
}

.filter-bar {
  margin-bottom: 14px;
}

.filter-group {
  display: flex;
  gap: 8px;
  flex-wrap: wrap;
}

.keyword-input {
  width: 260px;
}

.filter-select {
  width: 140px;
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

.desc {
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
  font-size: 12px;
}

.tag-row {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
}

.row-actions {
  display: flex;
  gap: 2px;
}

.detail-head {
  padding-bottom: 12px;
  border-bottom: 1px solid var(--app-border);
  margin-bottom: 14px;
}

.detail-sub {
  font-size: 12px;
  line-height: 1.6;
}

.detail-meta {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 10px;
  margin-top: 8px;
  font-size: 11.5px;
}

.path {
  max-width: 100%;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.block {
  margin-bottom: 14px;
}

.block-label {
  font-size: 11.5px;
  font-weight: 600;
  color: var(--app-muted);
  margin-bottom: 6px;
}

.io-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(200px, 1fr));
  gap: 12px;
  font-size: 11.5px;
}

.version-list {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  margin-bottom: 14px;
}

.version-item {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 7px 12px;
  border-radius: 9px;
  border: 1px solid var(--app-border);
  background: #fff;
  font-size: 12px;
  cursor: pointer;
  color: var(--app-text);
  font-family: inherit;
}

.version-item.active {
  border-color: var(--el-color-primary);
  background: rgba(47, 107, 255, 0.06);
}

.version-no {
  font-weight: 650;
  font-family: 'JetBrains Mono', 'SFMono-Regular', Consolas, monospace;
}

.instructions {
  margin: 0 0 14px;
  padding: 12px 14px;
  border-radius: 10px;
  background: #0f172a;
  color: #d7e2f5;
  font-family: 'JetBrains Mono', 'SFMono-Regular', Consolas, monospace;
  font-size: 11.5px;
  line-height: 1.65;
  white-space: pre-wrap;
  word-break: break-word;
  max-height: 320px;
  overflow: auto;
}

.gap {
  margin-top: 12px;
}

.hash {
  margin-top: 6px;
  word-break: break-all;
  font-size: 10.5px;
}

.version-actions {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  margin-bottom: 8px;
}

.dialog-actions {
  display: flex;
  align-items: center;
  gap: 12px;
  margin-bottom: 10px;
}

.preview-table {
  margin-top: 8px;
}

.hint {
  margin-top: 8px;
  font-size: 11.5px;
  line-height: 1.6;
}

.commit {
  margin-top: 8px;
  font-size: 11px;
  word-break: break-all;
}

.detail-danger {
  margin-top: 16px;
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding-top: 12px;
  border-top: 1px solid var(--app-border);
  font-size: 11.5px;
}
</style>
