<script setup lang="ts">
import { nextTick, onBeforeUnmount, ref, watch } from 'vue'
import type { FileAction } from './fileActions'

const props = defineProps<{
  open: boolean
  x: number
  y: number
  items: FileAction[]
}>()

const emit = defineEmits<{
  select: [key: FileAction['key']]
  close: []
}>()

const menuRef = ref<HTMLElement | null>(null)
const position = ref({ left: 0, top: 0 })

function place() {
  const node = menuRef.value
  if (!node) return
  const rect = node.getBoundingClientRect()
  position.value = {
    left: Math.max(8, Math.min(props.x, window.innerWidth - rect.width - 8)),
    top: Math.max(8, Math.min(props.y, window.innerHeight - rect.height - 8)),
  }
}

function focusFirst() {
  menuRef.value?.querySelector<HTMLButtonElement>('button:not(:disabled)')?.focus()
}

function onPointerDown(event: PointerEvent) {
  if (menuRef.value?.contains(event.target as Node)) return
  emit('close')
}

function onKeydown(event: KeyboardEvent) {
  if (event.key === 'Escape') {
    emit('close')
    return
  }
  if (event.key !== 'ArrowDown' && event.key !== 'ArrowUp') return
  event.preventDefault()
  const buttons = Array.from(
    menuRef.value?.querySelectorAll<HTMLButtonElement>('button:not(:disabled)') || [],
  )
  if (!buttons.length) return
  const index = buttons.indexOf(document.activeElement as HTMLButtonElement)
  const next = event.key === 'ArrowDown' ? index + 1 : index - 1
  buttons[(next + buttons.length) % buttons.length]?.focus()
}

function detach() {
  document.removeEventListener('pointerdown', onPointerDown, true)
  document.removeEventListener('keydown', onKeydown, true)
  window.removeEventListener('resize', place)
  window.removeEventListener('scroll', place, true)
}

watch(
  () => props.open,
  async (open) => {
    if (!open) {
      detach()
      return
    }
    position.value = { left: props.x, top: props.y }
    await nextTick()
    place()
    focusFirst()
    document.addEventListener('pointerdown', onPointerDown, true)
    document.addEventListener('keydown', onKeydown, true)
    window.addEventListener('resize', place)
    window.addEventListener('scroll', place, true)
  },
)

onBeforeUnmount(detach)

function choose(key: FileAction['key']) {
  emit('select', key)
  emit('close')
}
</script>

<template>
  <Teleport to="body">
    <div
      v-if="open"
      ref="menuRef"
      class="file-menu"
      role="menu"
      :style="{ left: `${position.left}px`, top: `${position.top}px` }"
      @pointerdown.stop
      @contextmenu.prevent
    >
      <button
        v-for="item in items"
        :key="item.key"
        type="button"
        role="menuitem"
        class="file-menu-item"
        :class="{ danger: item.danger }"
        @click="choose(item.key)"
      >
        <el-icon><component :is="item.icon" /></el-icon>
        <span>{{ item.label }}</span>
      </button>
      <p v-if="!items.length" class="file-menu-empty">没有可用操作</p>
    </div>
  </Teleport>
</template>

<style scoped>
.file-menu {
  position: fixed;
  z-index: 3000;
  min-width: 176px;
  padding: 4px;
  border: 1px solid var(--border);
  border-radius: 8px;
  background: var(--bg);
  box-shadow: 0 12px 32px rgba(15, 23, 42, 0.16);
}

.file-menu-item {
  display: flex;
  align-items: center;
  gap: 8px;
  width: 100%;
  height: 30px;
  padding: 0 8px;
  border: 0;
  border-radius: 5px;
  background: transparent;
  color: var(--text);
  font: inherit;
  font-size: 12.5px;
  text-align: left;
  cursor: pointer;
}

.file-menu-item:hover,
.file-menu-item:focus-visible {
  background: var(--hover);
  outline: none;
}

.file-menu-item .el-icon {
  color: var(--muted);
  font-size: 14px;
}

.file-menu-item.danger,
.file-menu-item.danger .el-icon {
  color: var(--danger);
}

.file-menu-empty {
  margin: 0;
  padding: 8px;
  color: var(--muted);
  font-size: 12px;
}
</style>
