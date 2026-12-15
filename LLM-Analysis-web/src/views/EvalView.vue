<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import { ElMessage } from 'element-plus'
import { DataAnalysis, Download, Refresh, VideoPlay } from '@element-plus/icons-vue'

import {
  createEval,
  evalCsvUrl,
  getEval,
  listEvalSamples,
  listEvals,
  resumeEval,
} from '@/api/eval'
import type {
  CreateEvalPayload,
  EvalMetrics,
  EvalMode,
  EvalRun,
  EvalSample,
} from '@/types/eval'
import { EVAL_MODE_META } from '@/types/eval'
import { formatDateTime, statusMeta } from '@/utils/format'

type MetricKey =
  | 'precision'
  | 'recall'
  | 'f1'
  | 'line_hit_rate'
  | 'raw_hallucination_rate'
  | 'grounded_rate'
  | 'residual_hallucination_rate'
  | 'dismissal_error_rate'

const metricDefs: Array<{ key: MetricKey; name: string; definition: string }> = [
  { key: 'precision', name: 'Precision', definition: '正确结论数 / 全部 A 级结论数' },
  { key: 'recall', name: 'Recall', definition: '正确结论数 / 标准答案缺陷数' },
  { key: 'f1', name: 'F1', definition: 'Precision 与 Recall 的调和平均' },
  { key: 'line_hit_rate', name: 'line_hit_rate', definition: '行号落在标准答案 ±2 行内的比例' },
  {
    key: 'raw_hallucination_rate',
    name: 'raw_hallucination_rate',
    definition: '未通过 C1–C4 的原始结论数 / 全部原始结论数',
  },
  {
    key: 'grounded_rate',
    name: 'grounded_rate',
    definition: '通过全部校验的结论数 / 全部结论数（校验后统计）',
  },
  {
    key: 'residual_hallucination_rate',
    name: 'residual_hallucination_rate',
    definition: '1 − A 级结论 precision，度量校验漏网率',
  },
  {
    key: 'dismissal_error_rate',
    name: 'dismissal_error_rate',
    definition: '被 dismissed 但为真阳性的证据数 / 全部 dismissed 证据数',
  },
]

const modeOptions: Array<{ value: EvalMode; label: string }> = (
  Object.keys(EVAL_MODE_META) as EvalMode[]
).map((value) => ({ value, label: EVAL_MODE_META[value].label }))

const sampleStatusOptions = [
  { label: '全部状态', value: '' },
  { label: '等待中', value: 'pending' },
  { label: '执行中', value: 'running' },
  { label: '已完成', value: 'completed' },
  { label: '失败', value: 'failed' },
]

const form = reactive({
  mode: 'B3' as EvalMode,
  ground_truth_path: '',
  source_root: '',
  model: '',
  snapshot_date: '',
  limit: undefined as number | undefined,
  concurrency: 2,
  line_tolerance: 2,
  tier_b_model: '',
})

const creating = ref(false)
const loadingList = ref(false)
const loadingDetail = ref(false)
const loadingSamples = ref(false)
const resumingId = ref('')

const runs = ref<EvalRun[]>([])
const totalRuns = ref(0)
const runsQuery = reactive({ page: 1, pageSize: 10 })

const activeId = ref('')
const activeRun = ref<EvalRun | null>(null)
const samples = ref<EvalSample[]>([])
const samplesTotal = ref(0)
const samplesQuery = reactive({ page: 1, pageSize: 20, status: '' })

function errorText(error: unknown): string {
  return error instanceof Error ? error.message : '操作失败'
}

function formatMetric(value: number | null | undefined): string {
  if (value === null || value === undefined) return '—'
  return `${(value * 100).toFixed(2)}%`
}

function formatSampleMetric(sample: EvalSample, key: MetricKey): string {
  return formatMetric(sample.metrics?.[key])
}

function canResume(run: EvalRun): boolean {
  return run.status === 'failed' || (run.status === 'completed' && run.failed_samples > 0)
}

function modeLabel(mode: string): string {
  return EVAL_MODE_META[mode as EvalMode]?.label ?? mode
}

