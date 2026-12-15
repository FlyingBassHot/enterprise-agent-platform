<script setup lang="ts">
import { ref } from 'vue'

withDefaults(
  defineProps<{
    fullscreen?: boolean
    fill?: boolean
    ariaLabel?: string
  }>(),
  { fullscreen: false, fill: false, ariaLabel: '文件预览' },
)

const root = ref<HTMLElement | null>(null)

function focus() {
  root.value?.focus()
}

defineExpose({ focus })
</script>

<template>
  <section
    ref="root"
    class="preview-container"
    :class="{ 'is-fullscreen': fullscreen, 'is-fill': fill }"
    :role="fullscreen ? 'dialog' : 'region'"
    :aria-modal="fullscreen ? 'true' : undefined"
    :aria-label="ariaLabel"
    tabindex="-1"
  >
    <header v-if="$slots.header || $slots['header-actions']" class="pv-head">
      <div class="pv-head-main">
        <slot name="header" />
      </div>
      <div v-if="$slots['header-actions']" class="pv-head-actions">
        <slot name="header-actions" />
      </div>
    </header>
    <slot name="toolbar" />
    <div class="pv-body">
      <slot />
    </div>
  </section>
</template>

<style scoped>
.preview-container {
  --pv-border: var(--app-border, var(--border, #e1e9f1));
  --pv-muted: var(--app-muted, var(--muted, #63788d));
  --pv-soft: var(--app-soft, var(--surface, #eef3f8));
  --pv-hover: var(--app-hover, var(--hover, #eaf1f7));
  display: flex;
  flex-direction: column;
  min-width: 0;
  min-height: 0;
  color: var(--app-text, var(--text, #18222e));
  outline: none;
}

.preview-container.is-fill {
  height: 100%;
}

.preview-container.is-fullscreen {
  position: fixed;
  inset: 0;
  z-index: 3000;
  width: auto;
  height: auto;
  padding: 18px 22px;
  background: var(--app-bg, var(--bg, #f3f7fb));
  border-radius: 0;
}

.pv-head {
  display: flex;
  flex: 0 0 auto;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 10px 14px;
  border-bottom: 1px solid var(--pv-border);
}

.pv-head-main {
  display: flex;
  align-items: center;
  gap: 10px;
  min-width: 0;
  flex: 1 1 auto;
}

.pv-head-actions {
  display: flex;
  flex: 0 0 auto;
  align-items: center;
  gap: 8px;
}

.pv-body {
  display: flex;
  flex: 1 1 auto;
  flex-direction: column;
  min-height: 0;
  overflow: auto;
}

.preview-container:not(.is-fill):not(.is-fullscreen) .pv-body {
  max-height: 72vh;
  min-height: 180px;
}

.pv-body > :deep(*) {
  flex: 1 1 auto;
  min-height: 0;
}
</style>
