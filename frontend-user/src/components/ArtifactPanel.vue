<script setup lang="ts">
import {
  computed,
  defineAsyncComponent,
  nextTick,
  onBeforeUnmount,
  onMounted,
  ref,
  watch,
  type Component,
} from 'vue'
import { ElMessage } from 'element-plus'
import {
  Close,
  Collection,
  Document,
  Download,
  EditPen,
  FullScreen,
  Loading,
  RefreshRight,
  ScaleToOriginal,
  Upload,
  Warning,
} from '@element-plus/icons-vue'
import { artifactsApi } from '@own/api/user'
import { artifactKnowledgeApi } from '@own/api/knowledge'
import { describeError, httpStatus } from '@own/api/client'
import type { ArtifactInfo } from '@own/types'
import { formatBytes } from '@shared/utils/format'
import { resolveArtifactFormat } from '@shared/components/artifacts/artifactFormat'

const props = withDefaults(
  defineProps<{
    artifact: ArtifactInfo
    siblings?: ArtifactInfo[]
    open?: boolean
  }>(),
  { siblings: () => [], open: true },
)

const emit = defineEmits<{ close: []; select: [id: string]; updated: [artifact: ArtifactInfo] }>()

const renderers: Record<string, Component> = {
  md: defineAsyncComponent(() =>
    import('@shared/components/renderers/MarkdownArtifactRenderer.vue'),
  ),
  markdown: defineAsyncComponent(() =>
    import('@shared/components/renderers/MarkdownArtifactRenderer.vue'),
  ),
  html: defineAsyncComponent(() =>
    import('@shared/components/renderers/HtmlArtifactRenderer.vue'),
  ),
  docx: defineAsyncComponent(() =>
    import('@shared/components/renderers/DocxArtifactRenderer.vue'),
  ),
  pdf: defineAsyncComponent(() => import('@shared/components/renderers/PdfArtifactRenderer.vue')),
  xlsx: defineAsyncComponent(() =>
    import('@shared/components/renderers/XlsxArtifactRenderer.vue'),
  ),
}

const TEXT_FORMATS = new Set(['txt', 'csv', 'json', 'log', 'xml', 'yaml', 'yml', 'tsv', 'code'])
const FOCUSABLE_SELECTOR =
  'a[href], button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])'

const panelRef = ref<HTMLElement | null>(null)
const bodyRef = ref<HTMLElement | null>(null)

const previewFormat = computed(() =>
  resolveArtifactFormat(props.artifact.format, props.artifact.filename),
)
const renderer = computed<Component | null>(() => renderers[previewFormat.value] ?? null)
const isText = computed(() => !renderer.value && TEXT_FORMATS.has(previewFormat.value))

const formatLabel = computed(() => {
  switch (previewFormat.value) {
    case 'md':
    case 'markdown':
      return 'Markdown'
    case 'docx':
      return 'Word'
    case 'xlsx':
      return 'Excel'
    case 'html':
      return 'HTML'
    case 'pdf':
      return 'PDF'
    default:
      return previewFormat.value.toUpperCase() || '文件'
  }
})

const isGenerating = computed(
  () => props.artifact.status === 'pending' || props.artifact.status === 'generating',
)
const isFailed = computed(() => props.artifact.status === 'failed')
const isReady = computed(() => !isGenerating.value && !isFailed.value)
const canDownload = computed(() => !isGenerating.value)
const EDITABLE_FORMATS = new Set([
  'html',
  'md',
  'markdown',
  'txt',
  'svg',
  'json',
  'xml',
  'yaml',
  'yml',
  'csv',
])
const canEdit = computed(
  () => isReady.value && EDITABLE_FORMATS.has(previewFormat.value),
)
const unsupportedLabel = computed(() =>
  formatLabel.value === '文件' ? '该文件' : `${formatLabel.value} 文件`,
)

