<script setup lang="ts">
import { onBeforeUnmount, ref, watch } from 'vue'
import { renderAsync } from 'docx-preview'
import { artifactsApi } from '@/api/platform'
import type { ArtifactInfo } from '@/types/api'
import { DOCX_RENDER_OPTIONS, scrubDocxContainer } from '@/components/renderers/docxPreview'

const props = defineProps<{ artifact: ArtifactInfo }>()
const container = ref<HTMLElement | null>(null)
const loading = ref(false)
const error = ref('')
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
  if (container.value) container.value.replaceChildren()
  try {
    const blob = await artifactsApi.preview(props.artifact.id, controller.signal)
    if (current !== token) return
    // Render into a detached container and swap in the finished, scrubbed result:
    // a fast artifact switch can neither paint a half-rendered document nor leave
    // the previous file's DOM behind.
    const stage = document.createElement('div')
    await renderAsync(blob, stage, undefined, DOCX_RENDER_OPTIONS)
    if (current !== token) return
    scrubDocxContainer(stage)
    if (current !== token || !container.value) return
    container.value.replaceChildren(...Array.from(stage.childNodes))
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
  if (container.value) container.value.innerHTML = ''
})
</script>

<template>
  <div class="artifact-docx">
    <div v-if="error" class="renderer-error">{{ error }}</div>
    <div v-loading="loading" ref="container" class="docx-container" />
  </div>
</template>

<style scoped>
.artifact-docx {
  height: 100%;
  min-height: 160px;
  overflow: auto;
  background: #eef1f5;
}

.docx-container {
  min-height: 160px;
  padding: 12px;
}

.docx-container :deep(.docx-wrapper) {
  background: transparent;
  padding: 0;
}

.docx-container :deep(.docx-wrapper > section.docx) {
  margin: 0 auto 14px;
  box-shadow: 0 2px 8px rgba(15, 23, 42, 0.12);
}

.renderer-error {
  color: var(--el-color-danger);
  font-size: 12px;
  padding: 12px;
}
</style>
