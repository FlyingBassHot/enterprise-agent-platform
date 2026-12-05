<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue'
import { useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import {
  Back,
  Delete,
  Document,
  Download,
  Edit,
  Folder,
  FolderAdd,
  FolderOpened,
  Rank,
  Refresh,
  Share,
  Upload,
} from '@element-plus/icons-vue'
import QuotaBar from '@own/components/QuotaBar.vue'
import FilePreviewDialog from '@own/components/FilePreviewDialog.vue'
import FileTree from '@own/components/FileTree.vue'
import { describeError } from '@own/api/client'
import { directoriesApi, filesApi, storageApi } from '@own/api/user'
import type {
  AuthorizedDirectory,
  DirectoryPermission,
  StorageQuota,
  UserFileEntry,
} from '@own/types'
import { formatBytes, formatDate } from '@shared/utils/format'

const router = useRouter()
const READ_ALLOW = ['READ', 'DOWNLOAD']
const WRITE_ALLOW = ['READ', 'WRITE', 'CREATE', 'DELETE', 'DOWNLOAD']

const quota = ref<StorageQuota | null>(null)
const quotaLoading = ref(false)
const quotaError = ref('')

const directories = ref<AuthorizedDirectory[]>([])
const directoriesLoading = ref(false)
const directoriesError = ref('')

const ownedDirectories = ref<UserFileEntry[]>([])
const ownedLoading = ref(false)

const activeDirectoryId = ref('')
const currentPath = ref('')
const entries = ref<UserFileEntry[]>([])
const filesLoading = ref(false)
const filesError = ref('')
const visibleEntries = ref(50)
const uploading = ref(false)
const downloadingPath = ref('')
const fileInput = ref<HTMLInputElement | null>(null)
const treeRefreshKey = ref(0)

const previewVisible = ref(false)
const previewFile = ref<UserFileEntry | null>(null)

const renameVisible = ref(false)
const renameTarget = ref<UserFileEntry | null>(null)
const renameName = ref('')
const renameLoading = ref(false)

const moveVisible = ref(false)
const moveTarget = ref<UserFileEntry | null>(null)
const moveTargetPath = ref('')
const moveLoading = ref(false)

const permissionVisible = ref(false)
const permissionTarget = ref<UserFileEntry | null>(null)
const permissionGrants = ref<DirectoryPermission[]>([])
const permissionLoading = ref(false)
const grantForm = reactive({ granteeId: '', permission: 'read' as 'read' | 'write' })

const sharedDirectories = computed(() => directories.value.filter((item) => !item.isOwner))

const activeDirectory = computed(
  () => directories.value.find((item) => item.id === activeDirectoryId.value) || null,
)

const activeOwnerId = computed(() => activeDirectory.value?.ownerId || undefined)

const activeBasePath = computed(() => activeDirectory.value?.path || '')

const readOnly = computed(() => {
  const directory = activeDirectory.value
  if (!directory) return false
  return directory.permission !== 'write'
})

const rootLabel = computed(() => activeDirectory.value?.name || '个人空间')

const relativePath = computed(() => {
  const base = activeBasePath.value
  if (!base) return currentPath.value
  if (currentPath.value === base) return ''
  if (currentPath.value.startsWith(`${base}/`)) return currentPath.value.slice(base.length + 1)
  return currentPath.value
})

const segments = computed(() => (relativePath.value ? relativePath.value.split('/').filter(Boolean) : []))

const shownEntries = computed(() => entries.value.slice(0, visibleEntries.value))

const permissionAllowText = (grant: DirectoryPermission): string => {
  if (grant.allow.includes('WRITE')) return '可写'
  if (grant.allow.includes('READ')) return '只读'
  return grant.allow.join(', ') || '无'
}

function joinPath(base: string, name: string): string {
  return base ? `${base}/${name}` : name
}

function parentPath(path: string): string {
  const index = path.lastIndexOf('/')
  return index > 0 ? path.slice(0, index) : ''
}

function entryPath(entry: UserFileEntry): string {
  return entry.path || joinPath(currentPath.value, entry.name)
}

async function loadQuota() {
  quotaLoading.value = true
  quotaError.value = ''
  try {
    quota.value = await storageApi.quota()
  } catch (err) {
    quotaError.value = describeError(err)
  } finally {
    quotaLoading.value = false
  }
}

async function loadDirectories() {
  directoriesLoading.value = true
  directoriesError.value = ''
  try {
    directories.value = await directoriesApi.authorized()
    if (
      activeDirectoryId.value &&
      !directories.value.some((item) => item.id === activeDirectoryId.value)
    ) {
      activeDirectoryId.value = ''
      currentPath.value = ''
    }
  } catch (err) {
    directoriesError.value = describeError(err)
  } finally {
    directoriesLoading.value = false
  }
}

async function loadOwnedDirectories() {
  ownedLoading.value = true
  try {
    const list = await filesApi.list({ path: '' })
    ownedDirectories.value = list.filter((item) => item.type === 'directory')
  } catch {
    ownedDirectories.value = []
  } finally {
    ownedLoading.value = false
  }
}

async function loadFiles() {
  filesLoading.value = true
  filesError.value = ''
  try {
    const requestedPath = currentPath.value || activeBasePath.value || undefined
    entries.value = await filesApi.list({
      path: requestedPath,
      ownerId: activeOwnerId.value,
    })
    visibleEntries.value = 50
  } catch (err) {
    entries.value = []
    filesError.value = describeError(err)
  } finally {
    filesLoading.value = false
  }
}

async function reloadAll() {
  await Promise.all([loadQuota(), loadDirectories(), loadOwnedDirectories()])
  await loadFiles()
}

async function refreshFiles() {
  treeRefreshKey.value += 1
  await Promise.all([loadFiles(), loadQuota(), loadOwnedDirectories()])
}

function openPersonal() {
  activeDirectoryId.value = ''
  currentPath.value = ''
  void loadFiles()
}

function openOwnedDirectory(entry: UserFileEntry) {
  activeDirectoryId.value = ''
  currentPath.value = entry.path
  void loadFiles()
}

function openSharedDirectory(directory: AuthorizedDirectory) {
  activeDirectoryId.value = directory.id
  currentPath.value = directory.path
  void loadFiles()
}

function openEntry(entry: UserFileEntry) {
  if (entry.type === 'directory') {
    currentPath.value = entryPath(entry)
    void loadFiles()
    return
  }
  previewFile.value = entry
  previewVisible.value = true
}

function goCrumb(index: number) {
  if (index < 0) {
    currentPath.value = activeBasePath.value
  } else {
    currentPath.value = joinPath(activeBasePath.value, segments.value.slice(0, index + 1).join('/'))
  }
  void loadFiles()
}

function goUp() {
  if (!segments.value.length) return
  currentPath.value = joinPath(activeBasePath.value, segments.value.slice(0, -1).join('/'))
  void loadFiles()
}

function selectTreePath(path: string) {
  currentPath.value = path
  void loadFiles()
}

function pickUpload() {
  if (readOnly.value) return
  fileInput.value?.click()
}

async function createFolder() {
  if (readOnly.value) return
  let name = ''
  try {
    const result = await ElMessageBox.prompt('文件夹名称', '新建文件夹', {
      confirmButtonText: '创建',
      cancelButtonText: '取消',
      inputPlaceholder: '例如 research',
      inputValidator: (value: string) => {
        const text = (value || '').trim()
        if (!text) return '名称不能为空'
        if (text.includes('/') || text.includes('\\')) return '名称不能包含路径分隔符'
        return true
      },
    })
    name = result.value.trim()
  } catch {
    return
  }
  const target = joinPath(currentPath.value || activeBasePath.value, name)
  try {
    await filesApi.createDirectory(target, activeOwnerId.value)
    ElMessage.success('文件夹已创建')
    await refreshFiles()
  } catch (err) {
    ElMessage.error(`创建失败：${describeError(err)}`)
  }
}

async function onFilesChange(event: Event) {
  const input = event.target as HTMLInputElement
  const files = Array.from(input.files || [])
  input.value = ''
  if (!files.length || readOnly.value) return
  uploading.value = true
  try {
    for (const file of files) {
      await filesApi.upload(file, {
        path: joinPath(currentPath.value || activeBasePath.value, file.name),
        ownerId: activeOwnerId.value,
      })
    }
    ElMessage.success(`已上传 ${files.length} 个文件`)
    await refreshFiles()
  } catch (err) {
    ElMessage.error(`上传失败：${describeError(err)}`)
  } finally {
    uploading.value = false
  }
}

async function downloadEntry(entry: UserFileEntry) {
  if (entry.type !== 'file' || downloadingPath.value) return
  downloadingPath.value = entryPath(entry)
  try {
    const blob = await filesApi.download(entryPath(entry), activeOwnerId.value)
    const url = URL.createObjectURL(blob)
    try {
      const link = document.createElement('a')
      link.href = url
      link.download = entry.name
      link.rel = 'noopener'
      document.body.appendChild(link)
      link.click()
      link.remove()
    } finally {
      window.setTimeout(() => URL.revokeObjectURL(url), 4000)
    }
  } catch (err) {
    ElMessage.error(`下载失败：${describeError(err)}`)
  } finally {
    downloadingPath.value = ''
  }
}

function openRename(entry: UserFileEntry) {
  renameTarget.value = entry
  renameName.value = entry.name
  renameVisible.value = true
}

async function submitRename() {
  const target = renameTarget.value
  const nextName = renameName.value.trim()
  if (!target || !nextName || nextName === target.name) {
    renameVisible.value = false
    return
  }
  if (nextName.includes('/') || nextName.includes('\\')) {
    ElMessage.warning('名称不能包含路径分隔符')
    return
  }
  renameLoading.value = true
  try {
    await filesApi.move(
      entryPath(target),
      joinPath(parentPath(entryPath(target)), nextName),
      activeOwnerId.value,
    )
    ElMessage.success('重命名完成')
    renameVisible.value = false
    await refreshFiles()
  } catch (err) {
    ElMessage.error(`重命名失败：${describeError(err)}`)
  } finally {
    renameLoading.value = false
  }
}

function openMove(entry: UserFileEntry) {
  moveTarget.value = entry
  moveTargetPath.value = parentPath(entryPath(entry))
  moveVisible.value = true
}

async function submitMove() {
  const target = moveTarget.value
  if (!target) return
  moveLoading.value = true
  try {
    const destination = joinPath(moveTargetPath.value.trim(), target.name)
    await filesApi.move(entryPath(target), destination, activeOwnerId.value)
    ElMessage.success('移动完成')
    moveVisible.value = false
    await refreshFiles()
  } catch (err) {
    ElMessage.error(`移动失败：${describeError(err)}`)
  } finally {
    moveLoading.value = false
  }
}

async function removeEntry(entry: UserFileEntry) {
  try {
    await ElMessageBox.confirm(
      `确定删除「${entry.name}」？非空目录需先清空，此操作不可撤销。`,
      '删除确认',
      { type: 'warning', confirmButtonText: '删除', cancelButtonText: '取消' },
    )
  } catch {
    return
  }
  try {
    await filesApi.remove(entryPath(entry), activeOwnerId.value)
    ElMessage.success('已删除')
    await refreshFiles()
  } catch (err) {
    ElMessage.error(`删除失败：${describeError(err)}`)
  }
}

async function loadPermissionGrants() {
  const target = permissionTarget.value
  if (!target?.id) {
    permissionGrants.value = []
    return
  }
  permissionLoading.value = true
  try {
    permissionGrants.value = await directoriesApi.grants(target.id)
  } catch (err) {
    permissionGrants.value = []
    ElMessage.error(`读取授权失败：${describeError(err)}`)
  } finally {
    permissionLoading.value = false
  }
}

function openPermissions(entry: UserFileEntry) {
  if (!entry.id) {
    ElMessage.error('目录缺少稳定 ID，无法管理授权')
    return
  }
  permissionTarget.value = entry
  grantForm.granteeId = ''
  grantForm.permission = 'read'
  permissionVisible.value = true
  void loadPermissionGrants()
}

async function addGrant() {
  const target = permissionTarget.value
  const granteeId = grantForm.granteeId.trim()
  if (!target?.id || !granteeId) {
    ElMessage.warning('请输入被授权用户的 ID')
    return
  }
  permissionLoading.value = true
  try {
    await directoriesApi.grant(target.id, {
      granteeId,
      allow: grantForm.permission === 'write' ? WRITE_ALLOW : READ_ALLOW,
    })
    ElMessage.success('授权已保存')
    grantForm.granteeId = ''
    await loadPermissionGrants()
  } catch (err) {
    ElMessage.error(`授权失败：${describeError(err)}`)
  } finally {
    permissionLoading.value = false
  }
}

async function revokeGrant(grant: DirectoryPermission) {
  const target = permissionTarget.value
  if (!target?.id) return
  try {
    await ElMessageBox.confirm(`确定移除对「${grant.grantee_id}」的授权？`, '撤销授权', {
      type: 'warning',
      confirmButtonText: '移除',
      cancelButtonText: '取消',
    })
  } catch {
    return
  }
  permissionLoading.value = true
  try {
    await directoriesApi.revoke(target.id, grant.grantee_id)
    ElMessage.success('授权已移除')
    await loadPermissionGrants()
  } catch (err) {
    ElMessage.error(`撤销失败：${describeError(err)}`)
  } finally {
    permissionLoading.value = false
  }
}

function ownerLabel(ownerId: string): string {
  return ownerId ? `用户 ${ownerId.slice(0, 8)}` : '他人共享'
}

onMounted(() => {
  void reloadAll()
})
</script>

<template>
  <div class="files-page">
    <header class="files-head">
      <div>
        <h1>文件</h1>
        <p>管理个人文件、查看他人授权的目录，并为自己的目录配置访问授权。</p>
      </div>
      <div class="head-actions">
        <el-button :icon="Back" @click="router.push({ name: 'chat' })">返回对话</el-button>
        <el-button v-if="activeDirectory" :icon="Back" @click="openPersonal">返回个人空间</el-button>
        <el-button :icon="Refresh" :loading="filesLoading" @click="reloadAll">刷新</el-button>
      </div>
    </header>

    <div class="files-grid">
      <section class="card files-main">
        <div class="files-toolbar">
          <div class="location">
            <el-icon><FolderOpened /></el-icon>
            <span class="location-name">{{ rootLabel }}</span>
            <el-tag v-if="activeDirectory" size="small" :type="readOnly ? 'info' : 'success'">
              {{ readOnly ? '只读' : '可写' }}
            </el-tag>
            <el-tag v-else size="small" type="warning">所有者</el-tag>
          </div>
          <div class="toolbar-actions">
            <input ref="fileInput" type="file" multiple class="hidden-input" @change="onFilesChange" />
            <el-button
              size="small"
              :icon="FolderAdd"
              :disabled="readOnly"
              @click="createFolder"
            >
              新建文件夹
            </el-button>
            <el-button
              type="primary"
              size="small"
              :icon="Upload"
              :loading="uploading"
              :disabled="readOnly"
              @click="pickUpload"
            >
              上传
            </el-button>
          </div>
        </div>

        <div class="crumbs">
          <el-button
            size="small"
            text
            :icon="Back"
            :disabled="!segments.length"
            title="上级目录"
            @click="goUp"
          >
            上级
          </el-button>
          <el-breadcrumb separator="/">
            <el-breadcrumb-item>
              <button type="button" class="crumb" @click="goCrumb(-1)">{{ rootLabel }}</button>
            </el-breadcrumb-item>
            <el-breadcrumb-item v-for="(segment, index) in segments" :key="`${segment}-${index}`">
              <button type="button" class="crumb" @click="goCrumb(index)">{{ segment }}</button>
            </el-breadcrumb-item>
          </el-breadcrumb>
        </div>

        <div class="files-body">
          <FileTree
            :active-path="currentPath"
            :owner-id="activeOwnerId"
            :base-path="activeBasePath"
            :refresh-key="treeRefreshKey"
            @select="selectTreePath"
          />

          <div class="files-list">
            <el-alert
              v-if="filesError"
              type="error"
              show-icon
              :closable="false"
              :title="filesError"
              class="files-alert"
            />

            <el-table
              v-loading="filesLoading"
              :data="shownEntries"
              class="files-table"
              row-key="path"
              @row-dblclick="openEntry"
            >
              <el-table-column label="名称" min-width="160">
                <template #default="{ row }">
                  <button type="button" class="entry-name" @click="openEntry(row)">
                    <el-icon class="entry-icon" :class="{ folder: row.type === 'directory' }">
                      <Folder v-if="row.type === 'directory'" />
                      <Document v-else />
                    </el-icon>
                    <span :title="entryPath(row)">{{ row.name }}</span>
                  </button>
                </template>
              </el-table-column>
              <el-table-column label="大小" width="90">
                <template #default="{ row }">
                  <span class="muted">{{ row.type === 'file' ? formatBytes(row.size) : '—' }}</span>
                </template>
              </el-table-column>
              <el-table-column label="修改时间" width="150">
                <template #default="{ row }">
                  <span class="muted">{{ formatDate(row.modified_at) }}</span>
                </template>
              </el-table-column>
              <el-table-column label="操作" width="148" align="right">
                <template #default="{ row }">
                  <div class="row-actions">
                    <el-button
                      v-if="row.type === 'file'"
                      link
                      size="small"
                      :icon="Download"
                      title="下载"
                      @click="downloadEntry(row)"
                    />
                    <el-button
                      v-if="row.type === 'directory' && !activeDirectory"
                      link
                      size="small"
                      :icon="Share"
                      title="授权"
                      @click="openPermissions(row)"
                    />
                    <el-button
                      link
                      size="small"
                      :icon="Edit"
                      title="重命名"
                      :disabled="readOnly"
                      @click="openRename(row)"
                    />
                    <el-button
                      link
                      size="small"
                      :icon="Rank"
                      title="移动"
                      :disabled="readOnly"
                      @click="openMove(row)"
                    />
                    <el-button
                      link
                      type="danger"
                      size="small"
                      :icon="Delete"
                      title="删除"
                      :disabled="readOnly"
                      @click="removeEntry(row)"
                    />
                  </div>
                </template>
              </el-table-column>
              <template #empty>
                <div class="table-empty">
                  {{ filesLoading ? '正在加载' : '目录为空' }}
                </div>
              </template>
            </el-table>

            <div class="table-foot">
              <span class="muted">
                共 {{ entries.length }} 项
                <template v-if="entries.length > shownEntries.length">
                  · 已显示 {{ shownEntries.length }}
                </template>
              </span>
              <el-button
                v-if="entries.length > shownEntries.length"
                size="small"
                text
                @click="visibleEntries += 50"
              >
                加载更多
              </el-button>
            </div>
          </div>
        </div>
      </section>

      <aside class="files-side">
        <section class="card quota-card">
          <div class="side-card-head">
            <h2>配额与用量</h2>
            <el-button
              link
              size="small"
              :icon="Refresh"
              :loading="quotaLoading"
              @click="loadQuota"
            />
          </div>
          <QuotaBar :used="quota?.usedBytes || 0" :quota="quota?.quotaBytes || 0" />
          <div v-if="quota" class="quota-breakdown">
            <span>文件 {{ formatBytes(quota.fileBytes ?? 0) }}</span>
            <span>产物 {{ formatBytes(quota.artifactBytes ?? 0) }}</span>
            <span>剩余 {{ formatBytes(quota.remainingBytes ?? 0) }}</span>
          </div>
          <el-alert
            v-if="quotaError"
            type="error"
            :closable="false"
            show-icon
            :title="quotaError"
          />
        </section>

        <section v-loading="directoriesLoading" class="card dirs-card">
          <div class="side-card-head">
            <h2>目录与授权</h2>
            <el-button link size="small" :icon="Refresh" @click="loadDirectories" />
          </div>
          <el-alert
            v-if="directoriesError"
            type="error"
            :closable="false"
            show-icon
            :title="directoriesError"
          />

          <div class="dir-section">
            <div class="dir-section-title">我的目录（可授权）</div>
            <div v-for="directory in ownedDirectories" :key="directory.path" class="dir-row">
              <div class="dir-main">
                <el-icon><FolderOpened /></el-icon>
                <div class="dir-text">
                  <span class="dir-name">{{ directory.name }}</span>
                  <span class="dir-sub">{{ directory.path }}</span>
                </div>
              </div>
              <div class="dir-actions">
                <el-button link size="small" @click="openOwnedDirectory(directory)">打开</el-button>
                <el-button
                  link
                  size="small"
                  type="primary"
                  :icon="Share"
                  @click="openPermissions(directory)"
                >
                  授权
                </el-button>
              </div>
            </div>
            <div v-if="!ownedDirectories.length && !ownedLoading" class="dir-empty">
              个人空间根目录下暂无子目录。
            </div>
          </div>

          <div class="dir-section">
            <div class="dir-section-title">他人授权目录</div>
            <div v-for="directory in sharedDirectories" :key="directory.id" class="dir-row">
              <div class="dir-main">
                <el-icon><FolderOpened /></el-icon>
                <div class="dir-text">
                  <span class="dir-name">{{ directory.name }}</span>
                  <span class="dir-sub">{{ ownerLabel(directory.ownerId) }}</span>
                </div>
              </div>
              <div class="dir-actions">
                <el-tag size="small" effect="plain">
                  {{ directory.permission === 'write' ? '可写' : '只读' }}
                </el-tag>
                <el-button link size="small" @click="openSharedDirectory(directory)">打开</el-button>
              </div>
            </div>
            <div v-if="!sharedDirectories.length && !directoriesLoading" class="dir-empty">
              暂无人向你授权目录。
            </div>
          </div>
        </section>
      </aside>
    </div>

    <el-dialog v-model="renameVisible" title="重命名" width="420px">
      <el-input v-model="renameName" maxlength="120" placeholder="新名称" @keyup.enter="submitRename" />
      <template #footer>
        <el-button @click="renameVisible = false">取消</el-button>
        <el-button type="primary" :loading="renameLoading" @click="submitRename">保存</el-button>
      </template>
    </el-dialog>

    <el-dialog v-model="moveVisible" title="移动到目录" width="460px">
      <p class="dialog-hint">目录路径相对当前空间根目录；留空表示根目录。</p>
      <el-input v-model="moveTargetPath" placeholder="例如 reports/2026" @keyup.enter="submitMove" />
      <template #footer>
        <el-button @click="moveVisible = false">取消</el-button>
        <el-button type="primary" :loading="moveLoading" @click="submitMove">移动</el-button>
      </template>
    </el-dialog>

    <el-dialog v-model="permissionVisible" title="目录授权管理" width="580px">
      <template v-if="permissionTarget">
        <div class="permission-head">
          <el-icon><FolderOpened /></el-icon>
          <strong>{{ permissionTarget.name }}</strong>
        </div>
        <p class="dialog-hint">
          输入被授权用户的账户 ID。只读允许浏览与下载；可写允许上传、重命名、移动和删除。
        </p>
        <div class="grant-form">
          <el-input v-model="grantForm.granteeId" placeholder="用户 ID" class="grant-input" />
          <el-select v-model="grantForm.permission" class="grant-select">
            <el-option label="只读" value="read" />
            <el-option label="可写" value="write" />
          </el-select>
          <el-button type="primary" :loading="permissionLoading" @click="addGrant">添加授权</el-button>
        </div>
        <el-table :data="permissionGrants" size="small" class="grant-table">
          <el-table-column prop="grantee_id" label="用户 ID" min-width="180" />
          <el-table-column label="权限" width="100">
            <template #default="{ row }">
              <el-tag size="small" effect="plain">{{ permissionAllowText(row) }}</el-tag>
            </template>
          </el-table-column>
          <el-table-column label="操作" width="90" align="right">
            <template #default="{ row }">
              <el-button link type="danger" size="small" @click="revokeGrant(row)">移除</el-button>
            </template>
          </el-table-column>
          <template #empty>
            <div class="table-empty">尚未授权任何用户。</div>
          </template>
        </el-table>
      </template>
      <template #footer>
        <el-button @click="permissionVisible = false">关闭</el-button>
      </template>
    </el-dialog>

    <FilePreviewDialog
      v-model="previewVisible"
      :file="previewFile"
      :owner-id="activeOwnerId"
    />
  </div>
</template>

<style scoped>
.files-page {
  flex: 1 1 auto;
  padding: 24px;
  max-width: 1320px;
  width: 100%;
  margin: 0 auto;
}

.files-head {
  display: flex;
  align-items: flex-end;
  justify-content: space-between;
  gap: 14px;
  flex-wrap: wrap;
  margin-bottom: 16px;
}

.files-head h1 {
  margin: 0 0 5px;
  font-size: 22px;
  letter-spacing: -0.3px;
}

.files-head p {
  margin: 0;
  color: var(--muted);
  font-size: 12.5px;
}

.head-actions {
  display: flex;
  gap: 8px;
  flex-wrap: wrap;
}

.files-grid {
  display: grid;
  grid-template-columns: minmax(0, 1fr) 320px;
  gap: 16px;
  align-items: start;
}

.files-main {
  padding: 0;
  overflow: hidden;
  min-width: 0;
}

.files-toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 14px 16px;
  border-bottom: 1px solid var(--border);
  min-width: 0;
}

