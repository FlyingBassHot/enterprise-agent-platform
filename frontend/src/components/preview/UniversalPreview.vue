<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { ElMessage } from 'element-plus'
import {
  Close,
  CopyDocument,
  Document,
  Download,
  FullScreen,
  Link,
  Loading,
  RefreshRight,
  ScaleToOriginal,
  View,
  Warning,
} from '@element-plus/icons-vue'
import PreviewContainer from './PreviewContainer.vue'
import PreviewToolbar from './PreviewToolbar.vue'
import { resolvePreviewRenderer } from './RendererRegistry'
import { canShowSource, previewKindLabel, resolvePreviewKind } from './format'
import type {
  PreviewAction,
  PreviewFormatKind,
  PreviewMode,
  PreviewSibling,
  PreviewSource,
} from './types'
import { formatBytes } from '../../utils/format'

const props = withDefaults(
  defineProps<{
    source: PreviewSource | null
    siblings?: PreviewSibling[]
    activeId?: string
    fill?: boolean
    showHeader?: boolean
    showClose?: boolean
    extraActions?: PreviewAction[]
    emptyText?: string
  }>(),
  {
    siblings: () => [],
    activeId: '',
    fill: false,
    showHeader: true,
    showClose: true,
    extraActions: () => [],
    emptyText: '暂无可预览的文件',
  },
)

const emit = defineEmits<{
  close: []
  select: [id: string]
  loaded: [blob: Blob]
  error: [message: string]
}>()

const containerRef = ref<InstanceType<typeof PreviewContainer> | null>(null)
const blob = ref<Blob | null>(null)
const loading = ref(false)
const error = ref('')
const mode = ref<PreviewMode>('preview')
const fullscreen = ref(false)
const downloading = ref(false)
const copying = ref(false)

let controller: AbortController | null = null
let requestToken = 0

function messageOf(err: unknown, fallback: string): string {
  if (err && typeof err === 'object') {
    const record = err as {
      response?: { data?: unknown }
      message?: unknown
    }
    const detail = record.response?.data
    if (typeof detail === 'string' && detail.trim()) return detail.trim()
    if (detail && typeof detail === 'object' && 'detail' in detail) {
      const value = (detail as { detail?: unknown }).detail
      if (typeof value === 'string' && value.trim()) return value.trim()
    }
    if (typeof record.message === 'string' && record.message.trim()) return record.message.trim()
  }
  return fallback
}

const sourceStatus = computed(() => props.source?.status || 'ready')
const isGenerating = computed(
  () => sourceStatus.value === 'pending' || sourceStatus.value === 'generating',
)
const isFailed = computed(() => sourceStatus.value === 'failed')
const isReady = computed(() => !!props.source && !isGenerating.value && !isFailed.value)

const rawFormat = computed(() => props.source?.format ?? null)
const kind = computed(() =>
  resolvePreviewKind(rawFormat.value, props.source?.name, props.source?.mimeType),
)
const formatLabel = computed(() => previewKindLabel(kind.value, rawFormat.value))
const canSource = computed(() => canShowSource(kind.value))
const canDownload = computed(() => !!props.source && !isGenerating.value)

const metaText = computed(() => {
  const parts: string[] = []
  if (props.source) parts.push(formatLabel.value)
  if (props.source?.size !== null && props.source?.size !== undefined) {
    parts.push(formatBytes(props.source.size))
  }
  const version = props.source?.version
  if (version !== null && version !== undefined && String(version) !== '' && String(version) !== '1') {
    parts.push(`v${version}`)
  }
  return parts.join(' · ')
})

const siblingOptions = computed<PreviewSibling[]>(() => {
  const result: PreviewSibling[] = []
  const seen: Record<string, true> = {}
  for (const item of props.siblings ?? []) {
    if (!item.id || seen[item.id]) continue
    seen[item.id] = true
    result.push(item)
  }
  if (props.source && !seen[props.source.id]) {
    result.unshift({ id: props.source.id, label: props.source.name })
  }
  return result
})

