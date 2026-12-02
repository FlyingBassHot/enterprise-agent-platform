<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { FolderOpened, Plus, Refresh } from '@element-plus/icons-vue'
import { fileRootsApi } from '@/api/platform'
import DirectoryPicker from '@/components/DirectoryPicker.vue'
import { useAuthStore } from '@/stores/auth'
import type { ConversationInfo, FileRootAccess, FileRootInfo } from '@/types/api'
import { formatDate } from '@/utils/format'

const props = defineProps<{
  agentId: string
  roots: FileRootAccess[]
  sessions: ConversationInfo[]
  activeRootId: string | null
  activeSessionId: string
  loadingSessions: boolean
}>()

const emit = defineEmits<{
  'select-root': [rootId: string | null]
  'new-session': [rootId: string | null]
  'select-session': [session: ConversationInfo]
  refresh: []
}>()

interface RootOption {
  id: string | null
  name: string
  count: number
}

const pickerVisible = ref(false)
const directoryPickerVisible = ref(false)
const visitedIds = ref<string[]>([])
const auth = useAuthStore()
const canAddWorkspace = computed(() => auth.has('agents:write'))

const unarchivedSessionCount = computed(
  () => props.sessions.filter((session) => session.root_id === null).length,
)

const rootOptions = computed<RootOption[]>(() => {
  const counts = new Map<string, number>()
  for (const session of props.sessions) {
    if (session.root_id !== null) {
      counts.set(session.root_id, (counts.get(session.root_id) ?? 0) + 1)
    }
  }

  const options: RootOption[] = props.roots.map((root) => ({
    id: root.id,
    name: root.name,
    count: counts.get(root.id) ?? 0,
  }))

  const known = new Set(props.roots.map((root) => root.id))
  for (const [rootId, count] of counts) {
    if (!known.has(rootId)) {
      options.push({ id: rootId, name: '其他会话', count })
    }
  }

  if (props.roots.length === 0 || unarchivedSessionCount.value > 0) {
    options.push({ id: null, name: '默认工作区', count: unarchivedSessionCount.value })
  }

  return options
})

function visitedStorageKey(): string {
  return `workspace_visited:${auth.user?.id || 'anon'}:${props.agentId}`
}

function loadVisited() {
  try {
    const parsed = JSON.parse(localStorage.getItem(visitedStorageKey()) || '[]')
    visitedIds.value = Array.isArray(parsed)
      ? parsed.filter((item): item is string => typeof item === 'string')
      : []
  } catch {
    visitedIds.value = []
  }
}

function markVisited(rootId: string | null) {
  if (!rootId || visitedIds.value.includes(rootId)) return
  visitedIds.value = [rootId, ...visitedIds.value].slice(0, 50)
  try {
    localStorage.setItem(visitedStorageKey(), JSON.stringify(visitedIds.value))
  } catch {
    // Best-effort UI preference.
  }
}

const visibleWorkspaces = computed<RootOption[]>(() => {
  const defaultOption: RootOption = {
    id: null,
    name: '默认工作区',
    count: unarchivedSessionCount.value,
  }
  const entered = rootOptions.value.filter(
    (option) =>
      option.id !== null &&
      (visitedIds.value.includes(option.id) || option.count > 0),
  )
  return [defaultOption, ...entered]
})

const visibleSessions = computed(() =>
  props.sessions.filter((session) => session.root_id === props.activeRootId),
)

const hasActiveRoot = computed(
  () =>
    props.activeRootId !== null &&
    props.roots.some((root) => root.id === props.activeRootId),
)

watch(
  [() => props.agentId, () => auth.user?.id],
  () => {
    loadVisited()
    if (props.activeRootId) markVisited(props.activeRootId)
  },
  { immediate: true },
)

watch(
  () => props.activeRootId,
  (rootId) => markVisited(rootId),
)

function selectRoot(rootId: string | null) {
  markVisited(rootId)
  emit('select-root', rootId)
}

function chooseWorkspace(rootId: string | null) {
  pickerVisible.value = false
  selectRoot(rootId)
}

function openDirectoryPicker() {
  pickerVisible.value = false
  directoryPickerVisible.value = true
}

async function onRootCreated(root: FileRootInfo) {
  try {
    const grants = await fileRootsApi.grants(root.id)
    if (!grants.some((grant) => grant.agent_id === props.agentId)) {
      await fileRootsApi.grant(root.id, {
        agent_id: props.agentId,
        permission: 'write',
      })
    }
  } catch {
    // The root still exists; the admin can grant it from the file-root page.
  }
  emit('refresh')
  chooseWorkspace(root.id)
}

function createSession() {
  emit('new-session', props.activeRootId)
}