const statusTitle = computed(() => {
  if (isGenerating.value) return '文件生成中'
  if (isFailed.value) return '文件生成失败'
  return '可预览'
})
const statusDetail = computed(() => {
  if (isGenerating.value) return '生成完成后即可在此预览，无需手动刷新。'
  if (isFailed.value) return props.artifact.error || '请重新生成，或下载原文件查看。'
  return ''
})

const siblingOptions = computed<ArtifactInfo[]>(() => {
  const seen = new Set<string>()
  const result: ArtifactInfo[] = []
  for (const item of [props.artifact, ...(props.siblings ?? [])]) {
    if (seen.has(item.id)) continue
    seen.add(item.id)
    result.push(item)
  }
  return result
})
const hasSiblingSwitch = computed(() => siblingOptions.value.length > 1)

function siblingLabel(item: ArtifactInfo): string {
  switch (item.status) {
    case 'pending':
      return `${item.filename}（待处理）`
    case 'generating':
      return `${item.filename}（生成中）`
    case 'failed':
      return `${item.filename}（生成失败）`
    default:
      return item.filename
  }
}

function selectSibling(id: string) {
  if (!id || id === props.artifact.id) return
  emit('select', id)
}

const ingestStatus = ref<string | null>(props.artifact.ingestion_status ?? null)
const ingestKnown = ref(false)
const ingestBusy = ref(false)

const ingestTag = computed(() => {
  switch (ingestStatus.value) {
    case 'ready':
    case 'succeeded':
      return { label: '已入库', type: 'success' as const }
    case 'pending':
    case 'processing':
    case 'indexing':
      return { label: '入库中', type: 'warning' as const }
    case 'failed':
      return { label: '入库失败', type: 'danger' as const }
    default:
      return null
  }
})

let ingestPoll: number | undefined

function stopIngestPoll() {
  if (ingestPoll !== undefined) {
    window.clearInterval(ingestPoll)
    ingestPoll = undefined
  }
}

function ensureIngestPoll() {
  const active = ['pending', 'processing', 'indexing'].includes(ingestStatus.value || '')
  if (!active) {
    stopIngestPoll()
    return
  }
  if (ingestPoll === undefined) {
    ingestPoll = window.setInterval(() => {
      void loadIngestStatus()
    }, 2500)
  }
}

async function loadIngestStatus() {
  if (!isReady.value) return
  try {
    const result = await artifactKnowledgeApi.status(props.artifact.id)
    ingestStatus.value = result.status
    ingestKnown.value = true
  } catch (error) {
    // No ingestion row yet is a normal state, not an error to surface.
    if (httpStatus(error) === 404) ingestStatus.value = null
    ingestKnown.value = true
  }
  ensureIngestPoll()
}

async function ingestToKnowledge() {
  if (ingestBusy.value || !isReady.value) return
  ingestBusy.value = true
  try {
    const result = await artifactKnowledgeApi.ingest(props.artifact.id)
    ingestStatus.value = result.status || 'pending'
    ingestKnown.value = true
    if (result.status === 'ready') {
      ElMessage.success('已存入个人知识库')
    } else if (result.status === 'failed') {
      ElMessage.error(`入库失败：${result.error || '请查看后端错误信息'}`)
    } else {
      ElMessage.success('已提交入库，后台解析与索引完成后可用')
    }
    ensureIngestPoll()
  } catch (error) {
    ElMessage.error(`入库失败：${describeError(error)}`)
  } finally {
    ingestBusy.value = false
  }
}

watch(
  () => props.artifact.id,
  () => {
    stopIngestPoll()
    ingestStatus.value = props.artifact.ingestion_status ?? null
    ingestKnown.value = false
    void loadIngestStatus()
  },
  { immediate: true },
)

const downloading = ref(false)
const objectUrls = new Set<string>()
const revokeTimers = new Set<number>()

function revokeObjectUrlLater(url: string) {
  const timer = window.setTimeout(() => {
    URL.revokeObjectURL(url)
    objectUrls.delete(url)
    revokeTimers.delete(timer)
  }, 1200)
  revokeTimers.add(timer)
}

