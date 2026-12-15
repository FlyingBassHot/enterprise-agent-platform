<script setup lang="ts">
import { computed } from 'vue'
import type { PreviewRenderProps } from '../preview/types'

const props = defineProps<PreviewRenderProps>()

const formatLabel = computed(() => {
  const value = (props.rawFormat || props.format || '').trim()
  return (value || 'unknown').toUpperCase()
})

const sizeLabel = computed(() => formatBytes(props.blob?.size ?? 0))

function formatBytes(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes <= 0) return '0 B'
  if (bytes < 1024) return `${bytes} B`
  const units = ['KB', 'MB', 'GB', 'TB']
  let value = bytes / 1024
  let index = 0
  while (value >= 1024 && index < units.length - 1) {
    value /= 1024
    index += 1
  }
  return `${value.toFixed(value >= 10 ? 1 : 2)} ${units[index]}`
}
</script>

<template>
  <div class="artifact-info">
    <div class="info-card">
      <div class="info-badge">{{ formatLabel }}</div>
      <div class="info-name" :title="filename || '未命名文件'">
        {{ filename || '未命名文件' }}
      </div>
      <dl class="info-meta">
        <div>
          <dt>格式</dt>
          <dd>{{ formatLabel }}</dd>
        </div>
        <div>
          <dt>大小</dt>
          <dd>{{ sizeLabel }}</dd>
        </div>
      </dl>
      <p class="info-note">不支持在线预览，请下载查看</p>
    </div>
  </div>
</template>

<style scoped>
.artifact-info {
  display: flex;
  align-items: center;
  justify-content: center;
  height: 100%;
  min-height: 160px;
  padding: 24px;
  background: var(--app-bg, #f3f7fb);
  color: var(--app-text, #152436);
}

.info-card {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 10px;
  width: min(360px, 100%);
  padding: 24px 20px;
  border: 1px solid var(--app-border, #e1e9f1);
  border-radius: 12px;
  background: var(--app-surface, #fff);
  text-align: center;
}

.info-badge {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  min-width: 54px;
  padding: 6px 12px;
  border-radius: 8px;
  background: var(--app-bg, #f3f7fb);
  color: var(--el-color-primary, #1f6fa8);
  font-size: 12px;
  font-weight: 700;
  letter-spacing: 0.04em;
}

.info-name {
  max-width: 100%;
  font-size: 13px;
  font-weight: 600;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.info-meta {
  display: flex;
  gap: 18px;
  margin: 0;
  padding: 0;
  color: var(--app-muted, #63788d);
  font-size: 12px;
}

.info-meta div {
  display: flex;
  gap: 6px;
}

.info-meta dt,
.info-meta dd {
  margin: 0;
}

.info-meta dt {
  color: var(--app-muted, #63788d);
}

.info-note {
  margin: 2px 0 0;
  color: var(--app-muted, #63788d);
  font-size: 12px;
}
</style>