const resolvedActiveId = computed(() => props.activeId || props.source?.id || '')

const activeRenderer = computed(() => {
  if (mode.value === 'source') return resolvePreviewRenderer('code')
  return resolvePreviewRenderer(kind.value)
})

const renderFormat = computed<PreviewFormatKind>(() =>
  mode.value === 'source' ? 'code' : kind.value,
)

const renderKey = computed(
  () => `${props.source?.id ?? ''}:${props.source?.version ?? ''}:${mode.value}`,
)

const statusTitle = computed(() => {
  if (isGenerating.value) return '文件生成中'
  if (isFailed.value) return '文件生成失败'
  return ''
})

const statusDetail = computed(() => {
  if (isGenerating.value) return '生成完成后即可在此预览，无需手动刷新。'
  if (isFailed.value) return props.source?.error || '请重新生成，或下载原文件查看。'
  return ''
})

function releaseBlob() {
  controller?.abort()
  controller = null
  blob.value = null
  error.value = ''
  loading.value = false
}

async function runLoad(resetMode: boolean) {
  const token = ++requestToken
  controller?.abort()
  controller = null
  blob.value = null
  error.value = ''
  loading.value = false
  if (resetMode) mode.value = 'preview'
  const source = props.source
  if (!source) return
  if (source.status === 'pending' || source.status === 'generating' || source.status === 'failed') {
    return
  }
  const ctrl = new AbortController()
  controller = ctrl
  loading.value = true
  try {
    const data = await source.load(ctrl.signal)
    if (token !== requestToken || ctrl.signal.aborted) return
    if (!(data instanceof Blob)) throw new Error('预览数据无效')
    blob.value = data
    emit('loaded', data)
  } catch (err) {
    if (token !== requestToken || ctrl.signal.aborted) return
    const message = messageOf(err, '预览加载失败')
    error.value = message
    emit('error', message)
  } finally {
    if (token === requestToken) loading.value = false
  }
}

watch(
  () =>
    props.source
      ? `${props.source.id}|${props.source.version ?? ''}|${props.source.status ?? 'ready'}`
      : '',
  () => void runLoad(true),
  { immediate: true },
)

function triggerDownload(data: Blob, filename: string) {
  const url = URL.createObjectURL(data)
  const anchor = document.createElement('a')
  anchor.href = url
  anchor.download = filename || 'download'
  anchor.rel = 'noopener'
  anchor.style.display = 'none'
  document.body.appendChild(anchor)
  try {
    anchor.click()
  } finally {
    anchor.remove()
    window.setTimeout(() => URL.revokeObjectURL(url), 4000)
  }
}

async function downloadSource(forBrowserOpen = false) {
  const source = props.source
  if (!source || downloading.value || !canDownload.value) return
  downloading.value = true
  try {
    let result: Blob | void
    if (source.download) result = await source.download()
    else result = blob.value ?? (await source.load())
    if (result instanceof Blob) triggerDownload(result, source.name)
    if (forBrowserOpen) {
      ElMessage.info('当前未配置独立 HTML 预览站点，已下载原始文件，请在本地浏览器中打开。')
    }
  } catch (err) {
    ElMessage.error(`下载失败：${messageOf(err, '请稍后重试')}`)
  } finally {
    downloading.value = false
  }
}

async function copyText(text: string) {
  if (navigator.clipboard?.writeText) {
    try {
      await navigator.clipboard.writeText(text)
      return
    } catch {
      // Clipboard API can reject without focus/permission; fall back below.
    }
  }
  const area = document.createElement('textarea')
  area.value = text
  area.setAttribute('readonly', '')
  area.style.position = 'fixed'
  area.style.opacity = '0'
  document.body.appendChild(area)
  try {
    area.select()
    if (!document.execCommand('copy')) throw new Error('浏览器不支持复制')
  } finally {
    area.remove()
  }
}

