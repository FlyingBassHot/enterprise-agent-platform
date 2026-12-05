<script setup lang="ts">
import { onBeforeUnmount, ref, watch } from 'vue'
import MarkdownRenderer from '@/components/renderers/MarkdownRenderer.vue'
import { artifactsApi } from '@/api/platform'
import type { ArtifactInfo } from '@/types/api'

const props = defineProps<{ artifact: ArtifactInfo }>()
const loading = ref(false)
const error = ref('')
const text = ref('')
const showSource = ref(false)
let token = 0
let controller: AbortController | null = null

function describe(errorValue: unknown): string {
  return errorValue instanceof Error ? errorValue.message : '文件加载失败'
}

async function load() {
  const current = ++token
  controller?.abort()
  controller = new AbortController()
  loading.value = true
  error.value = ''
  text.value = ''
  showSource.value = false
  try {
    const blob = await artifactsApi.preview(props.artifact.id, controller.signal)
    if (current !== token) return
    text.value = await blob.text()
  } catch (err) {
    if (current === token) error.value = describe(err)
  } finally {
    if (current === token) loading.value = false
  }
}

watch(
  () => [props.artifact.id, props.artifact.version] as const,
  () => void load(),
  { immediate: true },
)

onBeforeUnmount(() => {
  token += 1
  controller?.abort()
  controller = null
})
</script>

<template>
  <div v-loading="loading" class="artifact-md">
    <div v-if="error" class="renderer-error">{{ error }}</div>
    <template v-else-if="text">
      <div class="renderer-toolbar">
        <button type="button" class="source-toggle" @click="showSource = !showSource">
          {{ showSource ? '预览' : '查看源文' }}
        </button>
      </div>
      <pre v-if="showSource" class="source-view">{{ text }}</pre>
      <MarkdownRenderer v-else class="md-preview" :content="text" />
    </template>
    <div v-else-if="!loading" class="renderer-empty">文件内容为空</div>
  </div>
</template>

<style scoped>
.artifact-md {
  height: 100%;
  min-height: 160px;
  overflow: auto;
  padding: 14px 16px;
  background: #fff;
}

.renderer-toolbar {
  display: flex;
  justify-content: flex-end;
  margin-bottom: 6px;
}

.source-toggle {
  border: 1px solid var(--app-border);
  border-radius: 6px;
  background: #fff;
  color: var(--app-muted);
  font-size: 11px;
  padding: 3px 9px;
  cursor: pointer;
}

.source-view {
  margin: 0;
  padding: 12px;
  border: 1px solid var(--app-border);
  border-radius: 8px;
  background: #f8fafc;
  font-size: 12px;
  white-space: pre-wrap;
  word-break: break-word;
}

.renderer-error {
  color: var(--el-color-danger);
  font-size: 12px;
  padding: 12px;
}

.renderer-empty {
  padding: 20px;
  text-align: center;
  color: var(--app-muted);
  font-size: 12px;
}
</style>
