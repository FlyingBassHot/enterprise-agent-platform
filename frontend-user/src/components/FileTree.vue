<script setup lang="ts">
import { computed, reactive, ref, watch } from 'vue'
import { Folder, FolderOpened, Refresh } from '@element-plus/icons-vue'
import { describeError } from '@own/api/client'
import { filesApi } from '@own/api/user'
import type { UserFileEntry } from '@own/types'

const props = defineProps<{
  activePath: string
  ownerId?: string
  basePath?: string
  refreshKey?: number
}>()

const emit = defineEmits<{
  select: [path: string]
}>()

interface Row {
  entry: UserFileEntry
  path: string
  level: number
}

const rootEntries = ref<UserFileEntry[]>([])
const children = reactive<Record<string, UserFileEntry[]>>({})
const expanded = reactive<Record<string, boolean>>({})
const loading = reactive<Record<string, boolean>>({})
const rootLoading = ref(false)
const error = ref('')
let token = 0

function joinPath(base: string, name: string): string {
  return base ? `${base}/${name}` : name
}

function pathOf(entry: UserFileEntry, base = ''): string {
  return entry.path || joinPath(base, entry.name)
}

function directoriesOnly(list: UserFileEntry[]): UserFileEntry[] {
  return list
    .filter((item) => item.type === 'directory')
    .sort((a, b) => a.name.localeCompare(b.name, 'zh-CN'))
}

async function loadRoot() {
  const current = ++token
  rootLoading.value = true
  error.value = ''
  try {
    const list = await filesApi.list({ path: props.basePath || '', ownerId: props.ownerId })
    if (current !== token) return
    rootEntries.value = directoriesOnly(list)
  } catch (err) {
    if (current === token) {
      rootEntries.value = []
      error.value = describeError(err)
    }
  } finally {
    if (current === token) rootLoading.value = false
  }
}

async function loadChildren(path: string): Promise<void> {
  const current = token
  loading[path] = true
  try {
    const list = await filesApi.list({ path, ownerId: props.ownerId })
    if (current === token) children[path] = directoriesOnly(list)
  } catch (err) {
    if (current === token) {
      expanded[path] = false
      error.value = describeError(err)
    }
  } finally {
    if (current === token) loading[path] = false
  }
}

async function toggle(path: string) {
  emit('select', path)
  if (expanded[path]) {
    expanded[path] = false
    return
  }
  expanded[path] = true
  if (!children[path]) await loadChildren(path)
}

async function ensureExpanded(path: string) {
  if (!path) return
  const parts = path.split('/').filter(Boolean)
  let prefix = ''
  for (const part of parts) {
    prefix = joinPath(prefix, part)
    expanded[prefix] = true
    if (!children[prefix]) await loadChildren(prefix)
  }
}

const rows = computed<Row[]>(() => {
  const result: Row[] = []
  const walk = (list: UserFileEntry[], level: number, base = '') => {
    for (const entry of list) {
      const path = pathOf(entry, base)
      result.push({ entry, path, level })
      if (expanded[path]) {
        const nested = children[path]
        if (nested) walk(nested, level + 1, path)
      }
    }
  }
  walk(rootEntries.value, 0)
  return result
})

watch(
  () => [props.ownerId, props.basePath, props.refreshKey] as const,
  () => {
    token += 1
    rootEntries.value = []
    for (const key of Object.keys(children)) delete children[key]
    for (const key of Object.keys(expanded)) delete expanded[key]
    for (const key of Object.keys(loading)) delete loading[key]
    error.value = ''
    void loadRoot().then(() => ensureExpanded(props.activePath))
  },
  { immediate: true },
)

watch(
  () => props.activePath,
  (path) => void ensureExpanded(path),
)
</script>

<template>
  <div class="file-tree">
    <div class="tree-head">
      <span class="tree-title">目录树</span>
      <el-button
        link
        size="small"
        :icon="Refresh"
        :loading="rootLoading"
        title="刷新目录树"
        @click="loadRoot"
      />
    </div>
    <div class="tree-body">
      <button
        type="button"
        class="tree-row root"
        :class="{ active: activePath === (basePath || '') }"
        @click="emit('select', basePath || '')"
      >
        <el-icon><FolderOpened /></el-icon>
        <span>根目录</span>
      </button>
      <button
        v-for="row in rows"
        :key="row.path"
        type="button"
        class="tree-row"
        :class="{ active: activePath === row.path }"
        :style="{ paddingLeft: `${8 + row.level * 14}px` }"
        :title="row.path"
        @click="toggle(row.path)"
      >
        <el-icon>
          <FolderOpened v-if="expanded[row.path]" />
          <Folder v-else />
        </el-icon>
        <span>{{ row.entry.name }}</span>
        <span v-if="loading[row.path]" class="tree-loading">…</span>
      </button>
      <div v-if="error" class="tree-error">{{ error }}</div>
      <div v-else-if="!rootLoading && !rows.length" class="tree-empty">暂无子目录</div>
    </div>
  </div>
</template>

<style scoped>
.file-tree {
  display: flex;
  flex-direction: column;
  min-height: 0;
  border-right: 1px solid var(--border);
  background: var(--sidebar);
}

.tree-head {
  flex: 0 0 auto;
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 9px 10px;
  border-bottom: 1px solid var(--border);
}

.tree-title {
  font-size: 10.5px;
  font-weight: 650;
  letter-spacing: 0.4px;
  color: var(--muted);
  text-transform: uppercase;
}

.tree-body {
  flex: 1 1 auto;
  min-height: 0;
  overflow-y: auto;
  padding: 6px;
  display: flex;
  flex-direction: column;
  gap: 1px;
}

.tree-row {
  display: flex;
  align-items: center;
  gap: 6px;
  width: 100%;
  border: 0;
  border-radius: 7px;
  background: transparent;
  padding: 6px 8px;
  font: inherit;
  font-size: 12px;
  color: var(--text);
  text-align: left;
  cursor: pointer;
}

.tree-row span:not(.tree-loading) {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.tree-row .el-icon {
  color: var(--warning);
  flex: 0 0 auto;
}

.tree-row:hover {
  background: var(--hover);
}

.tree-row.active {
  background: var(--el-color-primary-light-9);
  color: var(--accent);
  font-weight: 600;
}

.tree-row.active .el-icon {
  color: var(--accent);
}

.tree-row:focus-visible {
  outline: 2px solid var(--accent);
  outline-offset: -2px;
}

.tree-loading {
  margin-left: auto;
  color: var(--muted);
}

.tree-error {
  padding: 8px 6px;
  font-size: 11px;
  color: var(--danger);
  line-height: 1.5;
}

.tree-empty {
  padding: 8px 6px;
  font-size: 11px;
  color: var(--muted);
}

@media (max-width: 900px) {
  .file-tree {
    max-height: 220px;
    border-right: 0;
    border-bottom: 1px solid var(--border);
  }
}
</style>