async function copySource() {
  const source = props.source
  if (!source || copying.value) return
  copying.value = true
  try {
    const data = blob.value ?? (await source.load())
    await copyText(await data.text())
    ElMessage.success('已复制源码')
  } catch (err) {
    ElMessage.error(`复制失败：${messageOf(err, '请稍后重试')}`)
  } finally {
    copying.value = false
  }
}

function toggleMode() {
  if (!canSource.value) return
  mode.value = mode.value === 'preview' ? 'source' : 'preview'
}

function toggleFullscreen() {
  fullscreen.value = !fullscreen.value
}

function requestClose() {
  if (fullscreen.value) fullscreen.value = false
  emit('close')
}

function selectSibling(id: string) {
  if (!id || id === resolvedActiveId.value) return
  emit('select', id)
}

function onKeydown(event: KeyboardEvent) {
  if (event.key !== 'Escape' || !fullscreen.value) return
  event.preventDefault()
  fullscreen.value = false
}

watch(fullscreen, (value) => {
  if (value) void nextTick(() => containerRef.value?.focus())
})

const toolbarActions = computed<PreviewAction[]>(() => {
  const actions: PreviewAction[] = []
  const source = props.source
  if (source && isReady.value && canSource.value) {
    actions.push({
      key: 'toggle-source',
      label: mode.value === 'source' ? '渲染预览' : '查看源码',
      title: mode.value === 'source' ? '渲染预览' : '查看源码',
      icon: mode.value === 'source' ? Document : View,
      active: mode.value === 'source',
      handler: toggleMode,
    })
  }
  if (source && isReady.value && canSource.value && mode.value === 'source') {
    actions.push({
      key: 'copy-source',
      label: '复制源码',
      title: '复制源代码',
      icon: CopyDocument,
      disabled: copying.value,
      handler: copySource,
    })
  }
  if (source && isReady.value && kind.value === 'html') {
    actions.push({
      key: 'browser-open',
      label: '浏览器打开',
      title: '浏览器打开（下载原始 HTML 并在本地浏览器打开）',
      icon: Link,
      handler: () => downloadSource(true),
    })
  }
  if (source && canDownload.value) {
    actions.push({
      key: 'download',
      label: '下载原文件',
      title: '下载原文件',
      icon: Download,
      disabled: downloading.value,
      handler: () => downloadSource(false),
    })
  }
  for (const action of props.extraActions ?? []) actions.push(action)
  if (source) {
    actions.push({
      key: 'fullscreen',
      label: fullscreen.value ? '退出全屏' : '全屏展示',
      title: fullscreen.value ? '退出全屏（Esc）' : '全屏预览',
      icon: fullscreen.value ? ScaleToOriginal : FullScreen,
      active: fullscreen.value,
      handler: toggleFullscreen,
    })
  }
  if (props.showClose) {
    actions.push({
      key: 'close',
      label: '关闭预览',
      title: '关闭预览',
      icon: Close,
      handler: requestClose,
    })
  }
  return actions
})

onMounted(() => window.addEventListener('keydown', onKeydown))

onBeforeUnmount(() => {
  window.removeEventListener('keydown', onKeydown)
  requestToken += 1
  releaseBlob()
})

defineExpose({
  reload: () => runLoad(false),
  getBlob: () => blob.value,
})
</script>

