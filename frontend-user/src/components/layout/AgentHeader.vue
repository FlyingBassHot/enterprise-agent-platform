<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref } from 'vue'
import type { AgentView, AvailableModel } from '@own/types'

const props = withDefaults(
  defineProps<{
    agent: AgentView | null
    statusLabel: string
    statusClass: string
    connected: boolean
    canStop: boolean
    artifactCount: number
    rightOpen: boolean
    conversationTitle?: string
    models?: AvailableModel[]
    modelId?: string
    modelDisabled?: boolean
    loading?: boolean
  }>(),
  { conversationTitle: '', models: () => [], modelId: '', modelDisabled: false, loading: false },
)

const emit = defineEmits<{
  'open-agents': []
  'toggle-files': []
  stop: []
  'open-settings': [command: 'account' | 'agents']
  'update:model-id': [value: string]
}>()

const moreRef = ref<HTMLElement | null>(null)
const moreButtonRef = ref<HTMLButtonElement | null>(null)
const accountRef = ref<HTMLButtonElement | null>(null)
const agentsRef = ref<HTMLButtonElement | null>(null)
const settingsOpen = ref(false)

const agentName = computed(() => {
  if (!props.agent) return '未知'
  return props.agent.displayName || props.agent.name || '未知'
})

const statusText = computed(() => {
  if (!props.connected) return '离线'
  return props.statusLabel || '未知'
})

const statusTone = computed(() => {
  if (!props.connected) return 'offline'
  if (/排队/.test(props.statusLabel)) return 'queued'
  if (props.statusClass) return props.statusClass
  if (/生成|准备中|停止|等待审批/.test(props.statusLabel)) return 'generating'
  if (/失败|错误|超时/.test(props.statusLabel)) return 'error'
  if (/完成/.test(props.statusLabel)) return 'done'
  if (/离线/.test(props.statusLabel)) return 'offline'
  if (/空闲/.test(props.statusLabel)) return 'idle'
  return 'unknown'
})

const selectorLabel = computed(() => {
  const suffix = props.conversationTitle ? `（当前会话：${props.conversationTitle}）` : ''
  return `切换 Agent 实例${suffix}`
})

function openAgents() {
  if (props.loading) return
  closeSettings()
  emit('open-agents')
}

function stopGeneration() {
  if (!props.canStop || !props.connected) return
  emit('stop')
}

async function toggleSettings() {
  settingsOpen.value = !settingsOpen.value
  if (settingsOpen.value) {
    await nextTick()
    accountRef.value?.focus()
  }
}

function closeSettings(restoreFocus = false) {
  if (!settingsOpen.value) return
  settingsOpen.value = false
  if (restoreFocus) moreButtonRef.value?.focus()
}

function chooseSettings(command: 'account' | 'agents') {
  settingsOpen.value = false
  emit('open-settings', command)
  void nextTick(() => moreButtonRef.value?.focus())
}

function onMenuKeydown(event: KeyboardEvent) {
  if (event.key === 'Escape') {
    event.stopPropagation()
    closeSettings(true)
    return
  }
  if (event.key !== 'ArrowDown' && event.key !== 'ArrowUp') return
  event.preventDefault()
  const items = [accountRef.value, agentsRef.value].filter(
    (item): item is HTMLButtonElement => item !== null,
  )
  if (!items.length) return
  const current = items.indexOf(document.activeElement as HTMLButtonElement)
  const step = event.key === 'ArrowDown' ? 1 : -1
  items[(current + step + items.length) % items.length]?.focus()
}

function onDocumentPointerDown(event: PointerEvent) {
  if (!settingsOpen.value) return
  const target = event.target as Node | null
  if (target && !moreRef.value?.contains(target)) settingsOpen.value = false
}

function onDocumentKeydown(event: KeyboardEvent) {
  if (event.key === 'Escape' && settingsOpen.value) closeSettings(true)
}

onMounted(() => {
  document.addEventListener('pointerdown', onDocumentPointerDown)
  document.addEventListener('keydown', onDocumentKeydown)
})

onBeforeUnmount(() => {
  document.removeEventListener('pointerdown', onDocumentPointerDown)
  document.removeEventListener('keydown', onDocumentKeydown)
})
</script>

