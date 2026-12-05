<script setup lang="ts">
import { computed } from 'vue'
import { Document, Loading, Warning } from '@element-plus/icons-vue'
import type { ArtifactInfo } from '@/types/api'
import { formatBytes } from '@/utils/format'
import { resolveArtifactFormat } from '@/components/artifacts/artifactFormat'

const props = defineProps<{ artifact: ArtifactInfo }>()
const emit = defineEmits<{ open: [artifact: ArtifactInfo] }>()

const formatLabel = computed(() => {
  const value = resolveArtifactFormat(props.artifact.format, props.artifact.filename)
  if (value === 'md') return 'Markdown'
  if (value === 'html') return 'HTML'
  if (value === 'docx') return 'Word'
  if (value === 'pdf') return 'PDF'
  if (value === 'xlsx') return 'Excel'
  return value.toUpperCase() || '文件'
})

const statusLabel = computed(() => {
  switch (props.artifact.status) {
    case 'pending':
    case 'generating':
      return '生成中'
    case 'failed':
      return '生成失败'
    default:
      return '可预览'
  }
})

const clickable = computed(() => props.artifact.status === 'ready')

function open() {
  if (clickable.value) emit('open', props.artifact)
}
</script>

<template>
  <button
    type="button"
    class="artifact-card"
    :class="[artifact.status, { clickable }]"
    :disabled="!clickable"
    :title="artifact.error || artifact.filename"
    @click="open"
  >
    <span class="artifact-icon">
      <el-icon v-if="artifact.status === 'failed'"><Warning /></el-icon>
      <el-icon v-else-if="!clickable" class="spin"><Loading /></el-icon>
      <el-icon v-else><Document /></el-icon>
    </span>
    <span class="artifact-main">
      <span class="artifact-name">{{ artifact.filename }}</span>
      <span class="artifact-meta">
        {{ formatLabel }}
        <template v-if="artifact.size"> · {{ formatBytes(artifact.size) }}</template>
        <template v-if="artifact.version > 1"> · v{{ artifact.version }}</template>
      </span>
      <span v-if="artifact.status === 'failed'" class="artifact-error">
        {{ artifact.error || '文件生成失败' }}
      </span>
    </span>
    <span class="artifact-state" :class="artifact.status">{{ statusLabel }}</span>
  </button>
</template>

<style scoped>
.artifact-card {
  display: flex;
  align-items: center;
  gap: 10px;
  width: min(360px, 100%);
  margin-top: 9px;
  padding: 9px 11px;
  border: 1px solid var(--app-border);
  border-radius: 10px;
  background: #fff;
  text-align: left;
  font: inherit;
  color: inherit;
  cursor: default;
}

.artifact-card.clickable {
  cursor: pointer;
  transition:
    border-color 0.12s ease,
    box-shadow 0.12s ease,
    transform 0.12s ease;
}

.artifact-card.clickable:hover {
  border-color: rgba(47, 107, 255, 0.45);
  box-shadow: 0 3px 10px rgba(47, 107, 255, 0.1);
  transform: translateY(-1px);
}

.artifact-card.failed {
  border-color: rgba(220, 68, 70, 0.35);
  background: #fff8f8;
}

.artifact-icon {
  display: flex;
  align-items: center;
  justify-content: center;
  width: 30px;
  height: 30px;
  flex: 0 0 30px;
  border-radius: 8px;
  background: rgba(47, 107, 255, 0.08);
  color: var(--el-color-primary);
  font-size: 16px;
}

.artifact-card.failed .artifact-icon {
  background: rgba(220, 68, 70, 0.08);
  color: var(--el-color-danger);
}

.spin {
  animation: spin 1.1s linear infinite;
}

.artifact-main {
  display: flex;
  flex-direction: column;
  gap: 2px;
  min-width: 0;
  flex: 1 1 auto;
}

.artifact-name {
  font-size: 12.5px;
  font-weight: 620;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.artifact-meta {
  font-size: 10.5px;
  color: var(--app-muted);
}

.artifact-error {
  font-size: 10.5px;
  color: var(--el-color-danger);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.artifact-state {
  flex: 0 0 auto;
  font-size: 10px;
  padding: 2px 7px;
  border-radius: 999px;
  background: rgba(47, 107, 255, 0.08);
  color: var(--el-color-primary);
}

.artifact-state.failed {
  background: rgba(220, 68, 70, 0.08);
  color: var(--el-color-danger);
}

.artifact-state.generating,
.artifact-state.pending {
  background: rgba(230, 162, 60, 0.12);
  color: #b57a12;
}

@keyframes spin {
  to {
    transform: rotate(360deg);
  }
}
</style>