<template>
  <PreviewContainer
    ref="containerRef"
    :fullscreen="fullscreen"
    :fill="fill"
    :aria-label="source ? `文件预览：${source.name}` : '文件预览'"
  >
    <template v-if="showHeader" #header>
      <div class="pv-title">
        <span class="pv-name" :title="source?.name || ''">{{ source?.name || '文件预览' }}</span>
        <span v-if="source && metaText" class="pv-meta">{{ metaText }}</span>
      </div>
      <slot name="header-extra" />
    </template>
    <template v-if="$slots['header-actions']" #header-actions>
      <slot name="header-actions" />
    </template>
    <template #toolbar>
      <PreviewToolbar
        :actions="toolbarActions"
        :siblings="siblingOptions"
        :active-id="resolvedActiveId"
        @select="selectSibling"
      />
    </template>

    <div v-if="!source" class="pv-state" role="status">
      <el-icon class="pv-state-icon"><Document /></el-icon>
      <p class="pv-state-title">{{ emptyText }}</p>
    </div>

    <div v-else-if="isGenerating" class="pv-state" role="status">
      <el-icon class="pv-state-icon spin"><Loading /></el-icon>
      <p class="pv-state-title">{{ statusTitle }}</p>
      <p class="pv-state-detail">{{ statusDetail }}</p>
    </div>

    <div v-else-if="isFailed" class="pv-state" role="alert">
      <el-icon class="pv-state-icon error"><Warning /></el-icon>
      <p class="pv-state-title">{{ statusTitle }}</p>
      <p class="pv-state-detail">{{ statusDetail }}</p>
      <el-button
        v-if="canDownload"
        type="primary"
        plain
        size="small"
        :icon="Download"
        :loading="downloading"
        @click="downloadSource(false)"
      >
        下载文件
      </el-button>
    </div>

    <div v-else-if="loading" class="pv-state" role="status">
      <el-icon class="pv-state-icon spin"><Loading /></el-icon>
      <p class="pv-state-title">正在加载预览…</p>
    </div>

    <div v-else-if="error" class="pv-state" role="alert">
      <el-icon class="pv-state-icon error"><Warning /></el-icon>
      <p class="pv-state-title">预览加载失败</p>
      <p class="pv-state-detail">{{ error }}</p>
      <el-button size="small" :icon="RefreshRight" @click="runLoad(false)">重试</el-button>
    </div>

    <div v-else-if="blob && activeRenderer" class="pv-stage">
      <component
        :is="activeRenderer"
        :key="renderKey"
        :blob="blob"
        :filename="source.name"
        :format="renderFormat"
        :raw-format="rawFormat"
      />
    </div>

    <div v-else class="pv-state" role="status">
      <el-icon class="pv-state-icon"><Document /></el-icon>
      <p class="pv-state-title">暂无可显示的内容</p>
    </div>
  </PreviewContainer>
</template>

<style scoped>
.preview-container {
  --pv-border: var(--app-border, var(--border, #e1e9f1));
  --pv-muted: var(--app-muted, var(--muted, #63788d));
  --pv-text: var(--app-text, var(--text, #18222e));
}

.pv-title {
  display: flex;
  flex-direction: column;
  gap: 2px;
  min-width: 0;
}

.pv-name {
  color: var(--pv-text);
  font-size: 13.5px;
  font-weight: 650;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.pv-meta {
  color: var(--pv-muted);
  font-size: 11px;
}

.pv-stage {
  display: flex;
  flex: 1 1 auto;
  flex-direction: column;
  min-height: 0;
}

.pv-stage > :deep(*) {
  flex: 1 1 auto;
  min-height: 0;
}

.pv-state {
  display: flex;
  flex: 1 1 auto;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 10px;
  min-height: 180px;
  padding: 28px 20px;
  color: var(--pv-muted);
  text-align: center;
}

.pv-state-icon {
  font-size: 28px;
  color: var(--pv-muted);
}

.pv-state-icon.error {
  color: var(--el-color-danger, #c45656);
}

.pv-state-title {
  margin: 0;
  color: var(--pv-text);
  font-size: 13px;
  font-weight: 600;
}

.pv-state-detail {
  margin: 0;
  max-width: 520px;
  font-size: 12px;
  line-height: 1.6;
  word-break: break-word;
}

.spin {
  animation: pv-spin 1s linear infinite;
}

@keyframes pv-spin {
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
