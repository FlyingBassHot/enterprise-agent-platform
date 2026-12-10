<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import {
  ArrowUp,
  Close,
  Document,
  Download,
  Folder,
  Refresh,
} from '@element-plus/icons-vue'
import { fileRootsApi } from '@/api/platform'
import type { FileRootEntry, FileRootInfo } from '@/types/api'
import { formatBytes, formatDate } from '@/utils/format'

const props = defineProps<{
  modelValue: boolean
  root: FileRootInfo | null
}>()

const emit = defineEmits<{
  'update:modelValue': [value: boolean]
}>()

const visible = computed({
  get: () => props.modelValue,
  set: (value: boolean) => emit('update:modelValue', value),
})

type PreviewKind = 'text' | 'image' | 'pdf' | 'binary'

const TEXT_EXTENSIONS = new Set([
  'txt',
  'md',
  'json',
  'yaml',
  'yml',
  'csv',
  'ts',
  'js',
  'vue',
  'py',
  'html',
  'css',
  'xml',
  'log',
  'ini',
  'conf',
  'sql',
  'sh',
  'tsv',
])

const IMAGE_EXTENSIONS = new Set(['png', 'jpg', 'jpeg', 'gif', 'webp', 'svg', 'bmp'])
const TEXT_PREVIEW_LIMIT = 1024 * 1024

const path = ref('')
const entries = ref<FileRootEntry[]>([])
const loading = ref(false)
const error = ref('')

const selected = ref<FileRootEntry | null>(null)
const previewLoading = ref(false)
const previewError = ref('')
const previewKind = ref<PreviewKind>('binary')
const previewText = ref('')
const previewUrl = ref('')
const previewBlob = ref<Blob | null>(null)

let requestToken = 0
let previewToken = 0

const segments = computed(() => {
  let accumulated = ''
  return path.value
    .split('/')
    .filter(Boolean)
    .map((name) => {
      accumulated = accumulated ? `${accumulated}/${name}` : name
      return { name, path: accumulated }
    })
})

function describeError(value: unknown): string {
  if (typeof value === 'object' && value !== null && 'response' in value) {
    const response = (
      value as { response?: { data?: { message?: string; detail?: string } } }
    ).response
    const message = response?.data?.message || response?.data?.detail
    if (typeof message === 'string' && message) return message
  }
  return value instanceof Error && /[\u4e00-\u9fff]/.test(value.message) ? value.message : '请求失败'
}

function fileExtension(name: string): string {
  const index = name.lastIndexOf('.')
  return index > 0 ? name.slice(index + 1).toLowerCase() : ''
}

function extensionKind(name: string): PreviewKind {
  const extension = fileExtension(name)
  if (TEXT_EXTENSIONS.has(extension)) return 'text'
  if (IMAGE_EXTENSIONS.has(extension)) return 'image'
  if (extension === 'pdf') return 'pdf'
  return 'binary'
}

function revokePreviewUrl() {
  if (previewUrl.value) {
    URL.revokeObjectURL(previewUrl.value)
    previewUrl.value = ''
  }
}

function resetPreview() {
  previewToken += 1
  revokePreviewUrl()
  selected.value = null
  previewLoading.value = false
  previewError.value = ''
  previewKind.value = 'binary'
  previewText.value = ''
  previewBlob.value = null
}

async function load(target = '') {
  const root = props.root
  if (!root) return
  const token = ++requestToken
  loading.value = true
  error.value = ''
  try {
    const data = await fileRootsApi.entries(root.id, target)
    if (token !== requestToken) return
    entries.value = data
    path.value = target
    resetPreview()
  } catch (err) {
    if (token === requestToken) {
      entries.value = []
      error.value = describeError(err)
    }
  } finally {
    if (token === requestToken) loading.value = false
  }
}

function openEntry(entry: FileRootEntry) {
  if (entry.type === 'directory') {
    void load(entry.path)
    return
  }
  void preview(entry)
}

