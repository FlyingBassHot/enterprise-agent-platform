<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import {
  ArrowUp,
  Document,
  Download,
  Files,
  Folder,
  FolderOpened,
  Refresh,
  Upload,
} from '@element-plus/icons-vue'
import FileTree from '@own/components/FileTree.vue'
import { describeError } from '@own/api/client'
import { filesApi } from '@own/api/user'
import type { UserFileEntry } from '@own/types'
import { formatBytes } from '@shared/utils/format'

const props = withDefaults(
  defineProps<{
    path?: string
    ownerId?: string
    refreshKey?: number
    readOnly?: boolean
  }>(),
  { path: '', refreshKey: 0, readOnly: false },
)

const emit = defineEmits<{
  'update:path': [path: string]
  open: [entry: UserFileEntry]
  upload: [files: File[]]
  download: [entry: UserFileEntry]
  'open-manager': []
}>()

const entries = ref<UserFileEntry[]>([])
const loading = ref(false)
const error = ref('')
const fileInput = ref<HTMLInputElement | null>(null)
const treeKey = ref(props.refreshKey)
let token = 0

const currentPath = computed(() => props.path || '')
const rootLabel = computed(() => (props.ownerId ? '共享目录' : '个人空间'))
const canGoUp = computed(() => currentPath.value.length > 0)
const segments = computed(() => currentPath.value.split('/').filter(Boolean))

const sortedEntries = computed(() => {
  const rank = (entry: UserFileEntry) => (entry.type === 'directory' ? 0 : 1)
  return [...entries.value].sort(
    (a, b) => rank(a) - rank(b) || a.name.localeCompare(b.name, 'zh-CN'),
  )
})

function joinPath(base: string, name: string): string {
  return base ? `${base}/${name}` : name
}

function entryPath(entry: UserFileEntry): string {
  return entry.path || joinPath(currentPath.value, entry.name)
}

function parentPath(path: string): string {
  const index = path.lastIndexOf('/')
  return index > 0 ? path.slice(0, index) : ''
}

function crumbPath(index: number): string {
  return segments.value.slice(0, index + 1).join('/')
}

async function load() {
  const current = ++token
  loading.value = true
  error.value = ''
  try {
    const list = await filesApi.list({
      path: currentPath.value || undefined,
      ownerId: props.ownerId || undefined,
    })
    if (current !== token) return
    entries.value = list
  } catch (err) {
    if (current !== token) return
    entries.value = []
    error.value = describeError(err)
  } finally {
    if (current === token) loading.value = false
  }
}

function goTo(path: string) {
  if (path === currentPath.value) return
  emit('update:path', path)
}

function activate(entry: UserFileEntry) {
  if (entry.type === 'directory') {
    goTo(entryPath(entry))
    return
  }
  emit('open', entry)
}

function goUp() {
  if (!canGoUp.value) return
  goTo(parentPath(currentPath.value))
}

function pickFiles() {
  if (props.readOnly) return
  fileInput.value?.click()
}

function onFilesPicked(event: Event) {
  const input = event.target as HTMLInputElement
  const files = Array.from(input.files || [])
  input.value = ''
  if (!files.length || props.readOnly) return
  emit('upload', files)
}

function reload() {
  treeKey.value += 1
  void load()
}

watch(
  () => props.refreshKey,
  (value) => {
    treeKey.value = value
  },
)

watch(
  () => [props.path, props.ownerId, props.refreshKey] as const,
  () => void load(),
  { immediate: true },
)
</script>

<template>
  <div class="file-browser">
    <header class="fb-head">
      <div class="fb-title">
        <el-icon><FolderOpened /></el-icon>
        <span class="fb-title-text">{{ rootLabel }}</span>
        <span v-if="readOnly" class="fb-badge">只读</span>
      </div>
      <div class="fb-actions">
        <el-button
          link
          size="small"
          :icon="ArrowUp"
          :disabled="!canGoUp"
          title="上一级"
          @click="goUp"
        />
        <el-button link size="small" :icon="Refresh" :loading="loading" title="刷新" @click="reload" />
        <el-button
          v-if="!readOnly"
          link
          size="small"
          :icon="Upload"
          title="上传到当前目录"
          @click="pickFiles"
        />
        <el-button link size="small" :icon="Files" title="打开文件管理" @click="emit('open-manager')" />
      </div>
    </header>

    <nav class="fb-crumbs" aria-label="目录路径">
      <button
        type="button"
        class="fb-crumb"
        :class="{ current: !segments.length }"
        @click="goTo('')"
      >
        {{ rootLabel }}
      </button>
      <template v-for="(segment, index) in segments" :key="`${segment}-${index}`">
        <span class="fb-sep">/</span>
        <button
          type="button"
          class="fb-crumb"
          :class="{ current: index === segments.length - 1 }"
          :title="crumbPath(index)"
          @click="goTo(crumbPath(index))"
        >
          {{ segment }}
        </button>
      </template>
    </nav>

    <div class="fb-body">
      <FileTree
        class="fb-tree"
        :active-path="currentPath"
        :owner-id="ownerId"
        :refresh-key="treeKey"
        @select="goTo"
      />

      <div v-loading="loading" class="fb-list">
        <div v-if="error" class="fb-state fb-error">
          <span>{{ error }}</span>
          <el-button link type="primary" size="small" @click="load">重试</el-button>
        </div>

        <div v-else-if="!loading && !sortedEntries.length" class="fb-state fb-empty">
          <el-icon class="fb-empty-icon"><Folder /></el-icon>
          <p>当前目录为空</p>
          <span v-if="!readOnly" class="fb-empty-hint">可上传文件或新建子目录</span>
        </div>

        <template v-else>
          <div
            v-for="entry in sortedEntries"
            :key="entry.path || entry.name"
            class="fb-row"
            :class="{ dir: entry.type === 'directory' }"
          >
            <button
              type="button"
              class="fb-entry"
              :title="entryPath(entry)"
              @click="activate(entry)"
            >
              <el-icon class="fb-entry-icon">
                <FolderOpened v-if="entry.type === 'directory'" />
                <Document v-else />
              </el-icon>
              <span class="fb-name">{{ entry.name }}</span>
            </button>
            <template v-if="entry.type === 'file'">
              <span class="fb-size">{{ formatBytes(entry.size) }}</span>
              <el-button
                link
                size="small"
                :icon="Download"
                title="下载"
                @click.stop="emit('download', entry)"
              />
            </template>
            <span v-else class="fb-dir-tag">目录</span>
          </div>
        </template>
      </div>
    </div>

    <input ref="fileInput" type="file" multiple class="fb-file-input" @change="onFilesPicked" />
  </div>