function cleanupObjectUrls() {
  for (const timer of revokeTimers) window.clearTimeout(timer)
  revokeTimers.clear()
  for (const url of objectUrls) URL.revokeObjectURL(url)
  objectUrls.clear()
}

async function download() {
  if (downloading.value || !canDownload.value) return
  downloading.value = true
  try {
    const blob = await artifactsApi.download(props.artifact.id)
    const url = URL.createObjectURL(blob)
    objectUrls.add(url)
    const link = document.createElement('a')
    link.href = url
    link.download = props.artifact.filename
    link.rel = 'noopener'
    link.style.display = 'none'
    try {
      document.body.appendChild(link)
      link.click()
    } finally {
      link.remove()
      revokeObjectUrlLater(url)
    }
  } catch (err) {
    ElMessage.error(`下载失败：${describeError(err)}`)
  } finally {
    downloading.value = false
  }
}

const editorOpen = ref(false)
const editorContent = ref('')
const editorLoading = ref(false)
const editorSaving = ref(false)

async function startEditing() {
  if (!canEdit.value) return
  editorOpen.value = true
  editorContent.value = textContent.value
  if (editorContent.value) return
  editorLoading.value = true
  try {
    const blob = await artifactsApi.preview(props.artifact.id)
    editorContent.value = await blob.text()
  } catch (err) {
    ElMessage.error(`读取文件失败：${describeError(err)}`)
    editorOpen.value = false
  } finally {
    editorLoading.value = false
  }
}

async function saveVersion() {
  if (!editorContent.value.trim() || editorSaving.value) return
  editorSaving.value = true
  try {
    const next = await artifactsApi.createVersion(
      props.artifact.id,
      editorContent.value,
    )
    emit('updated', next)
    editorOpen.value = false
    ElMessage.success(`已保存为 v${next.version}`)
  } catch (err) {
    ElMessage.error(`保存失败：${describeError(err)}`)
  } finally {
    editorSaving.value = false
  }
}

const textContent = ref('')
const textLoading = ref(false)
const textError = ref('')
let textToken = 0
let textController: AbortController | null = null

async function loadText() {
  textController?.abort()
  textController = null
  const token = ++textToken
  textContent.value = ''
  textError.value = ''
  if (!isReady.value || !isText.value) {
    textLoading.value = false
    return
  }
  const controller = new AbortController()
  textController = controller
  textLoading.value = true
  try {
    const blob = await artifactsApi.preview(props.artifact.id, controller.signal)
    if (token !== textToken) return
    textContent.value = await blob.text()
  } catch (err) {
    if (token === textToken && !controller.signal.aborted) textError.value = describeError(err)
  } finally {
    if (token === textToken) {
      textLoading.value = false
      if (textController === controller) textController = null
    }
  }
}

/**
 * Scroll positions are kept per artifact id and per descendant scroller, because
 * the shared renderers scroll inside their own root while text previews use ours.
 * A path such as "DIV:0/SECTION:2" survives a renderer swap without storing nodes.
 */
const scrollMemory = new Map<string, Map<string, number>>()
const recordingId = ref<string | null>(null)
let restoreTimers: number[] = []

function scrollPath(element: HTMLElement): string {
  const root = bodyRef.value
  if (!root) return ''
  const parts: string[] = []
  let node: HTMLElement | null = element
  while (node && node !== root) {
    const parent: HTMLElement | null = node.parentElement
    if (!parent) return ''
    parts.unshift(`${node.tagName}:${Array.prototype.indexOf.call(parent.children, node)}`)
    node = parent
  }
  return node === root ? parts.join('/') : ''
}

function elementAtPath(path: string): HTMLElement | null {
  const root = bodyRef.value
  if (!root) return null
  if (!path) return root
  let node: Element = root
  for (const segment of path.split('/')) {
    const split = segment.lastIndexOf(':')
    if (split < 0) return null
    const child = node.children[Number(segment.slice(split + 1))]
    if (!child || child.tagName !== segment.slice(0, split)) return null
    node = child
  }
  return node as HTMLElement
}