function goUp() {
  if (!path.value) return
  const parts = path.value.split('/').filter(Boolean)
  parts.pop()
  void load(parts.join('/'))
}

async function preview(entry: FileRootEntry) {
  const root = props.root
  if (!root) return
  const token = ++previewToken
  revokePreviewUrl()
  selected.value = entry
  previewLoading.value = true
  previewError.value = ''
  previewText.value = ''
  previewBlob.value = null
  previewKind.value = extensionKind(entry.name)

  try {
    const blob = await fileRootsApi.downloadFile(root.id, entry.path)
    if (token !== previewToken) return
    previewBlob.value = blob
    if (previewKind.value === 'text') {
      if (blob.size > TEXT_PREVIEW_LIMIT) {
        previewKind.value = 'binary'
      } else {
        previewText.value = await blob.text()
      }
    } else if (previewKind.value === 'image' || previewKind.value === 'pdf') {
      previewUrl.value = URL.createObjectURL(blob)
    }
  } catch (err) {
    if (token === previewToken) previewError.value = describeError(err)
  } finally {
    if (token === previewToken) previewLoading.value = false
  }
}

function closePreview() {
  resetPreview()
}

function download() {
  const file = selected.value
  const blob = previewBlob.value
  if (!file || !blob) return
  const url = URL.createObjectURL(blob)
  const anchor = document.createElement('a')
  anchor.href = url
  anchor.download = file.name
  document.body.appendChild(anchor)
  anchor.click()
  anchor.remove()
  URL.revokeObjectURL(url)
}

watch(
  () => [props.modelValue, props.root?.id] as const,
  ([open, rootId], previous) => {
    const previousRootId = previous?.[1]
    if (!open) {
      resetPreview()
      return
    }
    if (rootId && (rootId !== previousRootId || !previous?.[0])) {
      path.value = ''
      entries.value = []
      void load('')
    }
  },
  { immediate: true },
)

onBeforeUnmount(() => {
  requestToken += 1
  resetPreview()
})
</script>

<template>
  <el-drawer
    v-model="visible"
    :title="root ? `浏览工作区 · ${root.name}` : '浏览工作区'"
    size="680px"
    destroy-on-close
  >
    <div v-if="root" class="root-browser">
      <div class="browser-toolbar">
        <el-button size="small" :icon="ArrowUp" :disabled="!path" @click="goUp">
          上一级
        </el-button>
        <nav class="crumbs" :title="path || root.name">
          <button type="button" class="crumb" @click="load('')">{{ root.name }}</button>
          <template v-for="segment in segments" :key="segment.path">
            <span class="crumb-sep">/</span>
            <button type="button" class="crumb" @click="load(segment.path)">
              {{ segment.name }}
            </button>
          </template>
        </nav>
        <el-button
          size="small"
          :icon="Refresh"
          :loading="loading"
          circle
          @click="load(path)"
        />
      </div>

      <el-alert
        v-if="error"
        type="error"
        :closable="false"
        show-icon
        :title="error"
      >
        <el-button link type="primary" @click="load(path)">重试</el-button>
      </el-alert>

      <div v-loading="loading" class="entry-list">
        <button
          v-for="entry in entries"
          :key="entry.path"
          type="button"
          class="entry-row"
          @click="openEntry(entry)"
        >
          <el-icon class="entry-icon" :class="entry.type">
            <Folder v-if="entry.type === 'directory'" />
            <Document v-else />
          </el-icon>
          <span class="entry-name">{{ entry.name }}</span>
          <span class="entry-size">
            {{ entry.type === 'file' ? formatBytes(entry.size) : '' }}
          </span>
          <span class="entry-time">{{ formatDate(entry.modified_at) }}</span>
        </button>
        <div v-if="!loading && !entries.length && !error" class="empty-hint">
          目录为空
        </div>
      </div>

      <section v-if="selected" class="preview">
        <div class="preview-head">
          <div class="preview-title" :title="selected.name">{{ selected.name }}</div>
          <div class="preview-actions">
            <el-button size="small" :icon="Download" :disabled="!previewBlob" @click="download">
              下载
            </el-button>
            <el-button size="small" :icon="Close" circle @click="closePreview" />
          </div>
        </div>
        <div v-loading="previewLoading" class="preview-body">
          <el-alert
            v-if="previewError"
            type="error"
            :closable="false"
            show-icon
            :title="previewError"
          />
          <pre v-else-if="previewKind === 'text'" class="preview-text">{{ previewText }}</pre>
          <img
            v-else-if="previewKind === 'image' && previewUrl"
            class="preview-image"
            :src="previewUrl"
            :alt="selected.name"
          />
          <iframe
            v-else-if="previewKind === 'pdf' && previewUrl"
            class="preview-frame"
            :src="previewUrl"
            :title="selected.name"
          />
          <div v-else-if="!previewLoading" class="empty-hint">
            该文件类型不支持在线预览，请下载后查看。
          </div>
        </div>
      </section>
    </div>
  </el-drawer>
