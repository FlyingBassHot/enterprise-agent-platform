<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import {
  Delete,
  Document,
  EditPen,
  Refresh,
  Search,
  Upload,
  View,
} from '@element-plus/icons-vue'
import MarkdownRenderer from '@shared/components/renderers/MarkdownRenderer.vue'
import { formatBytes, formatDate } from '@shared/utils/format'
import { describeError, httpStatus } from '@own/api/client'
import { knowledgeApi, knowledgeSettingsApi } from '@own/api/knowledge'
import type {
  DocumentPreview,
  DocumentVersion,
  KnowledgeBase,
  KnowledgeChunk,
  KnowledgeDocument,
  KnowledgeSearchHit,
} from '@own/types'

const ACCEPT = [
  '.pdf',
  '.doc',
  '.docx',
  '.xls',
  '.xlsx',
  '.xlsm',
  '.ppt',
  '.pptx',
  '.odt',
  '.ods',
  '.odp',
  '.rtf',
  '.txt',
  '.md',
  '.markdown',
  '.csv',
  '.png',
  '.jpg',
  '.jpeg',
  '.webp',
  '.bmp',
  '.tif',
  '.tiff',
].join(',')

const STATUS_OPTIONS = [
  { value: '', label: '全部状态' },
  { value: 'pending', label: '等待处理' },
  { value: 'parsing', label: '解析中' },
  { value: 'indexing', label: '索引中' },
  { value: 'processing', label: '处理中' },
  { value: 'ready', label: '就绪' },
  { value: 'failed', label: '失败' },
]
const ACTIVE_STATUSES = new Set(['pending', 'parsing', 'indexing', 'processing'])
const STATUS_LABELS: Record<string, string> = {
  pending: '等待处理',
  parsing: '解析中',
  indexing: '索引中',
  processing: '处理中',
  ready: '就绪',
  failed: '失败',
  deleted: '已删除',
}
const INDEX_LABELS: Record<string, string> = {
  pending: '待索引',
  indexing: '索引中',
  indexed: '已索引',
  ready: '已索引',
  failed: '索引失败',
  deleted: '索引已删除',
  stale: '索引过期',
}

const STATUS_TYPES: Record<
  string,
  'success' | 'warning' | 'danger' | 'info' | 'primary'
> = {
  pending: 'warning',
  parsing: 'primary',
  indexing: 'primary',
  processing: 'primary',
  ready: 'success',
  failed: 'danger',
  deleted: 'info',
}

const route = useRoute()
const router = useRouter()

const base = ref<KnowledgeBase | null>(null)
const baseLoading = ref(false)
const baseError = ref('')

const documents = ref<KnowledgeDocument[]>([])
const documentsLoading = ref(false)
const documentsError = ref('')
const busyId = ref('')
const uploading = ref(false)

const statusFilter = ref('')
const tagFilter = ref('')
const filenameQuery = ref('')
const activeTab = ref<'documents' | 'search'>('documents')

const autoIngest = ref(false)
const autoIngestKnown = ref(false)
const autoIngestSaving = ref(false)
const settingsError = ref('')
const searchTopKDefault = ref(5)

const searchQuery = ref('')
const searchTopK = ref(5)
const searchResults = ref<KnowledgeSearchHit[]>([])
const searching = ref(false)
const searchError = ref('')
const searchPerformed = ref(false)

const uploadVisible = ref(false)
const uploadFile = ref<File | null>(null)
const uploadTags = ref('')
const uploadCategory = ref('')
const fileInput = ref<HTMLInputElement | null>(null)

const previewVisible = ref(false)
const previewDocument = ref<KnowledgeDocument | null>(null)
const previewTab = ref<'markdown' | 'original' | 'chunks' | 'versions'>('markdown')
const previewLoading = ref(false)
const previewError = ref('')
const preview = ref<DocumentPreview | null>(null)
const chunks = ref<KnowledgeChunk[]>([])
const chunksLoading = ref(false)
const originalUrl = ref('')
const originalLoading = ref(false)
const originalError = ref('')

const versions = ref<DocumentVersion[]>([])
const versionsLoading = ref(false)

const editVisible = ref(false)
const editDocument = ref<KnowledgeDocument | null>(null)
const editContent = ref('')
const editSaving = ref(false)

const PREVIEW_WARNING_LABELS: Record<string, string> = {
  parsed_preview_missing: '未找到已解析的预览内容，请重新解析文档。',
  preview_generated_from_chunks: '解析 Markdown 缺失，当前预览由切片拼接生成。',
  preview_unavailable: '预览暂不可用，请稍后重试。',
  vision_model_unavailable_ocr_fallback:
    '视觉模型调用失败，已自动降级为 OCR 解析，内容可能不准确。请联系管理员/运维确认视觉模型配置。',
}

