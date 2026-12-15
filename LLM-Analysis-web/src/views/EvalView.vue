<script setup lang="ts">
import { DataAnalysis } from '@element-plus/icons-vue'

const metrics = [
  { name: 'Precision', definition: '正确结论数 / 全部 A 级结论数' },
  { name: 'Recall', definition: '正确结论数 / 标准答案缺陷数' },
  { name: 'F1', definition: 'Precision 与 Recall 的调和平均' },
  { name: 'line_hit_rate', definition: '行号落在标准答案 ±2 行内的比例' },
  { name: 'raw_hallucination_rate', definition: '未通过 C1–C4 的原始结论数 / 全部原始结论数' },
  { name: 'grounded_rate', definition: '通过全部校验的结论数 / 全部结论数（校验后统计）' },
  { name: 'residual_hallucination_rate', definition: '1 − A 级结论 precision，度量校验漏网率' },
  { name: 'dismissal_error_rate', definition: '被 dismissed 但为真阳性的证据数 / 全部 dismissed 证据数' },
]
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
        title="评测模块已预留接口"
        description="后端已提供 POST /api/eval/run 与 GET /api/eval/{eval_id}/metrics 路由，当前返回 501；后续在 app/services/eval_service.py 中接入指标引擎与 CSV 导出。"
      />

      <el-table :data="metrics" stripe style="width: 100%; margin-top: 18px">
        <el-table-column prop="name" label="指标" width="240" />
        <el-table-column prop="definition" label="定义（需求文档 §5.2）" min-width="400" />
      </el-table>
    </el-card>
  </div>
</template>