<template>
  <header class="agent-header">
    <div class="left">
      <div class="agent-block">
        <button
          class="agent-trigger"
          type="button"
          :title="selectorLabel"
          :aria-label="selectorLabel"
          aria-haspopup="dialog"
          :aria-busy="loading"
          :disabled="loading"
          @click="openAgents"
        >
          <span class="agent-name">{{ agentName }}</span>
          <svg
            class="chevron"
            :class="{ spinning: loading }"
            viewBox="0 0 24 24"
            width="16"
            height="16"
            fill="none"
            stroke="currentColor"
            stroke-width="1.8"
            stroke-linecap="round"
            stroke-linejoin="round"
            aria-hidden="true"
          >
            <path d="m6 9 6 6 6-6" />
          </svg>
        </button>

        <span class="status" :class="statusTone" role="status">
          <i class="dot" aria-hidden="true" />
          <span>{{ statusText }}</span>
        </span>
      </div>
    </div>

    <div class="right">
      <el-select
        v-if="models.length"
        :model-value="modelId"
        class="model-picker"
        size="small"
        clearable
        placeholder="Agent 默认模型"
        :disabled="modelDisabled"
        @update:model-value="emit('update:model-id', String($event || ''))"
      >
        <el-option
          v-for="model in models"
          :key="model.id"
          :label="model.display_name || model.name"
          :value="model.id"
        />
      </el-select>
      <button
        v-if="canStop"
        class="icon-btn stop-btn"
        type="button"
        title="停止生成"
        aria-label="停止生成"
        :disabled="!connected"
        @click="stopGeneration"
      >
        <svg
          viewBox="0 0 24 24"
          width="18"
          height="18"
          fill="currentColor"
          aria-hidden="true"
        >
          <rect x="7" y="7" width="10" height="10" rx="1.6" />
        </svg>
        <span>停止</span>
      </button>

      <button
        class="icon-btn files-btn"
        :class="{ active: rightOpen }"
        type="button"
        title="文件"
        aria-label="打开文件面板"
        :aria-pressed="rightOpen"
        @click="emit('toggle-files')"
      >
        <svg
          viewBox="0 0 24 24"
          width="18"
          height="18"
          fill="none"
          stroke="currentColor"
          stroke-width="1.8"
          stroke-linecap="round"
          stroke-linejoin="round"
          aria-hidden="true"
        >
          <path d="M14 3H7a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V8z" />
          <path d="M14 3v5h5" />
        </svg>
        <span class="count">{{ artifactCount }}</span>
      </button>

      <div ref="moreRef" class="more">
        <button
          ref="moreButtonRef"
          class="icon-btn more-btn"
          :class="{ active: settingsOpen }"
          type="button"
          title="更多"
          aria-label="更多选项"
          aria-haspopup="menu"
          :aria-expanded="settingsOpen"
          @click="toggleSettings"
        >
          <svg viewBox="0 0 24 24" width="18" height="18" fill="currentColor" aria-hidden="true">
            <circle cx="5" cy="12" r="1.6" />
            <circle cx="12" cy="12" r="1.6" />
            <circle cx="19" cy="12" r="1.6" />
          </svg>
        </button>

        <div v-if="settingsOpen" class="menu" role="menu" @keydown="onMenuKeydown">
          <button
            ref="accountRef"
            class="menu-item"
            type="button"
            role="menuitem"
            @click="chooseSettings('account')"
          >
            账户设置
          </button>
          <button
            ref="agentsRef"
            class="menu-item"
            type="button"
            role="menuitem"
            @click="chooseSettings('agents')"
          >
            Agent 实例
          </button>
        </div>
      </div>
    </div>
  </header>
</template>

<style scoped>
.agent-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  height: 56px;
  min-height: 56px;
  padding: 0 16px;
  background: var(--bg);
  border-bottom: 1px solid var(--border);
  position: relative;
  z-index: 20;
}

.left {
  display: flex;
  align-items: center;
  min-width: 0;
  flex: 1 1 auto;
}

.agent-block {
  display: flex;
  align-items: center;
  gap: 10px;
  min-width: 0;
}

