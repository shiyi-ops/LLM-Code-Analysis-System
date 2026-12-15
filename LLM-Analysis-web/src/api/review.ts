import http from './http'
import type { ReviewCreated, ReviewList, ReviewTaskDetail } from '@/types/review'

export interface CreateReviewPayload {
  file?: File
  path?: string
}

export async function createReview(payload: CreateReviewPayload): Promise<ReviewCreated> {
  if (payload.file) {
    const form = new FormData()
    form.append('file', payload.file)
    const { data } = await http.post<ReviewCreated>('/review', form)
    return data
  }
  if (!payload.path) {
    throw new Error('请选择 Java 文件或填写文件路径')
  }
  const { data } = await http.post<ReviewCreated>('/review', { path: payload.path })
  return data
}

export async function getReview(taskId: string): Promise<ReviewTaskDetail> {
  const { data } = await http.get<ReviewTaskDetail>(`/review/${taskId}`)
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
} = {}): Promise<ReviewList> {
  const { data } = await http.get<ReviewList>('/reviews', { params })
  return data
}

export function artifactUrl(taskId: string, name: string): string {
  const base = (import.meta.env.VITE_API_BASE_URL || '/api').replace(/\/$/, '')
  return `${base}/review/${taskId}/artifacts/${encodeURIComponent(name)}`
}