const previewWarnings = computed(() =>
  (preview.value?.warnings || []).map(
    (warning) => PREVIEW_WARNING_LABELS[warning] || '预览存在异常。',
  ),
)

const tags = computed(() => {
  const values = new Set<string>()
  for (const document of documents.value) {
    for (const tag of document.tags) values.add(tag)
  }
  return Array.from(values).sort()
})

const filteredDocuments = computed(() => {
  const keyword = filenameQuery.value.trim().toLowerCase()
  return documents.value.filter((document) => {
    if (statusFilter.value && document.status !== statusFilter.value) return false
    if (tagFilter.value && !document.tags.includes(tagFilter.value)) return false
    if (keyword && !document.filename.toLowerCase().includes(keyword)) return false
    return true
  })
})

const stats = computed(() => {
  const total = documents.value.length
  const ready = documents.value.filter((item) => item.status === 'ready').length
  const active = documents.value.filter((item) => ACTIVE_STATUSES.has(item.status)).length
  const failed = documents.value.filter((item) => item.status === 'failed').length
  return { total, ready, active, failed }
})

function isProcessing(document: KnowledgeDocument): boolean {
  return ACTIVE_STATUSES.has(document.status)
}

function statusLabel(status: string): string {
  return STATUS_LABELS[status] || status || '未知'
}

function statusType(status: string) {
  return STATUS_TYPES[status] || 'info'
}

function indexLabel(status: string | null | undefined): string {
  if (!status) return ''
  return INDEX_LABELS[status] || status
}

function pendingLabel(document: KnowledgeDocument): string {
  if (!document.pending_status) return ''
  return STATUS_LABELS[document.pending_status] || document.pending_status
}

function isMissingRoute(error: unknown): boolean {
  const status = httpStatus(error)
  return status === 404 || status === 405 || status === 501
}

let pollTimer: number | undefined
let pollInFlight = false

function ensurePolling() {
  const hasActive = documents.value.some(isProcessing)
  if (!hasActive) {
    stopPolling()
    return
  }
  if (pollTimer === undefined) {
    pollTimer = window.setInterval(() => {
      void pollDocuments()
    }, 2500)
  }
}

function stopPolling() {
  if (pollTimer !== undefined) {
    window.clearInterval(pollTimer)
    pollTimer = undefined
  }
}

async function pollDocuments() {
  if (pollInFlight) return
  const currentBase = base.value
  if (!currentBase) {
    stopPolling()
    return
  }
  const pending = documents.value.filter(isProcessing)
  if (!pending.length) {
    stopPolling()
    return
  }
  pollInFlight = true
  try {
    const results = await Promise.allSettled(
      pending.map((item) => knowledgeApi.document(item.id)),
    )
    if (base.value?.id !== currentBase.id) return
    for (const result of results) {
      if (result.status !== 'fulfilled') continue
      const updated = result.value
      const index = documents.value.findIndex((item) => item.id === updated.id)
      if (index >= 0) documents.value[index] = updated
    }
    ensurePolling()
  } finally {
    pollInFlight = false
  }
}

async function loadBase() {
  baseLoading.value = true
  baseError.value = ''
  try {
    base.value = await knowledgeApi.personalBase()
    await loadDocuments()
  } catch (error) {
    base.value = null
    baseError.value = describeError(error)
  } finally {
    baseLoading.value = false
  }
}

async function loadDocuments() {
  const currentBase = base.value
  if (!currentBase) return
  documentsLoading.value = true
  documentsError.value = ''
  try {
    const list = await knowledgeApi.documents()
    if (base.value?.id !== currentBase.id) return
    documents.value = list
    currentBase.document_count = list.length
    ensurePolling()
  } catch (error) {
    if (base.value?.id === currentBase.id) {
      documents.value = []
      documentsError.value = describeError(error)
    }
  } finally {
    documentsLoading.value = false
  }
}

async function loadAutoIngest() {
  settingsError.value = ''
  try {
    const result = await knowledgeSettingsApi.get()
    autoIngest.value = result.auto_ingest_attachments
    searchTopKDefault.value = result.search_top_k
    autoIngestKnown.value = true
  } catch (error) {
    autoIngestKnown.value = false
    settingsError.value = describeError(error)
  }
}