function onPanelScroll(event: Event) {
  const id = recordingId.value
  const target = event.target
  if (!id || !(target instanceof HTMLElement) || !bodyRef.value?.contains(target)) return
  const path = scrollPath(target)
  if (!path && target !== bodyRef.value) return
  const positions = scrollMemory.get(id) ?? new Map<string, number>()
  positions.set(path, target.scrollTop)
  scrollMemory.set(id, positions)
}

function captureCurrentScroll(id: string) {
  const root = bodyRef.value
  if (!root) return
  const positions = scrollMemory.get(id) ?? new Map<string, number>()
  for (const element of [root, ...Array.from(root.querySelectorAll<HTMLElement>('*'))]) {
    if (element.scrollTop > 0 || element.scrollHeight > element.clientHeight + 1) {
      positions.set(scrollPath(element), element.scrollTop)
    }
  }
  if (positions.size) scrollMemory.set(id, positions)
}

function clearRestoreTimers() {
  for (const timer of restoreTimers) window.clearTimeout(timer)
  restoreTimers = []
}

let restoreObserver: MutationObserver | null = null

function cancelScrollRestore() {
  clearRestoreTimers()
  restoreObserver?.disconnect()
  restoreObserver = null
}

function restoreScroll(id: string) {
  cancelScrollRestore()
  const positions = scrollMemory.get(id)
  if (!positions) return
  const apply = () => {
    if (!bodyRef.value) return
    for (const [path, top] of positions) {
      const element = elementAtPath(path)
      if (element && Math.abs(element.scrollTop - top) > 1) element.scrollTop = top
    }
  }
  apply()
  // Async renderers (docx/xlsx/pdf) may add their scrollable content later.
  for (const delay of [120, 450, 1200]) {
    restoreTimers.push(window.setTimeout(apply, delay))
  }
  if (bodyRef.value && typeof MutationObserver !== 'undefined') {
    restoreObserver = new MutationObserver(apply)
    restoreObserver.observe(bodyRef.value, { childList: true, subtree: true, characterData: true })
  }
}

const isFullscreen = ref(false)
let previousFocus: HTMLElement | null = null
let previousBodyOverflow = ''

function enterFullscreen() {
  if (isFullscreen.value) return
  previousFocus = document.activeElement instanceof HTMLElement ? document.activeElement : null
  previousBodyOverflow = document.body.style.overflow
  document.body.style.overflow = 'hidden'
  isFullscreen.value = true
  void nextTick(() => panelRef.value?.focus())
}

function exitFullscreen() {
  if (!isFullscreen.value) return
  isFullscreen.value = false
  document.body.style.overflow = previousBodyOverflow
  const target = previousFocus
  previousFocus = null
  void nextTick(() => {
    if (target?.isConnected) target.focus()
  })
}

function releaseFullscreen() {
  if (!isFullscreen.value) return
  isFullscreen.value = false
  document.body.style.overflow = previousBodyOverflow
}

function toggleFullscreen() {
  if (isFullscreen.value) exitFullscreen()
  else enterFullscreen()
}

function requestClose() {
  releaseFullscreen()
  previousFocus = null
  emit('close')
}

function onDocumentKeydown(event: KeyboardEvent) {
  if (!isFullscreen.value || event.defaultPrevented) return
  if (event.key === 'Escape') {
    event.preventDefault()
    exitFullscreen()
    return
  }
  if (event.key !== 'Tab') return
  const root = panelRef.value
  if (!root) return
  const focusables = Array.from(
    root.querySelectorAll<HTMLElement>(FOCUSABLE_SELECTOR),
  ).filter((element) => element.getClientRects().length > 0)
  if (!focusables.length) {
    event.preventDefault()
    root.focus()
    return
  }
  const first = focusables[0]
  const last = focusables[focusables.length - 1]
  const active = document.activeElement
  if (event.shiftKey && (active === first || active === root || !root.contains(active))) {
    event.preventDefault()
    last.focus()
  } else if (!event.shiftKey && (active === last || !root.contains(active))) {
    event.preventDefault()
    first.focus()
  }
}

