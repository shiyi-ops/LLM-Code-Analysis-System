export type ReviewStatus = 'pending' | 'running' | 'completed' | 'failed'
export type TierBStatus = 'pending' | 'running' | 'completed' | 'failed'
export type ReviewMode = 'file' | 'diff'

export interface DiffEntry {
  path: string
  status: 'reviewed' | 'skipped' | 'failed' | string
  reason: string | null
  task_id: string | null
  error: string | null
}

export interface ReviewCreated {
  task_id: string
  status: ReviewStatus
  filename: string
  batch_id: string | null
  task_ids: string[]
  total: number
  entries: DiffEntry[]
}

export interface ReviewTaskSummary {
  id: string
  filename: string
  source_kind: string
  batch_id: string | null
  replay: boolean
  review_mode: ReviewMode
  repo_root: string | null
  status: ReviewStatus
  model: string | null
  run_id: string | null
  evidence_count: number
  finding_count: number
  duration_ms: number | null
  error: string | null
  tier_b_status: TierBStatus | null
  tier_b_model: string | null
  tier_b_error: string | null
  tier_b_duration_ms: number | null
  tier_b_started_at: string | null
  tier_b_finished_at: string | null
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
  cwe?: string | null
}

export interface TierBObservation {
  severity: string
  cwe: string
  title: string
  reason: string
  suggestion: string
}

export interface TierBResult {
  run_id?: string
  status?: string
  summary: string
  observations: TierBObservation[]
  requested_model?: string
  response_models?: string[]
  snapshot_date?: string
  prompt_version?: string
  elapsed_ms?: number
  observation_count?: number
  token_usage?: {
    prompt_tokens: number
    completion_tokens: number
    total_tokens: number
  } | null
  generated_at?: string
}

export interface TokenUsage {
  prompt_tokens: number
  completion_tokens: number
  total_tokens: number
}

export interface PromptSource {
  windowed: boolean
  kept_lines: number
  omitted_lines: number
}

export interface DiffMeta {
  path: string
  status: string
  added_line_count: number
  added_ranges: number[][]
  context_lines: number
  raw_finding_count: number
  kept_finding_count: number
  dropped_finding_count: number
}

export interface DiffHunk {
  old_start: number
  old_count?: number
  new_start: number
  new_count?: number
  lines?: string[]
}

export interface DroppedFindingSummary {
  rule_id: string
  file: string
  start_line: number
  end_line: number
}

export interface DiffArtifact {
  file: string
  old_path?: string | null
  status: string
  added_lines: number[]
  removed_lines: number[]
  hunks: DiffHunk[]
  context_lines: number
  raw_finding_count: number
  kept_finding_count: number
  dropped_finding_count: number
  dropped_findings?: DroppedFindingSummary[]
}

export interface ReviewMeta {
  run_id?: string
  file?: string
  source_path?: string
  total_lines?: number
  evidence_count?: number
  prompt_version?: string
  requested_model?: string
  response_models?: string[]
  snapshot_date?: string
  generated_at?: string
  semgrep_version?: string | null
  rule_commit?: string | null
  raw_output_path?: string | null
  disabled_rule_ids?: string[]
  prompt_source?: PromptSource
  token_usage?: TokenUsage | null
  diff?: DiffMeta | null
}

export interface ReviewTaskDetail extends ReviewTaskSummary {
  result: ReviewResult | null
  validation: ValidationReport | null
  meta: ReviewMeta | null
  tier_b: TierBResult | null
  disabled_rule_ids: string[]
  evidence: Evidence[]
  artifacts: string[]
}

export interface ReviewList {
  items: ReviewTaskSummary[]
  total: number
}
