<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { Download, EditPen, Refresh, View } from '@element-plus/icons-vue'
import MarkdownRenderer from '@/components/renderers/MarkdownRenderer.vue'
import {
  adminKnowledgeApi,
} from '@/api/platform'
import { useAuthStore } from '@/stores/auth'
import type {
  AdminKnowledgeStats,
  AdminKnowledgeUser,
  KnowledgeBaseInfo,
  KnowledgeDocumentChunk,
  KnowledgeDocumentInfo,
  KnowledgePreviewInfo,
  AdminDocumentVersionInfo,
} from '@/types/api'
import { formatBytes, formatDate, shortId } from '@/utils/format'

const auth = useAuthStore()
const canWrite = computed(() => auth.has('knowledge:write_all'))

const PREVIEW_WARNING_LABELS: Record<string, string> = {
  parsed_preview_missing: '未找到已解析的预览内容，请重新解析文档。',
  preview_generated_from_chunks: '解析 Markdown 缺失，当前预览由切片拼接生成。',
  preview_unavailable: '预览暂不可用，请稍后重试。',
  vision_model_unavailable_ocr_fallback:
    '视觉模型调用失败，已自动降级为 OCR 解析，内容可能不准确。请联系管理员/运维确认视觉模型配置。',
}

function previewWarningLabel(warning: string): string {
  return PREVIEW_WARNING_LABELS[warning] || '预览存在异常。'
}

const stats = ref<AdminKnowledgeStats | null>(null)
const users = ref<AdminKnowledgeUser[]>([])
const usersLoading = ref(false)
const usersError = ref('')
const usersTotal = ref<number | null>(null)
const usersOffset = ref(0)
const USERS_LIMIT = 50

const selectedUser = ref<AdminKnowledgeUser | null>(null)
const purpose = ref('')
const bases = ref<KnowledgeBaseInfo[]>([])
const baseFilter = ref('')

const documents = ref<KnowledgeDocumentInfo[]>([])
const documentsLoading = ref(false)
const documentsError = ref('')
const documentsTotal = ref<number | null>(null)
const documentsOffset = ref(0)
const DOCUMENTS_LIMIT = 20

const drawerVisible = ref(false)
const activeDocument = ref<KnowledgeDocumentInfo | null>(null)
const preview = ref<KnowledgePreviewInfo | null>(null)
const previewLoading = ref(false)
const previewError = ref('')
const chunks = ref<KnowledgeDocumentChunk[]>([])
const chunksLoading = ref(false)
const chunksTotal = ref<number | null>(null)
const chunksOffset = ref(0)
const CHUNKS_LIMIT = 20
const versions = ref<AdminDocumentVersionInfo[]>([])
const versionsLoading = ref(false)
const versionsLoaded = ref(false)
const versionsError = ref('')
const activeTab = ref<'preview' | 'chunks' | 'versions' | 'original'>('preview')
const originalUrl = ref('')
const originalLoading = ref(false)
const originalError = ref('')

const editVisible = ref(false)
const editContent = ref('')
const editSaving = ref(false)

const userLabel = (user: AdminKnowledgeUser) =>
  user.display_name || user.username || user.user_id

const documentPages = computed(() => {
  const total = documentsTotal.value
  if (total === null) return null
  return Math.max(1, Math.ceil(total / DOCUMENTS_LIMIT))
})

const chunkPages = computed(() => {
  const total = chunksTotal.value
  if (total === null) return null
  return Math.max(1, Math.ceil(total / CHUNKS_LIMIT))
})

function errorText(error: unknown): string {
  if (typeof error === 'object' && error !== null && 'response' in error) {
    const response = error.response
    if (typeof response === 'object' && response !== null && 'data' in response) {
      const data = response.data
      if (typeof data === 'string') return data
      if (data && typeof data === 'object') {
        if ('detail' in data && typeof data.detail === 'string') return data.detail
        if ('message' in data && typeof data.message === 'string') return data.message
      }
    }
  }
  return error instanceof Error && /[\u4e00-\u9fff]/.test(error.message) ? error.message : '请求失败'
}

function documentStatus(status: string): 'success' | 'warning' | 'danger' | 'info' | 'primary' {
  if (status === 'ready') return 'success'
  if (status === 'failed') return 'danger'
  if (status === 'processing' || status === 'parsing' || status === 'indexing') return 'primary'
  return 'warning'
}

async function loadStats() {
  try {
    stats.value = await adminKnowledgeApi.stats()
  } catch (error) {
    usersError.value = errorText(error)
  }
}

