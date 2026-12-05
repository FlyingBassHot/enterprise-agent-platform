<script setup lang="ts">
import { computed } from 'vue'
import { formatBytes } from '@shared/utils/format'

const props = defineProps<{
  used: number
  quota: number
  fileCount?: number | null
}>()

const unlimited = computed(() => !props.quota || props.quota <= 0)

const percent = computed(() => {
  if (unlimited.value) return 0
  return Math.max(0, Math.min(100, (props.used / props.quota) * 100))
})

const percentLabel = computed(() => `${percent.value.toFixed(1)}%`)

const tone = computed(() => {
  if (percent.value >= 90) return 'var(--danger)'
  if (percent.value >= 70) return 'var(--warning)'
  return 'var(--accent)'
})
</script>

<template>
  <div class="quota-bar">
    <div class="quota-head">
      <span class="quota-label">存储配额</span>
      <span class="quota-value">
        {{ formatBytes(used) }}
        <template v-if="!unlimited"> / {{ formatBytes(quota) }}</template>
        <template v-else> · 未限制</template>
      </span>
    </div>
    <div
      class="quota-track"
      role="progressbar"
      aria-label="已用存储空间"
      :aria-valuemin="0"
      :aria-valuemax="100"
      :aria-valuenow="Math.round(percent)"
    >
      <span
        class="quota-fill"
        :style="{ width: unlimited ? '100%' : percentLabel, background: unlimited ? 'var(--border)' : tone }"
      />
    </div>
    <div class="quota-foot">
      <span>{{ unlimited ? '未设置配额上限' : `已使用 ${percentLabel}` }}</span>
      <span v-if="fileCount !== null && fileCount !== undefined">{{ fileCount }} 个文件</span>
    </div>
  </div>
</template>

<style scoped>
.quota-bar {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.quota-head {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 10px;
}

.quota-label {
  font-size: 12.5px;
  font-weight: 650;
  color: var(--text);
}

.quota-value {
  font-size: 11.5px;
  color: var(--muted);
  text-align: right;
  font-variant-numeric: tabular-nums;
}

.quota-track {
  height: 6px;
  border-radius: 999px;
  background: var(--surface);
  overflow: hidden;
}

.quota-fill {
  display: block;
  height: 100%;
  border-radius: inherit;
  transition: width 0.2s ease;
}

.quota-foot {
  display: flex;
  justify-content: space-between;
  gap: 10px;
  font-size: 10.5px;
  color: var(--muted);
}
</style>
