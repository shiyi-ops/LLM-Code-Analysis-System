<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'
import { ArrowLeft, Loading, Location, Refresh } from '@element-plus/icons-vue'

import {
  artifactUrl,
  getReview,
  getReviewArtifact,
  getReviewPatch,
  getReviewSource,
} from '@/api/review'
import SourceViewer from '@/components/SourceViewer.vue'
import type {
  Evidence,
  Finding,
  ReviewMeta,
  ReviewTaskDetail,
  TierBObservation,
} from '@/types/review'
import { findDiffFile, parseUnifiedDiff, type DiffLine } from '@/utils/diff'
import { formatDateTime, formatDuration, severityMeta, statusMeta } from '@/utils/format'
import { localizeRuleMessage } from '@/utils/ruleMessages'

const route = useRoute()
const router = useRouter()

const taskId = computed(() => String(route.params.id))
const detail = ref<ReviewTaskDetail | null>(null)
const source = ref('')
const sourceLoaded = ref(false)
const sourceError = ref('')
const loading = ref(false)
const activeTab = ref('findings')
const selectedLine = ref<number | null>(null)
const viewerRef = ref<InstanceType<typeof SourceViewer> | null>(null)
const evidenceDialogVisible = ref(false)
const activeEvidenceId = ref<string | null>(null)
const selectedArtifact = ref<string | null>(null)
const artifactContent = ref('')
const artifactLoading = ref(false)
const artifactError = ref('')
const patch = ref('')
const patchLoaded = ref(false)
const patchLoading = ref(false)
const patchError = ref('')
let timer: number | undefined

const status = computed(() => detail.value?.status ?? 'pending')
const isPending = computed(() => status.value === 'pending' || status.value === 'running')
const tierBStatus = computed(() => detail.value?.tier_b_status ?? null)
const isTierBPending = computed(
  () => tierBStatus.value === 'pending' || tierBStatus.value === 'running',
)
const shouldPoll = computed(() => isPending.value || isTierBPending.value)
const statusInfo = computed(() => statusMeta(status.value))
const findings = computed<Finding[]>(() => detail.value?.result?.findings ?? [])
const evidence = computed<Evidence[]>(() => detail.value?.evidence ?? [])
const validation = computed(() => detail.value?.validation ?? null)
const meta = computed<ReviewMeta | null>(() => detail.value?.meta ?? null)
const isDiff = computed(() => detail.value?.review_mode === 'diff')
const diffMeta = computed(() => meta.value?.diff ?? null)
const hasDiffArtifact = computed(
  () => detail.value?.artifacts.includes('diff.json') ?? false,
)
const patchFiles = computed(() => (patch.value ? parseUnifiedDiff(patch.value) : []))
const diffFileView = computed(() =>
  findDiffFile(patchFiles.value, diffMeta.value?.path ?? detail.value?.filename ?? null),
)
const findingsByLine = computed(() => {
  const map = new Map<number, Finding[]>()
  for (const finding of findings.value) {
    if (!Number.isInteger(finding.line) || finding.line < 1) continue
    const bucket = map.get(finding.line)
    if (bucket) bucket.push(finding)
    else map.set(finding.line, [finding])
  }
  return map
})
const addedLineNumbers = computed<number[]>(() => {
  const fromPatch = new Set<number>()
  if (diffFileView.value) {
    for (const hunk of diffFileView.value.hunks) {
      for (const line of hunk.lines) {
        if (line.kind === 'add' && line.newLine != null) fromPatch.add(line.newLine)
      }
    }
  }
  if (fromPatch.size) return [...fromPatch].sort((a, b) => a - b)
  const lines: number[] = []
  for (const [start, end] of diffMeta.value?.added_ranges ?? []) {
    if (!Number.isFinite(start) || !Number.isFinite(end)) continue
    for (let line = Math.max(1, Math.floor(start)); line <= end && lines.length < 5000; line += 1) {
      lines.push(line)
    }
  }
  return lines
})
const disabledRuleIds = computed<string[]>(() => detail.value?.disabled_rule_ids ?? [])
const tierBObservations = computed<TierBObservation[]>(
  () => detail.value?.tier_b?.observations ?? [],
)
const activeEvidence = computed<Evidence | null>(
  () => evidence.value.find((item) => item.id === activeEvidenceId.value) ?? null,
)
const formattedArtifact = computed(() => {
  const raw = artifactContent.value
  if (!selectedArtifact.value?.endsWith('.json')) return raw
  try {
    return JSON.stringify(JSON.parse(raw), null, 2)
  } catch {
    return raw
  }
})

