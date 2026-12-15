import http from './http'
import type {
  CreateEvalPayload,
  EvalRun,
  EvalRunList,
  EvalSampleList,
} from '@/types/eval'

export async function createEval(payload: CreateEvalPayload): Promise<EvalRun> {
  const { data } = await http.post<EvalRun>('/eval/run', payload)
  return data
}

export async function listEvals(params: {
  limit?: number
  offset?: number
  status?: string
} = {}): Promise<EvalRunList> {
  const { data } = await http.get<EvalRunList>('/eval/runs', { params })
  return data
}

export async function getEval(evalId: string): Promise<EvalRun> {
  const { data } = await http.get<EvalRun>(`/eval/${evalId}`)
  return data
}

export async function listEvalSamples(
  evalId: string,
  params: {
    limit?: number
    offset?: number
    status?: string
  } = {},
): Promise<EvalSampleList> {
  const { data } = await http.get<EvalSampleList>(`/eval/${evalId}/samples`, { params })
  return data
}

export async function resumeEval(evalId: string): Promise<EvalRun> {
  const { data } = await http.post<EvalRun>(`/eval/${evalId}/resume`)
  return data
}

export function evalCsvUrl(evalId: string): string {
  const base = (import.meta.env.VITE_API_BASE_URL || '/api').replace(/\/$/, '')
  return `${base}/eval/${evalId}/csv`
}
