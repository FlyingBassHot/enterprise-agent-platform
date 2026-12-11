<script setup lang="ts">
import { onBeforeUnmount, ref, watch } from 'vue'
import { artifactsApi } from '@/api/platform'
import type { ArtifactInfo } from '@/types/api'

const props = defineProps<{ artifact: ArtifactInfo }>()
const text = ref('')
const error = ref('')
const loading = ref(false)
let controller: AbortController | null = null

async function load() {
  controller?.abort()
  controller = new AbortController()
  const current = controller
  text.value = ''
  error.value = ''
  loading.value = true
  try {
    const blob = await artifactsApi.preview(props.artifact.id, current.signal)
    if (controller === current) text.value = await blob.text()
  } catch (err) {
    if (controller === current && !current.signal.aborted) {
      error.value = err instanceof Error && /[\u4e00-\u9fff]/.test(err.message) ? err.message : '文本加载失败'
    }
  } finally {
    if (controller === current) loading.value = false
  }
}

watch(() => [props.artifact.id, props.artifact.version], load, { immediate: true })
onBeforeUnmount(() => controller?.abort())
</script>

<template>
  <div class="text-artifact">
    <div v-if="loading" class="text-state">加载中…</div>
    <div v-else-if="error" class="text-state error">{{ error }}</div>
    <pre v-else class="text-body">{{ text }}</pre>
  </div>
</template>

<style scoped>
.text-artifact {
  height: 100%;
  min-height: 0;
  overflow: auto;
  background: #fbfcfe;
}
.text-body {
  margin: 0;
  padding: 16px 18px;
  color: #263244;
  font: 12.5px/1.65 'JetBrains Mono', 'SFMono-Regular', Consolas, monospace;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}
.text-state {
  padding: 24px;
  color: var(--app-muted);
  font-size: 12px;
}
.text-state.error {
  color: #c45656;
}
</style>
