import http from './http'
import type { ReviewCreated, ReviewList, ReviewTaskDetail } from '@/types/review'

export interface CreateReviewPayload {
  file?: File
  diffFile?: File
  diffText?: string
  path?: string
  repoRoot?: string
  base?: string
  head?: string
  diffContextLines?: number | null
  disabledRuleIds?: string[]
}

export interface ReplayReviewPayload {
  run_id?: string
  run_dir?: string
}

export async function createReview(payload: CreateReviewPayload): Promise<ReviewCreated> {
  const disabled = (payload.disabledRuleIds ?? []).map((item) => item.trim()).filter(Boolean)
  const path = payload.path?.trim()
  const repoRoot = payload.repoRoot?.trim()
  const base = payload.base?.trim()
  const head = payload.head?.trim()
  const diffText = payload.diffText
  const hasDiffText = Boolean(diffText && diffText.trim())
  const hasDiff = hasDiffText || Boolean(base || head) || Boolean(payload.diffFile)
  const context =
    payload.diffContextLines == null || Number.isNaN(payload.diffContextLines)
      ? null
      : payload.diffContextLines

  if (payload.file || payload.diffFile) {
    const form = new FormData()
    if (payload.file) form.append('file', payload.file)
    if (payload.diffFile) form.append('diff', payload.diffFile)
    if (!payload.file && path) form.append('path', path)
    if (repoRoot) form.append('repo_root', repoRoot)
    if (base) form.append('base', base)
    if (head) form.append('head', head)
    if (context != null) form.append('diff_context_lines', String(context))
    if (disabled.length) form.append('disabled_rule_ids', JSON.stringify(disabled))
    const { data } = await http.post<ReviewCreated>('/review', form)
    return data
  }
  if (!path && !hasDiff) {
    throw new Error('请选择 Java 文件、上传补丁或填写文件路径')
  }
  const body: Record<string, unknown> = {}
  if (path) body.path = path
  if (hasDiffText) body.diff_text = diffText
  if (repoRoot) body.repo_root = repoRoot
  if (base) body.base = base
  if (head) body.head = head
  if (context != null) body.diff_context_lines = context
  if (disabled.length) body.disabled_rule_ids = disabled
  const { data } = await http.post<ReviewCreated>('/review', body)
  return data
}

export async function getReview(taskId: string): Promise<ReviewTaskDetail> {
  const { data } = await http.get<ReviewTaskDetail>(`/review/${taskId}`)
  return data
}

export async function replayReview(payload: ReplayReviewPayload): Promise<ReviewTaskDetail> {
  const { data } = await http.post<ReviewTaskDetail>('/review/replay', payload)
  return data
}

export async function getReviewSource(taskId: string): Promise<string> {
  const { data } = await http.get<string>(`/review/${taskId}/source`, { responseType: 'text' })
  return data
}

export async function getReviewPatch(taskId: string): Promise<string> {
  const { data } = await http.get<string>(`/review/${taskId}/patch`, { responseType: 'text' })
  return data
}

export async function listReviews(params: {
  limit?: number
  offset?: number
  status?: string
  batch_id?: string
} = {}): Promise<ReviewList> {
  const { data } = await http.get<ReviewList>('/reviews', { params })
  return data
}

export function artifactUrl(taskId: string, name: string): string {
  const base = (import.meta.env.VITE_API_BASE_URL || '/api').replace(/\/$/, '')
  return `${base}/review/${taskId}/artifacts/${encodeURIComponent(name)}`
}

export async function getReviewArtifact(taskId: string, name: string): Promise<string> {
  const { data } = await http.get<string>(
    `/review/${taskId}/artifacts/${encodeURIComponent(name)}`,
    { responseType: 'text' },
  )
  return typeof data === 'string' ? data : JSON.stringify(data)
}