function selectSession(session: ConversationInfo) {
  emit('select-session', session)
}

function refresh() {
  emit('refresh')
}
</script>

<template>
  <div class="workspace-root-sidebar">
    <header class="sidebar-header">
      <span class="sidebar-title">工作区</span>
      <div class="header-actions">
        <el-popover
          v-model:visible="pickerVisible"
          placement="bottom-end"
          :width="250"
          trigger="click"
          popper-class="workspace-picker-popper"
        >
          <template #reference>
            <button
              type="button"
              class="folder-button"
              title="选择工作区"
              aria-label="选择工作区"
            >
              <el-icon><FolderOpened /></el-icon>
            </button>
          </template>
          <div class="workspace-picker">
            <div class="picker-title">选择工作区</div>
            <button
              v-for="option in rootOptions"
              :key="option.id ?? '__default__'"
              type="button"
              class="picker-item"
              :class="{ active: option.id === activeRootId }"
              @click="chooseWorkspace(option.id)"
            >
              <el-icon><FolderOpened /></el-icon>
              <span class="picker-name">{{ option.name }}</span>
              <span class="picker-count">{{ option.count }}</span>
            </button>
            <div v-if="!roots.length" class="picker-hint">
              还没有授权文件根目录，可在“文件根目录”中创建并授权。
            </div>
            <button
              v-if="canAddWorkspace"
              type="button"
              class="picker-add"
              @click="openDirectoryPicker"
            >
              <el-icon><FolderOpened /></el-icon>
              浏览本地目录…
            </button>
          </div>
        </el-popover>
        <el-button
          class="refresh-button"
          text
          circle
          size="small"
          :icon="Refresh"
          aria-label="刷新工作区"
          title="刷新"
          @click="refresh"
        />
      </div>
    </header>

    <nav class="workspace-list" aria-label="已进入的工作区">
      <button
        v-for="option in visibleWorkspaces"
        :key="option.id ?? '__default__'"
        type="button"
        class="workspace-item"
        :class="{ active: option.id === activeRootId }"
        :title="option.name"
        @click="chooseWorkspace(option.id)"
      >
        <el-icon class="workspace-icon"><FolderOpened /></el-icon>
        <span class="workspace-name">{{ option.name }}</span>
        <span class="workspace-count">{{ option.count }}</span>
      </button>
      <button
        v-if="canAddWorkspace"
        type="button"
        class="workspace-add"
        @click="openDirectoryPicker"
      >
        <el-icon><Plus /></el-icon>
        打开本地目录
      </button>
    </nav>

    <div class="panel-label">会话</div>

    <section class="panel sessions-panel">
      <div v-loading="loadingSessions" class="sessions-body">
        <el-button
          v-if="!activeRootId || hasActiveRoot"
          class="new-session"
          type="primary"
          size="small"
          :icon="Plus"
          @click="createSession"
        >
          新建会话
        </el-button>

        <ul v-if="visibleSessions.length > 0" class="session-list">
          <li v-for="session in visibleSessions" :key="session.id">
            <button
              type="button"
              class="session-item"
              :class="{ active: session.id === activeSessionId }"
              :title="session.title || '未命名会话'"
              @click="selectSession(session)"
            >
              <span class="session-title">{{ session.title || '未命名会话' }}</span>
              <span class="session-time">{{ formatDate(session.updated_at) }}</span>
            </button>
          </li>
        </ul>

        <p v-if="!loadingSessions && visibleSessions.length === 0" class="empty-hint">暂无会话</p>
      </div>
    </section>

    <DirectoryPicker
      v-model="directoryPickerVisible"
      @created="onRootCreated"
    />
  </div>
</template>

<style scoped>
.workspace-root-sidebar {
  display: flex;
  flex-direction: column;
  height: 100%;
  min-height: 0;
  background: var(--app-surface);
  color: var(--app-text);
  overflow: hidden;
}

.sidebar-header {
  display: flex;
  flex: none;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 10px 12px;
  border-bottom: 1px solid var(--app-border);
}

.sidebar-title {
  font-size: 14px;
  font-weight: 600;
  letter-spacing: 0.02em;
}

.refresh-button {
  flex: none;
  color: var(--app-muted);
}

.header-actions {
  display: flex;
  align-items: center;
  gap: 2px;
}

.folder-button {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 28px;
  height: 28px;
  padding: 0;
  border: 0;
  border-radius: 6px;
  background: transparent;
  color: var(--app-muted);
  font-size: 15px;
  cursor: pointer;
}

.folder-button:hover {
  background: var(--app-bg);
  color: var(--el-color-primary);
}

