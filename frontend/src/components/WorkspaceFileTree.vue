<script setup lang="ts">
import { computed, reactive, ref, watch } from 'vue'
import { Document, Folder, FolderOpened, Refresh } from '@element-plus/icons-vue'
import { workspaceApi } from '@/api/platform'
import type { FileRootEntry } from '@/types/api'
import { formatBytes } from '@/utils/format'

const props = defineProps<{
  agentId: string
  rootId: string
  rootName: string
}>()

const emit = defineEmits<{
  'select-file': [entry: FileRootEntry]
}>()

interface Row {
  entry: FileRootEntry
  level: number
}

const rootEntries = ref<FileRootEntry[]>([])
const children = reactive<Record<string, FileRootEntry[]>>({})
const expanded = reactive<Record<string, boolean>>({})
const loading = reactive<Record<string, boolean>>({})
const error = ref('')
const rootLoading = ref(false)

let requestToken = 0

function describeError(value: unknown): string {
  if (typeof value === 'object' && value !== null && 'response' in value) {
    const response = (
      value as { response?: { data?: { message?: string } } }
    ).response
    if (response?.data?.message) return response.data.message
  }
  return value instanceof Error && /[\u4e00-\u9fff]/.test(value.message) ? value.message : '请求失败'
}

function reset() {
  requestToken += 1
  rootEntries.value = []
  for (const key of Object.keys(children)) delete children[key]
  for (const key of Object.keys(expanded)) delete expanded[key]
  for (const key of Object.keys(loading)) delete loading[key]
  error.value = ''
  rootLoading.value = false
}

async function loadRoot() {
  if (!props.agentId || !props.rootId) {
    reset()
    return
  }
  const token = ++requestToken
  rootLoading.value = true
  error.value = ''
  try {
    const data = await workspaceApi.entries(props.agentId, props.rootId, '')
    if (token === requestToken) rootEntries.value = data
  } catch (err) {
    if (token === requestToken) {
      rootEntries.value = []
      error.value = describeError(err)
    }
  } finally {
    if (token === requestToken) rootLoading.value = false
  }
}

async function toggle(entry: FileRootEntry) {
  if (entry.type !== 'directory') {
    emit('select-file', entry)
    return
  }
  if (expanded[entry.path]) {
    expanded[entry.path] = false
    return
  }
  expanded[entry.path] = true
  if (children[entry.path]) return

  const token = requestToken
  loading[entry.path] = true
  try {
    const data = await workspaceApi.entries(props.agentId, props.rootId, entry.path)
    if (token === requestToken) children[entry.path] = data
  } catch (err) {
    if (token === requestToken) {
      expanded[entry.path] = false
      error.value = describeError(err)
    }
  } finally {
    if (token === requestToken) loading[entry.path] = false
  }
}

const rows = computed<Row[]>(() => {
  const result: Row[] = []
  const walk = (entries: FileRootEntry[], level: number) => {
    for (const entry of entries) {
      result.push({ entry, level })
      if (entry.type === 'directory' && expanded[entry.path]) {
        const nested = children[entry.path]
        if (nested) walk(nested, level + 1)
      }
    }
  }
  walk(rootEntries.value, 0)
  return result
})

watch(
  [() => props.agentId, () => props.rootId],
  () => {
    reset()
    void loadRoot()
  },
  { immediate: true },
)
</script>

<template>
  <div class="file-tree">
    <div class="tree-head">
      <div class="tree-title">
        <el-icon><FolderOpened /></el-icon>
        <span>{{ rootName }}</span>
      </div>
      <el-button
        text
        circle
        size="small"
        :icon="Refresh"
        :loading="rootLoading"
        title="刷新目录"
        @click="loadRoot"
      />
    </div>

    <el-alert
      v-if="error"
      type="error"
      :closable="false"
      show-icon
      :title="error"
    />

    <div v-loading="rootLoading" class="tree-body">
      <button
        v-for="row in rows"
        :key="row.entry.path"
        type="button"
        class="tree-row"
        :style="{ paddingLeft: `${10 + row.level * 16}px` }"
        :title="row.entry.path"
        @click="toggle(row.entry)"
      >
        <el-icon class="row-icon" :class="{ open: expanded[row.entry.path] }">
          <Folder v-if="row.entry.type === 'directory'" />
          <Document v-else />
        </el-icon>
        <span class="row-name">{{ row.entry.name }}</span>
        <span v-if="row.entry.type === 'file'" class="row-meta">
          {{ formatBytes(row.entry.size) }}
        </span>
        <span v-else-if="loading[row.entry.path]" class="row-meta">加载中</span>
      </button>

      <div
        v-if="!rootLoading && !rows.length && !error"
        class="empty-hint"
      >
        当前工作区目录为空
      </div>
    </div>
  </div>
</template>

<style scoped>
.file-tree {
  display: flex;
  flex-direction: column;
  min-height: 0;
  height: 100%;
}

.tree-head {
  flex: none;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 10px 12px;
  border-bottom: 1px solid var(--app-border);
}

.tree-title {
  display: flex;
  align-items: center;
  gap: 7px;
  min-width: 0;
  font-size: 12.5px;
  font-weight: 600;
}

.tree-title span {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.tree-body {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  padding: 6px;
}

.tree-row {
  display: flex;
  align-items: center;
  gap: 7px;
  width: 100%;
  min-width: 0;
  padding: 6px 8px;
  border: 0;
  border-radius: 6px;
  background: transparent;
  color: var(--app-text);
  font: inherit;
  font-size: 12.5px;
  text-align: left;
  cursor: pointer;
}

.tree-row:hover {
  background: var(--app-bg);
}

.row-icon {
  flex: none;
  color: var(--app-muted);
}

.row-icon.open {
  color: var(--el-color-primary);
}

.row-name {
  flex: 1 1 auto;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.row-meta {
  flex: none;
  color: var(--app-muted);
  font-size: 10.5px;
}

.empty-hint {
  padding: 22px 12px;
  text-align: center;
  color: var(--app-muted);
  font-size: 12px;
}
</style>