async function saveSearchTopK(value: number) {
  if (!Number.isFinite(value)) return
  const next = Math.min(50, Math.max(1, Math.round(value)))
  searchTopKDefault.value = next
  searchTopK.value = next
  try {
    const saved = await knowledgeSettingsApi.update({ search_top_k: next })
    searchTopKDefault.value = saved.search_top_k
  } catch (error) {
    ElMessage.error(`保存默认检索条数失败：${describeError(error)}`)
  }
}

async function toggleAutoIngest(value: boolean) {
  if (autoIngestSaving.value) return
  const previous = autoIngest.value
  autoIngest.value = value
  autoIngestSaving.value = true
  try {
    const saved = await knowledgeSettingsApi.update({ auto_ingest_attachments: value })
    autoIngest.value = saved.auto_ingest_attachments
    ElMessage.success(value ? '已开启聊天附件自动入库' : '已关闭聊天附件自动入库')
  } catch (error) {
    autoIngest.value = previous
    ElMessage.error(`保存失败：${describeError(error)}`)
  } finally {
    autoIngestSaving.value = false
  }
}

function openUpload() {
  if (!base.value) return
  uploadFile.value = null
  uploadTags.value = ''
  uploadCategory.value = ''
  uploadVisible.value = true
  void nextTick(() => fileInput.value?.click())
}

function onFilePicked(event: Event) {
  const input = event.target as HTMLInputElement
  const file = input.files?.[0]
  input.value = ''
  if (!file) return
  uploadFile.value = file
  uploadVisible.value = true
}

function onDrop(event: DragEvent) {
  const file = event.dataTransfer?.files?.[0]
  if (!file || !base.value) return
  uploadFile.value = file
  uploadVisible.value = true
}

function onUploadDialogChange(file: { raw?: File }) {
  uploadFile.value = file.raw ?? null
}

function parseTags(text: string): string[] {
  return text
    .split(/[,，\s]+/)
    .map((tag) => tag.trim())
    .filter(Boolean)
}

async function submitUpload() {
  const currentBase = base.value
  const file = uploadFile.value
  if (!currentBase || !file) {
    ElMessage.warning('请选择要上传的文件')
    return
  }
  uploading.value = true
  try {
    await knowledgeApi.upload(file, {
      tags: parseTags(uploadTags.value),
      category: uploadCategory.value.trim() || undefined,
    })
    uploadVisible.value = false
    ElMessage.success('已上传，后台正在解析与索引')
    await loadDocuments()
  } catch (error) {
    ElMessage.error(`上传失败：${describeError(error)}`)
  } finally {
    uploading.value = false
  }
}

async function removeDocument(document: KnowledgeDocument) {
  try {
    await ElMessageBox.confirm(
      `确定删除「${document.filename}」吗？该文档的切片、索引与原件将一并删除。`,
      '删除文档',
      { confirmButtonText: '删除', cancelButtonText: '取消', type: 'warning' },
    )
  } catch {
    return
  }
  busyId.value = document.id
  try {
    await knowledgeApi.remove(document.id)
    ElMessage.success('文档已删除')
    await loadDocuments()
  } catch (error) {
    ElMessage.error(`删除失败：${describeError(error)}`)
  } finally {
    busyId.value = ''
  }
}

async function reprocess(document: KnowledgeDocument) {
  busyId.value = document.id
  try {
    const updated = await knowledgeApi.reprocess(document.id)
    const index = documents.value.findIndex((item) => item.id === updated.id)
    if (index >= 0) documents.value[index] = updated
    ensurePolling()
    ElMessage.success('已提交重新处理')
  } catch (error) {
    ElMessage.error(`重新处理失败：${describeError(error)}`)
  } finally {
    busyId.value = ''
  }
}

function clearOriginalUrl() {
  if (originalUrl.value) {
    URL.revokeObjectURL(originalUrl.value)
    originalUrl.value = ''
  }
}

function resetPreview() {
  clearOriginalUrl()
  preview.value = null
  previewError.value = ''
  chunks.value = []
  versions.value = []
  originalError.value = ''
}

async function openPreview(document: KnowledgeDocument) {
  previewDocument.value = document
  resetPreview()
  previewVisible.value = true
  previewTab.value = 'markdown'
  previewLoading.value = true
  try {
    preview.value = await knowledgeApi.preview(document.id)
  } catch (error) {
    previewError.value = describeError(error)
  } finally {
    previewLoading.value = false
  }
  void loadVersions(document.id)
}

async function loadVersions(documentId: string) {
  versionsLoading.value = true
  try {
    versions.value = await knowledgeApi.versions(documentId)
  } catch {
    versions.value = []
  } finally {
    versionsLoading.value = false
  }
}