.workspace-list {
  display: flex;
  flex: none;
  flex-direction: column;
  gap: 2px;
  max-height: 38%;
  padding: 8px;
  overflow-y: auto;
  border-bottom: 1px solid var(--app-border);
}

.workspace-item {
  display: flex;
  align-items: center;
  gap: 8px;
  width: 100%;
  min-width: 0;
  padding: 8px;
  border: 1px solid transparent;
  border-radius: 7px;
  background: transparent;
  color: var(--app-text);
  font: inherit;
  font-size: 12.5px;
  text-align: left;
  cursor: pointer;
}

.workspace-item:hover {
  background: var(--app-bg);
}

.workspace-item.active {
  background: var(--el-color-primary-light-9);
  border-color: var(--el-color-primary-light-7);
  color: var(--el-color-primary);
}

.workspace-icon {
  flex: none;
  color: var(--app-muted);
}

.workspace-item.active .workspace-icon {
  color: var(--el-color-primary);
}

.workspace-name {
  flex: 1 1 auto;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-weight: 550;
}

.workspace-count {
  flex: none;
  min-width: 18px;
  padding: 0 5px;
  border-radius: 9px;
  background: var(--app-bg);
  color: var(--app-muted);
  font-size: 11px;
  line-height: 16px;
  text-align: center;
}

.workspace-item.active .workspace-count {
  background: var(--el-color-primary-light-8);
  color: var(--el-color-primary);
}

.workspace-add {
  display: flex;
  align-items: center;
  gap: 7px;
  width: 100%;
  margin-top: 2px;
  padding: 8px;
  border: 1px dashed var(--app-border);
  border-radius: 7px;
  background: transparent;
  color: var(--el-color-primary);
  font: inherit;
  font-size: 12px;
  text-align: left;
  cursor: pointer;
}

.workspace-add:hover {
  background: var(--el-color-primary-light-9);
  border-color: var(--el-color-primary-light-5);
}

