<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { RouterLink } from 'vue-router'
import {
  ChatDotRound,
  Close,
  Collection,
  Expand,
  Fold,
  FolderOpened,
  Plus,
  Search,
  Setting,
  User,
} from '@element-plus/icons-vue'
import type { SessionWorkspace, UserProfile, WorkspaceSessionGroup } from '@own/types'
import SidebarSessionList from './SidebarSessionList.vue'

const props = withDefaults(
  defineProps<{
    collapsed?: boolean
    mobileOpen?: boolean
    groups?: WorkspaceSessionGroup[]
    workspaces?: SessionWorkspace[]
    activeWorkspacePath?: string
    activeSessionId?: string
    loading?: boolean
    error?: string
    agentName?: string
    user?: UserProfile | null
  }>(),
  {
    collapsed: false,
    mobileOpen: false,
    groups: () => [],
    workspaces: () => [],
    activeWorkspacePath: '',
    activeSessionId: '',
    loading: false,
    error: '',
    agentName: '',
    user: null,
  },
)

const emit = defineEmits<{
  toggle: []
  'new-chat': []
  'select-workspace': [path: string]
  'add-workspace': [path: string]
  'remove-workspace': [path: string]
  'new-chat-in-workspace': [path: string]
  'select-session': [id: string]
  'delete-session': [id: string]
  'open-files': []
  'open-settings': [command: 'account' | 'agents']
  refresh: []
  'close-mobile': []
}>()

const search = ref('')

/** Mobile always shows the full drawer, even if the desktop rail is collapsed. */
const rail = computed(() => props.collapsed && !props.mobileOpen)

const toggleLabel = computed(() => {
  if (props.mobileOpen) return '关闭侧边栏'
  return props.collapsed ? '展开侧边栏' : '折叠侧边栏'
})

const userLabel = computed(
  () => props.user?.display_name || props.user?.username || '未登录',
)

const userInitial = computed(() =>
  (props.user?.display_name || props.user?.username || 'U').slice(0, 1).toUpperCase(),
)

const avatarSrc = computed(() => props.user?.avatar || undefined)

const userHandle = computed(() => {
  const profile = props.user
  if (!profile?.username) return ''
  return profile.display_name ? `@${profile.username}` : ''
})

function handleBrandToggle() {
  if (props.mobileOpen) emit('close-mobile')
  else emit('toggle')
}

function handleSettings(command: string | number | Record<string, unknown>) {
  if (command === 'account' || command === 'agents') {
    emit('open-settings', command)
  }
}

function handleSelectSession(id: string) {
  emit('select-session', id)
}

const addableWorkspaces = computed(() =>
  props.workspaces
    .filter(
      (workspace) =>
        workspace.path !== '' &&
        !props.groups.some((group) => group.path === workspace.path),
    )
    .sort((a, b) => a.label.localeCompare(b.label, 'zh-CN')),
)

function handleAddWorkspace(command: string | number | Record<string, unknown>) {
  const path = String(command)
  if (path) emit('add-workspace', path)
}

function handleKeydown(event: KeyboardEvent) {
  if (event.key !== 'Escape' || !props.mobileOpen) return
  event.stopPropagation()
  emit('close-mobile')
}

let previousBodyOverflow: string | null = null

watch(
  () => props.mobileOpen,
  (open) => {
    if (open) {
      if (previousBodyOverflow === null) previousBodyOverflow = document.body.style.overflow
      document.body.style.overflow = 'hidden'
      window.addEventListener('keydown', handleKeydown)
    } else {
      window.removeEventListener('keydown', handleKeydown)
      if (previousBodyOverflow !== null) {
        document.body.style.overflow = previousBodyOverflow
        previousBodyOverflow = null
      }
    }
  },
  { immediate: true },
)

onBeforeUnmount(() => {
  window.removeEventListener('keydown', handleKeydown)
  if (previousBodyOverflow !== null) {
    document.body.style.overflow = previousBodyOverflow
    previousBodyOverflow = null
  }
})
</script>