async function loadChunks(documentId: string) {
  chunksLoading.value = true
  try {
    chunks.value = await knowledgeApi.chunks(documentId)
  } catch (error) {
    chunks.value = []
    previewError.value = describeError(error)
  } finally {
    chunksLoading.value = false
  }
}

async function loadOriginal() {
  const document = previewDocument.value
  if (!document || originalUrl.value || originalLoading.value) return
  originalLoading.value = true
  originalError.value = ''
  try {
    const blob = await knowledgeApi.original(document.id)
    originalUrl.value = URL.createObjectURL(blob)
  } catch (error) {
    originalError.value = isMissingRoute(error)
      ? '后端原件读取接口尚未就绪（w41a 契约）。'
      : describeError(error)
  } finally {
    originalLoading.value = false
  }
}

watch(previewTab, (tab) => {
  if (tab === 'chunks' && previewDocument.value && !chunks.value.length) {
    void loadChunks(previewDocument.value.id)
  }
  if (tab === 'original') void loadOriginal()
  if (tab === 'versions' && previewDocument.value && !versions.value.length) {
    void loadVersions(previewDocument.value.id)
  }
})

watch(previewVisible, (open) => {
  if (!open) resetPreview()
})

function openEdit(document: KnowledgeDocument) {
  editDocument.value = document
  editContent.value = ''
  editVisible.value = true
  void loadEditContent(document)
}

async function loadEditContent(document: KnowledgeDocument) {
  // Reuse the preview payload so correction edits the same Markdown that was
  // parsed, not a re-serialization done in the browser.
  try {
    const data = await knowledgeApi.preview(document.id)
    editContent.value = data.markdown
  } catch (error) {
    ElMessage.error(`读取正文失败：${describeError(error)}`)
  }
}

async function saveEdit() {
  const document = editDocument.value
  if (!document || editSaving.value) return
  if (!editContent.value.trim()) {
    ElMessage.warning('正文不能为空')
    return
  }
  editSaving.value = true
  try {
    const updated = await knowledgeApi.update(document.id, {
      content_markdown: editContent.value,
      expected_version: document.version,
    })
    const index = documents.value.findIndex((item) => item.id === updated.id)
    if (index >= 0) documents.value[index] = updated
    ensurePolling()
    editVisible.value = false
    ElMessage.success('已保存修订，旧索引保留至新版本就绪')
  } catch (error) {
    const status = httpStatus(error)
    if (status === 409) {
      ElMessage.error('文档已被其他操作更新，请刷新后重试')
      await loadDocuments()
    } else {
      ElMessage.error(`保存失败：${describeError(error)}`)
    }
  } finally {
    editSaving.value = false
  }
}

async function openDocumentById(documentId: string) {
  const existing =
    documents.value.find((item) => item.id === documentId) ||
    (await knowledgeApi.document(documentId).catch(() => null))
  if (!existing) {
    ElMessage.warning('引用文档不存在或无权访问')
    return
  }
  if (!documents.value.some((item) => item.id === documentId)) {
    documents.value = [existing, ...documents.value]
  }
  await openPreview(existing)
}

function openCitation(hit: KnowledgeSearchHit) {
  if (!hit.document_id) return
  void openDocumentById(hit.document_id)
}

async function runSearch() {
  const currentBase = base.value
  if (!currentBase) return
  const query = searchQuery.value.trim()
  if (!query) {
    ElMessage.warning('请输入检索内容')
    return
  }
  searching.value = true
  searchError.value = ''
  searchResults.value = []
  searchPerformed.value = true
  try {
    searchResults.value = await knowledgeApi.search({
      query,
      top_k: searchTopK.value,
    })
  } catch (error) {
    searchError.value = describeError(error)
  } finally {
    searching.value = false
  }
}

function useQueryDocument() {
  const docId = route.query.doc
  if (typeof docId === 'string' && docId) {
    void openDocumentById(docId)
    void router.replace({ query: { ...route.query, doc: undefined } })
  }
}

onMounted(async () => {
  await Promise.all([loadBase(), loadAutoIngest()])
  searchTopK.value = searchTopKDefault.value
  useQueryDocument()
})

onBeforeUnmount(() => {
  stopPolling()
  clearOriginalUrl()
})
</script>