watch(
  () => [props.artifact.id, props.artifact.version, props.artifact.format, props.artifact.filename, props.artifact.status] as const,
  () => void loadText(),
  { immediate: true },
)

watch(
  () => [props.artifact.id, props.artifact.version] as const,
  (next, previous) => {
    const previousId = previous?.[0]
    if (previousId) captureCurrentScroll(previousId)
    cancelScrollRestore()
    recordingId.value = null
    void nextTick(() => {
      restoreScroll(next[0])
      recordingId.value = next[0]
    })
  },
  { flush: 'pre' },
)

watch(
  () => props.open,
  (open) => {
    if (!open) {
      captureCurrentScroll(props.artifact.id)
      cancelScrollRestore()
      exitFullscreen()
      return
    }
    recordingId.value = props.artifact.id
    void nextTick(() => {
      restoreScroll(props.artifact.id)
      recordingId.value = props.artifact.id
    })
  },
)

onMounted(() => {
  recordingId.value = props.artifact.id
  document.addEventListener('keydown', onDocumentKeydown)
})

onBeforeUnmount(() => {
  textToken += 1
  textController?.abort()
  textController = null
  cancelScrollRestore()
  cleanupObjectUrls()
  document.removeEventListener('keydown', onDocumentKeydown)
  releaseFullscreen()
  previousFocus = null
})
</script>

