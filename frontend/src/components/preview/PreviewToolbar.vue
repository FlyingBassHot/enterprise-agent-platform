<script setup lang="ts">
import type { PreviewAction, PreviewSibling } from './types'

withDefaults(
  defineProps<{
    actions: PreviewAction[]
    siblings?: PreviewSibling[]
    activeId?: string
  }>(),
  { siblings: () => [], activeId: '' },
)

const emit = defineEmits<{ select: [id: string] }>()

async function run(action: PreviewAction) {
  if (action.disabled) return
  try {
    await action.handler()
  } catch (error) {
    console.error('preview toolbar action failed', action.key, error)
  }
}

function select(id: string) {
  if (typeof id === 'string' && id) emit('select', id)
}
</script>

<template>
  <div class="preview-toolbar">
    <div class="pv-actions">
      <button
        v-for="action in actions"
        :key="action.key"
        type="button"
        class="pv-action"
        :class="{ 'is-active': action.active }"
        :disabled="action.disabled"
        :title="action.title || action.label"
        :aria-label="action.title || action.label"
        :aria-pressed="action.active === undefined ? undefined : Boolean(action.active)"
        @click="run(action)"
      >
        <el-icon v-if="action.icon" class="pv-action-icon">
          <component :is="action.icon" />
        </el-icon>
        <span v-else class="pv-action-label">{{ action.label }}</span>
      </button>
    </div>
    <div v-if="siblings.length > 1" class="pv-siblings">
      <el-select
        :model-value="activeId"
        size="small"
        class="pv-sibling-select"
        aria-label="切换文件"
        :title="`切换文件（共 ${siblings.length} 个）`"
        @change="select"
      >
        <el-option
          v-for="item in siblings"
          :key="item.id"
          :label="item.label"
          :value="item.id"
        />
      </el-select>
    </div>
  </div>
</template>

<style scoped>
.preview-toolbar {
  --pv-border: var(--app-border, var(--border, #e1e9f1));
  --pv-muted: var(--app-muted, var(--muted, #63788d));
  --pv-soft: var(--app-soft, var(--surface, #eef3f8));
  --pv-hover: var(--app-hover, var(--hover, #eaf1f7));
  display: flex;
  flex: 0 0 auto;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  padding: 6px 12px;
  border-bottom: 1px solid var(--pv-border);
  background: var(--app-surface, var(--bg, #ffffff));
}

.pv-actions {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 2px;
  min-width: 0;
}

.pv-action {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  min-width: 28px;
  height: 28px;
  padding: 0 6px;
  border: 0;
  border-radius: 7px;
  background: transparent;
  color: var(--pv-muted);
  font: inherit;
  font-size: 12px;
  cursor: pointer;
}

.pv-action:hover:not(:disabled),
.pv-action.is-active {
  background: var(--pv-hover);
  color: var(--el-color-primary, var(--app-text, currentColor));
}

.pv-action:disabled {
  opacity: 0.45;
  cursor: not-allowed;
}

.pv-action-icon {
  font-size: 15px;
}

.pv-siblings {
  display: flex;
  flex: 0 1 auto;
  align-items: center;
  min-width: 0;
}

.pv-sibling-select {
  width: 170px;
  max-width: 46vw;
}

@media (max-width: 640px) {
  .preview-toolbar {
    flex-wrap: wrap;
  }

  .pv-sibling-select {
    width: 150px;
  }
}
</style>