</template>

<style scoped>
.root-browser {
  display: flex;
  flex-direction: column;
  gap: 12px;
  height: 100%;
  min-height: 0;
}

.browser-toolbar {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
  flex: none;
}

.crumbs {
  display: flex;
  flex: 1 1 auto;
  align-items: center;
  min-width: 0;
  overflow-x: auto;
  padding: 4px 8px;
  border-radius: 7px;
  background: var(--app-bg);
  white-space: nowrap;
}

.crumb {
  padding: 0;
  border: 0;
  background: transparent;
  color: var(--el-color-primary);
  font: inherit;
  font-size: 12px;
  line-height: 18px;
  cursor: pointer;
}

.crumb:hover {
  text-decoration: underline;
}

.crumb-sep {
  margin: 0 4px;
  color: var(--app-muted);
  font-size: 11px;
}

.entry-list {
  flex: 1 1 auto;
  min-height: 180px;
  overflow-y: auto;
  border: 1px solid var(--app-border);
  border-radius: 10px;
  padding: 6px;
}

.entry-row {
  display: flex;
  align-items: center;
  gap: 9px;
  width: 100%;
  padding: 8px 9px;
  border: 0;
  border-radius: 7px;
  background: transparent;
  color: var(--app-text);
  font: inherit;
  font-size: 13px;
  text-align: left;
  cursor: pointer;
}

.entry-row:hover {
  background: var(--app-bg);
}

.entry-icon {
  flex: none;
  color: var(--app-muted);
}

.entry-icon.directory {
  color: var(--el-color-primary);
}

.entry-name {
  flex: 1 1 auto;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.entry-size,
.entry-time {
  flex: none;
  color: var(--app-muted);
  font-size: 11px;
}

.entry-time {
  width: 148px;
  text-align: right;
}

.empty-hint {
  padding: 24px 12px;
  color: var(--app-muted);
  font-size: 12px;
  text-align: center;
}

.preview {
  flex: none;
  display: flex;
  flex-direction: column;
  max-height: 46vh;
  border: 1px solid var(--app-border);
  border-radius: 10px;
  overflow: hidden;
}

.preview-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  padding: 8px 10px;
  border-bottom: 1px solid var(--app-border);
  background: var(--app-surface);
}

.preview-title {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: 12.5px;
  font-weight: 600;
}

.preview-actions {
  display: flex;
  flex: none;
  align-items: center;
  gap: 6px;
}

.preview-body {
  flex: 1 1 auto;
  min-height: 120px;
  overflow: auto;
  background: var(--app-bg);
}

.preview-text {
  margin: 0;
  padding: 12px;
  font-size: 12px;
  line-height: 1.6;
  white-space: pre-wrap;
  word-break: break-word;
}

.preview-image {
  display: block;
  max-width: 100%;
  max-height: 40vh;
  margin: 12px auto;
}

.preview-frame {
  width: 100%;
  height: 40vh;
  border: 0;
}
</style>
