import http from './http'
import type { ReviewCreated, ReviewList, ReviewTaskDetail } from '@/types/review'

export interface CreateReviewPayload {
  file?: File
  path?: string
  disabledRuleIds?: string[]
}

export interface ReplayReviewPayload {
  run_id?: string
  run_dir?: string
}

export async function createReview(payload: CreateReviewPayload): Promise<ReviewCreated> {
  const disabled = (payload.disabledRuleIds ?? []).map((item) => item.trim()).filter(Boolean)
  if (payload.file) {
    const form = new FormData()
    form.append('file', payload.file)
    if (disabled.length) {
      form.append('disabled_rule_ids', JSON.stringify(disabled))
    }
    const { data } = await http.post<ReviewCreated>('/review', form)
    return data
  }
  if (!payload.path) {
    throw new Error('请选择 Java 文件或填写文件路径')
  }
  const { data } = await http.post<ReviewCreated>('/review', {
    path: payload.path,
    disabled_rule_ids: disabled.length ? disabled : undefined,
  })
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
