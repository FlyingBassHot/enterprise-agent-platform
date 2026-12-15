<script setup lang="ts">
import FilePreview from '@own/components/files/FilePreview.vue'
import type { UserFileEntry } from '@own/types'

defineProps<{
  modelValue: boolean
  file: UserFileEntry | null
  ownerId?: string
}>()

const emit = defineEmits<{
  'update:modelValue': [value: boolean]
}>()
</script>

<template>
  <el-dialog
    :model-value="modelValue"
    width="min(980px, 94vw)"
    top="5vh"
    destroy-on-close
    class="file-preview-dialog"
    @update:model-value="emit('update:modelValue', $event)"
  >
    <FilePreview
      v-if="modelValue"
      :file="file"
      :owner-id="ownerId"
      @close="emit('update:modelValue', false)"
    />
    <template #footer>
      <el-button size="small" @click="emit('update:modelValue', false)">关闭</el-button>
    </template>
  </el-dialog>
</template>
