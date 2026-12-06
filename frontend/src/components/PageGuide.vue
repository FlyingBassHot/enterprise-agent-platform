<script setup lang="ts">
import { ref } from 'vue'

const props = withDefaults(
  defineProps<{
    title?: string
    defaultOpen?: boolean
  }>(),
  { title: '使用说明', defaultOpen: true },
)

const open = ref(props.defaultOpen)
</script>

<template>
  <section class="page-guide" :class="{ 'is-collapsed': !open }">
    <button
      type="button"
      class="page-guide__toggle"
      :aria-expanded="open"
      @click="open = !open"
    >
      <span class="page-guide__title">{{ title }}</span>
      <span class="page-guide__action">{{ open ? '收起' : '展开' }}</span>
    </button>
    <div v-show="open" class="page-guide__body">
      <slot />
    </div>
  </section>
</template>

<style>
.page-guide {
  background: #f7f9ff;
  border: 1px solid var(--app-border);
  border-radius: 14px;
  overflow: hidden;
}

.page-guide__toggle {
  display: flex;
  width: 100%;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 11px 16px;
  border: 0;
  background: transparent;
  color: var(--app-text);
  font: inherit;
  text-align: left;
  cursor: pointer;
}

.page-guide__toggle:focus-visible {
  outline: 2px solid var(--el-color-primary);
  outline-offset: -2px;
}

.page-guide__title {
  font-size: 13px;
  font-weight: 650;
}

.page-guide__title::before {
  content: 'i';
  display: inline-grid;
  place-items: center;
  width: 17px;
  height: 17px;
  margin-right: 8px;
  border-radius: 50%;
  background: var(--el-color-primary);
  color: #fff;
  font-size: 11px;
  font-weight: 700;
  vertical-align: 1px;
}

.page-guide__action {
  flex: none;
  color: var(--el-color-primary);
  font-size: 12px;
}

.page-guide__body {
  padding: 0 16px 13px 41px;
  color: var(--app-muted);
  font-size: 12.5px;
  line-height: 1.7;
}

.page-guide__body :where(p) {
  margin: 0 0 8px;
}

.page-guide__body :where(p:last-child),
.page-guide__body :where(ul:last-child),
.page-guide__body :where(table:last-child) {
  margin-bottom: 0;
}

.page-guide__body :where(ul) {
  margin: 0 0 8px;
  padding-left: 18px;
}

.page-guide__body :where(li) {
  margin: 3px 0;
}

.page-guide__body :where(strong) {
  color: var(--app-text);
  font-weight: 600;
}

.page-guide__body :where(code) {
  padding: 1px 5px;
  border-radius: 4px;
  background: rgba(47, 107, 255, 0.08);
  color: #1f4fd8;
  font-family: 'JetBrains Mono', 'SFMono-Regular', Consolas, monospace;
  font-size: 11.5px;
  word-break: break-word;
}

.page-guide__body :where(table) {
  margin: 6px 0 8px;
  border-collapse: collapse;
  font-size: 12px;
}

.page-guide__body :where(th),
.page-guide__body :where(td) {
  border: 1px solid var(--app-border);
  padding: 4px 8px;
  text-align: left;
  vertical-align: top;
}

.page-guide__body :where(th) {
  background: #eef3ff;
  color: var(--app-text);
  font-weight: 600;
  white-space: nowrap;
}
</style>