<template>
  <div class="knowledge-page">
    <header class="page-head">
      <div>
        <h1>我的知识库</h1>
        <p class="muted">
          个人文档库：上传后自动解析、切片并建立索引，对话中会按需检索并展示引用。
        </p>
      </div>
      <div class="head-actions">
        <el-button :loading="baseLoading" @click="loadBase">
          <el-icon><Refresh /></el-icon>
          刷新
        </el-button>
        <el-button type="primary" :icon="Upload" :disabled="!base" @click="openUpload">
          上传文档
        </el-button>
      </div>
    </header>

    <el-alert
      v-if="baseError"
      type="error"
      :closable="false"
      show-icon
      :title="baseError"
    >
      <el-button link type="primary" @click="loadBase">重试</el-button>
    </el-alert>

    <div v-if="base" class="card base-card">
      <div class="base-main">
        <div class="base-title">
          <span class="base-mark">KB</span>
          <div>
            <strong>{{ base.name }}</strong>
            <div class="muted">{{ base.description || '个人知识库（仅你可见）' }}</div>
          </div>
        </div>
        <div class="base-chips">
          <el-tag size="small" effect="plain" round>{{ base.access_scope }}</el-tag>
          <el-tag size="small" effect="plain" round>{{ base.status }}</el-tag>
          <span class="muted mono">{{ base.embedding_model || 'embedding 未配置' }}</span>
        </div>
      </div>
      <div class="base-stats">
        <div><strong>{{ stats.total }}</strong><span class="muted">文档</span></div>
        <div><strong>{{ stats.ready }}</strong><span class="muted">就绪</span></div>
        <div><strong>{{ stats.active }}</strong><span class="muted">处理中</span></div>
        <div><strong :class="{ danger: stats.failed }">{{ stats.failed }}</strong><span class="muted">失败</span></div>
      </div>
      <div class="auto-ingest">
        <div>
          <strong>聊天附件自动入库</strong>
          <p class="muted">
            开启后，聊天中上传的附件会保存到个人库，供后续会话检索；发送时仍可按次覆盖。
          </p>
        </div>
        <el-switch
          v-model="autoIngest"
          :loading="autoIngestSaving"
          :disabled="!autoIngestKnown"
          @change="toggleAutoIngest"
        />
      </div>
      <div class="auto-ingest">
        <div>
          <strong>默认检索条数</strong>
          <p class="muted">对话与检索测试默认使用的个人库 Top K（1–50）。</p>
        </div>
        <el-input-number
          :model-value="searchTopKDefault"
          :min="1"
          :max="50"
          size="small"
          @change="saveSearchTopK"
        />
      </div>
      <el-alert
        v-if="settingsError"
        type="error"
        :closable="false"
        show-icon
        :title="`读取个人库设置失败：${settingsError}`"
      >
        <el-button link type="primary" @click="loadAutoIngest">重试</el-button>
      </el-alert>
    </div>

    <div v-if="base" class="card">
      <el-tabs v-model="activeTab">
        <el-tab-pane label="文档" name="documents">
          <div class="toolbar">
            <el-input
              v-model="filenameQuery"
              placeholder="按文件名筛选"
              clearable
              class="grow"
            >
              <template #prefix><el-icon><Search /></el-icon></template>
            </el-input>
            <el-select v-model="statusFilter" class="status-select" placeholder="全部状态">
              <el-option
                v-for="option in STATUS_OPTIONS"
                :key="option.value"
                :label="option.label"
                :value="option.value"
              />
            </el-select>
            <el-select v-model="tagFilter" clearable placeholder="全部标签" class="tag-select">
              <el-option v-for="tag in tags" :key="tag" :label="tag" :value="tag" />
            </el-select>
          </div>

          <el-alert
            v-if="documentsError"
            type="error"
            :closable="false"
            show-icon
            :title="documentsError"
          >
            <el-button link type="primary" @click="loadDocuments">重试</el-button>
          </el-alert>

          <el-table
            v-loading="documentsLoading"
            :data="filteredDocuments"
            row-key="id"
            empty-text="还没有文档，上传 PDF、Word、Excel、Markdown 或图片开始构建个人库"
          >
            <el-table-column label="文件" min-width="280">
              <template #default="{ row }">
                <div class="doc-name">
                  <el-icon><Document /></el-icon>
                  <span class="doc-title" :title="row.filename">{{ row.filename }}</span>
                  <el-tag
                    v-for="tag in row.tags"
                    :key="tag"
                    size="small"
                    effect="plain"
                    round
                  >
                    {{ tag }}
                  </el-tag>
                </div>
                <div class="muted mono doc-meta">
                  {{ formatBytes(row.size) }} · v{{ row.version }}
                  <template v-if="row.parser_version"> · parser {{ row.parser_version }}</template>
                  <template v-if="row.source"> · {{ row.source }}</template>
                  <template v-if="row.index_status"> · {{ indexLabel(row.index_status) }}</template>
                  <template v-if="row.pending_status">
                    · 新版本 {{ pendingLabel(row) }}
                  </template>
                </div>
                <div v-if="row.error" class="doc-error">{{ row.error }}</div>
              </template>
            </el-table-column>
            <el-table-column label="状态" width="110">
              <template #default="{ row }">
                <el-tag size="small" :type="statusType(row.status)" effect="light" round>
                  {{ statusLabel(row.status) }}
                </el-tag>
              </template>
            </el-table-column>
            <el-table-column label="切片" width="80">
              <template #default="{ row }">{{ row.chunk_count || '-' }}</template>
            </el-table-column>
            <el-table-column label="更新时间" width="168">
              <template #default="{ row }">{{ formatDate(row.updated_at || row.created_at) }}</template>
            </el-table-column>
            <el-table-column label="操作" width="230" fixed="right">
              <template #default="{ row }">
                <el-button link type="primary" :icon="View" @click="openPreview(row)">
                  预览
                </el-button>
                <el-button link type="primary" :icon="EditPen" @click="openEdit(row)">
                  修订
                </el-button>
                <el-button
                  link
                  type="primary"
                  :loading="busyId === row.id"
                  @click="reprocess(row)"
                >
                  重处理
                </el-button>
                <el-button link type="danger" :icon="Delete" @click="removeDocument(row)">
                  删除
                </el-button>
              </template>
            </el-table-column>
            <template #empty>
              <el-empty :image-size="90" description="暂无匹配文档" />
            </template>
          </el-table>
        </el-tab-pane>

        <el-tab-pane label="检索测试" name="search">
          <div class="search-bar">
            <el-input
              v-model="searchQuery"
              placeholder="输入问题或关键词，验证个人库召回效果"
              clearable
              @keyup.enter="runSearch"
            />
            <el-select v-model="searchTopK" class="topk-select">
              <el-option v-for="size in [3, 5, 10, 20]" :key="size" :label="`Top ${size}`" :value="size" />
            </el-select>
            <el-button type="primary" :loading="searching" @click="runSearch">检索</el-button>
          </div>

          <el-alert
            v-if="searchError"
            type="error"
            :closable="false"
            show-icon
            :title="searchError"
          />

          <el-empty
            v-if="searchPerformed && !searching && !searchResults.length && !searchError"
            :image-size="90"
            description="没有召回结果"
          />

          <div v-for="hit in searchResults" :key="hit.chunk_id || hit.content.slice(0, 40)" class="citation card">
            <div class="citation-head">
              <strong>{{ hit.document_title || hit.document_id || '未知文档' }}</strong>
              <span v-if="hit.score !== null" class="muted mono">score {{ hit.score.toFixed(3) }}</span>
              <el-button v-if="hit.document_id" link type="primary" @click="openCitation(hit)">
                查看文档
              </el-button>
            </div>
            <p class="citation-content">{{ hit.content }}</p>
            <div class="muted mono">{{ hit.chunk_id }}</div>
          </div>
        </el-tab-pane>
      </el-tabs>
    </div>

    <input
      ref="fileInput"
      type="file"
      class="hidden-input"
      :accept="ACCEPT"
      @change="onFilePicked"
    />

    <div
      v-if="base"
      class="drop-hint"
      @dragover.prevent
      @drop.prevent="onDrop"
    >
      也可以把文件拖到此处上传
    </div>

    <el-dialog v-model="uploadVisible" title="上传到个人知识库" width="520px">
      <div class="upload-form">
        <el-upload
          drag
          :auto-upload="false"
          :show-file-list="false"
          :accept="ACCEPT"
          @change="onUploadDialogChange"
        >
          <el-icon class="upload-icon"><Upload /></el-icon>
          <div>拖拽文件到这里，或点击选择</div>
          <template #tip>
            <div class="muted upload-tip">
              PDF / Word / Excel / PPT / Markdown / CSV / 图片；图片通过视觉模型生成 Markdown，不额外调用对话模型。
            </div>
          </template>
        </el-upload>
        <div v-if="uploadFile" class="picked-file">
          已选择：<strong>{{ uploadFile.name }}</strong>
          <span class="muted">{{ formatBytes(uploadFile.size) }}</span>
        </div>
        <label class="field-label">标签（逗号分隔，可选）</label>
        <el-input v-model="uploadTags" placeholder="例如：合同, 2026, 供应商" />
        <label class="field-label">分类（可选）</label>
        <el-input v-model="uploadCategory" placeholder="例如：项目资料" />
      </div>
      <template #footer>
        <el-button @click="uploadVisible = false">取消</el-button>
        <el-button type="primary" :loading="uploading" @click="submitUpload">上传</el-button>
      </template>
    </el-dialog>

    <el-dialog
      v-model="previewVisible"
      :title="previewDocument?.filename || '文档预览'"
      width="860px"
      top="6vh"
    >
      <div v-if="previewDocument" class="preview-meta muted mono">
        v{{ previewDocument.version }} · {{ formatBytes(previewDocument.size) }} ·
        {{ statusLabel(previewDocument.status) }}
        <template v-if="preview?.parser_version">
          · parser {{ preview.parser_version }}
        </template>
      </div>
      <el-tabs v-model="previewTab">
        <el-tab-pane label="Markdown" name="markdown">
          <div v-loading="previewLoading" class="preview-body">
            <el-alert
              v-for="warning in previewWarnings"
              :key="warning"
              class="preview-warning"
              type="warning"
              :closable="false"
              show-icon
              :title="warning"
            />
            <markdown-renderer
              v-if="preview?.markdown"
              :content="preview.markdown"
            />
            <template v-else-if="chunks.length">
              <div v-for="chunk in chunks" :key="chunk.id" class="chunk-block">
                <div class="muted mono">#{{ chunk.chunk_index + 1 }}</div>
                <p>{{ chunk.content }}</p>
              </div>
            </template>
            <el-empty
              v-else-if="!previewLoading && !previewError"
              :image-size="80"
              description="暂无解析内容"
            />
            <el-alert
              v-if="previewError"
              type="error"
              :closable="false"
              show-icon
              :title="previewError"
            />
          </div>
        </el-tab-pane>
        <el-tab-pane label="原件" name="original">
          <div v-loading="originalLoading" class="preview-body original-body">
            <el-alert
              v-if="originalError"
              type="info"
              :closable="false"
              show-icon
              :title="originalError"
            />
            <template v-else-if="originalUrl">
              <img
                v-if="previewDocument?.content_type.startsWith('image/')"
                :src="originalUrl"
                :alt="previewDocument?.filename"
                class="original-image"
              />
              <iframe
                v-else-if="previewDocument?.content_type === 'application/pdf'"
                :src="originalUrl"
                class="original-frame"
                :title="previewDocument?.filename"
              />
              <div v-else class="download-fallback">
                <p class="muted">该格式不支持内嵌预览，请下载原件查看。</p>
                <a :href="originalUrl" :download="previewDocument?.filename" class="el-button el-button--primary">
                  下载原件
                </a>
              </div>
            </template>
          </div>
        </el-tab-pane>
        <el-tab-pane label="切片" name="chunks">
          <div v-loading="chunksLoading" class="preview-body">
            <div v-for="chunk in chunks" :key="chunk.id" class="chunk-block">
              <div class="muted mono">#{{ chunk.chunk_index + 1 }} · {{ chunk.char_count }} 字</div>
              <p>{{ chunk.content }}</p>
            </div>
            <el-empty v-if="!chunksLoading && !chunks.length" :image-size="80" description="暂无切片" />
          </div>
        </el-tab-pane>
        <el-tab-pane label="版本" name="versions">
          <div v-loading="versionsLoading" class="preview-body">
            <el-table :data="versions" row-key="id" empty-text="暂无版本记录">
              <el-table-column label="版本" width="90">
                <template #default="{ row }">v{{ row.version }}</template>
              </el-table-column>
              <el-table-column label="类型" width="100">
                <template #default="{ row }">{{ row.kind }}</template>
              </el-table-column>
              <el-table-column label="状态" width="110">
                <template #default="{ row }">
                  <el-tag size="small" effect="plain" round>{{ row.status }}</el-tag>
                </template>
              </el-table-column>
              <el-table-column label="大小" width="100">
                <template #default="{ row }">{{ formatBytes(row.size) }}</template>
              </el-table-column>
              <el-table-column label="校验" min-width="160">
                <template #default="{ row }">
                  <span class="mono">{{ row.checksum.slice(0, 12) || '-' }}</span>
                </template>
              </el-table-column>
              <el-table-column label="创建时间" width="168">
                <template #default="{ row }">{{ formatDate(row.created_at) }}</template>
              </el-table-column>
            </el-table>
          </div>
        </el-tab-pane>
      </el-tabs>
    </el-dialog>

    <el-dialog v-model="editVisible" title="修订解析正文" width="820px" top="6vh">
      <el-alert
        type="info"
        :closable="false"
        show-icon
        title="保存后生成新版本并重新索引"
        description="旧版本索引在新版本就绪前仍可检索；检索与引用均校验当前有效版本。"
      />
      <div class="edit-grid">
        <label class="field-label">正文（Markdown）</label>
        <el-input
          v-model="editContent"
          type="textarea"
          :rows="18"
          class="mono edit-area"
          placeholder="解析正文"
        />
      </div>
      <template #footer>
        <el-button @click="editVisible = false">取消</el-button>
        <el-button
          type="primary"
          :loading="editSaving"
          @click="saveEdit"
        >
          保存修订
        </el-button>
      </template>
    </el-dialog>
  </div>
