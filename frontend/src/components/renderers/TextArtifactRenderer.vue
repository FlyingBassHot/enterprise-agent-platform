<script setup lang="ts">
import { onBeforeUnmount, ref, watch } from 'vue'
import type { PreviewRenderProps } from '../preview/types'

const props = defineProps<PreviewRenderProps>()
const text = ref('')
const error = ref('')
const loaded = ref(false)
let token = 0

async function decode(blob: Blob) {
  const current = ++token
  text.value = ''
  error.value = ''
  loaded.value = false
  try {
    const value = await blob.text()
    if (current !== token) return
    text.value = value
    loaded.value = true
  } catch (err) {
    if (current === token) {
      error.value = err instanceof Error && /[\u4e00-\u9fff]/.test(err.message)
        ? err.message
        : '文本加载失败'
    }
  }
}

watch(() => props.blob, (blob) => void decode(blob), { immediate: true })
onBeforeUnmount(() => {
  token += 1
})
</script>

<template>
  <div class="text-artifact">
    <div v-if="error" class="renderer-error">{{ error }}</div>
    <pre v-else-if="loaded" class="text-body">{{ text }}</pre>
  </div>
</template>

<style scoped>
.text-artifact {
  height: 100%;
  min-height: 0;
  overflow: auto;
  background: var(--app-surface, #fff);
  color: var(--app-text, #263244);
}

.text-body {
  margin: 0;
  padding: 16px 18px;
  color: inherit;
  font: 12.5px/1.65 'JetBrains Mono', 'SFMono-Regular', Consolas, monospace;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}

.renderer-error {
  color: var(--el-color-danger, #c45656);
  font-size: 12px;
  padding: 12px;
}
</style>
