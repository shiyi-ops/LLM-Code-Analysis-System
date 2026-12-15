export type EvalMode = 'B1' | 'B2' | 'B3'
export type EvalStatus = 'pending' | 'running' | 'completed' | 'failed'

export const EVAL_MODE_META: Record<EvalMode, { label: string; description: string }> = {
  B1: { label: 'B1 仅静态', description: 'Semgrep 原始告警作为结论' },
  B2: { label: 'B2 纯大模型', description: '无证据约束的大模型输出' },
  B3: { label: 'B3 本方案', description: '证据约束 + C1–C4 校验后的 A 级结论' },
}

export interface EvalMetrics {
  precision: number | null
  recall: number | null
  f1: number | null
  line_hit_rate: number | null
  raw_hallucination_rate: number | null
  grounded_rate: number | null
  residual_hallucination_rate: number | null
  dismissal_error_rate: number | null
  [key: string]: number | null
}

export interface EvalRun {
  id: string
  status: EvalStatus
  task_id: string | null
  ground_truth_path: string | null
  mode: EvalMode
  source_root: string | null
  model: string | null
  snapshot_date: string | null
  prompt_version: string | null
  rule_commit: string | null
  semgrep_version: string | null
  tier_b_model: string | null
  line_tolerance: number
  concurrency: number
  total_samples: number
  completed_samples: number
  failed_samples: number
  csv_available: boolean
  metrics: EvalMetrics | null
  error: string | null
  created_at: string
  started_at: string | null
  finished_at: string | null
}

export interface EvalSample {
  id: number
  sample_id: string
  file: string | null
  status: EvalStatus
  error: string | null
  metrics: EvalMetrics | null
  counts: Record<string, number> | null
  created_at: string
  started_at: string | null
  finished_at: string | null
}

export interface EvalRunList {
  items: EvalRun[]
  total: number
}

export interface EvalSampleList {
  items: EvalSample[]
  total: number
}

export interface CreateEvalPayload {
  mode: EvalMode
  ground_truth_path: string
  source_root?: string
  model?: string
  snapshot_date?: string
  line_tolerance?: number
  concurrency?: number
  rule_commit?: string
  semgrep_version?: string
  tier_b_model?: string
  sample_ids?: string[]
  limit?: number
}
