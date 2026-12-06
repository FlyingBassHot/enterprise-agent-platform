<script setup lang="ts">
import { computed } from 'vue'
import { Files, Folder, FolderOpened, Document, DocumentCopy, Picture, Tickets } from '@element-plus/icons-vue'
import { categoryOf, typeLabel } from './fileTypes'

const props = withDefaults(
  defineProps<{
    name?: string
    type?: 'file' | 'directory'
    open?: boolean
    size?: number
  }>(),
  { name: '', type: 'file', open: false, size: 16 },
)

const category = computed(() => categoryOf(props.name, props.type))

const icon = computed(() => {
  switch (category.value) {
    case 'folder':
      return props.open ? FolderOpened : Folder
    case 'excel':
      return Tickets
    case 'image':
      return Picture
    case 'archive':
      return Files
    case 'code':
      return DocumentCopy
    default:
      return Document
  }
})

const label = computed(() => typeLabel(props.name, props.type))
</script>

<template>
  <el-icon
    class="file-icon"
    :class="`kind-${category}`"
    :size="size"
    :title="label"
    :aria-label="label"
  >
    <component :is="icon" />
  </el-icon>
</template>

<style scoped>
.file-icon {
  flex: 0 0 auto;
  color: var(--muted);
}

.file-icon.kind-folder {
  color: #d97706;
}

.file-icon.kind-word {
  color: #2563eb;
}

.file-icon.kind-excel {
  color: #15803d;
}

.file-icon.kind-pdf {
  color: #dc2626;
}

.file-icon.kind-markdown {
  color: var(--muted);
}

.file-icon.kind-image {
  color: #7c3aed;
}

.file-icon.kind-archive {
  color: #b45309;
}

.file-icon.kind-code {
  color: #0f766e;
}

.file-icon.kind-text {
  color: var(--muted);
}
</style>
