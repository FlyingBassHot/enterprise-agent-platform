<script setup lang="ts">
import { computed } from 'vue'
import { formatBytes } from '@shared/utils/format'

const props = defineProps<{
  used: number
  quota: number
  fileCount?: number | null
}>()

const percent = computed(() => {
  if (!props.quota || props.quota <= 0) return 0
  return Math.max(0, Math.min(100, (props.used / props.quota) * 100))
})

const tone = computed(() => {
  if (percent.value >= 90) return '#dc4446'
  if (percent.value >= 70) return '#e6a23c'
  return '#2f6bff'
})

const unlimited = computed(() => !props.quota || props.quota <= 0)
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
    <el-progress
      v-if="!unlimited"
      :percentage="Number(percent.toFixed(1))"
      :stroke-width="8"
      :show-text="false"
      :color="tone"
    />
    <div class="quota-foot">
      <span>{{ unlimited ? '未设置配额上限' : `已使用 ${percent.toFixed(1)}%` }}</span>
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
}

.quota-value {
  font-size: 11.5px;
  color: var(--app-muted);
  text-align: right;
}

.quota-foot {
  display: flex;
  justify-content: space-between;
  gap: 10px;
  font-size: 10.5px;
  color: var(--app-muted);
}
</style>