.workspace-picker {
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.picker-title {
  padding: 2px 6px 6px;
  color: var(--app-muted);
  font-size: 11px;
  font-weight: 600;
}

.picker-item {
  display: flex;
  align-items: center;
  gap: 8px;
  width: 100%;
  min-width: 0;
  padding: 7px 8px;
  border: 0;
  border-radius: 6px;
  background: transparent;
  color: var(--app-text);
  font: inherit;
  font-size: 12.5px;
  text-align: left;
  cursor: pointer;
}

.picker-item:hover {
  background: var(--app-bg);
}

.picker-item.active {
  background: var(--el-color-primary-light-9);
  color: var(--el-color-primary);
}

.picker-name {
  flex: 1 1 auto;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.picker-count {
  flex: none;
  min-width: 18px;
  color: var(--app-muted);
  font-size: 11px;
  text-align: center;
}

.picker-hint {
  padding: 6px;
  color: var(--app-muted);
  font-size: 11px;
  line-height: 1.5;
}

.picker-add {
  display: flex;
  align-items: center;
  gap: 8px;
  width: 100%;
  margin-top: 2px;
  padding: 8px;
  border: 1px dashed var(--app-border);
  border-radius: 6px;
  background: transparent;
  color: var(--el-color-primary);
  font: inherit;
  font-size: 12px;
  text-align: left;
  cursor: pointer;
}

.picker-add:hover {
  background: var(--el-color-primary-light-9);
  border-color: var(--el-color-primary-light-5);
}

.root-list {
  display: flex;
  flex: none;
  flex-direction: column;
  gap: 2px;
  max-height: 34%;
  padding: 8px;
  overflow-y: auto;
  border-bottom: 1px solid var(--app-border);
}

.root-item {
  display: flex;
  align-items: center;
  gap: 8px;
  width: 100%;
  min-width: 0;
  padding: 7px 8px;
  border: 0;
  border-radius: 6px;
  background: transparent;
  color: var(--app-text);
  font-size: 13px;
  text-align: left;
  cursor: pointer;
}

.root-item:hover {
  background: var(--app-bg);
}

.root-item.active {
  background: var(--el-color-primary-light-9);
  color: var(--el-color-primary);
}

.root-icon {
  flex: none;
  color: var(--app-muted);
}

.root-item.active .root-icon {
  color: var(--el-color-primary);
}

.root-name {
  flex: 1 1 auto;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.root-count {
  flex: none;
  min-width: 18px;
  padding: 0 5px;
  border-radius: 9px;
  background: var(--app-bg);
  color: var(--app-muted);
  font-size: 11px;
  line-height: 16px;
  text-align: center;
}

.root-item.active .root-count {
  background: var(--el-color-primary-light-8);
  color: var(--el-color-primary);
}

.tab-bar {
  display: flex;
  flex: none;
  padding: 0 8px;
  border-bottom: 1px solid var(--app-border);
}

.tab-button {
  position: relative;
  flex: 1 1 0;
  min-width: 0;
  padding: 8px 4px;
  border: 0;
  background: transparent;
  color: var(--app-muted);
  font-size: 13px;
  cursor: pointer;
}

.tab-button:hover {
  color: var(--app-text);
}

.tab-button.active {
  color: var(--el-color-primary);
  font-weight: 600;
}

.tab-button.active::after {
  position: absolute;
  right: 20%;
  bottom: -1px;
  left: 20%;
  height: 2px;
  border-radius: 1px;
  background: var(--el-color-primary);
  content: '';
}

.panel-label {
  flex: none;
  padding: 9px 14px 3px;
  color: var(--app-muted);
  font-size: 11px;
  font-weight: 600;
  letter-spacing: 0.3px;
}

.panel {
  display: flex;
  flex: 1 1 auto;
  flex-direction: column;
  min-height: 0;
}

.sessions-panel,
.sessions-body {
  min-height: 0;
}

.sessions-body {
  position: relative;
  display: flex;
  flex: 1 1 auto;
  flex-direction: column;
  padding: 8px;
  overflow: hidden;
}

.new-session {
  flex: none;
  width: 100%;
}

.session-list {
  display: flex;
  flex: 1 1 auto;
  flex-direction: column;
  gap: 2px;
  min-height: 0;
  margin: 8px 0 0;
  padding: 0;
  list-style: none;
  overflow-y: auto;
}

.session-item {
  display: flex;
  flex-direction: column;
  gap: 2px;
  width: 100%;
  min-width: 0;
  padding: 7px 8px;
  border: 0;
  border-radius: 6px;
  background: transparent;
  color: var(--app-text);
  text-align: left;
  cursor: pointer;
}

.session-item:hover {
  background: var(--app-bg);
}

.session-item.active {
  background: var(--el-color-primary-light-9);
}

.session-title {
  min-width: 0;
  overflow: hidden;
  font-size: 13px;
  line-height: 18px;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.session-item.active .session-title {
  color: var(--el-color-primary);
  font-weight: 600;
}

.session-time {
  color: var(--app-muted);
  font-size: 11px;
  line-height: 15px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.files-panel {
  padding: 8px;
}

.breadcrumbs {
  display: flex;
  flex: none;
  flex-wrap: wrap;
  align-items: center;
  gap: 0;
  max-height: 58px;
  padding-bottom: 6px;
  overflow-y: auto;
  border-bottom: 1px solid var(--app-border);
}

.crumb {
  max-width: 100%;
  padding: 1px 2px;
  overflow: hidden;
  border: 0;
  border-radius: 3px;
  background: transparent;
  color: var(--el-color-primary);
  font-size: 12px;
  line-height: 18px;
  text-overflow: ellipsis;
  white-space: nowrap;
  cursor: pointer;
}

.crumb:hover {
  background: var(--app-bg);
}

.crumb.current {
  color: var(--app-text);
  font-weight: 600;
  cursor: default;
}

.crumb-sep {
  color: var(--app-muted);
  font-size: 11px;
}

.entries-body {
  position: relative;
  display: flex;
  flex: 1 1 auto;
  flex-direction: column;
  gap: 2px;
  min-height: 0;
  margin-top: 6px;
  overflow-y: auto;
}

.entry-item {
  display: flex;
  align-items: flex-start;
  gap: 8px;
  width: 100%;
  min-width: 0;
  padding: 6px 8px;
  border: 0;
  border-radius: 6px;
  background: transparent;
  color: var(--app-text);
  text-align: left;
  cursor: pointer;
}

.entry-item:hover {
  background: var(--app-bg);
}

.entry-icon {
  flex: none;
  margin-top: 2px;
  color: var(--app-muted);
}

.entry-item.directory .entry-icon {
  color: var(--el-color-primary);
}

.entry-main {
  display: flex;
  flex: 1 1 auto;
  flex-direction: column;
  gap: 2px;
  min-width: 0;
}

.entry-name {
  min-width: 0;
  overflow: hidden;
  font-size: 13px;
  line-height: 18px;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.entry-meta {
  color: var(--app-muted);
  font-size: 11px;
  line-height: 15px;
  overflow-wrap: anywhere;
}

.empty-hint {
  margin: 16px 8px;
  color: var(--app-muted);
  font-size: 12px;
  line-height: 18px;
  text-align: center;
}

.error-hint {
  margin: 12px 8px;
  color: var(--el-color-danger);
  font-size: 12px;
  line-height: 18px;
  overflow-wrap: anywhere;
}
</style>
