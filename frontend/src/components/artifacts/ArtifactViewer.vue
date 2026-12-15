<script setup lang="ts">
import { computed } from 'vue'
import UniversalPreview from '@/components/preview/UniversalPreview.vue'
import type { ArtifactInfo } from '@/types/api'
import { createArtifactPreviewSource } from './artifactPreviewSource'

const props = defineProps<{ artifact: ArtifactInfo }>()
const emit = defineEmits<{ close: [] }>()

const source = computed(() => createArtifactPreviewSource(props.artifact))
</script>

<template>
  <section class="artifact-viewer">
    <UniversalPreview
      :source="source"
      :active-id="source.id"
      fill
      show-header
      show-close
      @close="emit('close')"
    />
  </section>
</template>

<style scoped>
.artifact-viewer {
  display: flex;
  flex-direction: column;
  height: 100%;
  min-width: 0;
  min-height: 0;
  overflow: hidden;
  color: var(--app-text);
}

.artifact-viewer > :deep(*) {
  flex: 1 1 auto;
  min-width: 0;
  min-height: 0;
}
</style>
