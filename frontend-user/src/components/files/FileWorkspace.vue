<script setup lang="ts">
import { computed, onMounted, reactive, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'
import { Menu } from '@element-plus/icons-vue'
import { describeError } from '@own/api/client'
import { directoriesApi, storageApi } from '@own/api/user'
import { useFilesStore } from '@own/stores/files'
import type { PreviewSibling } from '@shared/components/preview/types'
import QuotaBar from '@own/components/QuotaBar.vue'
import FileBreadcrumb from './FileBreadcrumb.vue'
import FileContextMenu from './FileContextMenu.vue'
import FileGrid from './FileGrid.vue'
import FileList from './FileList.vue'
import FilePreview from './FilePreview.vue'
import FileToolbar from './FileToolbar.vue'
import FileTree from './FileTree.vue'
import ShareDialog from './ShareDialog.vue'
import { buildFileActions } from './fileActions'
import type { FileActionKey } from './fileActions'
import type { FileTreeSection } from './FileTree.vue'
import { DEFAULT_SORT, parseSort } from './fileView'
import type { FileSort, FileViewMode } from './fileView'
import { useFileActions } from './useFileActions'
import type { AuthorizedDirectory, StorageQuota, UserFileEntry } from '@own/types'

interface Space {
  key: string
  label: string
  ownerId: string
  basePath: string
  readOnly: boolean
  kind: 'personal' | 'shared'
}

const route = useRoute()
const router = useRouter()
const store = useFilesStore()

const authorized = ref<AuthorizedDirectory[]>([])
const authorizedLoading = ref(false)
const authorizedError = ref('')
const spaceKey = ref('personal')
const currentPath = ref('')
const viewMode = ref<FileViewMode>(
  localStorage.getItem('files.view') === 'grid' ? 'grid' : 'list',
)
const sort = ref<FileSort>(
  route.query.sort ? parseSort(String(route.query.sort)) : { ...DEFAULT_SORT },
)
const search = ref('')
const selectedPath = ref('')
const previewFile = ref<UserFileEntry | null>(null)
const previewOwnerId = ref('')
const treeKey = ref(0)
const navOpen = ref(false)
const shareGap = ref(false)
const quota = ref<StorageQuota | null>(null)
const fileInput = ref<HTMLInputElement | null>(null)
const dragActive = ref(false)

const menu = reactive({
  open: false,
  x: 0,
  y: 0,
  entry: null as UserFileEntry | null,
  ownerId: '',
  path: '',
  readOnly: false,
})

const spaces = computed<Space[]>(() => {
  const list: Space[] = [
    { key: 'personal', label: '个人空间', ownerId: '', basePath: '', readOnly: false, kind: 'personal' },
  ]
  for (const directory of authorized.value) {
    list.push({
      key: `shared:${directory.id || directory.path}`,
      label: directory.name,
      ownerId: directory.ownerId,
      basePath: directory.path,
      readOnly: directory.permission !== 'write',
      kind: 'shared',
    })
  }
  return list
})

const activeSpace = computed(() => spaces.value.find((space) => space.key === spaceKey.value) || spaces.value[0])

const activeSection = computed<FileTreeSection>(() => ({
  key: activeSpace.value.key,
  label: activeSpace.value.label,
  ownerId: activeSpace.value.ownerId,
  basePath: activeSpace.value.basePath,
  readOnly: activeSpace.value.readOnly,
}))

const listing = computed(() => store.peek(activeSpace.value.ownerId, currentPath.value))

const actionState = useFileActions({
  preview: openPreview,
  refresh: async () => {
    await store.load(activeSpace.value.ownerId, currentPath.value, true)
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

const segments = computed(() => {
  const base = activeSpace.value.basePath
  const prefix = base ? `${base}/` : ''
  const relative = currentPath.value === base ? '' : currentPath.value.startsWith(prefix)
    ? currentPath.value.slice(prefix.length)
    : currentPath.value
  let accumulated = base
  return relative
    .split('/')
    .filter(Boolean)
    .map((name) => {
      accumulated = accumulated ? `${accumulated}/${name}` : name
      return { name, path: accumulated }
    })
})

const visibleEntries = computed(() => {
  const query = search.value.trim().toLowerCase()
  const entries = query
    ? listing.value.entries.filter((entry) => entry.name.toLowerCase().includes(query))
    : listing.value.entries
  const direction = sort.value.order === 'asc' ? 1 : -1
  return [...entries].sort((a, b) => {
    if (a.type !== b.type) return a.type === 'directory' ? -1 : 1
    let compared = 0
    if (sort.value.field === 'time') {
      compared = (a.modified_at || '').localeCompare(b.modified_at || '')
    } else if (sort.value.field === 'size') {
      compared = a.size - b.size
    } else {
      compared = a.name.localeCompare(b.name, 'zh-CN')
    }
    if (compared === 0) compared = a.name.localeCompare(b.name, 'zh-CN')
    return compared * direction
  })
})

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

async function loadQuota() {
  try {
    quota.value = await storageApi.quota()
  } catch {
    quota.value = null
  }
}

function applyRouteTarget() {
  const ownerId = typeof route.query.owner_id === 'string' ? route.query.owner_id : ''
  const path = typeof route.query.path === 'string' ? route.query.path : ''
  const space = ownerId
    ? spaces.value.find((item) => item.ownerId === ownerId && item.kind === 'shared')
    : spaces.value[0]
  spaceKey.value = space?.key || 'personal'
  const base = space?.basePath || ''
  let next = path || base
  if (base && next !== base && !next.startsWith(`${base}/`)) next = base
  currentPath.value = next
}

function selectSpace(key: string) {
  shareGap.value = false
  navOpen.value = false
  if (spaceKey.value === key) {
    navigate(activeSpace.value.basePath)
    return
  }
  spaceKey.value = key
  currentPath.value = spaces.value.find((space) => space.key === key)?.basePath || ''
  selectedPath.value = ''
  previewFile.value = null
  search.value = ''
}

function navigate(path: string) {
  shareGap.value = false
  navOpen.value = false
  const next = path || activeSpace.value.basePath
  if (next === currentPath.value) return
  currentPath.value = next
  selectedPath.value = ''
  previewFile.value = null
  search.value = ''
}

function goUp() {
  const base = activeSpace.value.basePath
  if (currentPath.value === base) return
  const index = currentPath.value.lastIndexOf('/')
  const parent = index >= 0 ? currentPath.value.slice(0, index) : ''
  navigate(parent || base)
}

const previewSiblings = computed<PreviewSibling[]>(() =>
  visibleEntries.value
    .filter((entry) => entry.type === 'file')
    .map((entry) => ({ id: entry.path, label: entry.name })),
)

function openPreview(entry: UserFileEntry) {
  selectedPath.value = entry.path
  previewFile.value = entry
  previewOwnerId.value = activeSpace.value.ownerId
}

function selectPreview(id: string) {
  const entry = visibleEntries.value.find((item) => item.type === 'file' && item.path === id)
  if (!entry) return
  openPreview(entry)
}

function openEntry(entry: UserFileEntry) {
  if (entry.type === 'directory') navigate(entry.path)
  else openPreview(entry)
  selectedPath.value = entry.path
}

async function refresh() {
  await loadShared()
  treeKey.value += 1
  await store.load(activeSpace.value.ownerId, currentPath.value, true)
  if (spaceKey.value !== 'personal' && !spaces.value.some((space) => space.key === spaceKey.value)) {
    spaceKey.value = 'personal'
    currentPath.value = ''
  }
}

function changeSort(field: FileSort['field']) {
  if (sort.value.field === field) {
    sort.value = { ...sort.value, order: sort.value.order === 'asc' ? 'desc' : 'asc' }
    return
  }
  sort.value = { field, order: field === 'name' ? 'asc' : 'desc' }
}

function onMenu(payload: { entry: UserFileEntry; x: number; y: number }) {
  const entry = payload.entry
  const index = entry.path.lastIndexOf('/')
  menu.open = true
  menu.x = payload.x
  menu.y = payload.y
  menu.entry = entry
  menu.ownerId = activeSpace.value.ownerId
  menu.path = entry.type === 'directory'
    ? entry.path
    : index >= 0
      ? entry.path.slice(0, index)
      : activeSpace.value.basePath
  menu.readOnly = activeSpace.value.readOnly
}

function handleAction(key: FileActionKey) {
  const entry = menu.entry
  if (!entry) return
  switch (key) {
    case 'open':
      navigate(menu.path)
      break
    case 'preview':
      openPreview(entry)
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
      pickUpload(menu.path)
      break
    case 'new-folder':
      void actionState.createFolder(menu.ownerId, menu.path)
      break
  }
}

function pickUpload(path?: string) {
  if (activeSpace.value.readOnly || uploading.value) return
  if (path !== undefined && path !== currentPath.value) {
    currentPath.value = path
  }
  fileInput.value?.click()
}

async function onFilesPicked(event: Event) {
  const input = event.target as HTMLInputElement
  const files = Array.from(input.files || [])
  input.value = ''
  if (!files.length) return
  await actionState.upload(files, {
    ownerId: activeSpace.value.ownerId,
    path: currentPath.value,
  })
}

function onDrop(event: DragEvent) {
  dragActive.value = false
  if (activeSpace.value.readOnly) {
    ElMessage.warning('当前目录只读，无法上传')
    return
  }
  const files = Array.from(event.dataTransfer?.files || [])
  if (!files.length) return
  void actionState.upload(files, {
    ownerId: activeSpace.value.ownerId,
    path: currentPath.value,
  })
}

watch(viewMode, (mode) => localStorage.setItem('files.view', mode))

watch(
  () => [activeSpace.value.ownerId, currentPath.value] as const,
  () => {
    void store.load(activeSpace.value.ownerId, currentPath.value)
  },
  { immediate: true },
)

onMounted(async () => {
  await loadShared()
  applyRouteTarget()
  void loadQuota()
})
</script>

<template>
  <div class="file-workspace">
    <header class="ws-head">
      <button type="button" class="ws-back" @click="router.push({ name: 'chat' })">← 返回对话</button>
      <h1 class="ws-title">工作区文件</h1>
      <button type="button" class="ws-nav-toggle" aria-label="打开目录" @click="navOpen = true">
        <el-icon><Menu /></el-icon>
      </button>
    </header>

    <div class="ws-body">
      <aside class="ws-nav" :class="{ open: navOpen }">
        <div class="ws-nav-scroll">
          <section class="ws-nav-group">
            <h2>工作空间</h2>
            <button
              type="button"
              class="space-item"
              :class="{ active: !shareGap && spaceKey === 'personal' }"
              @click="selectSpace('personal')"
            >
              <span class="space-dot" aria-hidden="true" />
              个人空间
            </button>

            <template v-if="authorized.length">
              <h3>他人共享</h3>
              <button
                v-for="space in spaces.filter((item) => item.kind === 'shared')"
                :key="space.key"
                type="button"
                class="space-item shared"
                :class="{ active: !shareGap && spaceKey === space.key }"
                :title="space.label"
                @click="selectSpace(space.key)"
              >
                <span class="space-dot" aria-hidden="true" />
                <span class="space-label">{{ space.label }}</span>
                <span class="space-flag">{{ space.readOnly ? '只读' : '可写' }}</span>
              </button>
            </template>
            <p v-else-if="authorizedLoading" class="nav-note">正在加载共享目录…</p>
            <p v-else-if="authorizedError" class="nav-note error">{{ authorizedError }}</p>

            <button
              type="button"
              class="space-item"
              :class="{ active: shareGap }"
              @click="shareGap = true"
            >
              <span class="space-dot" aria-hidden="true" />
              我的共享
            </button>
          </section>

          <section class="ws-nav-group tree-group">
            <h2>目录</h2>
            <FileTree
              :sections="[activeSection]"
              :show-files="false"
              :show-headers="false"
              :active-path="currentPath"
              :active-owner-id="activeSpace.ownerId"
              :refresh-key="treeKey"
              @open-dir="({ path }) => navigate(path)"
            />
          </section>
        </div>
        <QuotaBar v-if="quota" :used="quota.usedBytes" :quota="quota.quotaBytes" />
      </aside>

      <div v-if="navOpen" class="ws-nav-backdrop" @click="navOpen = false" />

      <section
        class="ws-main"
        :class="{ 'drag-active': dragActive }"
        @dragover.prevent="dragActive = true"
        @dragleave.self="dragActive = false"
        @drop.prevent="onDrop"
      >
        <template v-if="shareGap">
          <div class="ws-gap">
            <h2>我的共享</h2>
            <p>后端暂未提供共享记录列表接口，无法在不虚构数据的前提下列出你共享过的目录。</p>
            <p>你仍可在自己的目录上右键 →「共享权限…」查看和管理该目录的授权记录。</p>
            <el-button size="small" @click="selectSpace('personal')">返回个人空间</el-button>
          </div>
        </template>

        <template v-else>
          <div class="ws-path-row">
            <FileBreadcrumb
              :base-label="activeSpace.label"
              :segments="segments"
              @navigate="(path) => navigate(path || activeSpace.basePath)"
            />
            <el-tag
              v-if="activeSpace.kind === 'shared'"
              size="small"
              :type="activeSpace.readOnly ? 'info' : 'success'"
            >
              {{ activeSpace.readOnly ? '只读共享' : '可写共享' }}
            </el-tag>
          </div>

          <FileToolbar
            mode="full"
            :uploading="uploading"
            :can-write="!activeSpace.readOnly"
            :loading="listing.loading"
            :search="search"
            :view="viewMode"
            :sort="sort"
            @upload="pickUpload()"
            @new-folder="actionState.createFolder(activeSpace.ownerId, currentPath)"
            @refresh="refresh"
            @update:search="search = $event"
            @update:view="viewMode = $event"
            @update:sort="sort = $event"
          />

          <p v-if="search" class="ws-search-note">
            在当前目录中匹配「{{ search }}」· {{ visibleEntries.length }} 项
          </p>

          <div class="ws-content-row">
            <FileList
              v-if="viewMode === 'list'"
              :entries="visibleEntries"
              :loading="listing.loading"
              :error="listing.error"
              :selected-path="selectedPath"
              :sort="sort"
              :empty-text="search ? '当前目录没有匹配项' : '目录为空'"
              :hint-text="activeSpace.readOnly ? '只读共享目录' : '可上传文件或新建文件夹'"
              @open="openEntry"
              @select="selectedPath = $event.path"
              @menu="onMenu"
              @sort="changeSort"
              @retry="store.load(activeSpace.ownerId, currentPath, true)"
            />
            <FileGrid
              v-else
              :entries="visibleEntries"
              :loading="listing.loading"
              :error="listing.error"
              :selected-path="selectedPath"
              :empty-text="search ? '当前目录没有匹配项' : '目录为空'"
              :hint-text="activeSpace.readOnly ? '只读共享目录' : '可上传文件或新建文件夹'"
              @open="openEntry"
              @select="selectedPath = $event.path"
              @menu="onMenu"
              @retry="store.load(activeSpace.ownerId, currentPath, true)"
            />

            <aside v-if="previewFile && !shareGap" class="ws-preview">
              <FilePreview
                :file="previewFile"
                :owner-id="previewOwnerId"
                :siblings="previewSiblings"
                :active-id="previewFile.path"
                fill
                @select="selectPreview"
                @close="previewFile = null"
              >
                <template #actions>
                  <el-button size="small" text @click="previewFile = null">返回文件</el-button>
                </template>
              </FilePreview>
            </aside>
          </div>

          <footer class="ws-foot">
            <span>共 {{ visibleEntries.length }} 项</span>
            <button type="button" class="ws-up" :disabled="currentPath === activeSpace.basePath" @click="goUp">
              上级目录
            </button>
          </footer>
        </template>
      </section>
    </div>

    <input ref="fileInput" type="file" multiple class="ws-file-input" @change="onFilesPicked" />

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
.file-workspace {
  display: flex;
  flex: 1 1 auto;
  flex-direction: column;
  min-height: 0;
  background: var(--bg);
}

.ws-head {
  display: flex;
  flex: 0 0 auto;
  align-items: center;
  gap: 12px;
  height: 52px;
  padding: 0 16px;
  border-bottom: 1px solid var(--border);
}

.ws-back {
  padding: 4px 8px;
  border: 1px solid transparent;
  border-radius: 6px;
  background: transparent;
  color: var(--muted);
  font: inherit;
  font-size: 12.5px;
  cursor: pointer;
}

.ws-back:hover {
  background: var(--hover);
  color: var(--text);
}

.ws-title {
  margin: 0;
  color: var(--text);
  font-size: 14px;
  font-weight: 650;
}

.ws-nav-toggle {
  display: none;
  margin-left: auto;
  width: 32px;
  height: 32px;
  padding: 0;
  border: 1px solid var(--border);
  border-radius: 6px;
  background: var(--bg);
  color: var(--muted);
  cursor: pointer;
}

.ws-body {
  position: relative;
  display: flex;
  flex: 1 1 auto;
  min-height: 0;
  overflow: hidden;
}

.ws-nav {
  display: flex;
  flex: 0 0 232px;
  flex-direction: column;
  min-height: 0;
  border-right: 1px solid var(--border);
  background: var(--sidebar);
}

.ws-nav-scroll {
  flex: 1 1 auto;
  min-height: 0;
  overflow-y: auto;
  padding: 10px 8px;
  scrollbar-width: thin;
}

.ws-nav-group + .ws-nav-group {
  margin-top: 14px;
}

.ws-nav-group h2,
.ws-nav-group h3 {
  margin: 0 0 4px;
  padding: 0 8px;
  color: var(--muted);
  font-size: 10.5px;
  font-weight: 650;
  letter-spacing: 0.4px;
  text-transform: uppercase;
}

.ws-nav-group h3 {
  margin-top: 8px;
}

.space-item {
  display: flex;
  align-items: center;
  gap: 7px;
  width: 100%;
  height: 30px;
  padding: 0 8px;
  border: 0;
  border-radius: 6px;
  background: transparent;
  color: var(--text);
  font: inherit;
  font-size: 12.5px;
  text-align: left;
  cursor: pointer;
}

.space-item:hover {
  background: var(--hover);
}

.space-item.active {
  background: var(--el-color-primary-light-9);
  color: var(--accent);
  font-weight: 600;
}

.space-dot {
  flex: 0 0 6px;
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: var(--placeholder);
}

.space-item.active .space-dot {
  background: var(--accent);
}

.space-item.shared {
  padding-left: 12px;
}

.space-label {
  flex: 1 1 auto;
  overflow: hidden;
  white-space: nowrap;
  text-overflow: ellipsis;
}

.space-flag {
  flex: 0 0 auto;
  color: var(--placeholder);
  font-size: 10px;
}

.nav-note {
  margin: 4px 8px;
  color: var(--muted);
  font-size: 11px;
}

.nav-note.error {
  color: var(--danger);
}

.tree-group {
  display: flex;
  flex-direction: column;
  min-height: 260px;
}

.tree-group :deep(.file-tree) {
  padding-left: 0;
  padding-right: 0;
}

.ws-content-row {
  display: flex;
  flex: 1 1 auto;
  min-width: 0;
  min-height: 0;
  overflow: hidden;
}

.ws-content-row > .file-list,
.ws-content-row > .file-grid {
  flex: 1 1 auto;
  min-width: 0;
}

.ws-main {
  position: relative;
  display: flex;
  flex: 1 1 auto;
  flex-direction: column;
  min-width: 0;
  min-height: 0;
  background: var(--bg);
}

.ws-main.drag-active::after {
  position: absolute;
  inset: 10px;
  z-index: 5;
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

.ws-path-row {
  display: flex;
  flex: 0 0 auto;
  align-items: center;
  gap: 8px;
  min-width: 0;
  padding: 6px 12px;
  border-bottom: 1px solid var(--border);
}

.ws-search-note {
  margin: 0;
  padding: 5px 12px;
  border-bottom: 1px solid var(--border);
  color: var(--muted);
  font-size: 11.5px;
}

.ws-foot {
  display: flex;
  flex: 0 0 auto;
  align-items: center;
  justify-content: space-between;
  height: 34px;
  padding: 0 12px;
  border-top: 1px solid var(--border);
  color: var(--muted);
  font-size: 11.5px;
}

.ws-up {
  padding: 2px 6px;
  border: 0;
  border-radius: 5px;
  background: transparent;
  color: var(--muted);
  font: inherit;
  font-size: 11.5px;
  cursor: pointer;
}

.ws-up:hover:not(:disabled) {
  background: var(--hover);
  color: var(--text);
}

.ws-up:disabled {
  opacity: 0.5;
  cursor: default;
}

.ws-preview {
  display: flex;
  flex: 0 0 min(46%, 560px);
  flex-direction: column;
  min-width: 320px;
  min-height: 0;
  border-left: 1px solid var(--border);
  background: var(--bg);
}

.ws-gap {
  display: flex;
  flex: 1 1 auto;
  flex-direction: column;
  align-items: flex-start;
  justify-content: center;
  gap: 10px;
  max-width: 520px;
  margin: 0 auto;
  padding: 32px;
  color: var(--muted);
  font-size: 13px;
  line-height: 1.7;
}

.ws-gap h2 {
  margin: 0;
  color: var(--text);
  font-size: 16px;
}

.ws-gap p {
  margin: 0;
}

.ws-file-input {
  display: none;
}

.ws-nav-backdrop {
  display: none;
}

@media (max-width: 1100px) {
  .ws-preview {
    position: absolute;
    top: 0;
    right: 0;
    bottom: 0;
    z-index: 20;
    width: min(560px, 94%);
    min-width: 0;
    box-shadow: -12px 0 32px rgba(15, 23, 42, 0.14);
  }
}

@media (max-width: 900px) {
  .ws-nav-toggle {
    display: grid;
    place-items: center;
  }

  .ws-nav {
    position: fixed;
    top: 0;
    bottom: 0;
    left: 0;
    z-index: 90;
    width: 264px;
    transform: translateX(-102%);
    transition: transform 160ms ease;
    box-shadow: 16px 0 40px rgba(15, 23, 42, 0.16);
  }

  .ws-nav.open {
    transform: none;
  }

  .ws-nav-backdrop {
    position: fixed;
    inset: 0;
    z-index: 85;
    display: block;
    background: rgba(16, 24, 40, 0.28);
  }
}

@media (prefers-reduced-motion: reduce) {
  .ws-nav {
    transition: none;
  }
}
</style>