async function loadUsers(offset = usersOffset.value) {
  usersLoading.value = true
  usersError.value = ''
  try {
    const page = await adminKnowledgeApi.users({ limit: USERS_LIMIT, offset })
    users.value = page.items
    usersTotal.value = page.total
    usersOffset.value = offset
  } catch (error) {
    users.value = []
    usersError.value = errorText(error)
  } finally {
    usersLoading.value = false
  }
}

async function refresh() {
  await Promise.all([loadStats(), loadUsers(0)])
}

async function inspectUser(user: AdminKnowledgeUser) {
  let reason = ''
  try {
    const { value } = await ElMessageBox.prompt(
      `查看「${userLabel(user)}」的知识库、文档正文、原件与切片需要填写审计用途；该用途会写入审计日志（不记录正文）。`,
      '查看用户知识库',
      {
        confirmButtonText: '继续查看',
        cancelButtonText: '取消',
        inputPlaceholder: '例如：用户申诉排查 / 数据合规抽检',
        inputValidator: (input) => (input && input.trim() ? true : '请填写审计用途'),
      },
    )
    reason = value.trim()
  } catch {
    return
  }
  selectedUser.value = user
  purpose.value = reason
  baseFilter.value = ''
  documentsOffset.value = 0
  documents.value = []
  documentsTotal.value = null
  try {
    bases.value = await adminKnowledgeApi.userBases(user.user_id)
  } catch {
    bases.value = []
  }
  await loadDocuments(0)
}

async function loadDocuments(offset: number) {
  const user = selectedUser.value
  if (!user) return
  documentsLoading.value = true
  documentsError.value = ''
  try {
    const params = {
      purpose: purpose.value,
      limit: DOCUMENTS_LIMIT,
      offset,
    }
    const page = baseFilter.value
      ? await adminKnowledgeApi.baseDocuments(baseFilter.value, params)
      : await adminKnowledgeApi.userDocuments(user.user_id, params)
    documents.value = page.items
    documentsTotal.value = page.total
    documentsOffset.value = offset
  } catch (error) {
    documents.value = []
    documentsError.value = errorText(error)
  } finally {
    documentsLoading.value = false
  }
}

async function openDocument(document: KnowledgeDocumentInfo) {
  activeDocument.value = document
  drawerVisible.value = true
  activeTab.value = 'preview'
  preview.value = null
  previewError.value = ''
  chunks.value = []
  chunksOffset.value = 0
  chunksTotal.value = null
  versions.value = []
  versionsLoaded.value = false
  versionsError.value = ''
  clearOriginal()
  previewLoading.value = true
  try {
    preview.value = await adminKnowledgeApi.preview(document.id, purpose.value)
  } catch (error) {
    previewError.value = errorText(error)
  } finally {
    previewLoading.value = false
  }
  void loadChunks(0)
}

async function loadVersions() {
  const document = activeDocument.value
  if (!document) return
  if (!purpose.value.trim()) {
    versions.value = []
    versionsLoaded.value = false
    versionsError.value = '缺少审计用途，未发起版本读取请求'
    return
  }
  versionsLoading.value = true
  versionsError.value = ''
  try {
    versions.value = await adminKnowledgeApi.versions(document.id, purpose.value)
    versionsLoaded.value = true
  } catch (error) {
    versions.value = []
    versionsLoaded.value = false
    versionsError.value = errorText(error)
  } finally {
    versionsLoading.value = false
  }
}

async function loadChunks(offset: number) {
  const document = activeDocument.value
  if (!document) return
  chunksLoading.value = true
  try {
    const page = await adminKnowledgeApi.chunks(document.id, {
      purpose: purpose.value,
      limit: CHUNKS_LIMIT,
      offset,
    })
    chunks.value = page.items
    chunksTotal.value = page.total
    chunksOffset.value = offset
  } catch {
    chunks.value = []
    chunksTotal.value = null
  } finally {
    chunksLoading.value = false
  }
}

function clearOriginal() {
  if (originalUrl.value) {
    URL.revokeObjectURL(originalUrl.value)
    originalUrl.value = ''
  }
  originalError.value = ''
}

async function loadOriginal() {
  const document = activeDocument.value
  if (!document || originalUrl.value || originalLoading.value) return
  originalLoading.value = true
  try {
    const blob = await adminKnowledgeApi.original(document.id, purpose.value)
    originalUrl.value = URL.createObjectURL(blob)
  } catch (error) {
    originalError.value = errorText(error)
  } finally {
    originalLoading.value = false
  }
}