<template>
  <section
    v-show="open"
    ref="panelRef"
    class="artifact-panel"
    :class="{ 'is-fullscreen': isFullscreen }"
    :role="isFullscreen ? 'dialog' : 'region'"
    :aria-modal="isFullscreen ? 'true' : undefined"
    :aria-label="`产物预览：${artifact.filename}`"
    tabindex="-1"
  >
    <header class="panel-head">
      <div class="panel-title">
        <span class="panel-name" :title="artifact.filename">{{ artifact.filename }}</span>
        <span class="panel-meta">
          {{ formatLabel }} · {{ formatBytes(artifact.size) }}
          <template v-if="artifact.version > 1"> · v{{ artifact.version }}</template>
        </span>
      </div>
      <div class="panel-actions">
        <el-select
          v-if="hasSiblingSwitch"
          class="sibling-select"
          :model-value="artifact.id"
          size="small"
          aria-label="切换同级文件"
          :title="`切换同级文件（共 ${siblingOptions.length} 个）`"
          @change="selectSibling"
        >
          <el-option
            v-for="item in siblingOptions"
            :key="item.id"
            :label="siblingLabel(item)"
            :value="item.id"
            :disabled="item.status !== 'ready'"
          />
        </el-select>
        <el-button
          v-if="canEdit"
          link
          size="small"
          :icon="EditPen"
          title="编辑此文件并保存为新版本"
          aria-label="编辑此文件"
          @click="startEditing"
        />
        <el-tag
          v-if="isReady && ingestTag"
          size="small"
          effect="light"
          round
          class="ingest-tag"
          :type="ingestTag.type"
        >
          {{ ingestTag.label }}
        </el-tag>
        <el-button
          v-if="isReady && ingestKnown && ingestStatus !== 'ready' && ingestStatus !== 'succeeded'"
          link
          size="small"
          :icon="ingestStatus === 'failed' ? RefreshRight : Upload"
          :loading="ingestBusy"
          :title="ingestStatus === 'failed' ? '重新入库' : '存入个人知识库'"
          :aria-label="ingestStatus === 'failed' ? '重新入库' : '存入个人知识库'"
          @click="ingestToKnowledge"
        />
        <el-button
          v-if="isReady && !ingestKnown"
          link
          size="small"
          :icon="Collection"
          :loading="ingestBusy"
          title="存入个人知识库"
          aria-label="存入个人知识库"
          @click="ingestToKnowledge"
        />
        <el-button
          link
          size="small"
          :icon="Download"
          :loading="downloading"
          :disabled="!canDownload"
          :title="canDownload ? '下载文件' : '文件生成完成后可下载'"
          aria-label="下载文件"
          @click="download"
        />
        <el-button
          link
          size="small"
          :icon="isFullscreen ? ScaleToOriginal : FullScreen"
          :title="isFullscreen ? '退出全屏（Esc）' : '全屏预览'"
          :aria-label="isFullscreen ? '退出全屏' : '全屏预览'"
          :aria-pressed="isFullscreen ? 'true' : 'false'"
          @click="toggleFullscreen"
        />
        <el-button
          link
          size="small"
          :icon="Close"
          title="关闭预览"
          aria-label="关闭预览"
          @click="requestClose"
        />
      </div>
    </header>

    <div
      ref="bodyRef"
      class="panel-body"
      @scroll.capture="onPanelScroll"
      @wheel.passive="cancelScrollRestore"
      @touchmove.passive="cancelScrollRestore"
      @pointerdown.passive="cancelScrollRestore"
      @keydown="cancelScrollRestore"
    >
      <div v-if="!isReady" class="panel-state" role="status">
        <el-icon class="state-icon" :class="{ spin: isGenerating }">
          <Loading v-if="isGenerating" />
          <Warning v-else />
        </el-icon>
        <p class="state-title">{{ statusTitle }}</p>
        <p class="state-detail">{{ statusDetail }}</p>
        <el-button
          v-if="canDownload"
          type="primary"
          plain
          size="small"
          :icon="Download"
          @click="download"
        >
          下载文件
        </el-button>
      </div>

      <component
        :is="renderer"
        v-else-if="renderer"
        :key="`${artifact.id}:${artifact.version}`"
        :artifact="artifact"
      />

      <div v-else-if="isText" class="text-preview">
        <div v-if="textLoading" class="panel-state" role="status">
          <el-icon class="state-icon spin"><Loading /></el-icon>
          <p class="state-title">正在加载预览…</p>
        </div>
        <div v-else-if="textError" class="panel-state" role="alert">
          <el-icon class="state-icon error"><Warning /></el-icon>
          <p class="state-title">预览加载失败</p>
          <p class="state-detail">{{ textError }}</p>
          <el-button size="small" :icon="RefreshRight" @click="loadText">重试</el-button>
        </div>
        <div v-else-if="!textContent" class="panel-state">
          <p class="state-title">文件内容为空</p>
          <p class="state-detail">该文件没有可显示的文本内容。</p>
        </div>
        <pre v-else>{{ textContent }}</pre>
      </div>

      <div v-else class="panel-state" role="status">
        <el-icon class="state-icon"><Document /></el-icon>
        <p class="state-title">暂不支持该格式</p>
        <p class="state-detail">
          无法在线预览 {{ unsupportedLabel }}，请下载原文件查看。
        </p>
        <el-button type="primary" plain size="small" :icon="Download" @click="download">
          下载文件
        </el-button>
      </div>
    </div>

    <el-dialog
      v-model="editorOpen"
      :title="`编辑 ${artifact.filename}`"
      width="min(900px, 92vw)"
      destroy-on-close
    >
      <el-input
        v-model="editorContent"
        type="textarea"
        :rows="22"
        spellcheck="false"
        class="artifact-editor"
        placeholder="编辑文件内容…"
      />
      <template #footer>
        <el-button @click="editorOpen = false">取消</el-button>
        <el-button type="primary" :loading="editorSaving" @click="saveVersion">
          保存为新版本
        </el-button>
      </template>
    </el-dialog>
  </section>
</template>

<style scoped>
.artifact-panel {
  position: relative;
  display: flex;
  flex-direction: column;
  width: 100%;
  height: 100%;
  min-width: 0;
  min-height: 0;
  background: var(--bg);
  color: var(--text);
}