<template>
  <div class="sidebar-shell">
    <Transition name="sidebar-overlay">
      <div
        v-if="mobileOpen"
        class="sidebar-overlay"
        aria-hidden="true"
        @click="emit('close-mobile')"
      />
    </Transition>

    <aside
      class="app-sidebar"
      :class="{ 'is-collapsed': rail, 'is-mobile-open': mobileOpen }"
      :role="mobileOpen ? 'dialog' : undefined"
      :aria-modal="mobileOpen ? 'true' : undefined"
      aria-label="会话侧边栏"
    >
      <div class="sidebar-brand">
        <div class="brand-lockup">
          <span class="brand-mark" aria-hidden="true">A</span>
          <span v-if="!rail" class="brand-text">
            <span class="brand-name">Agent 工作台</span>
            <span v-if="agentName" class="brand-agent" :title="agentName">{{ agentName }}</span>
          </span>
        </div>
        <button
          type="button"
          class="brand-toggle"
          :aria-label="toggleLabel"
          :title="toggleLabel"
          @click="handleBrandToggle"
        >
          <el-icon aria-hidden="true">
            <Close v-if="mobileOpen" />
            <Expand v-else-if="collapsed" />
            <Fold v-else />
          </el-icon>
        </button>
      </div>

      <button
        type="button"
        class="new-chat"
        :class="{ 'is-rail': rail }"
        title="新建对话"
        aria-label="新建对话"
        @click="emit('new-chat')"
      >
        <el-icon class="new-chat-icon" aria-hidden="true"><Plus /></el-icon>
        <span v-if="!rail" class="new-chat-text">新建对话</span>
      </button>

      <div class="workspace-add-row" :class="{ rail }">
        <span v-if="!rail" class="workspace-caption">工作区</span>
        <el-dropdown trigger="click" placement="bottom-start" max-height="320px" @command="handleAddWorkspace">
          <button
            type="button"
            class="workspace-add"
            :class="{ rail }"
            title="添加工作区"
            aria-label="添加工作区"
          >
            <el-icon aria-hidden="true"><Plus /></el-icon>
          </button>
          <template #dropdown>
            <el-dropdown-menu>
              <el-dropdown-item
                v-for="workspace in addableWorkspaces"
                :key="workspace.path"
                :command="workspace.path"
              >
                <span class="add-option">
                  <span class="add-name" :title="workspace.path">{{ workspace.label }}</span>
                  <span class="add-count">{{ workspace.count ?? 0 }}</span>
                </span>
              </el-dropdown-item>
              <el-dropdown-item v-if="!addableWorkspaces.length" disabled>
                没有更多工作区
              </el-dropdown-item>
            </el-dropdown-menu>
          </template>
        </el-dropdown>
      </div>

      <div v-if="!rail" class="session-search">
        <el-icon class="search-icon" aria-hidden="true"><Search /></el-icon>
        <input
          v-model="search"
          class="search-input"
          type="text"
          placeholder="搜索会话"
          aria-label="搜索会话"
          autocomplete="off"
        />
        <button
          v-if="search"
          type="button"
          class="search-clear"
          aria-label="清空搜索"
          title="清空搜索"
          @click="search = ''"
        >
          <el-icon aria-hidden="true"><Close /></el-icon>
        </button>
      </div>

      <SidebarSessionList
        class="sidebar-list"
        :groups="groups"
        :active-session-id="activeSessionId"
        :active-workspace-path="activeWorkspacePath"
        :loading="loading"
        :error="error"
        :query="search"
        :rail="rail"
        @select-session="handleSelectSession"
        @select-workspace="emit('select-workspace', $event)"
        @new-chat-in-workspace="emit('new-chat-in-workspace', $event)"
        @remove-workspace="emit('remove-workspace', $event)"
        @delete-session="emit('delete-session', $event)"
        @refresh="emit('refresh')"
      />

      <div class="sidebar-foot" :class="{ 'is-rail': rail }">
        <RouterLink
          class="foot-button"
          :to="{ name: 'memory' }"
          title="长期记忆"
          aria-label="长期记忆"
          @click="emit('close-mobile')"
        >
          <el-icon aria-hidden="true"><Collection /></el-icon>
          <span v-if="!rail" class="foot-text">长期记忆</span>
        </RouterLink>

        <button
          type="button"
          class="foot-button"
          title="工作区文件"
          aria-label="工作区文件"
          @click="emit('open-files')"
        >
          <el-icon aria-hidden="true"><FolderOpened /></el-icon>
          <span v-if="!rail" class="foot-text">工作区文件</span>
        </button>

        <el-dropdown trigger="click" placement="top-start" @command="handleSettings">
          <button
            type="button"
            class="foot-button"
            title="设置"
            aria-label="设置"
            aria-haspopup="menu"
          >
            <el-icon aria-hidden="true"><Setting /></el-icon>
            <span v-if="!rail" class="foot-text">设置</span>
          </button>
          <template #dropdown>
            <el-dropdown-menu>
              <el-dropdown-item command="account">
                <el-icon><User /></el-icon>账户
              </el-dropdown-item>
              <el-dropdown-item command="agents">
                <el-icon><ChatDotRound /></el-icon>Agent 实例
              </el-dropdown-item>
            </el-dropdown-menu>
          </template>
        </el-dropdown>

        <div class="user-row" :title="userLabel">
          <el-avatar
            class="user-avatar"
            :size="rail ? 28 : 30"
            :src="avatarSrc"
            role="img"
            :aria-label="userLabel"
          >
            {{ userInitial }}
          </el-avatar>
          <div v-if="!rail" class="user-meta">
            <span class="user-name">{{ userLabel }}</span>
            <span v-if="userHandle" class="user-handle" :title="userHandle">{{ userHandle }}</span>
          </div>
        </div>
      </div>
    </aside>
  </div>