function selectTab(tab: 'preview' | 'chunks' | 'versions' | 'original') {
  activeTab.value = tab
  if (tab === 'original') void loadOriginal()
  if (tab === 'chunks' && !chunks.value.length) void loadChunks(0)
  if (tab === 'versions' && !versionsLoaded.value) void loadVersions()
}

async function downloadOriginal() {
  const document = activeDocument.value
  if (!document) return
  try {
    const blob = await adminKnowledgeApi.original(document.id, purpose.value)
    const url = URL.createObjectURL(blob)
    const link = window.document.createElement('a')
    link.href = url
    link.download = document.filename
    link.click()
    window.setTimeout(() => URL.revokeObjectURL(url), 1500)
  } catch (error) {
    ElMessage.error(`下载失败：${errorText(error)}`)
  }
}

async function reprocess(document: KnowledgeDocumentInfo) {
  try {
    await adminKnowledgeApi.reprocess(document.id)
    ElMessage.success('已提交重新处理')
    await loadDocuments(documentsOffset.value)
  } catch (error) {
    ElMessage.error(`重新处理失败：${errorText(error)}`)
  }
}

async function removeDocument(document: KnowledgeDocumentInfo) {
  try {
    await ElMessageBox.confirm(
      `确定删除用户文档「${document.filename}」吗？将删除全部版本、切片、索引与原件。`,
      '管理员删除文档',
      { confirmButtonText: '删除', cancelButtonText: '取消', type: 'warning' },
    )
  } catch {
    return
  }
  try {
    await adminKnowledgeApi.remove(document.id)
    ElMessage.success('文档已删除')
    drawerVisible.value = false
    await loadDocuments(documentsOffset.value)
  } catch (error) {
    ElMessage.error(`删除失败：${errorText(error)}`)
  }
}

function startEdit() {
  if (!preview.value) return
  editContent.value = preview.value.markdown
  editVisible.value = true
}

async function saveEdit() {
  const document = activeDocument.value
  if (!document || !editContent.value.trim() || editSaving.value) return
  editSaving.value = true
  try {
    const updated = await adminKnowledgeApi.revise(document.id, {
      content_markdown: editContent.value,
      expected_version: document.version,
    })
    activeDocument.value = updated
    editVisible.value = false
    ElMessage.success('修订已提交，新版本就绪前旧索引仍可检索')
  } catch (error) {
    ElMessage.error(`修订失败：${errorText(error)}`)
  } finally {
    editSaving.value = false
  }
}

function closeDrawer() {
  clearOriginal()
  activeDocument.value = null
  preview.value = null
  chunks.value = []
}

onMounted(refresh)
onBeforeUnmount(clearOriginal)
</script>