.artifact-panel:focus {
  outline: none;
}

.artifact-panel.is-fullscreen {
  position: fixed;
  inset: 0;
  z-index: 1000;
  width: 100%;
  height: 100%;
  background: var(--bg);
}

.artifact-editor :deep(textarea) {
  font-family: var(--app-mono, ui-monospace, SFMono-Regular, Menlo, monospace);
  font-size: 12px;
  line-height: 1.55;
}

.panel-head {
  flex: 0 0 auto;
  display: flex;
  align-items: center;
  gap: 10px;
  min-height: 52px;
  padding: 9px 12px;
  border-bottom: 1px solid var(--border);
  background: var(--bg);
}

.is-fullscreen .panel-head {
  padding: 12px 20px;
}

.panel-title {
  display: flex;
  flex-direction: column;
  gap: 1px;
  flex: 1 1 auto;
  min-width: 0;
}

.panel-name {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: 13.5px;
  font-weight: 600;
  line-height: 1.45;
  color: var(--text);
}

.panel-meta {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: 11.5px;
  line-height: 1.5;
  color: var(--muted);
}

.ingest-tag {
  margin-right: 2px;
}

.panel-actions {
  flex: 0 0 auto;
  display: flex;
  align-items: center;
  gap: 2px;
  min-width: 0;
}

.panel-actions :deep(.el-button) {
  color: var(--muted);
}

.panel-actions :deep(.el-button:hover),
.panel-actions :deep(.el-button:focus-visible) {
  color: var(--accent);
}

.panel-actions :deep(.el-button.is-disabled) {
  color: var(--placeholder);
}

.panel-actions :deep(.el-icon) {
  font-size: 18px;
}

.sibling-select {
  width: 168px;
  flex: 0 1 168px;
  margin-right: 4px;
}

.is-fullscreen .sibling-select {
  width: 220px;
  flex-basis: 220px;
}

.sibling-select :deep(.el-select__wrapper) {
  min-height: 28px;
  padding: 1px 8px;
  border-radius: 7px;
  font-size: 12px;
  background: var(--bg);
  box-shadow: 0 0 0 1px var(--border) inset;
}

.sibling-select :deep(.el-select__wrapper.is-focused) {
  box-shadow: 0 0 0 1px var(--accent) inset;
}

.sibling-select :deep(.el-select__placeholder) {
  color: var(--text);
}

.sibling-select :deep(.el-select__placeholder.is-transparent) {
  color: var(--placeholder);
}

.panel-body {
  flex: 1 1 auto;
  display: flex;
  min-width: 0;
  min-height: 0;
  overflow: hidden;
  background: var(--bg);
}

.panel-body > * {
  flex: 1 1 auto;
  min-width: 0;
  min-height: 0;
}

.text-preview {
  height: 100%;
  overflow: auto;
  background: var(--bg);
}

.text-preview pre {
  margin: 0;
  padding: 16px 18px;
  font-family: var(--font-mono);
  font-size: 12.5px;
  line-height: 1.65;
  color: var(--text);
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  tab-size: 2;
}

.panel-state {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 10px;
  height: 100%;
  padding: 32px 24px;
  overflow: auto;
  text-align: center;
  color: var(--muted);
}

.state-icon {
  font-size: 28px;
  color: var(--muted);
}

.state-icon.error {
  color: var(--danger);
}

.state-title {
  margin: 0;
  font-size: 13.5px;
  font-weight: 600;
  line-height: 1.5;
  color: var(--text);
}

.state-detail {
  max-width: 420px;
  margin: 0;
  font-size: 12px;
  line-height: 1.65;
  color: var(--muted);
  overflow-wrap: anywhere;
}

.spin {
  animation: artifact-spin 0.9s linear infinite;
}

@keyframes artifact-spin {
  to {
    transform: rotate(360deg);
  }
}

@media (prefers-reduced-motion: reduce) {
  .spin {
    animation: none;
  }
}
</style>