.agent-trigger {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  max-width: 360px;
  height: 32px;
  margin-left: -8px;
  padding: 0 8px;
  border: 1px solid transparent;
  border-radius: var(--radius-sm);
  background: transparent;
  color: var(--text);
  font: inherit;
  font-size: 14px;
  font-weight: 600;
  cursor: pointer;
}

.agent-trigger:hover:not(:disabled) {
  background: var(--surface);
}

.agent-trigger:disabled {
  cursor: progress;
  color: var(--muted);
}

.agent-name {
  overflow: hidden;
  white-space: nowrap;
  text-overflow: ellipsis;
}

.chevron {
  flex: 0 0 auto;
  color: var(--muted);
}

.chevron.spinning {
  animation: chevron-pulse 1s ease-in-out infinite;
}

.status {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  flex: 0 0 auto;
  font-size: 12px;
  color: var(--muted);
  white-space: nowrap;
}

.dot {
  width: 7px;
  height: 7px;
  border-radius: 50%;
  background: var(--placeholder);
}

.status.online .dot,
.status.idle .dot {
  background: var(--success);
}

.status.generating .dot,
.status.busy .dot,
.status.running .dot,
.status.live .dot {
  background: var(--accent);
  animation: status-pulse 1.6s ease-out infinite;
}

.status.queued .dot,
.status.warning .dot {
  background: var(--warning);
}

.status.done .dot {
  background: var(--success);
}

.status.error .dot {
  background: var(--danger);
}

.status.offline .dot,
.status.unknown .dot {
  background: var(--placeholder);
}

.right {
  display: flex;
  align-items: center;
  gap: 4px;
  flex: 0 0 auto;
}

.icon-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 5px;
  min-width: 32px;
  height: 32px;
  padding: 0 8px;
  border: 1px solid transparent;
  border-radius: var(--radius-sm);
  background: transparent;
  color: var(--muted);
  font: inherit;
  font-size: 12px;
  font-variant-numeric: tabular-nums;
  cursor: pointer;
}

.icon-btn:hover:not(:disabled) {
  background: var(--surface);
  color: var(--text);
}

.icon-btn.active {
  background: var(--surface);
  border-color: var(--border);
  color: var(--text);
}

.icon-btn:disabled {
  cursor: not-allowed;
  opacity: 0.5;
}

.stop-btn {
  color: var(--danger);
}

.stop-btn:hover:not(:disabled) {
  background: color-mix(in srgb, var(--danger) 8%, var(--bg));
  color: var(--danger);
}

.count {
  min-width: 1ch;
  text-align: center;
}

.more {
  position: relative;
}

.menu {
  position: absolute;
  top: calc(100% + 6px);
  right: 0;
  z-index: 30;
  width: 168px;
  padding: 4px;
  background: var(--bg);
  border: 1px solid var(--border);
  border-radius: var(--radius-sm);
  box-shadow: 0 4px 16px rgba(15, 23, 42, 0.08);
}

.menu-item {
  display: block;
  width: 100%;
  height: 34px;
  padding: 0 10px;
  border: 0;
  border-radius: 6px;
  background: transparent;
  color: var(--text);
  font: inherit;
  font-size: 13px;
  text-align: left;
  cursor: pointer;
}

.menu-item:hover,
.menu-item:focus-visible {
  background: var(--surface);
}

.agent-trigger:focus-visible,
.icon-btn:focus-visible,
.menu-item:focus-visible {
  outline: 2px solid var(--accent);
  outline-offset: 1px;
}

@keyframes status-pulse {
  0% {
    box-shadow: 0 0 0 0 color-mix(in srgb, var(--accent) 45%, transparent);
  }
  70% {
    box-shadow: 0 0 0 5px transparent;
  }
  100% {
    box-shadow: 0 0 0 0 transparent;
  }
}

@keyframes chevron-pulse {
  0%,
  100% {
    opacity: 0.4;
  }
  50% {
    opacity: 1;
  }
}

@media (prefers-reduced-motion: reduce) {
  .status .dot,
  .chevron.spinning {
    animation: none;
  }
}
.model-picker {
  width: 154px;
}

@media (max-width: 720px) {
  .model-picker {
    width: 124px;
  }
}
</style>