function modeTagType(mode: string): 'success' | 'info' | 'warning' {
  if (mode === 'B3') return 'success'
  if (mode === 'B2') return 'warning'
  return 'info'
}

const metricCards = computed(() => {
  const metrics = activeRun.value?.metrics
  return metricDefs.map((item) => ({
    ...item,
    value: metrics ? metrics[item.key] : null,
  }))
})

const progressPercent = computed(() => {
  const run = activeRun.value
  if (!run || run.total_samples <= 0) return 0
  const done = run.completed_samples + run.failed_samples
  return Math.min(100, Math.round((done / run.total_samples) * 100))
})

const progressStatus = computed<'success' | 'exception' | 'warning' | undefined>(() => {
  const run = activeRun.value
  if (!run) return undefined
  if (run.status === 'failed' || run.failed_samples > 0) return 'exception'
  if (run.status === 'completed') return 'success'
  if (run.status === 'running') return 'warning'
  return undefined
})

const hasLiveRuns = computed(
  () =>
    runs.value.some((run) => run.status === 'pending' || run.status === 'running') ||
    activeRun.value?.status === 'pending' ||
    activeRun.value?.status === 'running',
)

let pollTimer: number | undefined

function stopPolling(): void {
  if (pollTimer !== undefined) {
    window.clearTimeout(pollTimer)
    pollTimer = undefined
  }
}

async function loadRuns(silent = false): Promise<void> {
  if (!silent) loadingList.value = true
  try {
    const data = await listEvals({
      limit: runsQuery.pageSize,
      offset: (runsQuery.page - 1) * runsQuery.pageSize,
    })
    runs.value = data.items
    totalRuns.value = data.total
    if (!activeId.value && data.items.length > 0) {
      activeId.value = data.items[0].id
      activeRun.value = data.items[0]
      await Promise.all([loadActive(silent), loadSamples(silent)])
    }
  } catch (error) {
    if (!silent) ElMessage.error(errorText(error))
  } finally {
    if (!silent) loadingList.value = false
  }
}

async function loadActive(silent = false): Promise<void> {
  const id = activeId.value
  if (!id) {
    activeRun.value = null
    return
  }
  if (!silent) loadingDetail.value = true
  try {
    const run = await getEval(id)
    if (id !== activeId.value) return
    activeRun.value = run
    const index = runs.value.findIndex((item) => item.id === id)
    if (index >= 0) runs.value[index] = run
  } catch (error) {
    if (!silent) ElMessage.error(errorText(error))
  } finally {
    if (!silent) loadingDetail.value = false
  }
}

async function loadSamples(silent = false): Promise<void> {
  const id = activeId.value
  if (!id) {
    samples.value = []
    samplesTotal.value = 0
    return
  }
  if (!silent) loadingSamples.value = true
  try {
    const data = await listEvalSamples(id, {
      limit: samplesQuery.pageSize,
      offset: (samplesQuery.page - 1) * samplesQuery.pageSize,
      status: samplesQuery.status || undefined,
    })
    if (id !== activeId.value) return
    samples.value = data.items
    samplesTotal.value = data.total
  } catch (error) {
    if (!silent) ElMessage.error(errorText(error))
  } finally {
    if (!silent) loadingSamples.value = false
  }
}

async function pollOnce(): Promise<void> {
  await loadRuns(true)
  if (activeId.value) {
    await Promise.all([loadActive(true), loadSamples(true)])
  }
}

function schedulePolling(): void {
  stopPolling()
  if (!hasLiveRuns.value) return
  pollTimer = window.setTimeout(async () => {
    pollTimer = undefined
    try {
      await pollOnce()
    } finally {
      schedulePolling()
    }
  }, 2000)
}

watch(hasLiveRuns, (live) => {
  if (live) schedulePolling()
  else stopPolling()
})

async function selectRun(run: EvalRun): Promise<void> {
  activeId.value = run.id
  activeRun.value = run
  samplesQuery.page = 1
  await Promise.all([loadActive(), loadSamples()])
}

