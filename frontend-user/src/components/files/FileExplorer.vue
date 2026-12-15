<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue'
import { ElMessage } from 'element-plus'
import { Search } from '@element-plus/icons-vue'
import { describeError } from '@own/api/client'
import { directoriesApi } from '@own/api/user'
import { useFilesStore } from '@own/stores/files'
import FileContextMenu from './FileContextMenu.vue'
import FileToolbar from './FileToolbar.vue'
import FileTree from './FileTree.vue'
import ShareDialog from './ShareDialog.vue'
import { buildFileActions } from './fileActions'
import type { FileActionKey } from './fileActions'
import type { FileTreeSection } from './FileTree.vue'
import { useFileActions } from './useFileActions'
import type { AuthorizedDirectory, UserFileEntry } from '@own/types'

const props = withDefaults(
  defineProps<{
    workspacePath?: string
  }>(),
  { workspacePath: '' },
)

const emit = defineEmits<{
  'open-file': [payload: { entry: UserFileEntry; ownerId: string }]
}>()

const store = useFilesStore()
const authorized = ref<AuthorizedDirectory[]>([])
const authorizedLoading = ref(false)
const authorizedError = ref('')
const treeKey = ref(0)
const search = ref('')
const fileInput = ref<HTMLInputElement | null>(null)
const dragActive = ref(false)
const pendingTarget = ref<{ ownerId: string; path: string } | null>(null)
const selected = ref<{ ownerId: string; path: string; readOnly: boolean; sectionKey: string } | null>(null)
const selectedFile = ref<{ ownerId: string; path: string } | null>(null)

const menu = reactive({
  open: false,
  x: 0,
  y: 0,
  entry: null as UserFileEntry | null,
  ownerId: '',
  path: '',
  readOnly: false,
  sectionKey: '',
})

const sections = computed<FileTreeSection[]>(() => {
  const list: FileTreeSection[] = [
    { key: 'personal', label: '个人空间', ownerId: '', basePath: '', readOnly: false },
  ]
  for (const directory of authorized.value) {
    list.push({
      key: `shared:${directory.id || directory.path}`,
      label: directory.name,
      ownerId: directory.ownerId,
      basePath: directory.path,
      readOnly: directory.permission !== 'write',
      group: '他人共享',
      hint: directory.permission === 'write' ? '可写共享' : '只读共享',
    })
  }
  return list
})

const target = computed(() => {
  if (selected.value) return selected.value
  return { ownerId: '', path: props.workspacePath || '', readOnly: false, sectionKey: 'personal' }
})

const actionState = useFileActions({
  preview: (entry, ownerId) => emit('open-file', { entry, ownerId }),
  refresh: () => {
    treeKey.value += 1
  },
})
const { uploading, shareVisible, shareTarget } = actionState

const menuItems = computed(() => {
  const entry = menu.entry
  if (!entry) return []
  return buildFileActions(entry, {
    writable: !menu.readOnly,
    canShare: !menu.ownerId && entry.type === 'directory' && Boolean(entry.id),
  })
})

const selectedListing = computed(() => store.peek(target.value.ownerId, target.value.path))

async function loadShared() {
  authorizedLoading.value = true
  authorizedError.value = ''
  try {
    authorized.value = await directoriesApi.authorized()
  } catch (err) {
    authorized.value = []
    authorizedError.value = describeError(err)
  } finally {
    authorizedLoading.value = false
  }
}

function selectTarget(ownerId: string, path: string, readOnly: boolean, sectionKey: string) {
  selected.value = { ownerId, path, readOnly, sectionKey }
  selectedFile.value = null
}

function onOpenDir(payload: { ownerId: string; path: string; sectionKey: string }) {
  const section = sections.value.find((item) => item.key === payload.sectionKey)
  selectTarget(payload.ownerId, payload.path, section?.readOnly === true, payload.sectionKey)
}

function onOpenFile(payload: {
  ownerId: string
  path: string
  entry: UserFileEntry
  sectionKey: string
}) {
  const section = sections.value.find((item) => item.key === payload.sectionKey)
  selectedFile.value = { ownerId: payload.ownerId, path: payload.path }
  const index = payload.path.lastIndexOf('/')
  const parent = index > 0 ? payload.path.slice(0, index) : section?.basePath || ''
  selectTarget(payload.ownerId, parent, section?.readOnly === true, payload.sectionKey)
  emit('open-file', { entry: payload.entry, ownerId: payload.ownerId })
}

function onMenu(payload: {
  x: number
  y: number
  ownerId: string
  path: string
  entry: UserFileEntry | null
  readOnly: boolean
  sectionKey: string
}) {
  if (!payload.entry) return
  menu.open = true
  menu.x = payload.x
  menu.y = payload.y
  menu.entry = payload.entry
  menu.ownerId = payload.ownerId
  menu.path = payload.path
  menu.readOnly = payload.readOnly
  menu.sectionKey = payload.sectionKey
}

function pickUpload() {
  if (target.value.readOnly || uploading.value) return
  pendingTarget.value = { ownerId: target.value.ownerId, path: target.value.path }
  fileInput.value?.click()
}

async function onFilesPicked(event: Event) {
  const input = event.target as HTMLInputElement
  const files = Array.from(input.files || [])
  input.value = ''
  const destination = pendingTarget.value
  pendingTarget.value = null
  if (!files.length || !destination) return
  await actionState.upload(files, destination)
}

