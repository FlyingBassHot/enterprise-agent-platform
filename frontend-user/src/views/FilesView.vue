<script setup lang="ts">
import FileWorkspace from '@own/components/files/FileWorkspace.vue'
</script>

<template>
  <div class="files-page">
    <FileWorkspace />
  </div>
</template>

<style scoped>
.files-page {
  display: flex;
  flex: 1 1 auto;
  width: 100%;
  min-width: 0;
  min-height: 0;
  height: 100%;
  background: var(--bg);
}

.files-page > * {
  flex: 1 1 auto;
}
</style>