</template>

<style scoped>
.sidebar-shell {
  display: contents;
}

.app-sidebar {
  display: flex;
  flex: 0 0 248px;
  flex-direction: column;
  width: 248px;
  height: 100%;
  max-height: 100%;
  min-width: 0;
  overflow: hidden;
  border-right: 1px solid var(--border);
  background: var(--sidebar);
  color: var(--text);
  transition:
    width 160ms ease,
    flex-basis 160ms ease;
}

.app-sidebar.is-collapsed {
  flex-basis: 64px;
  width: 64px;
}

.sidebar-brand {
  display: flex;
  flex: 0 0 auto;
  align-items: center;
  gap: 8px;
  min-height: 56px;
  padding: 12px 12px 8px;
}

.brand-lockup {
  display: flex;
  flex: 1 1 auto;
  align-items: center;
  gap: 10px;
  min-width: 0;
}

.brand-mark {
  display: grid;
  flex: 0 0 auto;
  place-items: center;
  width: 28px;
  height: 28px;
  border-radius: 9px;
  background: var(--accent);
  color: #fff;
  font-size: 14px;
  font-weight: 600;
  line-height: 1;
}

.brand-text {
  display: flex;
  flex-direction: column;
  min-width: 0;
  line-height: 1.3;
}

.brand-name {
  overflow: hidden;
  color: var(--text);
  font-size: 15px;
  font-weight: 600;
  white-space: nowrap;
  text-overflow: ellipsis;
}

.brand-agent {
  overflow: hidden;
  color: var(--muted);
  font-size: 12px;
  white-space: nowrap;
  text-overflow: ellipsis;
}

.app-sidebar.is-collapsed .sidebar-brand {
  justify-content: center;
  gap: 4px;
  padding: 12px 6px 8px;
}

.app-sidebar.is-collapsed .brand-lockup {
  flex: 0 0 auto;
  gap: 0;
}

.app-sidebar.is-collapsed .brand-mark {
  width: 24px;
  height: 24px;
  border-radius: 8px;
  font-size: 12px;
}

.brand-toggle {
  display: grid;
  flex: 0 0 auto;
  place-items: center;
  width: 28px;
  height: 28px;
  padding: 0;
  border: 1px solid transparent;
  border-radius: 8px;
  background: transparent;
  color: var(--muted);
  cursor: pointer;
  transition:
    background-color 140ms ease,
    color 140ms ease;
}

.brand-toggle:hover {
  background: var(--hover);
  color: var(--text);
}

.app-sidebar.is-collapsed .brand-toggle {
  width: 22px;
  height: 22px;
  border-radius: 6px;
}