function stopPolling(): void {
  if (timer !== undefined) {
    window.clearInterval(timer)
    timer = undefined
  }
}

function startPolling(): void {
  stopPolling()
  timer = window.setInterval(() => {
    if (shouldPoll.value) {
      void fetchDetail(true)
    }
  }, 2000)
}

function diffStatusLabel(status: string): string {
  const labels: Record<string, string> = {
    added: '新增文件',
    modified: '修改',
    renamed: '重命名',
    deleted: '删除',
    copied: '复制',
    binary: '二进制',
  }
  return labels[status] ?? status
}

function findingsAt(line: DiffLine): Finding[] {
  if (line.newLine == null) return []
  return findingsByLine.value.get(line.newLine) ?? []
}

async function loadPatch(): Promise<void> {
  if (patchLoaded.value || patchLoading.value) return
  patchLoading.value = true
  patchError.value = ''
  try {
    patch.value = await getReviewPatch(taskId.value)
    patchLoaded.value = true
  } catch (error) {
    const message = error instanceof Error ? error.message : '补丁读取失败'
    patchError.value = /status code 404/.test(message)
      ? '补丁原文不可用：任务未保存补丁，且无法从仓库重新生成'
      : message
  } finally {
    patchLoading.value = false
  }
}

async function loadSource(): Promise<void> {
  try {
    source.value = await getReviewSource(taskId.value)
    sourceLoaded.value = true
    sourceError.value = ''
  } catch (error) {
    sourceError.value = error instanceof Error ? error.message : '源码读取失败'
  }
}

async function fetchDetail(silent = false): Promise<void> {
  if (!silent) loading.value = true
  try {
    const data = await getReview(taskId.value)
    detail.value = data
    if (data.status === 'completed' && !sourceLoaded.value) {
      await loadSource()
    }
    if (data.status === 'completed' && isDiff.value && !patchLoaded.value) {
      void loadPatch()
    }
    if (!shouldPoll.value) stopPolling()
  } catch (error) {
    if (!silent) {
      ElMessage.error(error instanceof Error ? error.message : '获取任务失败')
    }
    stopPolling()
  } finally {
    if (!silent) loading.value = false
  }
}

function locateLine(line: number): void {
  selectedLine.value = line
  activeTab.value = 'source'
  void nextTick(() => viewerRef.value?.revealLine(line))
}

function openEvidence(evidenceId: string): void {
  activeEvidenceId.value = evidenceId
  evidenceDialogVisible.value = true
}

function viewDiffArtifact(): void {
  if (!hasDiffArtifact.value) return
  activeTab.value = 'artifacts'
  void selectArtifact('diff.json')
}

async function selectArtifact(name: string): Promise<void> {
  if (selectedArtifact.value === name && !artifactError.value) return
  selectedArtifact.value = name
  artifactLoading.value = true
  artifactError.value = ''
  artifactContent.value = ''
  try {
    artifactContent.value = await getReviewArtifact(taskId.value, name)
  } catch (error) {
    artifactError.value = error instanceof Error ? error.message : '产物读取失败'
  } finally {
    artifactLoading.value = false
  }
}

async function copyArtifact(): Promise<void> {
  if (!artifactContent.value) return
  try {
    await navigator.clipboard.writeText(formattedArtifact.value)
    ElMessage.success('已复制产物内容')
  } catch {
    ElMessage.error('复制失败，请手动选择文本复制')
  }
}

function back(): void {
  void router.push({ name: 'history' })
}

