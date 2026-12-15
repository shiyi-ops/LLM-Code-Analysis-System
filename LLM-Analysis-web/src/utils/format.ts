import type { ReviewStatus } from '@/types/review'

export type TagType = 'primary' | 'success' | 'info' | 'warning' | 'danger'

const STATUS_META: Record<ReviewStatus, { label: string; type: TagType }> = {
  pending: { label: '等待中', type: 'info' },
  running: { label: '执行中', type: 'warning' },
  completed: { label: '已完成', type: 'success' },
  failed: { label: '失败', type: 'danger' },
}

export function statusMeta(status: string): { label: string; type: TagType } {
  return STATUS_META[status as ReviewStatus] ?? { label: status || '未知', type: 'info' }
}

export function formatDateTime(value: string | null | undefined): string {
  if (!value) return '—'
  // SQLite returns naive UTC datetimes; append Z when no timezone suffix exists.
  const normalized = /[zZ]|[+-]\d{2}:\d{2}$/.test(value) ? value : `${value}Z`
  const date = new Date(normalized)
  if (Number.isNaN(date.getTime())) return value
  const pad = (n: number) => String(n).padStart(2, '0')
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())} ${pad(
    date.getHours(),
  )}:${pad(date.getMinutes())}:${pad(date.getSeconds())}`
}

export function formatDuration(ms: number | null | undefined): string {
  if (ms == null) return '—'
  if (ms < 1000) return `${ms} ms`
  return `${(ms / 1000).toFixed(1)} s`
}

const SEVERITY_META: Record<string, { label: string; type: TagType }> = {
  critical: { label: '严重', type: 'danger' },
  high: { label: '高危', type: 'danger' },
  medium: { label: '中危', type: 'warning' },
  low: { label: '低危', type: 'info' },
}

export function severityMeta(severity: string): { label: string; type: TagType } {
  return (
    SEVERITY_META[(severity || '').toLowerCase()] ?? {
      label: severity || '未知',
      type: 'info',
    }
  )
}