function newFolder() {
  if (target.value.readOnly) return
  void actionState.createFolder(target.value.ownerId, target.value.path)
}

async function refresh() {
  await loadShared()
  treeKey.value += 1
  if (selected.value?.ownerId) {
    const stillShared = authorized.value.some(
      (directory) =>
        directory.ownerId === selected.value?.ownerId &&
        (selected.value.path === directory.path ||
          selected.value.path.startsWith(`${directory.path}/`)),
    )
    if (!stillShared) selected.value = null
  }
}

function handleAction(key: FileActionKey) {
  const entry = menu.entry
  if (!entry) return
  switch (key) {
    case 'open':
      selectTarget(menu.ownerId, menu.path, menu.readOnly, menu.sectionKey)
      break
    case 'preview':
      emit('open-file', { entry, ownerId: menu.ownerId })
      break
    case 'download':
      void actionState.download(entry, menu.ownerId)
      break
    case 'rename':
      void actionState.rename(entry, menu.ownerId, menu.path)
      break
    case 'move':
      void actionState.move(entry, menu.ownerId, menu.path)
      break
    case 'delete':
      void actionState.remove(entry, menu.ownerId, menu.path)
      break
    case 'share':
      actionState.openShare(entry)
      break
    case 'upload':
      selectTarget(menu.ownerId, menu.path, menu.readOnly, menu.sectionKey)
      pickUpload()
      break
    case 'new-folder':
      selectTarget(menu.ownerId, menu.path, menu.readOnly, menu.sectionKey)
      newFolder()
      break
  }
}

function onDrop(event: DragEvent) {
  dragActive.value = false
  if (target.value.readOnly) {
    ElMessage.warning('当前目录只读，无法上传')
    return
  }
  const files = Array.from(event.dataTransfer?.files || [])
  if (!files.length) return
  void actionState.upload(files, { ownerId: target.value.ownerId, path: target.value.path })
}

function getManagerTarget() {
  return { ownerId: target.value.ownerId, path: target.value.path }
}

defineExpose({ getManagerTarget, refresh })

onMounted(() => {
  void loadShared()
  if (props.workspacePath) selectTarget('', props.workspacePath, false, 'personal')
})
</script>

<template>
  <div
    class="file-explorer"
    :class="{ 'drag-active': dragActive }"
    @dragover.prevent="dragActive = true"
    @dragleave.self="dragActive = false"
    @drop.prevent="onDrop"
  >
    <FileToolbar
      mode="compact"
      :uploading="uploading"
      :can-write="!target.readOnly"
      :loading="authorizedLoading || selectedListing.loading"
      @upload="pickUpload"
      @new-folder="newFolder"
      @refresh="refresh"
    />

    <div class="explorer-search">
      <el-input
        v-model="search"
        size="small"
        clearable
        :prefix-icon="Search"
        placeholder="搜索已加载目录…"
        title="仅匹配已经加载的目录内容"
      />
    </div>

    <div v-if="authorizedError" class="explorer-alert">
      <span>他人共享加载失败：{{ authorizedError }}</span>
      <el-button link type="primary" size="small" @click="loadShared">重试</el-button>
    </div>

    <FileTree
      :sections="sections"
      :show-files="true"
      :show-headers="true"
      :active-path="selectedFile ? '' : target.path"
      :active-owner-id="target.ownerId"
      :active-file-path="selectedFile?.path || ''"
      :active-file-owner-id="selectedFile?.ownerId || ''"
      :refresh-key="treeKey"
      :reveal-path="workspacePath"
      :filter="search"
      @open-dir="onOpenDir"
      @open-file="onOpenFile"
      @menu="onMenu"
    />

    <input
      ref="fileInput"
      type="file"
      multiple
      class="explorer-file-input"
      @change="onFilesPicked"
    />

    <FileContextMenu
      :open="menu.open"
      :x="menu.x"
      :y="menu.y"
      :items="menuItems"
      @select="handleAction"
      @close="menu.open = false"
    />

    <ShareDialog v-model="shareVisible" :directory="shareTarget" />
  </div>
</template>

<style scoped>
.file-explorer {
  position: relative;
  display: flex;
  flex: 1 1 auto;
  flex-direction: column;
  min-width: 0;
  min-height: 0;
  height: 100%;
  background: var(--bg);
}

.file-explorer.drag-active::after {
  position: absolute;
  inset: 6px;
  z-index: 10;
  display: grid;
  place-items: center;
  border: 1px dashed var(--accent);
  border-radius: 8px;
  background: var(--el-color-primary-light-9);
  color: var(--accent);
  font-size: 12px;
  content: '松开以上传到当前目录';
  pointer-events: none;
}

.explorer-search {
  flex: 0 0 auto;
  padding: 6px 8px;
  border-bottom: 1px solid var(--border);
}

.explorer-alert {
  display: flex;
  flex: 0 0 auto;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 5px 8px;
  border-bottom: 1px solid var(--border);
  color: var(--danger);
  font-size: 11.5px;
}

.explorer-alert span {
  overflow: hidden;
  white-space: nowrap;
  text-overflow: ellipsis;
}

.explorer-file-input {
  display: none;
}
</style>
