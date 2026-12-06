<script setup lang="ts">
import { computed } from 'vue'
import { FolderAdd, Grid, List, Refresh, Search, Upload } from '@element-plus/icons-vue'
import { parseSort, sortValue } from './fileView'
import type { FileSort, FileViewMode } from './fileView'

const props = withDefaults(
  defineProps<{
    mode?: 'compact' | 'full'
    uploading?: boolean
    canWrite?: boolean
    loading?: boolean
    search?: string
    view?: FileViewMode
    sort?: FileSort
  }>(),
  {
    mode: 'full',
    uploading: false,
    canWrite: false,
    loading: false,
    search: '',
    view: 'list',
    sort: () => ({ field: 'name', order: 'asc' }),
  },
)

const emit = defineEmits<{
  upload: []
  'new-folder': []
  refresh: []
  'update:search': [value: string]
  'update:view': [value: FileViewMode]
  'update:sort': [value: FileSort]
}>()

const sortOptions = [
  { value: 'name:asc', label: '名称 A→Z' },
  { value: 'name:desc', label: '名称 Z→A' },
  { value: 'time:desc', label: '最近修改' },
  { value: 'time:asc', label: '最早修改' },
  { value: 'size:desc', label: '从大到小' },
  { value: 'size:asc', label: '从小到大' },
]

const sortModel = computed({
  get: () => sortValue(props.sort),
  set: (value: string) => emit('update:sort', parseSort(value)),
})
</script>

<template>
  <div class="file-toolbar" :class="mode">
    <div class="toolbar-main">
      <span v-if="mode === 'compact'" class="toolbar-title">资源管理器</span>
      <el-button
        v-if="canWrite"
        :icon="FolderAdd"
        size="small"
        :class="{ 'is-icon-only': mode === 'compact' }"
        :title="'新建文件夹'"
        @click="emit('new-folder')"
      >
        <span v-if="mode === 'full'">新建</span>
      </el-button>
      <el-button
        v-if="canWrite"
        :icon="Upload"
        size="small"
        type="primary"
        :loading="uploading"
        :class="{ 'is-icon-only': mode === 'compact' }"
        title="上传到当前目录"
        @click="emit('upload')"
      >
        <span v-if="mode === 'full'">上传</span>
      </el-button>
      <el-button
        :icon="Refresh"
        size="small"
        text
        :loading="loading"
        :class="{ 'is-icon-only': mode === 'compact' }"
        title="刷新"
        @click="emit('refresh')"
      >
        <span v-if="mode === 'full'">刷新</span>
      </el-button>
    </div>

    <div v-if="mode === 'full'" class="toolbar-extra">
      <el-input
        :model-value="search"
        size="small"
        clearable
        :prefix-icon="Search"
        placeholder="搜索当前目录…"
        title="仅搜索当前目录，不是全空间"
        class="toolbar-search"
        @update:model-value="emit('update:search', $event)"
      />
      <el-select v-model="sortModel" size="small" class="toolbar-sort" title="排序">
        <el-option v-for="option in sortOptions" :key="option.value" :label="option.label" :value="option.value" />
      </el-select>
      <el-button-group class="toolbar-view">
        <el-button
          size="small"
          :icon="List"
          :type="view === 'list' ? 'primary' : 'default'"
          title="列表视图"
          aria-label="列表视图"
          @click="emit('update:view', 'list')"
        />
        <el-button
          size="small"
          :icon="Grid"
          :type="view === 'grid' ? 'primary' : 'default'"
          title="网格视图"
          aria-label="网格视图"
          @click="emit('update:view', 'grid')"
        />
      </el-button-group>
    </div>
  </div>
</template>

<style scoped>
.file-toolbar {
  display: flex;
  flex: 0 0 auto;
  align-items: center;
  gap: 8px;
  min-width: 0;
  padding: 6px 8px;
  border-bottom: 1px solid var(--border);
}

.file-toolbar.compact {
  padding: 6px 8px;
}

.toolbar-main {
  display: flex;
  flex: 0 0 auto;
  align-items: center;
  gap: 4px;
}

.toolbar-title {
  margin-right: auto;
  color: var(--muted);
  font-size: 11.5px;
  font-weight: 650;
  letter-spacing: 0.2px;
}

.toolbar-main .el-button + .el-button {
  margin-left: 0;
}

.is-icon-only {
  padding: 5px 7px;
}

.toolbar-extra {
  display: flex;
  flex: 1 1 auto;
  align-items: center;
  justify-content: flex-end;
  gap: 6px;
  min-width: 0;
}

.toolbar-search {
  max-width: 210px;
}

.toolbar-sort {
  width: 118px;
}

.toolbar-view {
  flex: 0 0 auto;
}

@media (max-width: 640px) {
  .toolbar-search {
    max-width: none;
    flex: 1 1 auto;
  }

  .toolbar-sort {
    display: none;
  }
}
</style>