.brand-toggle .el-icon {
  font-size: 17px;
}

.app-sidebar.is-collapsed .brand-toggle .el-icon {
  font-size: 15px;
}

.new-chat {
  display: flex;
  flex: 0 0 auto;
  align-items: center;
  justify-content: center;
  gap: 8px;
  height: 38px;
  margin: 4px 12px 10px;
  padding: 0 12px;
  border: 1px solid var(--border);
  border-radius: 10px;
  background: var(--bg);
  color: var(--text);
  font-family: inherit;
  font-size: 13.5px;
  font-weight: 500;
  cursor: pointer;
  transition: background-color 140ms ease;
}

.new-chat:hover {
  background: var(--surface);
}

.new-chat:active {
  background: var(--hover);
}

.new-chat.is-rail {
  width: 40px;
  height: 40px;
  margin: 2px auto 8px;
  padding: 0;
}

.new-chat-icon {
  font-size: 18px;
}

.new-chat-text {
  overflow: hidden;
  white-space: nowrap;
  text-overflow: ellipsis;
}

.workspace-add-row {
  display: flex;
  flex: 0 0 auto;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 0 12px 6px;
}

.workspace-add-row.rail {
  justify-content: center;
  padding: 2px 0 6px;
}

.workspace-caption {
  color: var(--muted);
  font-size: 10.5px;
  font-weight: 650;
  letter-spacing: 0.4px;
  text-transform: uppercase;
}

.workspace-add {
  display: grid;
  place-items: center;
  width: 24px;
  height: 24px;
  padding: 0;
  border: 1px solid var(--border);
  border-radius: 6px;
  background: var(--bg);
  color: var(--muted);
  cursor: pointer;
  transition: background-color 140ms ease, color 140ms ease, border-color 140ms ease;
}

.workspace-add:hover {
  border-color: var(--el-color-primary-light-5);
  background: var(--surface);
  color: var(--accent);
}

.workspace-add.rail {
  width: 36px;
  height: 32px;
}

.add-option {
  display: flex;
  align-items: center;
  gap: 12px;
  min-width: 200px;
  max-width: 280px;
}

.add-name {
  flex: 1 1 auto;
  overflow: hidden;
  white-space: nowrap;
  text-overflow: ellipsis;
}

.add-count {
  flex: 0 0 auto;
  min-width: 20px;
  padding: 0 5px;
  border-radius: 999px;
  background: var(--surface);
  color: var(--muted);
  font-size: 10.5px;
  line-height: 17px;
  text-align: center;
  font-variant-numeric: tabular-nums;
}

.session-search {
  position: relative;
  flex: 0 0 auto;
  margin: 0 12px 8px;
}

.search-icon {
  position: absolute;
  top: 50%;
  left: 10px;
  color: var(--muted);
  font-size: 15px;
  transform: translateY(-50%);
  pointer-events: none;
}

.search-input {
  width: 100%;
  height: 34px;
  padding: 0 30px;
  border: 1px solid var(--border);
  border-radius: var(--radius-sm);
  background: var(--bg);
  color: var(--text);
  font-family: inherit;
  font-size: 13px;
  transition:
    border-color 140ms ease,
    box-shadow 140ms ease;
}

.search-input::placeholder {
  color: var(--placeholder);
}

.search-input:focus {
  border-color: var(--accent);
  outline: none;
  box-shadow: 0 0 0 3px rgba(79, 70, 229, 0.12);
}

.search-clear {
  position: absolute;
  top: 50%;
  right: 4px;
  display: grid;
  place-items: center;
  width: 24px;
  height: 24px;
  padding: 0;
  border: 0;
  border-radius: 6px;
  background: transparent;
  color: var(--muted);
  cursor: pointer;
  transform: translateY(-50%);
  transition:
    background-color 140ms ease,
    color 140ms ease;
}

.search-clear:hover {
  background: var(--hover);
  color: var(--text);
}

.search-clear .el-icon {
  font-size: 13px;
}

.sidebar-list {
  flex: 1 1 auto;
  min-height: 0;
}

