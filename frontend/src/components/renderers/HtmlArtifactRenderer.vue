<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { artifactsApi } from '@/api/platform'
import type { ArtifactInfo } from '@/types/api'
import { sanitizeHtmlArtifact } from '@/components/renderers/sanitizeHtmlArtifact'

const props = defineProps<{ artifact: ArtifactInfo }>()
const loading = ref(false)
const error = ref('')
const html = ref('')
let token = 0
let controller: AbortController | null = null

const srcDoc = computed(() => sanitizeHtmlArtifact(html.value))

async function load() {
  const current = ++token
  controller?.abort()
  controller = new AbortController()
  loading.value = true
  error.value = ''
  html.value = ''
  try {
    const blob = await artifactsApi.preview(props.artifact.id, controller.signal)
    if (current !== token) return
    html.value = await blob.text()
  } catch (err) {
    if (current === token)
      error.value = err instanceof Error && /[\u4e00-\u9fff]/.test(err.message) ? err.message : '文件加载失败'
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
  <div v-loading="loading" class="artifact-html">
    <div v-if="error" class="renderer-error">{{ error }}</div>
    <iframe
      v-else-if="srcDoc"
      class="html-frame"
      title="HTML 文件预览"
      sandbox=""
      referrerpolicy="no-referrer"
      :srcdoc="srcDoc"
    />
    <div v-else-if="!loading" class="renderer-empty">文件内容为空</div>
  </div>
</template>

<style scoped>
.artifact-html {
  height: 100%;
  min-height: 160px;
  background: #fff;
}

.html-frame {
  width: 100%;
  height: 100%;
  min-height: 320px;
  border: 0;
  background: #fff;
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
