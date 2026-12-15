<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { sanitizeHtmlArtifact } from './sanitizeHtmlArtifact'
import type { PreviewRenderProps } from '../preview/types'

const props = defineProps<PreviewRenderProps>()
const source = ref('')
const error = ref('')
const loaded = ref(false)
let token = 0

const srcDoc = computed(() => sanitizeHtmlArtifact(source.value))

async function decode(blob: Blob) {
  const current = ++token
  error.value = ''
  source.value = ''
  loaded.value = false
  try {
    const value = await blob.text()
    if (current !== token) return
    source.value = value
    loaded.value = true
  } catch (err) {
    if (current === token) {
      error.value = err instanceof Error && /[\u4e00-\u9fff]/.test(err.message)
        ? err.message
        : '文件加载失败'
    }
  }
}

watch(() => props.blob, (blob) => void decode(blob), { immediate: true })
onBeforeUnmount(() => {
  token += 1
})
</script>

<template>
  <div class="artifact-html">
    <div v-if="error" class="renderer-error">{{ error }}</div>
    <iframe
      v-else-if="srcDoc"
      class="html-frame"
      title="HTML 文件预览"
      sandbox=""
      referrerpolicy="no-referrer"
      :srcdoc="srcDoc"
    />
    <div v-else-if="loaded" class="renderer-empty">文件内容为空</div>
  </div>
</template>

<style scoped>
.artifact-html {
  width: 100%;
  height: 100%;
  min-height: 160px;
  background: var(--app-surface, #fff);
}

.html-frame {
  display: block;
  width: 100%;
  height: 100%;
  min-height: 320px;
  border: 0;
  background: var(--app-surface, #fff);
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
