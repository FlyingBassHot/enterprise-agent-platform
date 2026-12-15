<script setup lang="ts">
import { computed } from 'vue'
import UniversalPreview from '@/components/preview/UniversalPreview.vue'
import type { FileRootEntry } from '@/types/api'
import { createWorkspaceFilePreviewSource } from './WorkspaceFilePreviewSource'

const props = defineProps<{
  agentId: string
  rootId: string
  rootName: string
  file: FileRootEntry
}>()

const emit = defineEmits<{
  close: []
}>()

const source = computed(() =>
  createWorkspaceFilePreviewSource(props.agentId, props.rootId, props.file),
)
</script>

<template>
  <section class="file-preview">
    <UniversalPreview
      :source="source"
      :active-id="source.id"
      fill
      show-header
      show-close
      @close="emit('close')"
    >
      <template #header-extra>
        <span class="file-location" :title="`${rootName} / ${file.path}`">
          <span class="location-root">{{ rootName }}</span>
          <span class="location-sep">/</span>
          <span class="location-path">{{ file.path }}</span>
        </span>
      </template>
    </UniversalPreview>
  </section>
</template>

<style scoped>
.file-preview {
  display: flex;
  flex-direction: column;
  height: 100%;
  min-width: 0;
  min-height: 0;
  overflow: hidden;
  color: var(--app-text);
}

.file-preview > :deep(*) {
  flex: 1 1 auto;
  min-width: 0;
  min-height: 0;
}

.file-location {
  display: flex;
  align-items: baseline;
  gap: 3px;
  min-width: 0;
  margin-left: auto;
  color: var(--app-muted);
  font-size: 11px;
  line-height: 1.4;
}

.location-root,
.location-path {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.location-root {
  flex: none;
  max-width: 50%;
}

.location-path {
  flex: 0 1 auto;
  min-width: 0;
}

.location-sep {
  flex: none;
  color: var(--app-border);
}
</style>