async function submitCreate(): Promise<void> {
  if (!form.ground_truth_path.trim()) {
    ElMessage.warning('请填写 ground truth 文件路径')
    return
  }
  creating.value = true
  try {
    const payload: CreateEvalPayload = {
      mode: form.mode,
      ground_truth_path: form.ground_truth_path.trim(),
      source_root: form.source_root.trim() || undefined,
      model: form.model.trim() || undefined,
      snapshot_date: form.snapshot_date.trim() || undefined,
      line_tolerance: form.line_tolerance,
      concurrency: form.concurrency,
      tier_b_model: form.tier_b_model.trim() || undefined,
    }
    if (form.limit && form.limit > 0) payload.limit = form.limit
    const run = await createEval(payload)
    ElMessage.success(`评测任务已创建（共 ${run.total_samples} 个样本）`)
    activeId.value = run.id
    activeRun.value = run
    samples.value = []
    samplesTotal.value = 0
    samplesQuery.page = 1
    samplesQuery.status = ''
    await loadRuns()
    await Promise.all([loadActive(), loadSamples()])
  } catch (error) {
    ElMessage.error(errorText(error))
  } finally {
    creating.value = false
  }
}

async function handleResume(run: EvalRun): Promise<void> {
  resumingId.value = run.id
  try {
    await resumeEval(run.id)
    ElMessage.success('已重新开始评测')
    activeId.value = run.id
    activeRun.value = run
    samplesQuery.page = 1
    await loadRuns()
    await Promise.all([loadActive(), loadSamples()])
  } catch (error) {
    ElMessage.error(errorText(error))
  } finally {
    resumingId.value = ''
  }
}

function openCsv(run: EvalRun): void {
  window.open(evalCsvUrl(run.id), '_blank', 'noopener')
}

function refreshAll(): void {
  void loadRuns()
  if (activeId.value) {
    void loadActive()
    void loadSamples()
  }
}

function handleRunsPageChange(page: number): void {
  runsQuery.page = page
  void loadRuns()
}

function handleSamplesPageChange(page: number): void {
  samplesQuery.page = page
  void loadSamples()
}

function handleSampleFilterChange(): void {
  samplesQuery.page = 1
  void loadSamples()
}

onMounted(() => {
  void loadRuns()
})

onBeforeUnmount(() => {
  stopPolling()
})
</script>

