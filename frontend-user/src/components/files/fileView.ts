export type FileSortField = 'name' | 'time' | 'size'
export type FileSortOrder = 'asc' | 'desc'
export type FileViewMode = 'list' | 'grid'

export interface FileSort {
  field: FileSortField
  order: FileSortOrder
}

export const DEFAULT_SORT: FileSort = { field: 'name', order: 'asc' }

export function sortValue(sort: FileSort): string {
  return `${sort.field}:${sort.order}`
}

export function parseSort(value: string): FileSort {
  const [field, order] = value.split(':')
  const validField = field === 'time' || field === 'size' ? field : 'name'
  const validOrder = order === 'desc' ? 'desc' : 'asc'
  return { field: validField, order: validOrder }
}
