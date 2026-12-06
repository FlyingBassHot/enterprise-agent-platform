import type { Component } from 'vue'
import {
  Delete,
  Document,
  Download,
  Edit,
  FolderAdd,
  Share,
  Upload,
  View,
  Rank,
} from '@element-plus/icons-vue'
import type { UserFileEntry } from '@own/types'

export type FileActionKey =
  | 'open'
  | 'preview'
  | 'upload'
  | 'new-folder'
  | 'download'
  | 'rename'
  | 'move'
  | 'delete'
  | 'share'

export interface FileAction {
  key: FileActionKey
  label: string
  icon: Component
  danger?: boolean
}

export interface FileActionContext {
  /** The scope allows writes (personal space or a writable shared directory). */
  writable: boolean
  /** Directory belongs to the signed-in user, so its grants can be managed. */
  canShare: boolean
}

export function buildFileActions(entry: UserFileEntry, ctx: FileActionContext): FileAction[] {
  if (entry.type === 'directory') {
    const actions: FileAction[] = [
      { key: 'open', label: '打开目录', icon: View },
    ]
    if (ctx.writable) {
      actions.push(
        { key: 'upload', label: '上传到此处', icon: Upload },
        { key: 'new-folder', label: '在此新建文件夹', icon: FolderAdd },
        { key: 'rename', label: '重命名', icon: Edit },
        { key: 'move', label: '移动到…', icon: Rank },
        { key: 'delete', label: '删除', icon: Delete, danger: true },
      )
    }
    if (ctx.canShare) actions.push({ key: 'share', label: '共享权限…', icon: Share })
    return actions
  }

  const actions: FileAction[] = [
    { key: 'preview', label: '预览', icon: Document },
    { key: 'download', label: '下载', icon: Download },
  ]
  if (ctx.writable) {
    actions.push(
      { key: 'rename', label: '重命名', icon: Edit },
      { key: 'move', label: '移动到…', icon: Rank },
      { key: 'delete', label: '删除', icon: Delete, danger: true },
    )
  }
  return actions
}