<template>
  <section class="admin-knowledge">
    <div class="section-heading">
      <div>
        <h3>管理员：按用户查看</h3>
        <p class="muted">
          默认可查看其他用户的知识库与正文；每次读取正文/原件/切片都需填写用途并写入审计。
        </p>
      </div>
      <el-button :loading="usersLoading" @click="refresh">
        <el-icon><Refresh /></el-icon>
        刷新
      </el-button>
    </div>

    <div class="stats-grid">
      <div class="card stat-card">
        <span class="stat-label">用户</span>
        <strong>{{ stats?.users ?? '-' }}</strong>
      </div>
      <div class="card stat-card">
        <span class="stat-label">知识库</span>
        <strong>{{ stats?.knowledge_bases ?? '-' }}</strong>
      </div>
      <div class="card stat-card">
        <span class="stat-label">文档</span>
        <strong>{{ stats?.documents ?? '-' }}</strong>
      </div>
      <div class="card stat-card">
        <span class="stat-label">切片</span>
        <strong>{{ stats?.chunks ?? '-' }}</strong>
      </div>
      <div class="card stat-card">
        <span class="stat-label">个人库 / 就绪</span>
        <strong>
          {{ stats ? `${stats.personal_bases} / ${stats.ready_documents}` : '-' }}
        </strong>
      </div>
      <div class="card stat-card">
        <span class="stat-label">占用空间</span>
        <strong>{{ stats ? formatBytes(stats.bytes) : '-' }}</strong>
      </div>
      <div class="card stat-card">
        <span class="stat-label">失败文档</span>
        <strong :class="{ danger: (stats?.failed_documents ?? 0) > 0 }">
          {{ stats?.failed_documents ?? '-' }}
        </strong>
      </div>
    </div>

    <el-alert
      v-if="usersError"
      type="error"
      :closable="false"
      show-icon
      :title="usersError"
    >
      <el-button link type="primary" @click="refresh">重试</el-button>
    </el-alert>

    <div class="card table-card">
      <el-table
        v-loading="usersLoading"
        :data="users"
        row-key="user_id"
        empty-text="暂无知识库用户数据"
      >
        <el-table-column label="用户" min-width="220">
          <template #default="{ row }">
            <div class="user-name">{{ userLabel(row) }}</div>
            <div class="muted mono user-id">{{ row.user_id }}</div>
          </template>
        </el-table-column>
        <el-table-column label="个人库" width="110">
          <template #default="{ row }">
            <span v-if="row.personal_base_id" class="mono" :title="row.personal_base_id">
              {{ row.personal_base_id.slice(0, 8) }}
            </span>
            <span v-else class="muted">未建</span>
          </template>
        </el-table-column>
        <el-table-column label="文档" width="80" prop="documents" />
        <el-table-column label="切片" width="80" prop="chunks" />
        <el-table-column label="占用" width="110">
          <template #default="{ row }">{{ formatBytes(row.bytes) }}</template>
        </el-table-column>
        <el-table-column label="操作" width="120" fixed="right">
          <template #default="{ row }">
            <el-button link type="primary" @click="inspectUser(row)">查看内容</el-button>
          </template>
        </el-table-column>
        <template #empty>
          <el-empty :image-size="90" description="暂无知识库用户数据" />
        </template>
      </el-table>
      <div v-if="usersTotal !== null" class="pager">
        <span class="muted">
          {{ usersOffset + 1 }}–{{ Math.min(usersOffset + USERS_LIMIT, usersTotal) }} /
          {{ usersTotal }}
        </span>
        <el-button
          size="small"
          :disabled="usersOffset === 0"
          @click="loadUsers(Math.max(0, usersOffset - USERS_LIMIT))"
        >
          上一页
        </el-button>
        <el-button
          size="small"
          :disabled="usersOffset + USERS_LIMIT >= usersTotal"
          @click="loadUsers(usersOffset + USERS_LIMIT)"
        >
          下一页
        </el-button>
      </div>
    </div>

    <template v-if="selectedUser">
      <div class="section-heading">
        <div>
          <h3>{{ userLabel(selectedUser) }} 的文档</h3>
          <p class="muted">
            审计用途：{{ purpose }} · 列表读取记 <code>admin_listing</code>，正文读取记录用途与目标用户。
          </p>
        </div>
        <div class="doc-filters">
          <el-select v-model="baseFilter" clearable placeholder="全部知识库" @change="loadDocuments(0)">
            <el-option v-for="base in bases" :key="base.id" :label="base.name" :value="base.id" />
          </el-select>
          <el-button :loading="documentsLoading" :icon="Refresh" @click="loadDocuments(documentsOffset)">
            刷新
          </el-button>
        </div>
      </div>

      <el-alert
        v-if="documentsError"
        type="error"
        :closable="false"
        show-icon
        :title="documentsError"
      />

      <div class="card table-card">
        <el-table
          v-loading="documentsLoading"
          :data="documents"
          row-key="id"
          empty-text="该用户暂无文档"
        >
          <el-table-column label="文档" min-width="260">
            <template #default="{ row }">
              <div class="doc-name">{{ row.filename }}</div>
              <div class="muted mono">
                {{ formatBytes(row.size) }} · v{{ row.version }}
                <template v-if="row.chunk_count"> · {{ row.chunk_count }} 切片</template>
              </div>
            </template>
          </el-table-column>
          <el-table-column label="状态" width="110">
            <template #default="{ row }">
              <el-tag size="small" :type="documentStatus(row.status)" effect="light" round>
                {{ row.status }}
              </el-tag>
            </template>
          </el-table-column>
          <el-table-column label="库" width="120">
            <template #default="{ row }">
              <span class="mono muted">{{ row.knowledge_base_id.slice(0, 8) }}</span>
            </template>
          </el-table-column>
          <el-table-column label="更新时间" width="168">
            <template #default="{ row }">{{ formatDate(row.updated_at) }}</template>
          </el-table-column>
          <el-table-column label="操作" width="200" fixed="right">
            <template #default="{ row }">
              <el-button link type="primary" :icon="View" @click="openDocument(row)">内容</el-button>
              <el-button v-if="canWrite" link type="primary" @click="reprocess(row)">重处理</el-button>
              <el-button v-if="canWrite" link type="danger" @click="removeDocument(row)">删除</el-button>
            </template>
          </el-table-column>
        </el-table>
        <div v-if="documentsTotal !== null" class="pager">
          <span class="muted">
            第 {{ Math.floor(documentsOffset / DOCUMENTS_LIMIT) + 1 }}
            <template v-if="documentPages"> / {{ documentPages }}</template>
            页 · 共 {{ documentsTotal }} 条
          </span>
          <el-button
            size="small"
            :disabled="documentsOffset === 0"
            @click="loadDocuments(Math.max(0, documentsOffset - DOCUMENTS_LIMIT))"
          >
            上一页
          </el-button>
          <el-button
            size="small"
            :disabled="documentsTotal !== null && documentsOffset + DOCUMENTS_LIMIT >= documentsTotal"
            @click="loadDocuments(documentsOffset + DOCUMENTS_LIMIT)"
          >
            下一页
          </el-button>
        </div>
      </div>
    </template>

    <el-drawer
      v-model="drawerVisible"
      :title="activeDocument?.filename || '文档内容'"
      size="900px"
      @closed="closeDrawer"
    >
      <template v-if="activeDocument">
        <el-alert
          type="warning"
          :closable="false"
          show-icon
          :title="`审计用途：${purpose}`"
          description="本次正文/原件/切片读取会写入 knowledge.admin.read 审计，不复制正文。"
        />
        <div class="drawer-toolbar">
          <el-segmented
            :model-value="activeTab"
            :options="[
              { label: 'Markdown', value: 'preview' },
              { label: '切片', value: 'chunks' },
              { label: '版本', value: 'versions' },
              { label: '原件', value: 'original' },
            ]"
            @change="selectTab($event as 'preview' | 'chunks' | 'original')"
          />
          <div class="drawer-actions">
            <el-button :icon="Download" @click="downloadOriginal">下载原件</el-button>
            <el-button v-if="canWrite && preview" :icon="EditPen" @click="startEdit">修订</el-button>
          </div>
        </div>

        <div v-if="activeTab === 'preview'" v-loading="previewLoading" class="drawer-body">
          <el-alert
            v-if="previewError"
            type="error"
            :closable="false"
            show-icon
            :title="previewError"
          />
          <el-alert
            v-for="warning in preview?.warnings || []"
            :key="warning"
            type="info"
            :closable="false"
            show-icon
            :title="previewWarningLabel(warning)"
          />
          <markdown-renderer v-if="preview?.markdown" :content="preview.markdown" />
          <el-empty v-else-if="!previewLoading && !previewError" description="暂无解析正文" />
        </div>

        <div v-if="activeTab === 'chunks'" v-loading="chunksLoading" class="drawer-body">
          <div v-for="chunk in chunks" :key="chunk.id" class="chunk-block">
            <div class="muted mono">#{{ chunk.chunk_index + 1 }} · {{ chunk.char_count }} 字</div>
            <p>{{ chunk.content }}</p>
          </div>
          <el-empty v-if="!chunksLoading && !chunks.length" description="暂无切片" />
          <div v-if="chunksTotal !== null" class="pager">
            <span class="muted">
              共 {{ chunksTotal }} 条
              <template v-if="chunkPages"> · {{ Math.floor(chunksOffset / CHUNKS_LIMIT) + 1 }}/{{ chunkPages }}</template>
            </span>
            <el-button
              size="small"
              :disabled="chunksOffset === 0"
              @click="loadChunks(Math.max(0, chunksOffset - CHUNKS_LIMIT))"
            >
              上一页
            </el-button>
            <el-button
              size="small"
              :disabled="chunksTotal !== null && chunksOffset + CHUNKS_LIMIT >= chunksTotal"
              @click="loadChunks(chunksOffset + CHUNKS_LIMIT)"
            >
              下一页
            </el-button>
          </div>
        </div>

        <div v-if="activeTab === 'versions'" v-loading="versionsLoading" class="drawer-body">
          <el-alert
            v-if="versionsError"
            type="error"
            :closable="false"
            show-icon
            :title="versionsError"
          >
            <el-button
              v-if="purpose.trim()"
              link
              type="primary"
              @click="loadVersions"
            >
              重试
            </el-button>
          </el-alert>
          <el-table :data="versions" row-key="id" size="small" empty-text="暂无版本记录">
            <el-table-column label="版本" width="80">
              <template #default="{ row }">v{{ row.version }}</template>
            </el-table-column>
            <el-table-column label="类型" width="100">
              <template #default="{ row }">
                <el-tag size="small" effect="plain" round>{{ row.kind }}</el-tag>
              </template>
            </el-table-column>
            <el-table-column label="状态" width="110">
              <template #default="{ row }">
                <el-tag
                  size="small"
                  effect="light"
                  round
                  :type="
                    row.status === 'ready'
                      ? 'success'
                      : row.status === 'failed'
                        ? 'danger'
                        : row.status === 'superseded'
                          ? 'info'
                          : 'warning'
                  "
                >
                  {{ row.status }}
                </el-tag>
              </template>
            </el-table-column>
            <el-table-column label="大小" width="100">
              <template #default="{ row }">{{ formatBytes(row.size) }}</template>
            </el-table-column>
            <el-table-column label="校验和" min-width="160">
              <template #default="{ row }">
                <span class="mono" :title="row.checksum">
                  {{ row.checksum ? row.checksum.slice(0, 16) : '-' }}
                </span>
              </template>
            </el-table-column>
            <el-table-column label="创建者" width="110">
              <template #default="{ row }">
                <span class="mono muted" :title="row.created_by || ''">
                  {{ row.created_by ? shortId(row.created_by, 8) : '-' }}
                </span>
              </template>
            </el-table-column>
            <el-table-column label="创建时间" width="168">
              <template #default="{ row }">{{ formatDate(row.created_at) }}</template>
            </el-table-column>
            <template #empty>
              <el-empty :image-size="70" description="暂无版本记录" />
            </template>
          </el-table>
        </div>

        <div v-if="activeTab === 'original'" v-loading="originalLoading" class="drawer-body original">
          <el-alert
            v-if="originalError"
            type="error"
            :closable="false"
            show-icon
            :title="originalError"
          />
          <template v-else-if="originalUrl">
            <img
              v-if="activeDocument.content_type.startsWith('image/')"
              :src="originalUrl"
              :alt="activeDocument.filename"
              class="original-image"
            />
            <iframe
              v-else-if="activeDocument.content_type === 'application/pdf'"
              :src="originalUrl"
              class="original-frame"
              :title="activeDocument.filename"
            />
            <a v-else :href="originalUrl" :download="activeDocument.filename" class="el-button el-button--primary">
              下载原件
            </a>
          </template>
        </div>
      </template>
    </el-drawer>

    <el-dialog v-model="editVisible" title="管理员修订文档" width="820px" top="6vh">
      <el-alert
        type="warning"
        :closable="false"
        show-icon
        title="将以目标用户身份生成新版本"
        description="需要 knowledge:write_all；保存后新版本就绪前旧索引继续可检索。"
      />
      <el-input v-model="editContent" type="textarea" :rows="18" class="mono edit-area" />
      <template #footer>
        <el-button @click="editVisible = false">取消</el-button>
        <el-button type="primary" :loading="editSaving" @click="saveEdit">保存修订</el-button>
      </template>
    </el-dialog>
  </section>