</template>

<style scoped>
.file-browser {
  display: flex;
  flex-direction: column;
  min-width: 0;
  min-height: 0;
  height: 100%;
  background: var(--bg);
  color: var(--text);
  container-type: inline-size;
}

.fb-head {
  flex: 0 0 auto;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 10px 12px;
  border-bottom: 1px solid var(--border);
  background: var(--bg);
}

.fb-title {
  display: flex;
  align-items: center;
  gap: 6px;
  min-width: 0;
}

.fb-title .el-icon {
  color: var(--accent);
  font-size: 17px;
  flex: 0 0 auto;
}

.fb-title-text {
  font-size: 13px;
  font-weight: 650;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.fb-badge {
  flex: 0 0 auto;
  padding: 1px 7px;
  border: 1px solid var(--border);
  border-radius: 999px;
  background: var(--surface);
  color: var(--muted);
  font-size: 10.5px;
  line-height: 1.6;
}

.fb-actions {
  flex: 0 0 auto;
  display: flex;
  align-items: center;
  gap: 2px;
}

.fb-crumbs {
  flex: 0 0 auto;
  display: flex;
  align-items: center;
  gap: 4px;
  min-width: 0;
  padding: 7px 12px;
  border-bottom: 1px solid var(--border);
  background: var(--sidebar);
  overflow-x: auto;
  white-space: nowrap;
  scrollbar-width: thin;
}

.fb-crumb {
  border: 0;
  background: transparent;
  padding: 0;
  font: inherit;
  font-size: 11.5px;
  color: var(--muted);
  cursor: pointer;
  border-radius: 4px;
}

.fb-crumb:hover {
  color: var(--accent);
}

.fb-crumb.current {
  color: var(--text);
  font-weight: 600;
}

.fb-sep {
  color: var(--placeholder);
  font-size: 11px;
}

.fb-body {
  flex: 1 1 auto;
  display: grid;
  grid-template-columns: 152px minmax(0, 1fr);
  min-height: 0;
}

.fb-tree {
  min-height: 0;
}

.fb-list {
  min-width: 0;
  min-height: 0;
  overflow-y: auto;
  padding: 6px;
  display: flex;
  flex-direction: column;
  gap: 1px;
}

.fb-row {
  display: flex;
  align-items: center;
  gap: 6px;
  border-radius: var(--radius-sm);
  padding: 5px 6px;
  min-width: 0;
}

.fb-row:hover {
  background: var(--hover);
}

.fb-entry {
  flex: 1 1 auto;
  display: flex;
  align-items: center;
  gap: 7px;
  min-width: 0;
  border: 0;
  background: transparent;
  padding: 0;
  font: inherit;
  color: inherit;
  text-align: left;
  cursor: pointer;
}

.fb-entry-icon {
  flex: 0 0 auto;
  font-size: 16px;
  color: var(--muted);
}

.fb-row.dir .fb-entry-icon {
  color: var(--warning);
}

.fb-name {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: 12.5px;
}

.fb-entry:hover .fb-name {
  color: var(--accent);
}

.fb-size {
  flex: 0 0 auto;
  color: var(--muted);
  font-size: 10.5px;
  font-variant-numeric: tabular-nums;
}

.fb-dir-tag {
  flex: 0 0 auto;
  color: var(--placeholder);
  font-size: 10px;
}

.fb-state {
  margin: auto;
  padding: 24px 12px;
  text-align: center;
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 6px;
}

.fb-error {
  color: var(--danger);
  font-size: 12px;
  line-height: 1.6;
}

.fb-empty {
  color: var(--muted);
  font-size: 12px;
}

.fb-empty p {
  margin: 0;
}

.fb-empty-icon {
  font-size: 26px;
  color: var(--placeholder);
}

.fb-empty-hint {
  color: var(--placeholder);
  font-size: 11px;
}

.fb-file-input {
  display: none;
}

@container (max-width: 360px) {
  .fb-size,
  .fb-dir-tag {
    display: none;
  }
}

@container (max-width: 560px) {
  .fb-body {
    grid-template-columns: 1fr;
    grid-template-rows: auto minmax(0, 1fr);
  }

  .fb-body > .fb-tree {
    max-height: 160px;
    border-right: 0;
    border-bottom: 1px solid var(--border);
  }
}
</style>