</template>

<style scoped>
.knowledge-page {
  display: flex;
  flex-direction: column;
  gap: 16px;
  width: 100%;
  max-width: 1180px;
  margin: 0 auto;
  padding: 28px 24px 48px;
  overflow: auto;
}

.page-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 16px;
  flex-wrap: wrap;
}

.page-head h1 {
  margin: 0 0 4px;
  font-size: 22px;
  font-weight: 650;
}

.page-head p {
  margin: 0;
  font-size: 13px;
}

.head-actions {
  display: flex;
  gap: 8px;
}

.base-card {
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.base-main {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
}

.base-title {
  display: flex;
  gap: 10px;
  align-items: center;
}

.base-mark {
  width: 34px;
  height: 34px;
  border-radius: 9px;
  display: grid;
  place-items: center;
  font-size: 11px;
  font-weight: 700;
  color: #fff;
  background: var(--accent);
}

.base-chips {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
}

.base-stats {
  display: flex;
  gap: 24px;
  flex-wrap: wrap;
}

.base-stats div {
  display: flex;
  flex-direction: column;
  line-height: 1.2;
}

.base-stats strong {
  font-size: 20px;
}

.base-stats span {
  font-size: 12px;
}

.base-stats .danger {
  color: var(--danger);
}

.auto-ingest {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
  padding-top: 12px;
  border-top: 1px solid var(--border);
}

.auto-ingest p {
  margin: 2px 0 0;
  font-size: 12.5px;
}

.toolbar {
  display: flex;
  gap: 8px;
  margin-bottom: 12px;
  flex-wrap: wrap;
}

.grow {
  flex: 1 1 220px;
}

.status-select {
  width: 140px;
}

.tag-select {
  width: 160px;
}

.doc-name {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
}

.doc-title {
  font-weight: 550;
  overflow-wrap: anywhere;
}

.doc-meta {
  margin-top: 3px;
}

.doc-error {
  margin-top: 4px;
  font-size: 12px;
  color: var(--danger);
  overflow-wrap: anywhere;
}

.search-bar {
  display: flex;
  gap: 8px;
  margin-bottom: 12px;
}

.topk-select {
  width: 100px;
}

.citation {
  margin-top: 10px;
  padding: 12px 14px;
}

.citation-head {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}

.citation-content {
  margin: 8px 0;
  font-size: 13.5px;
  overflow-wrap: anywhere;
  white-space: pre-wrap;
}

.hidden-input {
  display: none;
}

.drop-hint {
  padding: 10px 14px;
  border: 1px dashed var(--border);
  border-radius: var(--radius-md);
  color: var(--muted);
  font-size: 12.5px;
  text-align: center;
}

.upload-form {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.upload-icon {
  font-size: 34px;
  color: var(--muted);
}

.upload-tip {
  margin-top: 6px;
  font-size: 12px;
}

.picked-file {
  display: flex;
  gap: 8px;
  align-items: center;
  font-size: 13px;
}

.field-label {
  margin-top: 6px;
  font-size: 12.5px;
  color: var(--muted);
}

.preview-meta {
  margin-bottom: 8px;
}

.preview-body {
  min-height: 240px;
  max-height: 62vh;
  overflow: auto;
}

.original-body {
  display: flex;
  justify-content: center;
}

.original-image {
  max-width: 100%;
  max-height: 62vh;
  object-fit: contain;
}

.original-frame {
  width: 100%;
  height: 62vh;
  border: 0;
}

.download-fallback {
  display: flex;
  flex-direction: column;
  gap: 12px;
  align-items: center;
  padding: 40px 0;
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

.edit-grid {
  display: flex;
  flex-direction: column;
  gap: 8px;
  margin-top: 10px;
}

.edit-area :deep(textarea) {
  font-family: var(--font-mono);
  font-size: 12.5px;
}

.edit-row {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 12px;
}

@media (max-width: 720px) {
  .knowledge-page {
    padding: 20px 14px 40px;
  }

  .edit-row {
    grid-template-columns: 1fr;
  }
}
</style>