</template>

<style scoped>
.admin-knowledge {
  display: flex;
  flex-direction: column;
  gap: 14px;
  margin-top: 24px;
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
}

.stats-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(130px, 1fr));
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

.danger {
  color: var(--danger);
}

.user-name {
  font-weight: 550;
}

.user-id {
  font-size: 11px;
}

.doc-name {
  font-weight: 550;
  overflow-wrap: anywhere;
}

.doc-filters {
  display: flex;
  gap: 8px;
  align-items: center;
}

.pager {
  display: flex;
  align-items: center;
  justify-content: flex-end;
  gap: 8px;
  padding-top: 8px;
  font-size: 12px;
}

.drawer-toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  margin: 12px 0;
  flex-wrap: wrap;
}

.drawer-actions {
  display: flex;
  gap: 8px;
}

.drawer-body {
  min-height: 240px;
  max-height: 66vh;
  overflow: auto;
}

.drawer-body.original {
  display: flex;
  justify-content: center;
}

.original-image {
  max-width: 100%;
  max-height: 66vh;
  object-fit: contain;
}

.original-frame {
  width: 100%;
  height: 66vh;
  border: 0;
}

.chunk-block {
  padding: 10px 0;
  border-bottom: 1px solid var(--border);
}

.chunk-block p {
  margin: 4px 0 0;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}

.edit-area :deep(textarea) {
  font-family: var(--font-mono);
  font-size: 12.5px;
  margin-top: 10px;
}
</style>