function openBatch(batchId: string): void {
  void router.push({ name: 'history', query: { batch_id: batchId } })
}

function refresh(): void {
  void fetchDetail()
}

watch(
  () => route.params.id,
  () => {
    stopPolling()
    detail.value = null
    source.value = ''
    sourceLoaded.value = false
    sourceError.value = ''
    selectedLine.value = null
    activeTab.value = 'findings'
    selectedArtifact.value = null
    artifactContent.value = ''
    artifactError.value = ''
    patch.value = ''
    patchLoaded.value = false
    patchLoading.value = false
    patchError.value = ''
    void fetchDetail().then(() => {
      if (shouldPoll.value) startPolling()
    })
  },
)

onMounted(async () => {
  await fetchDetail()
  if (shouldPoll.value) startPolling()
})

onBeforeUnmount(stopPolling)
</script>

<template>
  <div class="page-container">
    <div class="detail-topbar">
      <el-button text :icon="ArrowLeft" @click="back">返回历史</el-button>
      <el-button :icon="Refresh" :loading="loading" @click="refresh">刷新</el-button>
    </div>

    <el-card v-if="!detail && loading" shadow="never" class="panel-card">
      <el-skeleton :rows="8" animated />
    </el-card>

    <template v-else-if="detail">
      <el-card shadow="never" class="detail-header-card">
        <div class="detail-title-row">
          <div>
            <div class="title-line">
              <h1>{{ detail.filename }}</h1>
              <el-tag :type="statusInfo.type" round>{{ statusInfo.label }}</el-tag>
              <el-tag v-if="detail.replay" type="warning" effect="plain" round>
                replay · 缓存回放
              </el-tag>
              <el-tag v-if="isDiff" type="info" effect="plain" round>增量 diff</el-tag>
            </div>
            <div class="meta-row">
              <span>任务 ID：<code>{{ detail.id }}</code></span>
              <span v-if="detail.batch_id">
                批次：
                <el-link
                  type="primary"
                  :underline="false"
                  @click="openBatch(detail.batch_id)"
                >
                  {{ detail.batch_id.slice(0, 8) }}…
                </el-link>
              </span>
              <span>提交时间：{{ formatDateTime(detail.created_at) }}</span>
              <span v-if="detail.model">模型：{{ detail.model }}</span>
              <span v-if="detail.repo_root">
                仓库：<code>{{ detail.repo_root }}</code>
              </span>
              <span v-if="detail.duration_ms != null">
                耗时：{{ formatDuration(detail.duration_ms) }}
              </span>
            </div>
          </div>
          <div class="count-chips">
            <div class="chip">
              <strong>{{ detail.evidence_count }}</strong>
              <span>证据</span>
            </div>
            <div class="chip">
              <strong>{{ detail.finding_count }}</strong>
              <span>发现</span>
            </div>
          </div>
        </div>
      </el-card>

      <el-card v-if="isPending" shadow="never" class="panel-card">
        <div class="pending-box">
          <el-icon class="spin"><Loading /></el-icon>
          <div>
            <h3>{{ status === 'pending' ? '任务排队中' : '正在分析代码' }}</h3>
            <p>后台正在执行规则扫描、证据构建、模型审查与接地校验，请稍候…</p>
          </div>
        </div>
        <el-progress
          :percentage="status === 'pending' ? 10 : 55"
          :indeterminate="true"
          :duration="2"
        />
      </el-card>

      <el-card v-else-if="status === 'failed'" shadow="never" class="panel-card">
        <el-result
          icon="error"
          title="审查失败"
          :sub-title="detail.error || '未知错误'"
        >
          <template #extra>
            <el-button type="primary" @click="back">返回重新提交</el-button>
          </template>
        </el-result>
      </el-card>

      <template v-else>
        <el-card shadow="never" class="panel-card">
          <template #header>
            <div class="card-title">审查摘要</div>
          </template>
          <p class="summary-text">{{ detail.result?.summary || '暂无摘要' }}</p>
          <div v-if="validation" class="validation-row">
            <el-tag :type="validation.complete ? 'success' : 'warning'" effect="light">
              接地校验 {{ validation.complete ? '全部通过' : '存在未通过项' }}
            </el-tag>
            <el-tag v-if="validation.raw_hallucination" type="info" effect="plain">
              原始幻觉率
              {{ (validation.raw_hallucination.rate * 100).toFixed(1) }}%
            </el-tag>
            <el-tag v-if="validation.dropped_finding_indices.length" type="danger" effect="plain">
              剔除 {{ validation.dropped_finding_indices.length }} 条
            </el-tag>
            <el-tag
              v-if="validation.rewritten_finding_indices.length"
              type="warning"
              effect="plain"
            >
              改写行号 {{ validation.rewritten_finding_indices.length }} 条
            </el-tag>
          </div>
        </el-card>

        <el-card v-if="isDiff" shadow="never" class="panel-card diff-detail-card">
          <template #header>
            <div class="card-title diff-result-title">
              <span>增量 Diff 信息</span>
              <el-button
                v-if="hasDiffArtifact"
                size="small"
                type="primary"
                plain
                @click="viewDiffArtifact"
              >
                查看 diff.json 产物
              </el-button>
            </div>
          </template>
          <el-descriptions v-if="diffMeta" :column="3" border size="small">
            <el-descriptions-item label="Diff 目标文件">
              <code>{{ diffMeta.path }}</code>
            </el-descriptions-item>
            <el-descriptions-item label="变更状态">
              {{ diffMeta.status }}
            </el-descriptions-item>
            <el-descriptions-item label="新增行数">
              {{ diffMeta.added_line_count }}
            </el-descriptions-item>
            <el-descriptions-item label="新增行号范围" :span="2">
              <template v-if="diffMeta.added_ranges.length">
                <el-tag
                  v-for="(range, index) in diffMeta.added_ranges"
                  :key="index"
                  size="small"
                  effect="plain"
                  style="margin-right: 6px"
                >
                  {{ range[0] }}-{{ range[1] }}
                </el-tag>
              </template>
              <span v-else>—</span>
            </el-descriptions-item>
            <el-descriptions-item label="上下文容差">
              {{ diffMeta.context_lines }}
            </el-descriptions-item>
            <el-descriptions-item label="发现过滤" :span="3">
              原始 {{ diffMeta.raw_finding_count }} 条 → 保留
              {{ diffMeta.kept_finding_count }} 条 → 剔除
              {{ diffMeta.dropped_finding_count }} 条
            </el-descriptions-item>
            <el-descriptions-item v-if="detail.repo_root" label="仓库根目录" :span="3">
              <code>{{ detail.repo_root }}</code>
            </el-descriptions-item>
          </el-descriptions>
          <p v-else class="hint">
            该 diff 任务尚未生成 meta.diff 摘要（任务可能仍在执行或失败）。
          </p>
          <p v-if="!hasDiffArtifact" class="hint" style="margin-top: 8px">
            当前任务尚未生成 diff.json 产物（任务可能仍在执行或失败）。
          </p>
        </el-card>

        <el-card shadow="never" class="panel-card tabs-card">
          <el-tabs v-model="activeTab">
            <el-tab-pane label="审查结论" name="findings">
              <el-empty v-if="!findings.length" description="未发现需要报告的缺陷" />
              <div v-else class="finding-grid">
                <article v-for="(finding, index) in findings" :key="index" class="finding-card">
                  <header>
                    <el-tag
                      :type="severityMeta(finding.severity).type"
                      effect="dark"
                      size="small"
                    >
                      {{ severityMeta(finding.severity).label }}
                    </el-tag>
                    <h3>{{ finding.title }}</h3>
                    <el-button
                      text
                      type="primary"
                      size="small"
                      :icon="Location"
                      @click="locateLine(finding.line)"
                    >
                      定位第 {{ finding.line }} 行
                    </el-button>
                  </header>
                  <p class="finding-reason">{{ finding.reason }}</p>
                  <blockquote v-if="finding.quote" class="quote">{{ finding.quote }}</blockquote>
                  <p v-if="finding.suggestion" class="suggestion">
                    <strong>修复建议：</strong>{{ finding.suggestion }}
                  </p>
                  <footer>
                    <span class="evidence-refs">
                      证据：
                      <template v-if="finding.evidence_ids.length">
                        <el-link
                          v-for="evidenceId in finding.evidence_ids"
                          :key="evidenceId"
                          type="primary"
                          :underline="false"
                          class="evidence-link"
                          @click="openEvidence(evidenceId)"
                        >
                          {{ evidenceId }}
                        </el-link>
                      </template>
                      <span v-else>—</span>
                    </span>
                    <span v-if="finding.tier">Tier {{ finding.tier }}</span>
                  </footer>
                </article>
              </div>
            </el-tab-pane>

            <el-tab-pane v-if="isDiff" label="Diff 变更" name="diffview">
              <div v-if="patchLoading" class="artifact-placeholder">
                <el-icon class="spin"><Loading /></el-icon>
                <span>正在读取补丁原文…</span>
              </div>
              <el-alert
                v-else-if="patchError"
                type="error"
                :title="patchError"
                :closable="false"
              />
              <el-alert
                v-else-if="!diffFileView"
                type="info"
                title="补丁中没有当前文件的差异内容"
                :closable="false"
              />
              <div v-else class="diff-view">
                <div class="diff-view__header">
                  <strong>{{ diffMeta?.path || diffFileView.path }}</strong>
                  <el-tag size="small" effect="plain">
                    {{ diffStatusLabel(diffMeta?.status || 'modified') }}
                  </el-tag>
                  <span v-if="diffMeta" class="diff-view__stats">
                    新增 {{ diffMeta.added_line_count }} 行 · 上下文容差
                    {{ diffMeta.context_lines }} 行
                  </span>
                </div>
                <div
                  v-for="(hunk, hunkIndex) in diffFileView.hunks"
                  :key="hunkIndex"
                  class="diff-hunk"
                >
                  <div class="diff-hunk__header">{{ hunk.header }}</div>
                  <div
                    v-for="(line, lineIndex) in hunk.lines"
                    :key="lineIndex"
                    class="diff-line"
                    :class="`diff-line--${line.kind}`"
                  >
                    <span class="diff-line__no">{{ line.oldLine ?? '' }}</span>
                    <span class="diff-line__no">{{ line.newLine ?? '' }}</span>
                    <span class="diff-line__sign">
                      {{ line.kind === 'add' ? '+' : line.kind === 'del' ? '-' : ' ' }}
                    </span>
                    <div class="diff-line__main">
                      <pre class="diff-line__content">{{ line.content || ' ' }}</pre>
                      <div v-if="findingsAt(line).length" class="diff-line__findings">
                        <template
                          v-for="(finding, findingIndex) in findingsAt(line)"
                          :key="findingIndex"
                        >
                          <button
                            type="button"
                            class="diff-finding"
                            @click="locateLine(finding.line)"
                          >
                            <el-tag
                              :type="severityMeta(finding.severity).type"
                              size="small"
                              effect="dark"
                            >
                              {{ severityMeta(finding.severity).label }}
                            </el-tag>
                            <span>{{ finding.title }}</span>
                            <span class="diff-finding__line">L{{ finding.line }}</span>
                          </button>
                          <el-link
                            v-for="evidenceId in finding.evidence_ids"
                            :key="evidenceId"
                            type="primary"
                            :underline="false"
                            class="evidence-link"
                            @click="openEvidence(evidenceId)"
                          >
                            {{ evidenceId }}
                          </el-link>
                        </template>
                      </div>
                    </div>
                  </div>
                </div>
              </div>
            </el-tab-pane>

            <el-tab-pane label="源码定位" name="source">
              <div v-if="sourceError" class="source-error">
                <el-alert type="error" :title="sourceError" :closable="false" />
              </div>
              <div v-else class="source-layout">
                <SourceViewer
                  ref="viewerRef"
                  :source="source"
                  language="java"
                  :findings="findings"
                  :selected-line="selectedLine"
                  :added-lines="isDiff ? addedLineNumbers : []"
                />
                <aside class="source-side">
                  <h4>发现位置</h4>
                  <el-empty
                    v-if="!findings.length"
                    description="暂无发现"
                    :image-size="64"
                  />
                  <button
                    v-for="(finding, index) in findings"
                    :key="index"
                    class="locate-item"
                    :class="{ active: selectedLine === finding.line }"
                    @click="locateLine(finding.line)"
                  >
                    <el-tag
                      :type="severityMeta(finding.severity).type"
                      size="small"
                      effect="light"
                    >
                      {{ severityMeta(finding.severity).label }}
                    </el-tag>
                    <span class="locate-title">{{ finding.title }}</span>
                    <span class="locate-line">L{{ finding.line }}</span>
                  </button>
                </aside>
              </div>
            </el-tab-pane>

            <el-tab-pane label="证据链" name="evidence">
              <el-table :data="evidence" stripe style="width: 100%">
                <el-table-column prop="id" label="ID" width="96" />
                <el-table-column
                  prop="rule_id"
                  label="规则"
                  min-width="220"
                  show-overflow-tooltip
                />
                <el-table-column label="行号" width="90">
                  <template #default="{ row }">
                    {{ row.start_line
                    }}<span v-if="row.end_line !== row.start_line">-{{ row.end_line }}</span>
                  </template>
                </el-table-column>
                <el-table-column prop="snippet" label="证据片段" min-width="320">
                  <template #default="{ row }">
                    <pre class="snippet">{{ row.snippet }}</pre>
                  </template>
                </el-table-column>
                <el-table-column label="说明" min-width="220" show-overflow-tooltip>
                  <template #default="{ row }">
                    {{ localizeRuleMessage(row.rule_id, row.message) }}
                  </template>
                </el-table-column>
              </el-table>
            </el-tab-pane>

            <el-tab-pane label="校验详情" name="validation">
              <pre class="json-block">{{ JSON.stringify(detail.validation, null, 2) }}</pre>
            </el-tab-pane>

            <el-tab-pane label="运行留痕" name="trace">
              <el-descriptions
                v-if="meta || detail.disabled_rule_ids.length"
                :column="2"
                border
                size="small"
              >
                <el-descriptions-item label="Run ID">
                  {{ meta?.run_id || detail.run_id || '—' }}
                </el-descriptions-item>
                <el-descriptions-item label="提示词版本">
                  {{ meta?.prompt_version || '—' }}
                </el-descriptions-item>
                <el-descriptions-item label="请求模型">
                  {{ meta?.requested_model || detail.model || '—' }}
                </el-descriptions-item>
                <el-descriptions-item label="响应模型">
                  {{ (meta?.response_models ?? []).join(' / ') || '—' }}
                </el-descriptions-item>
                <el-descriptions-item label="快照日期">
                  {{ meta?.snapshot_date || '—' }}
                </el-descriptions-item>
                <el-descriptions-item label="生成时间">
                  {{ formatDateTime(meta?.generated_at) }}
                </el-descriptions-item>
                <el-descriptions-item label="Semgrep 版本">
                  {{ meta?.semgrep_version || '—' }}
                </el-descriptions-item>
                <el-descriptions-item label="规则集 commit">
                  <code v-if="meta?.rule_commit">{{ meta.rule_commit }}</code>
                  <span v-else>—</span>
                </el-descriptions-item>
                <el-descriptions-item label="Token 用量">
                  <template v-if="meta?.token_usage">
                    总计 {{ meta.token_usage.total_tokens }}（输入
                    {{ meta.token_usage.prompt_tokens }} / 输出
                    {{ meta.token_usage.completion_tokens }}）
                  </template>
                  <span v-else>未返回用量</span>
                </el-descriptions-item>
                <el-descriptions-item label="耗时">
                  {{ formatDuration(detail.duration_ms) }}
                </el-descriptions-item>
                <el-descriptions-item label="源码窗口" :span="2">
                  <template v-if="meta?.prompt_source">
                    {{ meta.prompt_source.windowed ? '按证据 ±30 行开窗发送' : '全文发送' }}；
                    发送 {{ meta.prompt_source.kept_lines }} 行，省略
                    {{ meta.prompt_source.omitted_lines }} 行；校验使用完整
                    {{ meta.total_lines ?? '—' }} 行源码
                  </template>
                  <span v-else>—</span>
                </el-descriptions-item>
                <el-descriptions-item label="本次禁用规则" :span="2">
                  <template v-if="disabledRuleIds.length">
                    <el-tag
                      v-for="rule in disabledRuleIds"
                      :key="rule"
                      size="small"
                      effect="plain"
                      style="margin-right: 6px"
                    >
                      {{ rule }}
                    </el-tag>
                  </template>
                  <span v-else>无（仅使用全局配置）</span>
                </el-descriptions-item>
                <el-descriptions-item label="原始扫描输出" :span="2">
                  <span v-if="meta?.raw_output_path">{{ meta.raw_output_path }}</span>
                  <span v-else>—</span>
                </el-descriptions-item>
              </el-descriptions>
              <el-empty v-else description="暂无运行留痕信息" />
            </el-tab-pane>

            <el-tab-pane label="原始产物" name="artifacts">
              <el-empty v-if="!detail.artifacts.length" description="暂无产物" />
              <div v-else class="artifact-layout">
                <aside class="artifact-list">
                  <button
                    v-for="name in detail.artifacts"
                    :key="name"
                    type="button"
                    class="artifact-item"
                    :class="{ active: selectedArtifact === name }"
                    @click="selectArtifact(name)"
                  >
                    {{ name }}
                  </button>
                </aside>
                <section class="artifact-preview">
                  <template v-if="selectedArtifact">
                    <header class="artifact-toolbar">
                      <strong>{{ selectedArtifact }}</strong>
                      <div>
                        <el-button
                          size="small"
                          :disabled="!artifactContent"
                          @click="copyArtifact"
                        >
                          复制内容
                        </el-button>
                        <el-button
                          size="small"
                          tag="a"
                          :href="artifactUrl(detail.id, selectedArtifact)"
                          target="_blank"
                        >
                          下载
                        </el-button>
                      </div>
                    </header>
                    <div v-if="artifactLoading" class="artifact-placeholder">
                      <el-icon class="spin"><Loading /></el-icon>
                      <span>正在读取产物…</span>
                    </div>
                    <el-alert
                      v-else-if="artifactError"
                      type="error"
                      :title="artifactError"
                      :closable="false"
                    />
                    <pre v-else class="json-block artifact-content">{{ formattedArtifact }}</pre>
                  </template>
                  <div v-else class="artifact-placeholder">
                    点击左侧文件即可在此直接查看内容，无需下载
                  </div>
                </section>
              </div>
            </el-tab-pane>
          </el-tabs>
        </el-card>

        <!-- Tier B is a collapsed, evidence-free supplementary section. It is
             never merged with Tier A findings or metrics. -->
        <el-card class="panel-card tier-b-card" shadow="never">
          <template #header>
            <div class="card-title tier-b-title">
              <span>Tier B 补充观察</span>
              <el-tag type="warning" effect="plain" size="small">未经证据验证</el-tag>
              <el-tag type="info" effect="plain" size="small">不计入 A 级指标</el-tag>
            </div>
          </template>
          <div v-if="tierBStatus === 'pending' || tierBStatus === 'running'" class="tier-b-pending">
            <el-icon class="spin"><Loading /></el-icon>
            <span>
              {{ tierBStatus === 'pending' ? 'Tier B 排队中' : 'Tier B 正在生成无证据补充观察' }}，
              请稍候…
            </span>
          </div>
          <el-alert
            v-else-if="tierBStatus === 'failed'"
            type="warning"
            :closable="false"
            :title="detail.tier_b_error || 'Tier B 未完成'"
            description="Tier A 的结论与校验不受影响；Tier B 仅作为独立补充记录。"
          />
          <p v-if="detail.tier_b" class="hint" style="margin-bottom: 8px">
            <template v-if="detail.tier_b_model">模型：{{ detail.tier_b_model }}　</template>
            <template v-if="detail.tier_b.prompt_version">
              提示词：{{ detail.tier_b.prompt_version }}　
            </template>
            <template v-if="detail.tier_b.elapsed_ms != null">
              耗时：{{ formatDuration(detail.tier_b.elapsed_ms) }}　
            </template>
            <template v-if="detail.tier_b.token_usage">
              Token：{{ detail.tier_b.token_usage.total_tokens }}（输入
              {{ detail.tier_b.token_usage.prompt_tokens }} / 输出
              {{ detail.tier_b.token_usage.completion_tokens }}）
            </template>
          </p>
          <el-collapse v-if="detail.tier_b">
            <el-collapse-item name="tier-b">
              <template #title>
                <span>
                  {{ detail.tier_b.summary || '查看 Tier B 补充观察' }}
                  <em class="tier-b-count">（{{ tierBObservations.length }} 条）</em>
                </span>
              </template>
              <el-empty
                v-if="!tierBObservations.length"
                description="Tier B 未给出补充观察"
                :image-size="64"
              />
              <div v-else class="finding-grid">
                <article
                  v-for="(observation, index) in tierBObservations"
                  :key="index"
                  class="finding-card tier-b-card-item"
                >
                  <header>
                    <el-tag
                      :type="severityMeta(observation.severity).type"
                      effect="dark"
                      size="small"
                    >
                      {{ severityMeta(observation.severity).label }}
                    </el-tag>
                    <el-tag type="info" effect="plain" size="small">
                      {{ observation.cwe }}
                    </el-tag>
                    <h3>{{ observation.title }}</h3>
                  </header>
                  <p class="finding-reason">{{ observation.reason }}</p>
                  <p v-if="observation.suggestion" class="suggestion">
                    <strong>修复建议：</strong>{{ observation.suggestion }}
                  </p>
                  <footer>
                    <span>Tier B · 无行号、无证据引用，请人工复核</span>
                  </footer>
                </article>
              </div>
            </el-collapse-item>
          </el-collapse>
          <div v-else class="tier-b-pending">
            <span>暂无 Tier B 结果</span>
          </div>
        </el-card>
      </template>
    </template>

    <el-card v-else shadow="never" class="panel-card">
      <el-empty description="未找到任务" />
    </el-card>

    <el-dialog v-model="evidenceDialogVisible" title="证据溯源" width="680px">
      <el-descriptions v-if="activeEvidence" :column="1" border>
        <el-descriptions-item label="证据 ID">{{ activeEvidence.id }}</el-descriptions-item>
        <el-descriptions-item label="规则（rule_id）">
          <code>{{ activeEvidence.rule_id }}</code>
        </el-descriptions-item>
        <el-descriptions-item label="严重级别">{{ activeEvidence.severity }}</el-descriptions-item>
        <el-descriptions-item label="CWE">{{ activeEvidence.cwe || '—' }}</el-descriptions-item>
        <el-descriptions-item label="源码位置">
          {{ activeEvidence.file }}
          <span v-if="activeEvidence.start_line === activeEvidence.end_line">
            :{{ activeEvidence.start_line }}
          </span>
          <span v-else>
            :{{ activeEvidence.start_line }}-{{ activeEvidence.end_line }}
          </span>
        </el-descriptions-item>
        <el-descriptions-item label="证据片段">
          <pre class="snippet">{{ activeEvidence.snippet }}</pre>
        </el-descriptions-item>
        <el-descriptions-item label="规则说明">{{ localizeRuleMessage(activeEvidence.rule_id, activeEvidence.message) }}</el-descriptions-item>
        <el-descriptions-item label="指纹">
          <code>{{ activeEvidence.fingerprint }}</code>
        </el-descriptions-item>
      </el-descriptions>
      <el-empty v-else description="未找到对应的基础证据" />
    </el-dialog>
  </div>
</template>
