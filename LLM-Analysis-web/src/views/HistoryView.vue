<script setup lang="ts">
import { onMounted, reactive, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'
import { Refresh } from '@element-plus/icons-vue'

import { listReviews } from '@/api/review'
import type { ReviewTaskSummary } from '@/types/review'
import { formatDateTime, formatDuration, statusMeta } from '@/utils/format'

const router = useRouter()
const route = useRoute()
const loading = ref(false)
const rows = ref<ReviewTaskSummary[]>([])
const total = ref(0)
const query = reactive({ page: 1, pageSize: 10, status: '' })
const batchId = ref<string>(String(route.query.batch_id || ''))
const batchIdDraft = ref(batchId.value)

const statusOptions = [
  { label: '全部状态', value: '' },
  { label: '等待中', value: 'pending' },
  { label: '执行中', value: 'running' },
  { label: '已完成', value: 'completed' },
  { label: '失败', value: 'failed' },
]

async function load(): Promise<void> {
  loading.value = true
  try {
    const data = await listReviews({
      limit: query.pageSize,
      offset: (query.page - 1) * query.pageSize,
      status: query.status || undefined,
      batch_id: batchId.value || undefined,
    })
    rows.value = data.items
    total.value = data.total
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : '加载历史失败')
  } finally {
    loading.value = false
  }
}

function handleStatusChange(): void {
  query.page = 1
  void load()
}

function applyBatchFilter(): void {
  const next = batchIdDraft.value.trim()
  batchId.value = next
  query.page = 1
  void router.replace({
    name: 'history',
    query: next ? { batch_id: next } : {},
  })
  void load()
}

function clearBatchFilter(): void {
  batchIdDraft.value = ''
  applyBatchFilter()
}

function filterByBatch(value: string): void {
  batchIdDraft.value = value
  applyBatchFilter()
}

function handlePageChange(page: number): void {
  query.page = page
  void load()
}

function handleSizeChange(size: number): void {
  query.pageSize = size
  query.page = 1
  void load()
}

function openReview(row: ReviewTaskSummary): void {
  void router.push({ name: 'review-detail', params: { id: row.id } })
}

watch(
  () => route.query.batch_id,
  (value) => {
    batchId.value = String(value || '')
    batchIdDraft.value = batchId.value
    query.page = 1
    void load()
  },
)

onMounted(() => {
  void load()
})
</script>

<template>
  <div class="page-container">
    <el-card shadow="never" class="panel-card">
      <template #header>
        <div class="card-title">审查历史</div>
      </template>

      <div class="toolbar">
        <div class="toolbar-left">
          <el-select
            v-model="query.status"
            style="width: 140px"
            @change="handleStatusChange"
          >
            <el-option
              v-for="option in statusOptions"
              :key="option.value"
              :label="option.label"
              :value="option.value"
            />
          </el-select>
          <el-input
            v-model="batchIdDraft"
            placeholder="按批次 ID 筛选"
            clearable
            style="width: 240px"
            @keyup.enter="applyBatchFilter"
            @clear="clearBatchFilter"
          />
          <el-button @click="applyBatchFilter">筛选批次</el-button>
          <el-button v-if="batchId" link type="primary" @click="clearBatchFilter">
            清除批次
          </el-button>
          <span style="color: var(--muted); font-size: 12px">共 {{ total }} 条任务</span>
        </div>
        <el-button :icon="Refresh" :loading="loading" @click="load">刷新</el-button>
      </div>

      <el-table v-loading="loading" :data="rows" stripe style="width: 100%">
        <el-table-column label="批次" width="130" show-overflow-tooltip>
          <template #default="{ row }">
            <el-link
              v-if="row.batch_id"
              type="primary"
              :underline="false"
              @click="filterByBatch(row.batch_id)"
            >
              {{ row.batch_id.slice(0, 8) }}…
            </el-link>
            <span v-else>—</span>
          </template>
        </el-table-column>
        <el-table-column prop="filename" label="文件名" min-width="200" show-overflow-tooltip />
        <el-table-column label="模式" width="90">
          <template #default="{ row }">
            <el-tag
              :type="row.review_mode === 'diff' ? 'warning' : 'info'"
              size="small"
              effect="plain"
              round
            >
              {{ row.review_mode === 'diff' ? 'diff' : '整文件' }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column label="状态" width="110">
          <template #default="{ row }">
            <el-tag :type="statusMeta(row.status).type" size="small" effect="light" round>
              {{ statusMeta(row.status).label }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column prop="evidence_count" label="证据" width="80" align="center" />
        <el-table-column prop="finding_count" label="发现" width="80" align="center" />
        <el-table-column label="模型" min-width="130" show-overflow-tooltip>
          <template #default="{ row }">{{ row.model || '—' }}</template>
        </el-table-column>
        <el-table-column label="耗时" width="100">
          <template #default="{ row }">{{ formatDuration(row.duration_ms) }}</template>
        </el-table-column>
        <el-table-column label="创建时间" width="180">
          <template #default="{ row }">{{ formatDateTime(row.created_at) }}</template>
        </el-table-column>
        <el-table-column label="操作" width="100" fixed="right">
          <template #default="{ row }">
            <el-button link type="primary" @click="openReview(row)">查看</el-button>
          </template>
        </el-table-column>
        <template #empty>
          <el-empty description="暂无审查记录" />
        </template>
      </el-table>

      <div class="pagination-wrap">
        <el-pagination
          :current-page="query.page"
          :page-size="query.pageSize"
          :page-sizes="[10, 20, 50]"
          :total="total"
          layout="total, sizes, prev, pager, next"
          @size-change="handleSizeChange"
          @current-change="handlePageChange"
        />
      </div>
    </el-card>
  </div>
</template>