<template>
  <div class="page-container">
    <el-card shadow="never" class="panel-card">
      <template #header>
        <div class="card-title">
          <el-icon><DataAnalysis /></el-icon>
          批量评测
        </div>
      </template>

      <el-alert
        type="info"
        :closable="false"
        show-icon
        title="三组基线共用同一套八项指标"
        description="B1 仅 Semgrep 原始告警；B2 纯大模型（无证据）；B3 本方案（证据约束 + C1–C4 校验后的 A 级结论）。每个样本独立执行并持久化，失败样本可在评测结束后继续评测。"
      />

      <el-form :model="form" label-position="top" class="eval-form">
        <el-row :gutter="16">
          <el-col :xs="24" :sm="12" :md="8">
            <el-form-item label="评测模式" required>
              <el-select v-model="form.mode" style="width: 100%">
                <el-option
                  v-for="item in modeOptions"
                  :key="item.value"
                  :label="item.label"
                  :value="item.value"
                />
              </el-select>
            </el-form-item>
          </el-col>
          <el-col :xs="24" :sm="12" :md="8">
            <el-form-item label="Ground truth 文件" required>
              <el-input
                v-model="form.ground_truth_path"
                placeholder="CSV 或 JSON 绝对路径（相对项目根）"
                clearable
              />
            </el-form-item>
          </el-col>
          <el-col :xs="24" :sm="12" :md="8">
            <el-form-item label="样本源码根目录">
              <el-input
                v-model="form.source_root"
                placeholder="OWASP 仓库根目录（JSON 可留空）"
                clearable
              />
            </el-form-item>
          </el-col>
          <el-col :xs="24" :sm="12" :md="8">
            <el-form-item label="模型（可选）">
              <el-input v-model="form.model" placeholder="留空使用默认模型" clearable />
            </el-form-item>
          </el-col>
          <el-col :xs="24" :sm="12" :md="8">
            <el-form-item label="模型快照日期（可选）">
              <el-input v-model="form.snapshot_date" placeholder="例如 2026-12-15" clearable />
            </el-form-item>
          </el-col>
          <el-col :xs="24" :sm="12" :md="8">
            <el-form-item label="样本数量上限（可选）">
              <el-input-number
                v-model="form.limit"
                :min="1"
                :step="50"
                controls-position="right"
                style="width: 100%"
                placeholder="全部样本"
              />
            </el-form-item>
          </el-col>
          <el-col :xs="24" :sm="12" :md="8">
            <el-form-item label="并发数">
              <el-select v-model="form.concurrency" style="width: 100%">
                <el-option label="1（串行）" :value="1" />
                <el-option label="2（并发）" :value="2" />
              </el-select>
            </el-form-item>
          </el-col>
          <el-col :xs="24" :sm="12" :md="8">
            <el-form-item label="行号匹配容差">
              <el-input-number
                v-model="form.line_tolerance"
                :min="0"
                :max="10"
                controls-position="right"
                style="width: 100%"
              />
            </el-form-item>
          </el-col>
          <el-col :xs="24" :sm="12" :md="8">
            <el-form-item label="Tier B 模型（可选）">
              <el-input v-model="form.tier_b_model" placeholder="仅 B3 记录" clearable />
            </el-form-item>
          </el-col>
        </el-row>
      </el-form>

      <div class="eval-actions">
        <el-button type="primary" :loading="creating" @click="submitCreate">
          创建评测
        </el-button>
      </div>

      <el-collapse>
        <el-collapse-item title="指标定义（需求文档 §5.2）" name="metrics">
          <el-table :data="metricDefs" stripe size="small" style="width: 100%">
            <el-table-column prop="name" label="指标" width="240" />
            <el-table-column prop="definition" label="定义" min-width="400" />
          </el-table>
        </el-collapse-item>
      </el-collapse>
    </el-card>

    <el-card shadow="never" class="panel-card">
      <template #header>
        <div class="eval-toolbar">
          <div class="card-title">评测历史</div>
          <el-button :icon="Refresh" size="small" :loading="loadingList" @click="refreshAll">
            刷新
          </el-button>
        </div>
      </template>

      <el-table
        v-loading="loadingList"
        :data="runs"
        stripe
        style="width: 100%"
        empty-text="暂无评测记录"
      >
        <el-table-column label="创建时间" width="170">
          <template #default="{ row }">{{ formatDateTime(row.created_at) }}</template>
        </el-table-column>
        <el-table-column label="模式" width="120">
          <template #default="{ row }">
            <el-tag :type="modeTagType(row.mode)" size="small">{{ modeLabel(row.mode) }}</el-tag>
          </template>
        </el-table-column>
        <el-table-column label="状态" width="100">
          <template #default="{ row }">
            <el-tag :type="statusMeta(row.status).type" size="small">
              {{ statusMeta(row.status).label }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column label="样本" width="120">
          <template #default="{ row }">
            <span>{{ row.completed_samples + row.failed_samples }}/{{ row.total_samples }}</span>
            <span v-if="row.failed_samples > 0" class="sample-error">
              （失败 {{ row.failed_samples }}）
            </span>
          </template>
        </el-table-column>
        <el-table-column label="Precision" width="110">
          <template #default="{ row }">{{ formatMetric(row.metrics?.precision) }}</template>
        </el-table-column>
        <el-table-column label="Recall" width="110">
          <template #default="{ row }">{{ formatMetric(row.metrics?.recall) }}</template>
        </el-table-column>
        <el-table-column label="F1" width="110">
          <template #default="{ row }">{{ formatMetric(row.metrics?.f1) }}</template>
        </el-table-column>
        <el-table-column label="操作" width="250" fixed="right">
          <template #default="{ row }">
            <el-button link type="primary" @click="selectRun(row)">查看</el-button>
            <el-button
              v-if="canResume(row)"
              link
              type="warning"
              :loading="resumingId === row.id"
              :icon="VideoPlay"
              @click="handleResume(row)"
            >
              继续评测
            </el-button>
            <el-button
              v-if="row.csv_available"
              link
              type="primary"
              :icon="Download"
              @click="openCsv(row)"
            >
              CSV
            </el-button>
          </template>
        </el-table-column>
      </el-table>

      <div class="eval-pagination">
        <el-pagination
          :current-page="runsQuery.page"
          :page-size="runsQuery.pageSize"
          :total="totalRuns"
          layout="total, prev, pager, next"
          small
          background
          @current-change="handleRunsPageChange"
        />
      </div>
    </el-card>

    <el-card v-if="activeRun" v-loading="loadingDetail" shadow="never" class="panel-card">
      <template #header>
        <div class="eval-detail-header">
          <div class="card-title">
            <el-icon><DataAnalysis /></el-icon>
            评测详情
          </div>
          <div class="eval-tags">
            <el-tag :type="modeTagType(activeRun.mode)">{{ modeLabel(activeRun.mode) }}</el-tag>
            <el-tag :type="statusMeta(activeRun.status).type">
              {{ statusMeta(activeRun.status).label }}
            </el-tag>
          </div>
        </div>
      </template>

      <el-descriptions :column="3" size="small" border>
        <el-descriptions-item label="评测 ID" :span="2">{{ activeRun.id }}</el-descriptions-item>
        <el-descriptions-item label="并发 / 容差">
          {{ activeRun.concurrency }} / ±{{ activeRun.line_tolerance }} 行
        </el-descriptions-item>
        <el-descriptions-item label="Ground truth" :span="2">
          {{ activeRun.ground_truth_path || '—' }}
        </el-descriptions-item>
        <el-descriptions-item label="样本源码根目录">
          {{ activeRun.source_root || '—' }}
        </el-descriptions-item>
        <el-descriptions-item label="模型">{{ activeRun.model || '—' }}</el-descriptions-item>
        <el-descriptions-item label="快照日期">
          {{ activeRun.snapshot_date || '—' }}
        </el-descriptions-item>
        <el-descriptions-item label="Tier B 模型">
          {{ activeRun.tier_b_model || '—' }}
        </el-descriptions-item>
        <el-descriptions-item label="提示词版本">
          {{ activeRun.prompt_version || '—' }}
        </el-descriptions-item>
        <el-descriptions-item label="规则 commit">
          {{ activeRun.rule_commit || '—' }}
        </el-descriptions-item>
        <el-descriptions-item label="Semgrep 版本">
          {{ activeRun.semgrep_version || '—' }}
        </el-descriptions-item>
        <el-descriptions-item label="创建 / 完成">
          {{ formatDateTime(activeRun.created_at) }} / {{ formatDateTime(activeRun.finished_at) }}
        </el-descriptions-item>
      </el-descriptions>

      <el-alert
        v-if="activeRun.error"
        type="warning"
        :closable="false"
        show-icon
        :title="activeRun.error"
        style="margin-top: 14px"
      />

      <div class="eval-progress-row">
        <el-progress
          :percentage="progressPercent"
          :status="progressStatus"
          :stroke-width="10"
          style="flex: 1"
        />
        <span class="eval-progress-text">
          {{ activeRun.completed_samples }}/{{ activeRun.total_samples }} 完成，{{
            activeRun.failed_samples
          }} 失败
        </span>
      </div>

      <div class="eval-actions-row">
        <el-button :icon="Refresh" size="small" @click="refreshAll">刷新</el-button>
        <el-button
          v-if="canResume(activeRun)"
          type="warning"
          size="small"
          :icon="VideoPlay"
          :loading="resumingId === activeRun.id"
          @click="handleResume(activeRun)"
        >
          继续评测（只重跑未完成样本）
        </el-button>
        <el-button
          v-if="activeRun.csv_available"
          type="primary"
          size="small"
          :icon="Download"
          @click="openCsv(activeRun)"
        >
          下载 metrics.csv
        </el-button>
      </div>

      <div class="metric-grid">
        <div v-for="item in metricCards" :key="item.key" class="metric-card">
          <div class="metric-name">{{ item.name }}</div>
          <div class="metric-value">{{ formatMetric(item.value) }}</div>
          <div class="metric-def">{{ item.definition }}</div>
        </div>
      </div>

      <div class="eval-section-header">
        <span class="eval-section-title">样本明细</span>
        <el-select
          v-model="samplesQuery.status"
          size="small"
          style="width: 130px"
          @change="handleSampleFilterChange"
        >
          <el-option
            v-for="item in sampleStatusOptions"
            :key="item.value"
            :label="item.label"
            :value="item.value"
          />
        </el-select>
      </div>

      <el-table
        v-loading="loadingSamples"
        :data="samples"
        stripe
        size="small"
        style="width: 100%"
        empty-text="暂无样本记录"
      >
        <el-table-column prop="sample_id" label="样本" width="180" show-overflow-tooltip />
        <el-table-column prop="file" label="文件" min-width="240" show-overflow-tooltip />
        <el-table-column label="状态" width="90">
          <template #default="{ row }">
            <el-tag :type="statusMeta(row.status).type" size="small">
              {{ statusMeta(row.status).label }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column label="Precision" width="100">
          <template #default="{ row }">{{ formatSampleMetric(row, 'precision') }}</template>
        </el-table-column>
        <el-table-column label="Recall" width="100">
          <template #default="{ row }">{{ formatSampleMetric(row, 'recall') }}</template>
        </el-table-column>
        <el-table-column label="F1" width="100">
          <template #default="{ row }">{{ formatSampleMetric(row, 'f1') }}</template>
        </el-table-column>
        <el-table-column label="line_hit_rate" width="120">
          <template #default="{ row }">{{ formatSampleMetric(row, 'line_hit_rate') }}</template>
        </el-table-column>
        <el-table-column label="错误" min-width="220" show-overflow-tooltip>
          <template #default="{ row }">
            <span v-if="row.error" class="sample-error">{{ row.error }}</span>
            <span v-else>—</span>
          </template>
        </el-table-column>
      </el-table>

      <div class="eval-pagination">
        <el-pagination
          :current-page="samplesQuery.page"
          :page-size="samplesQuery.pageSize"
          :total="samplesTotal"
          layout="total, prev, pager, next"
          small
          background
          @current-change="handleSamplesPageChange"
        />
      </div>
    </el-card>
  </div>
</template>

<style scoped>
.eval-form {
  margin-top: 18px;
}

.eval-actions {
  display: flex;
  justify-content: flex-end;
  margin-bottom: 8px;
}

.eval-toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  width: 100%;
}

.eval-detail-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  width: 100%;
  gap: 12px;
}

