<script setup lang="ts">
defineProps<{
  baseLabel: string
  segments: Array<{ name: string; path: string }>
}>()

const emit = defineEmits<{
  navigate: [path: string]
}>()
</script>

<template>
  <nav class="file-breadcrumb" aria-label="目录路径">
    <button type="button" class="crumb" @click="emit('navigate', '')">{{ baseLabel }}</button>
    <template v-for="segment in segments" :key="segment.path">
      <span class="crumb-sep" aria-hidden="true">/</span>
      <button type="button" class="crumb" :title="segment.path" @click="emit('navigate', segment.path)">
        {{ segment.name }}
      </button>
    </template>
  </nav>
</template>

<style scoped>
.file-breadcrumb {
  display: flex;
  flex: 1 1 auto;
  align-items: center;
  gap: 2px;
  min-width: 0;
  overflow-x: auto;
  white-space: nowrap;
  scrollbar-width: none;
}

.file-breadcrumb::-webkit-scrollbar {
  display: none;
}

.crumb {
  max-width: 220px;
  padding: 3px 5px;
  overflow: hidden;
  border: 0;
  border-radius: 5px;
  background: transparent;
  color: var(--muted);
  font: inherit;
  font-size: 12px;
  white-space: nowrap;
  text-overflow: ellipsis;
  cursor: pointer;
}

.crumb:hover {
  background: var(--hover);
  color: var(--text);
}

.crumb:last-of-type {
  color: var(--text);
  font-weight: 600;
}

.crumb-sep {
  flex: 0 0 auto;
  color: var(--placeholder);
  font-size: 11px;
}
</style>
