<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { Document, Picture } from '@element-plus/icons-vue'
import { artifactsApi } from '@own/api/user'
import type { ArtifactInfo } from '@own/types'

const props = withDefaults(
  defineProps<{
    artifact: ArtifactInfo
    compact?: boolean
    interactive?: boolean
  }>(),
  { compact: false, interactive: true },
)

const emit = defineEmits<{ open: [artifact: ArtifactInfo] }>()

const isImage = computed(
  () =>
    props.artifact.content_type?.startsWith('image/') ||
    /\.(png|jpe?g|webp|gif|bmp|tiff?)$/i.test(props.artifact.filename || ''),
)
const isPdf = computed(
  () =>
    props.artifact.content_type === 'application/pdf' ||
    /\.pdf$/i.test(props.artifact.filename || ''),
)
const imageUrl = ref('')
const loading = ref(false)
let controller: AbortController | null = null
let objectUrl = ''

function release() {
  controller?.abort()
  controller = null
  if (objectUrl) {
    URL.revokeObjectURL(objectUrl)
    objectUrl = ''
  }
  imageUrl.value = ''
}

async function loadImage() {
  release()
  if (!isImage.value || !props.artifact.id) return
  loading.value = true
  controller = new AbortController()
  try {
    const blob = await artifactsApi.preview(props.artifact.id, controller.signal)
    objectUrl = URL.createObjectURL(blob)
    imageUrl.value = objectUrl
  } catch {
    imageUrl.value = ''
  } finally {
    loading.value = false
  }
}

watch(() => [props.artifact.id, isImage.value], loadImage, { immediate: true })
onBeforeUnmount(release)

function open() {
  if (props.interactive && props.artifact.status === 'ready') {
    emit('open', props.artifact)
  }
}
</script>

<template>
  <component
    :is="interactive ? 'button' : 'div'"
    type="button"
    class="attachment-preview"
    :class="{ compact, image: isImage, pdf: isPdf }"
    :title="artifact.filename"
    :aria-label="interactive ? `打开附件 ${artifact.filename}` : artifact.filename"
    @click="open"
  >
    <img v-if="imageUrl" :src="imageUrl" :alt="artifact.filename" />
    <span v-else class="attachment-placeholder">
      <el-icon><Picture v-if="isImage" /><Document v-else /></el-icon>
      <span v-if="!compact">{{ loading ? '加载中…' : isPdf ? 'PDF' : '文件' }}</span>
    </span>
    <span v-if="!compact" class="attachment-name">{{ artifact.filename }}</span>
  </component>
</template>

<style scoped>
.attachment-preview {
  display: flex;
  align-items: center;
  gap: 7px;
  min-width: 0;
  max-width: 220px;
  padding: 0;
  border: 0;
  background: transparent;
  color: inherit;
  font: inherit;
  text-align: left;
}
button.attachment-preview {
  cursor: pointer;
}
.attachment-preview img {
  width: 44px;
  height: 44px;
  object-fit: cover;
  border-radius: 7px;
  border: 1px solid var(--app-border);
  background: var(--app-surface);
  flex: 0 0 auto;
}
.attachment-preview.image:not(.compact) {
  flex-direction: column;
  align-items: flex-start;
  gap: 6px;
  max-width: 190px;
}
.attachment-preview.image:not(.compact) img {
  width: 190px;
  height: auto;
  max-height: 190px;
  border-radius: 9px;
}
.attachment-preview.image:not(.compact) .attachment-placeholder {
  width: 190px;
  height: 120px;
}
.attachment-preview.image:not(.compact) .attachment-name {
  max-width: 100%;
}
.attachment-preview.compact img {
  width: 24px;
  height: 24px;
  border-radius: 5px;
}
.attachment-placeholder {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 3px;
  width: 44px;
  height: 44px;
  border-radius: 7px;
  border: 1px solid var(--app-border);
  background: var(--app-surface);
  color: var(--app-muted);
  font-size: 10px;
  flex: 0 0 auto;
}
.attachment-preview.compact .attachment-placeholder {
  width: 24px;
  height: 24px;
  font-size: 11px;
}
.attachment-name {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: 11px;
  color: var(--app-muted);
}
</style>