.sidebar-foot {
  display: flex;
  flex: 0 0 auto;
  flex-direction: column;
  gap: 2px;
  padding: 8px;
  border-top: 1px solid var(--border);
  background: var(--sidebar);
}

.sidebar-foot :deep(.el-dropdown) {
  display: block;
  width: 100%;
}

.foot-button {
  display: flex;
  align-items: center;
  gap: 10px;
  width: 100%;
  min-height: 34px;
  padding: 0 10px;
  border: 1px solid transparent;
  border-radius: var(--radius-sm);
  background: transparent;
  color: var(--muted);
  font-family: inherit;
  font-size: 13.5px;
  line-height: 1.4;
  text-align: left;
  cursor: pointer;
  transition:
    background-color 140ms ease,
    color 140ms ease;
}

.foot-button:hover {
  background: var(--hover);
  color: var(--text);
}

.foot-button .el-icon {
  flex: 0 0 auto;
  font-size: 18px;
}

.foot-text {
  min-width: 0;
  overflow: hidden;
  white-space: nowrap;
  text-overflow: ellipsis;
}

.user-row {
  display: flex;
  align-items: center;
  gap: 10px;
  min-width: 0;
  margin-top: 6px;
  padding: 8px 10px 4px;
  border-top: 1px solid var(--border);
}

.user-avatar {
  flex: 0 0 auto;
  background: var(--surface);
  color: var(--muted);
  font-size: 13px;
}

.user-meta {
  display: flex;
  flex-direction: column;
  min-width: 0;
  line-height: 1.35;
}

.user-name {
  overflow: hidden;
  color: var(--text);
  font-size: 13px;
  font-weight: 500;
  white-space: nowrap;
  text-overflow: ellipsis;
}

.user-handle {
  overflow: hidden;
  color: var(--muted);
  font-size: 11px;
  white-space: nowrap;
  text-overflow: ellipsis;
}

.sidebar-foot.is-rail {
  align-items: center;
  gap: 4px;
  padding: 8px 0 10px;
}

.sidebar-foot.is-rail .foot-button {
  justify-content: center;
  width: 40px;
  min-height: 36px;
  padding: 0;
}

.sidebar-foot.is-rail :deep(.el-dropdown) {
  width: auto;
}

.sidebar-foot.is-rail .user-row {
  justify-content: center;
  width: 100%;
  gap: 0;
  margin-top: 2px;
  padding: 10px 0 0;
}

.app-sidebar button:focus-visible,
.app-sidebar a:focus-visible {
  outline: 2px solid var(--accent);
  outline-offset: 2px;
}

.sidebar-overlay {
  display: none;
}

.sidebar-overlay-enter-active,
.sidebar-overlay-leave-active {
  transition: opacity 180ms ease;
}

.sidebar-overlay-enter-from,
.sidebar-overlay-leave-to {
  opacity: 0;
}

@media (max-width: 768px) {
  .app-sidebar {
    position: fixed;
    top: 0;
    bottom: 0;
    left: 0;
    z-index: 60;
    flex: none;
    width: min(86vw, 320px);
    max-width: 320px;
    height: 100vh;
    height: 100dvh;
    border-right: 1px solid var(--border);
    box-shadow: 0 0 24px rgba(15, 23, 42, 0.14);
    visibility: hidden;
    transform: translateX(-100%);
    transition:
      transform 180ms ease,
      visibility 0s linear 180ms;
  }

  .app-sidebar.is-collapsed {
    flex-basis: auto;
    width: min(86vw, 320px);
  }

  .app-sidebar.is-mobile-open {
    visibility: visible;
    transform: translateX(0);
    transition: transform 180ms ease;
  }

  .sidebar-overlay {
    position: fixed;
    inset: 0;
    z-index: 55;
    display: block;
    background: rgba(16, 24, 40, 0.32);
  }
}

@media (prefers-reduced-motion: reduce) {
  .app-sidebar,
  .app-sidebar.is-mobile-open,
  .brand-toggle,
  .new-chat,
  .search-input,
  .search-clear,
  .foot-button,
  .sidebar-overlay-enter-active,
  .sidebar-overlay-leave-active {
    transition: none !important;
  }
}
</style>
