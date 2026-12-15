<script setup lang="ts">
import { onBeforeUnmount, ref, watch } from 'vue'
import { renderAsync } from 'docx-preview'
import { DOCX_RENDER_OPTIONS, scrubDocxContainer } from './docxPreview'
import type { PreviewRenderProps } from '../preview/types'

const props = defineProps<PreviewRenderProps>()
const container = ref<HTMLElement | null>(null)
const error = ref('')
let token = 0

function describe(errorValue: unknown): string {
  return errorValue instanceof Error ? errorValue.message : '文件加载失败'
}

async function render(blob: Blob) {
  const current = ++token
  error.value = ''
  if (container.value) container.value.replaceChildren()
  try {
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
  }
}

watch(() => props.blob, (blob) => void render(blob), { immediate: true })

onBeforeUnmount(() => {
  token += 1
  if (container.value) container.value.innerHTML = ''
})
</script>

<template>
  <div class="artifact-docx">
    <div v-if="error" class="renderer-error">{{ error }}</div>
    <div ref="container" class="docx-container" />
  </div>
</template>

<style scoped>
.artifact-docx {
  height: 100%;
  min-height: 160px;
  overflow: auto;
  background: var(--app-bg, #eef1f5);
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
  box-shadow: 0 2px 8px color-mix(in srgb, var(--app-text, #152436) 12%, transparent);
}

.renderer-error {
  color: var(--el-color-danger, #c45656);
  font-size: 12px;
  padding: 12px;
}
</style>
