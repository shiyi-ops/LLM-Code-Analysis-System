<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'
import { ArrowLeft, Loading, Location, Refresh } from '@element-plus/icons-vue'

import { artifactUrl, getReview, getReviewSource } from '@/api/review'
import SourceViewer from '@/components/SourceViewer.vue'
import type { Evidence, Finding, ReviewTaskDetail } from '@/types/review'
import { formatDateTime, formatDuration, severityMeta, statusMeta } from '@/utils/format'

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
let timer: number | undefined

const status = computed(() => detail.value?.status ?? 'pending')
const isPending = computed(() => status.value === 'pending' || status.value === 'running')
const statusInfo = computed(() => statusMeta(status.value))
const findings = computed<Finding[]>(() => detail.value?.result?.findings ?? [])
const evidence = computed<Evidence[]>(() => detail.value?.evidence ?? [])
const validation = computed(() => detail.value?.validation ?? null)

function stopPolling(): void {
  if (timer !== undefined) {
    window.clearInterval(timer)
    timer = undefined
  }
}

function startPolling(): void {
  stopPolling()
  timer = window.setInterval(() => {
    if (isPending.value) {
      void fetchDetail(true)
    }
  }, 2000)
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
    if (!isPending.value) stopPolling()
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

function back(): void {
  void router.push({ name: 'history' })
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
    void fetchDetail().then(() => {
      if (isPending.value) startPolling()
    })
  },
)

onMounted(async () => {
  await fetchDetail()
  if (isPending.value) startPolling()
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
            </div>
            <div class="meta-row">
              <span>任务 ID：<code>{{ detail.id }}</code></span>
              <span>提交时间：{{ formatDateTime(detail.created_at) }}</span>
              <span v-if="detail.model">模型：{{ detail.model }}</span>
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
                    <span>证据：{{ finding.evidence_ids.join('、') }}</span>
                    <span v-if="finding.tier">Tier {{ finding.tier }}</span>
                  </footer>
                </article>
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
                <el-table-column
                  prop="message"
                  label="说明"
                  min-width="220"
                  show-overflow-tooltip
                />
              </el-table>
            </el-tab-pane>

            <el-tab-pane label="校验详情" name="validation">
              <pre class="json-block">{{ JSON.stringify(detail.validation, null, 2) }}</pre>
            </el-tab-pane>

            <el-tab-pane label="原始产物" name="artifacts">
              <el-empty v-if="!detail.artifacts.length" description="暂无产物" />
              <div v-else class="artifact-list">
                <el-link
                  v-for="name in detail.artifacts"
                  :key="name"
                  :href="artifactUrl(detail.id, name)"
                  target="_blank"
                  type="primary"
                >
                  {{ name }}
                </el-link>
              </div>
            </el-tab-pane>
          </el-tabs>
        </el-card>
      </template>
    </template>

    <el-card v-else shadow="never" class="panel-card">
      <el-empty description="未找到任务" />
    </el-card>
  </div>
</template>