.location {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
}

.location-name {
  font-size: 14px;
  font-weight: 650;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.toolbar-actions {
  display: flex;
  gap: 6px;
  flex-wrap: wrap;
}

.hidden-input {
  display: none;
}

.crumbs {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 9px 16px;
  border-bottom: 1px solid var(--border);
  background: var(--sidebar);
  flex-wrap: wrap;
  min-width: 0;
}

.crumbs :deep(.el-breadcrumb) {
  min-width: 0;
}

.crumb {
  border: 0;
  background: transparent;
  padding: 0;
  font: inherit;
  font-size: 12px;
  color: var(--muted);
  cursor: pointer;
}

.crumb:hover {
  color: var(--accent);
}

.files-body {
  display: grid;
  grid-template-columns: 190px minmax(0, 1fr);
  min-height: 380px;
  min-width: 0;
}

.files-list {
  display: flex;
  flex-direction: column;
  min-width: 0;
  min-height: 0;
}

.files-alert {
  margin: 10px 16px 0;
}

.files-table {
  width: 100%;
  --el-table-border-color: var(--border);
  --el-table-header-bg-color: var(--surface);
  --el-table-header-text-color: var(--muted);
  --el-table-bg-color: var(--bg);
  --el-table-tr-bg-color: var(--bg);
  --el-table-row-hover-bg-color: var(--hover);
  --el-table-text-color: var(--text);
}

.entry-name {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  border: 0;
  background: transparent;
  padding: 0;
  font: inherit;
  color: inherit;
  cursor: pointer;
  max-width: 100%;
}

.entry-name span {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.entry-icon {
  color: var(--muted);
  font-size: 16px;
  flex: 0 0 auto;
}

.entry-icon.folder {
  color: var(--warning);
}

.entry-name:hover span {
  color: var(--accent);
}

.row-actions {
  display: flex;
  align-items: center;
  justify-content: flex-end;
  gap: 2px;
  flex-wrap: wrap;
}

.table-empty {
  padding: 16px;
  color: var(--muted);
  font-size: 12px;
  text-align: center;
}

.table-foot {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  padding: 10px 16px;
  border-top: 1px solid var(--border);
  font-size: 11.5px;
}

.files-side {
  display: flex;
  flex-direction: column;
  gap: 16px;
}

.quota-card,
.dirs-card {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.side-card-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.side-card-head h2 {
  margin: 0;
  font-size: 14px;
}

.quota-breakdown {
  display: flex;
  gap: 10px;
  flex-wrap: wrap;
  font-size: 10.5px;
  color: var(--muted);
}

.dir-section {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.dir-section + .dir-section {
  padding-top: 12px;
  border-top: 1px solid var(--border);
}

.dir-section-title {
  font-size: 10.5px;
  font-weight: 650;
  letter-spacing: 0.4px;
  color: var(--muted);
  text-transform: uppercase;
}

.dir-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 8px;
  border: 1px solid var(--border);
  border-radius: 10px;
  background: var(--bg);
  transition: border-color 0.12s ease, background 0.12s ease;
}

.dir-row:hover {
  border-color: var(--accent);
  background: var(--surface);
}

.dir-main {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
}

.dir-main .el-icon {
  color: var(--warning);
  flex: 0 0 auto;
  font-size: 17px;
}

.dir-text {
  display: flex;
  flex-direction: column;
  min-width: 0;
  gap: 1px;
}

.dir-name {
  font-size: 12.5px;
  font-weight: 600;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.dir-sub {
  font-size: 10.5px;
  color: var(--muted);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.dir-actions {
  display: flex;
  align-items: center;
  gap: 2px;
  flex: 0 0 auto;
  flex-wrap: wrap;
  justify-content: flex-end;
}

.dir-empty {
  padding: 4px 2px;
  color: var(--muted);
  font-size: 11.5px;
}

.dialog-hint {
  margin: 0 0 10px;
  color: var(--muted);
  font-size: 11.5px;
  line-height: 1.7;
}

.permission-head {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 14px;
  margin-bottom: 8px;
}

.permission-head .el-icon {
  color: var(--warning);
}

.grant-form {
  display: flex;
  gap: 8px;
  margin-bottom: 12px;
  flex-wrap: wrap;
}

.grant-input {
  flex: 1 1 180px;
}

.grant-select {
  width: 110px;
}

.grant-table {
  --el-table-border-color: var(--border);
  --el-table-header-bg-color: var(--surface);
}

@media (max-width: 900px) {
  .files-body {
    grid-template-columns: 1fr;
  }
}

@media (max-width: 1200px) {
  .files-grid {
    grid-template-columns: 1fr;
  }

  .files-side {
    flex-direction: row;
    flex-wrap: wrap;
  }

  .files-side > .card {
    flex: 1 1 320px;
  }
}

@media (max-width: 720px) {
  .files-page {
    padding: 14px;
  }

  .files-head {
    align-items: flex-start;
  }

  .files-side {
    flex-direction: column;
  }

  .files-toolbar {
    flex-wrap: wrap;
  }
}
</style>
