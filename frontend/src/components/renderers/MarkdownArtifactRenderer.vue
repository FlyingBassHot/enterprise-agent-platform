<script setup lang="ts">
import { onBeforeUnmount, ref, watch } from 'vue'
import MarkdownRenderer from './MarkdownRenderer.vue'
import type { PreviewRenderProps } from '../preview/types'

const props = defineProps<PreviewRenderProps>()
const text = ref('')
const error = ref('')
const loaded = ref(false)
let token = 0

function describe(errorValue: unknown): string {
  return errorValue instanceof Error ? errorValue.message : '文件加载失败'
}

async function decode(blob: Blob) {
  const current = ++token
  error.value = ''
  text.value = ''
  loaded.value = false
  try {
    const value = await blob.text()
    if (current !== token) return
    text.value = value
    loaded.value = true
  } catch (err) {
    if (current === token) error.value = describe(err)
  }
}

watch(() => props.blob, (blob) => void decode(blob), { immediate: true })
onBeforeUnmount(() => {
  token += 1
})
</script>

<template>
  <div class="artifact-md">
    <div v-if="error" class="renderer-error">{{ error }}</div>
    <MarkdownRenderer v-else-if="text" class="md-preview" :content="text" />
    <div v-else-if="loaded" class="renderer-empty">文件内容为空</div>
  </div>
</template>

<style scoped>
.artifact-md {
  height: 100%;
  min-height: 160px;
  overflow: auto;
  padding: 14px 16px;
  background: var(--app-surface, #fff);
  color: var(--app-text, #1f2937);
}

.renderer-error {
  color: var(--el-color-danger, #c45656);
  font-size: 12px;
  padding: 12px;
}

.renderer-empty {
  padding: 20px;
  text-align: center;
  color: var(--app-muted, #63788d);
  font-size: 12px;
}
</style>
