<script setup lang="ts">
import { computed } from 'vue'
import { describeApproval } from '@/utils/approvalView'

const props = defineProps<{
  toolName: string
  arguments: Record<string, unknown> | null
}>()

const view = computed(() => describeApproval(props.toolName, props.arguments))
</script>

<template>
  <div class="approval-details">
    <div class="summary-title">{{ view.title }}</div>

    <div v-if="view.fields.length" class="summary-fields">
      <div v-for="field in view.fields" :key="field.label" class="summary-row">
        <span class="summary-label">{{ field.label }}</span>
        <span class="summary-value" :class="{ mono: field.mono }">{{ field.value }}</span>
      </div>
    </div>

    <div v-for="preview in view.previews" :key="preview.label" class="text-preview">
      <div class="preview-head">
        <span class="preview-label">{{ preview.label }}</span>
        <span class="preview-meta">
          {{ preview.totalChars.toLocaleString() }} 字符
          <template v-if="preview.truncated"> · 仅展示前 800 字符</template>
        </span>
      </div>
      <pre class="preview-body">{{ preview.text }}</pre>
    </div>

    <el-collapse v-if="view.rawText" class="raw">
      <el-collapse-item title="原始参数（调试用）" name="raw">
        <pre class="raw-body">{{ view.rawText }}</pre>
      </el-collapse-item>
    </el-collapse>
  </div>
</template>

<style scoped>
.approval-details {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.summary-title {
  font-size: 14px;
  font-weight: 650;
  line-height: 1.5;
  color: var(--app-text, var(--text, inherit));
}

.summary-fields {
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding: 10px 12px;
  border: 1px solid var(--app-border, var(--border, #e5e7eb));
  border-radius: 9px;
  background: var(--app-bg, var(--bg, transparent));
}

.summary-row {
  display: flex;
  align-items: flex-start;
  gap: 12px;
  font-size: 12.5px;
  line-height: 1.6;
}

.summary-label {
  flex: 0 0 76px;
  color: var(--app-muted, var(--muted, #667085));
}

.summary-value {
  flex: 1 1 auto;
  min-width: 0;
  overflow-wrap: anywhere;
  font-weight: 550;
}

.mono {
  font-family: var(--font-mono, ui-monospace, SFMono-Regular, Menlo, monospace);
}

.text-preview {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.preview-head {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 8px;
}

.preview-label {
  font-size: 12px;
  font-weight: 600;
}

.preview-meta {
  color: var(--app-muted, var(--muted, #667085));
  font-size: 11px;
}

.preview-body,
.raw-body {
  margin: 0;
  max-height: 220px;
  overflow: auto;
  padding: 10px 12px;
  border: 1px solid var(--app-border, var(--border, #e5e7eb));
  border-radius: 9px;
  background: var(--app-bg, var(--bg, transparent));
  font-family: var(--font-mono, ui-monospace, SFMono-Regular, Menlo, monospace);
  font-size: 12px;
  line-height: 1.6;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}

.raw :deep(.el-collapse-item__header),
.raw :deep(.el-collapse-item__wrap) {
  background: transparent;
  font-size: 12px;
}

.raw :deep(.el-collapse-item__header) {
  color: var(--app-muted, var(--muted, #667085));
}

.raw-body {
  max-height: 260px;
  border: 0;
  padding: 6px 0 0;
}
</style>
