<script setup lang="ts">
import { onBeforeUnmount, ref, watch } from 'vue'
import type { PreviewRenderProps } from '../preview/types'

const props = defineProps<PreviewRenderProps>()
const objectUrl = ref('')
const loading = ref(false)
const error = ref('')
let currentUrl: string | null = null

function revoke() {
  if (!currentUrl) return
  URL.revokeObjectURL(currentUrl)
  currentUrl = null
}

function onLoad() {
  loading.value = false
  error.value = ''
}

function onError(event: Event) {
  const target = event.target as HTMLImageElement | null
  if (!objectUrl.value || target?.getAttribute('src') !== objectUrl.value) return
  loading.value = false
  error.value = '图片加载失败'
}

watch(
  () => props.blob,
  (blob) => {
    revoke()
    error.value = ''
    objectUrl.value = ''
    if (!blob) {
      loading.value = false
      return
    }
    loading.value = true
    currentUrl = URL.createObjectURL(blob)
    objectUrl.value = currentUrl
  },
  { immediate: true },
)

onBeforeUnmount(() => {
  revoke()
  objectUrl.value = ''
})
</script>

<template>
  <div class="artifact-image">
    <div v-if="error" class="renderer-error">{{ error }}</div>
    <template v-else-if="objectUrl">
      <img
        :key="objectUrl"
        class="image-preview"
        :src="objectUrl"
        :alt="filename || '图片预览'"
        draggable="false"
        @load="onLoad"
        @error="onError"
      />
      <div v-if="loading" class="image-state">图片加载中…</div>
    </template>
  </div>
</template>

<style scoped>
.artifact-image {
  position: relative;
  display: flex;
  align-items: center;
  justify-content: center;
  height: 100%;
  min-height: 160px;
  padding: 12px;
  overflow: auto;
  background: var(--app-bg, #f3f7fb);
}

.image-preview {
  display: block;
  max-width: 100%;
  max-height: 100%;
  width: auto;
  height: auto;
  object-fit: contain;
  border: 1px solid var(--app-border, #e1e9f1);
  border-radius: 6px;
  background: var(--app-surface, #fff);
}

.image-state {
  position: absolute;
  inset: 0;
  display: flex;
  align-items: center;
  justify-content: center;
  color: var(--app-muted, #63788d);
  font-size: 12px;
  pointer-events: none;
}

.renderer-error {
  color: var(--el-color-danger, #c45656);
  font-size: 12px;
  padding: 12px;
}
</style>