.eval-tags {
  display: flex;
  align-items: center;
  gap: 8px;
}

.eval-progress-row {
  display: flex;
  align-items: center;
  gap: 14px;
  margin: 16px 0 4px;
}

.eval-progress-text {
  color: #606266;
  font-size: 13px;
  white-space: nowrap;
}

.eval-actions-row {
  display: flex;
  flex-wrap: wrap;
  gap: 10px;
  margin: 12px 0 4px;
}

.metric-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(190px, 1fr));
  gap: 12px;
  margin: 16px 0 6px;
}

.metric-card {
  border: 1px solid var(--el-border-color-lighter);
  border-radius: 8px;
  padding: 12px 14px;
  background: var(--el-fill-color-blank);
}

.metric-name {
  color: #606266;
  font-size: 13px;
  font-weight: 600;
}

.metric-value {
  font-size: 22px;
  font-weight: 600;
  margin: 6px 0;
}

.metric-def {
  color: #909399;
  font-size: 12px;
  line-height: 1.4;
}

.eval-section-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin: 20px 0 10px;
}

.eval-section-title {
  font-size: 15px;
  font-weight: 600;
}

.eval-pagination {
  display: flex;
  justify-content: flex-end;
  margin-top: 12px;
}

.sample-error {
  color: var(--el-color-danger);
}
</style>
