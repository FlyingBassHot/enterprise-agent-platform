<script setup lang="ts">
import { computed } from 'vue'
import UniversalPreview from '@shared/components/preview/UniversalPreview.vue'
import type { PreviewSibling } from '@shared/components/preview/types'
import type { UserFileEntry } from '@own/types'
import { createFilePreviewSource } from '@own/components/preview/filePreviewSource'

const props = withDefaults(
  defineProps<{
    file: UserFileEntry | null
    ownerId?: string
    fill?: boolean
    showHeader?: boolean
    siblings?: PreviewSibling[]
    activeId?: string
  }>(),
  { ownerId: '', fill: false, showHeader: true, siblings: () => [] },
)

const emit = defineEmits<{
  select: [id: string]
  close: []
  loaded: [blob: Blob]
  error: [message: string]
}>()

const source = computed(() =>
  props.file && props.file.type === 'file'
    ? createFilePreviewSource(props.file, props.ownerId)
    : null,
)

const currentId = computed(() => props.activeId || props.file?.path || '')
</script>

<template>
  <div class="file-preview" :class="{ fill }">
    <UniversalPreview
      :source="source"
      :siblings="siblings"
      :active-id="currentId"
      :fill="fill"
      :show-header="showHeader"
      @select="emit('select', $event)"
      @close="emit('close')"
      @loaded="emit('loaded', $event)"
      @error="emit('error', $event)"
    >
      <template v-if="$slots['header-extra']" #header-extra>
        <slot name="header-extra" />
      </template>
      <template v-if="$slots.actions || $slots['header-actions']" #header-actions>
        <slot name="actions" />
        <slot name="header-actions" />
      </template>
    </UniversalPreview>
  </div>
</template>

<style scoped>
.file-preview {
  display: flex;
  flex-direction: column;
  min-width: 0;
  min-height: 0;
}

.file-preview.fill {
  height: 100%;
}

.file-preview.fill > :deep(*) {
  flex: 1 1 auto;
  min-height: 0;
}
</style>
