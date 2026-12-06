import { ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { describeError } from '@own/api/client'
import { filesApi } from '@own/api/user'
import { useFilesStore } from '@own/stores/files'
import type { UserFileEntry } from '@own/types'

export interface FileTarget {
  ownerId: string
  path: string
  readOnly: boolean
}

function joinPath(base: string, name: string): string {
  return base ? `${base}/${name}` : name
}

function parentPath(path: string): string {
  const index = path.lastIndexOf('/')
  return index > 0 ? path.slice(0, index) : ''
}

export function useFileActions(options: {
  preview: (entry: UserFileEntry, ownerId: string) => void
  refresh: (ownerId: string) => void | Promise<void>
}) {
  const store = useFilesStore()
  const uploading = ref(false)
  const shareVisible = ref(false)
  const shareTarget = ref<UserFileEntry | null>(null)

  async function afterMutation(ownerId: string) {
    store.invalidateOwner(ownerId)
    await options.refresh(ownerId)
  }

  function pathOf(entry: UserFileEntry, dirPath: string): string {
    return entry.path || joinPath(dirPath, entry.name)
  }

  async function download(entry: UserFileEntry, ownerId: string) {
    if (entry.type !== 'file') return
    try {
      const blob = await filesApi.download(entry.path, ownerId || undefined)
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
    }
  }

  async function upload(files: File[], target: { ownerId: string; path: string }) {
    if (!files.length || uploading.value) return
    uploading.value = true
    let done = 0
    try {
      const state = store.peek(target.ownerId, target.path)
      let names: string[]
      if (state.loaded && !state.error) {
        names = state.entries.map((item) => item.name)
      } else {
        const list = await filesApi.list({
          path: target.path || undefined,
          ownerId: target.ownerId || undefined,
        })
        names = list.map((item) => item.name)
      }
      const conflicts = files.filter((file) => names.includes(file.name))
      if (conflicts.length) {
        const labels = conflicts.map((file) => `「${file.name}」`).join('、')
        await ElMessageBox.confirm(`目标目录已存在 ${labels}，继续将覆盖原文件。`, '覆盖确认', {
          type: 'warning',
          confirmButtonText: '覆盖',
          cancelButtonText: '取消',
        })
      }
      for (const file of files) {
        await filesApi.upload(file, {
          path: joinPath(target.path, file.name),
          ownerId: target.ownerId || undefined,
        })
        done += 1
      }
      ElMessage.success(`已上传 ${done} 个文件`)
    } catch (err) {
      if (done > 0) ElMessage.error(`已上传 ${done} 个文件，其余失败：${describeError(err)}`)
      else if (err !== 'cancel') ElMessage.error(`上传失败：${describeError(err)}`)
    } finally {
      uploading.value = false
      if (done > 0) await afterMutation(target.ownerId)
    }
  }

  async function createFolder(ownerId: string, dirPath: string) {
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
    try {
      await filesApi.createDirectory(joinPath(dirPath, name), ownerId || undefined)
      ElMessage.success('文件夹已创建')
      await afterMutation(ownerId)
    } catch (err) {
      ElMessage.error(`创建失败：${describeError(err)}`)
    }
  }

  async function rename(entry: UserFileEntry, ownerId: string, dirPath: string) {
    const source = pathOf(entry, dirPath)
    const nextName = await promptName(entry)
    if (!nextName || nextName === entry.name) return
    try {
      await filesApi.move(source, joinPath(parentPath(source), nextName), ownerId || undefined)
      ElMessage.success('重命名完成')
      await afterMutation(ownerId)
    } catch (err) {
      ElMessage.error(`重命名失败：${describeError(err)}`)
    }
  }

  async function move(entry: UserFileEntry, ownerId: string, dirPath: string) {
    const source = pathOf(entry, dirPath)
    const destinationDir = await promptDestination(entry, dirPath)
    if (destinationDir === null) return
    const destination = joinPath(destinationDir, entry.name)
    if (destination === source) return
    if (entry.type === 'directory' && (destination === source || destination.startsWith(`${source}/`))) {
      ElMessage.warning('不能将目录移动到它自身或子目录中')
      return
    }
    try {
      await filesApi.move(source, destination, ownerId || undefined)
      ElMessage.success('移动完成')
      await afterMutation(ownerId)
    } catch (err) {
      ElMessage.error(`移动失败：${describeError(err)}`)
    }
  }

  async function remove(entry: UserFileEntry, ownerId: string, dirPath: string) {
    try {
      await ElMessageBox.confirm(
        `确定删除「${entry.name}」？${
          entry.type === 'directory' ? '非空目录需先清空，' : ''
        }此操作不可撤销。`,
        '删除确认',
        { type: 'warning', confirmButtonText: '删除', cancelButtonText: '取消' },
      )
    } catch {
      return
    }
    try {
      await filesApi.remove(pathOf(entry, dirPath), ownerId || undefined)
      ElMessage.success('已删除')
      await afterMutation(ownerId)
    } catch (err) {
      ElMessage.error(`删除失败：${describeError(err)}`)
    }
  }

  function openShare(entry: UserFileEntry) {
    if (!entry.id) {
      ElMessage.error('目录缺少稳定 ID，无法管理授权')
      return
    }
    shareTarget.value = entry
    shareVisible.value = true
  }

  return {
    uploading,
    shareVisible,
    shareTarget,
    download,
    upload,
    createFolder,
    rename,
    move,
    remove,
    openShare,
  }
}

async function promptName(entry: UserFileEntry): Promise<string | null> {
  try {
    const result = await ElMessageBox.prompt('新的名称', '重命名', {
      confirmButtonText: '确定',
      cancelButtonText: '取消',
      inputValue: entry.name,
      inputValidator: (value: string) => {
        const text = (value || '').trim()
        if (!text) return '名称不能为空'
        if (text.includes('/') || text.includes('\\')) return '名称不能包含路径分隔符'
        return true
      },
    })
    return result.value.trim()
  } catch {
    return null
  }
}

async function promptDestination(entry: UserFileEntry, dirPath: string): Promise<string | null> {
  try {
    const result = await ElMessageBox.prompt(
      '输入目标目录（相对你的空间根目录，使用 / 分隔），文件将移入该目录。',
      `移动「${entry.name}」`,
      {
        confirmButtonText: '移动',
        cancelButtonText: '取消',
        inputValue: dirPath,
        inputPlaceholder: '例如 research/2026',
      },
    )
    return result.value.trim().replace(/^\/+|\/+$/g, '')
  } catch {
    return null
  }
}
