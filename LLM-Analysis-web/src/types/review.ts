export type ReviewStatus = 'pending' | 'running' | 'completed' | 'failed'

export interface ReviewCreated {
  task_id: string
  status: ReviewStatus
  filename: string
}

export interface ReviewTaskSummary {
  id: string
  filename: string
  source_kind: string
  status: ReviewStatus
  model: string | null
  run_id: string | null
  evidence_count: number
  finding_count: number
  duration_ms: number | null
  error: string | null
  created_at: string
  started_at: string | null
  finished_at: string | null
}

export interface Verdict {
  evidence_id: string
  verdict: string
  reason: string
}

export interface Finding {
  evidence_ids: string[]
  severity: string
  line: number
  quote: string
  title: string
  reason: string
  suggestion: string
  tier?: string | null
}

export interface ReviewResult {
  summary: string
  verdicts: Verdict[]
  findings: Finding[]
}

export interface RawHallucinationStats {
  finding_total: number
  finding_failed: number
  verdict_total: number
  verdict_failed: number
  total_conclusions: number
  failed_conclusions: number
  rate: number
}

export interface ValidationReport {
  complete: boolean
  needs_retry: boolean
  retry_feedback: string | null
  missing_verdict_ids: string[]
  unknown_verdict_ids: string[]
  duplicate_verdict_ids: string[]
  finding_reports: Array<Record<string, unknown>>
  dropped_finding_indices: number[]
  rewritten_finding_indices: number[]
  unreviewed_evidence_ids: string[]
  raw_hallucination: RawHallucinationStats | null
}

export interface Evidence {
  id: string
  rule_id: string
  severity: string
  file: string
  start_line: number
  end_line: number
  snippet: string
  message: string
  fingerprint: string
}

export interface ReviewTaskDetail extends ReviewTaskSummary {
  result: ReviewResult | null
  validation: ValidationReport | null
  meta: Record<string, unknown> | null
  evidence: Evidence[]
  artifacts: string[]
}

export interface ReviewList {
  items: ReviewTaskSummary[]
  total: number
}
