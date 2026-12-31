<script setup lang="ts">
import { reactive, ref } from 'vue'
import { useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'
import type { UploadFile } from 'element-plus'
import { UploadFilled } from '@element-plus/icons-vue'

import { createReview, replayReview } from '@/api/review'
import type { DiffEntry, ReviewCreated } from '@/types/review'

const router = useRouter()
type Mode = 'upload' | 'path' | 'diff'
type DiffSource = 'text' | 'file' | 'git'
const mode = ref<Mode>('upload')
const diffSource = ref<DiffSource>('text')
const diffFile = ref<File | null>(null)
const diffResult = ref<ReviewCreated | null>(null)
const selectedFile = ref<File | null>(null)
const form = reactive({ path: 'samples/BuggyService.java' })
const diffForm = reactive({
  text: '',
  repoRoot: '',
  base: '',
  head: 'HEAD',
  targetPath: '',
  contextLines: '',
})
const disabledRulesText = ref('')
const submitting = ref(false)
const replayRunId = ref('')
const replaying = ref(false)

function parseDisabledRules(): string[] {
  return disabledRulesText.value
    .split(/[,，\n]/)
    .map((item) => item.trim())
    .filter(Boolean)
}

function handleChange(file: UploadFile): void {
  selectedFile.value = file.raw ?? null
}

function handleRemove(): void {
  selectedFile.value = null
}

function handleDiffFileChange(file: UploadFile): void {
  diffFile.value = file.raw ?? null
}

function handleDiffFileRemove(): void {
  diffFile.value = null
}

function entryStatusType(status: string): 'success' | 'info' | 'danger' {
  if (status === 'reviewed') return 'success'
  if (status === 'failed') return 'danger'
  return 'info'
}

function entryStatusLabel(status: string): string {
  if (status === 'reviewed') return '已生成任务'
  if (status === 'skipped') return '已跳过'
  if (status === 'failed') return '失败'
  return status
}

const diffReasonLabels: Record<string, string> = {
  deleted: '文件已删除',
  binary: '二进制文件',
  not_java: '非 Java 文件',
  no_added_lines: '没有新增行',
  invalid_path: '路径非法',
  missing_file: '源文件缺失',
}

function entryDetail(entry: DiffEntry): string {
  if (entry.error) return entry.error
  if (entry.reason) return diffReasonLabels[entry.reason] ?? entry.reason
  return '—'
}

function openTask(taskId: string): void {
  void router.push({ name: 'review-detail', params: { id: taskId } })
}

function openBatch(batchId: string): void {
  void router.push({ name: 'history', query: { batch_id: batchId } })
}

async function submit(): Promise<void> {
  if (mode.value === 'upload' && !selectedFile.value) {
    ElMessage.warning('请先选择一个 .java 文件')
    return
  }
  if (mode.value === 'path' && !form.path.trim()) {
    ElMessage.warning('请填写 Java 文件路径')
    return
  }
  if (mode.value === 'diff') {
    if (diffSource.value === 'text' && !diffForm.text.trim()) {
      ElMessage.warning('请粘贴 unified diff 补丁文本')
      return
    }
    if (diffSource.value === 'file' && !diffFile.value) {
      ElMessage.warning('请选择补丁文件')
      return
    }
    if (
      diffSource.value === 'git' &&
      (!diffForm.base.trim() || !diffForm.head.trim())
    ) {
      ElMessage.warning('请填写 base 与 head 提交或分支')
      return
    }
    const contextText = diffForm.contextLines.trim()
    if (contextText && !/^\d+$/.test(contextText)) {
      ElMessage.warning('上下文容差必须是非负整数')
      return
    }
  }
  submitting.value = true
  try {
    const disabledRuleIds = parseDisabledRules()
    if (mode.value === 'diff') {
      const contextText = diffForm.contextLines.trim()
      const common = {
        path: diffForm.targetPath.trim() || undefined,
        repoRoot: diffForm.repoRoot.trim() || undefined,
        diffContextLines: contextText ? Number(contextText) : null,
        disabledRuleIds,
      }
      let task: ReviewCreated
      if (diffSource.value === 'text') {
        task = await createReview({ ...common, diffText: diffForm.text })
      } else if (diffSource.value === 'file') {
        task = await createReview({ ...common, diffFile: diffFile.value as File })
      } else {
        task = await createReview({
          ...common,
          base: diffForm.base.trim(),
          head: diffForm.head.trim(),
        })
      }
      diffResult.value = task
      ElMessage.success(`已提交 diff 审查：${task.total} 个文件进入审查`)
      return
    }
    diffResult.value = null
    const task = await createReview(
      mode.value === 'upload'
        ? { file: selectedFile.value as File, disabledRuleIds }
        : { path: form.path.trim(), disabledRuleIds },
    )
    if (task.batch_id) {
      ElMessage.success(`已提交批次审查，共 ${task.total} 个文件，后台逐文件执行`)
      await router.push({ name: 'history', query: { batch_id: task.batch_id } })
      return
    }
    ElMessage.success('审查任务已提交')
    await router.push({ name: 'review-detail', params: { id: task.task_id } })
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : '提交失败')
  } finally {
    submitting.value = false
  }
}

async function replay(): Promise<void> {
  const runId = replayRunId.value.trim()
  if (!runId) {
    ElMessage.warning('请填写缓存运行 ID')
    return
  }
  replaying.value = true
  try {
    const task = await replayReview({ run_id: runId })
    ElMessage.success('已从缓存回放结果（replay，不调用模型与 Semgrep）')
    await router.push({ name: 'review-detail', params: { id: task.id } })
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : '回放失败')
  } finally {
    replaying.value = false
  }
}
</script>

<template>
  <div class="page-container">
    <section class="hero-card">
      <div>
        <p class="eyebrow">LLM-ANALYSIS</p>
        <h1>提交 Java 代码审查</h1>
        <p>
          静态分析提供可追溯的证据，大模型逐条表态并给出解释，程序化校验拦截越界行号与
          不实引用，让每一条审查结论都有据可查。
        </p>
      </div>
      <div class="hero-steps">
        <div class="hero-step"><b>STEP 01</b>Semgrep 规则扫描</div>
        <div class="hero-step"><b>STEP 02</b>构造证据池</div>
        <div class="hero-step"><b>STEP 03</b>DeepSeek 证据审查</div>
        <div class="hero-step"><b>STEP 04</b>接地校验与归档</div>
      </div>
    </section>

    <div class="home-grid">
      <el-card shadow="never" class="panel-card">
        <template #header>
          <div class="card-title">新建审查任务</div>
        </template>

        <el-radio-group v-model="mode" class="mode-switch">
          <el-radio-button value="upload">上传文件</el-radio-button>
          <el-radio-button value="path">服务器路径</el-radio-button>
          <el-radio-button value="diff">增量 diff</el-radio-button>
        </el-radio-group>

        <div v-if="mode === 'upload'" class="upload-area">
          <el-upload
            drag
            :auto-upload="false"
            :limit="1"
            accept=".java"
            :on-change="handleChange"
            :on-remove="handleRemove"
          >
            <el-icon class="el-icon--upload"><UploadFilled /></el-icon>
            <div class="el-upload__text">
              将 .java 文件拖到此处，或<em>点击选择</em>
            </div>
            <template #tip>
              <div class="el-upload__tip">仅支持 Java 文件，单个文件不超过 5 MB</div>
            </template>
          </el-upload>
        </div>

        <div v-else-if="mode === 'path'" class="path-area">
          <el-input
            v-model="form.path"
            placeholder="例如 samples/BuggyService.java、目录路径或绝对路径"
            clearable
          />
          <p class="hint">
            相对路径以 <code>code-review-mvp</code> 目录为基准。填写目录时递归收集其中的
            <code>.java</code> 文件，忽略 <code>.git</code>/<code>target</code>/<code>build</code>
            等目录，最多 100 个文件，并按文件生成同一批次下的独立任务。
          </p>
        </div>

        <div v-else class="diff-area">
          <el-radio-group v-model="diffSource" size="small" class="mode-switch">
            <el-radio-button value="text">粘贴补丁</el-radio-button>
            <el-radio-button value="file">上传补丁文件</el-radio-button>
            <el-radio-button value="git">Git 基线对比</el-radio-button>
          </el-radio-group>

          <template v-if="diffSource === 'text'">
            <el-input
              v-model="diffForm.text"
              type="textarea"
              :rows="8"
              resize="vertical"
              placeholder="粘贴 unified diff 文本，例如 git diff 的输出"
            />
          </template>
          <template v-else-if="diffSource === 'file'">
            <el-upload
              drag
              :auto-upload="false"
              :limit="1"
              accept=".patch,.diff,.txt"
              :on-change="handleDiffFileChange"
              :on-remove="handleDiffFileRemove"
            >
              <el-icon class="el-icon--upload"><UploadFilled /></el-icon>
              <div class="el-upload__text">
                将补丁文件拖到此处，或<em>点击选择</em>
              </div>
              <template #tip>
                <div class="el-upload__tip">
                  支持 unified diff / git diff 输出，单个补丁不超过 10 MB
                </div>
              </template>
            </el-upload>
          </template>
          <template v-else>
            <div class="diff-git-row">
              <el-input
                v-model="diffForm.base"
                placeholder="base：基准提交或分支，例如 HEAD~1"
              />
              <el-input
                v-model="diffForm.head"
                placeholder="head：目标提交或分支，例如 HEAD"
              />
            </div>
            <p class="hint">
              服务端在 <code>repo_root</code> 指向的 git 仓库执行
              <code>git diff base...head</code>，只解析新增行所在的 Java 文件。
            </p>
          </template>

          <div class="diff-common-grid">
            <el-input
              v-model="diffForm.repoRoot"
              clearable
              placeholder="repo_root：仓库根目录（可选，默认 code-review-mvp）"
            />
            <el-input
              v-model="diffForm.contextLines"
              clearable
              placeholder="diff_context_lines：证据行号容差（可选，默认 0）"
            />
          </div>
          <el-input
            v-model="diffForm.targetPath"
            clearable
            placeholder="path（可选）：仅审查单个 .java 文件，如 src/Demo.java；留空审查全部可审查文件"
          />
          <p class="hint">
            diff 模式只审查新增行；删除、二进制、非 Java 与无新增行的文件会显示为
            skipped。留空 path 时批量创建同一批次任务并返回 entries；填写 path 时只审查指定
            文件。所有 diff 任务都会生成 diff.json 与补丁原文。
          </p>
        </div>

        <div class="rule-switch">
          <el-input
            v-model="disabledRulesText"
            clearable
            placeholder="可选：按规则 ID 禁用（逗号或换行分隔）"
          />
          <p class="hint">
            留空则使用全局配置 <code>DISABLED_RULE_IDS</code>。禁用规则不进入证据池，原始
            Semgrep 输出仍会保留，任务详情会记录本次开关。
          </p>
        </div>

        <el-button
          type="primary"
          size="large"
          class="submit-btn"
          :loading="submitting"
          @click="submit"
        >
          开始审查
        </el-button>
      </el-card>

      <el-card shadow="never" class="panel-card">
        <template #header>
          <div class="card-title">审查流程</div>
        </template>
        <ul class="flow-list">
          <li><b>1</b><span>Semgrep 扫描 Java 源码，收集规则命中作为证据。</span></li>
          <li><b>2</b><span>模型对证据逐条作出 confirmed / dismissed 裁决，并给出带引用的审查发现。</span></li>
          <li><b>3</b><span>四道程序化校验检查证据覆盖、行号范围、行号一致性与代码片段匹配。</span></li>
          <li><b>4</b><span>校验通过的结果写入 SQLite 与运行产物目录，前端展示摘要、证据链、运行留痕与源码高亮。</span></li>
        </ul>
        <p class="hint" style="margin-top: 12px">
          目录提交会创建批次，可在“审查历史”中按批次筛选并逐个查看任务。
        </p>
        <el-alert
          class="side-tip"
          type="info"
          :closable="false"
          show-icon
          title="审查在后台执行"
          description="提交后可离开页面，稍后在“审查历史”中查看结果。"
        />
      </el-card>
    </div>

    <el-card
      v-if="diffResult && mode === 'diff'"
      shadow="never"
      class="panel-card diff-result-card"
    >
      <template #header>
        <div class="card-title diff-result-title">
          <span>Diff 审查已受理：{{ diffResult.total }} 个文件进入审查</span>
          <div class="diff-result-actions">
            <el-button
              v-if="diffResult.batch_id"
              size="small"
              @click="openBatch(diffResult.batch_id)"
            >
              查看批次历史
            </el-button>
            <el-button
              v-if="diffResult.task_id"
              size="small"
              type="primary"
              @click="openTask(diffResult.task_id)"
            >
              查看审查结果
            </el-button>
          </div>
        </div>
      </template>
      <el-table :data="diffResult.entries" stripe style="width: 100%">
        <el-table-column prop="path" label="文件路径" min-width="240" show-overflow-tooltip />
        <el-table-column label="状态" width="120">
          <template #default="{ row }">
            <el-tag :type="entryStatusType(row.status)" size="small" effect="light" round>
              {{ entryStatusLabel(row.status) }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column label="说明" min-width="220" show-overflow-tooltip>
          <template #default="{ row }">{{ entryDetail(row) }}</template>
        </el-table-column>
        <el-table-column label="操作" width="100" fixed="right">
          <template #default="{ row }">
            <el-button
              v-if="row.task_id"
              link
              type="primary"
              @click="openTask(row.task_id)"
            >
              查看任务
            </el-button>
            <span v-else>—</span>
          </template>
        </el-table-column>
      </el-table>
      <p class="hint" style="margin-top: 10px">
        reviewed 表示已生成审查任务；skipped / failed 不会生成任务，原因见“说明”列。
      </p>
    </el-card>

    <el-card shadow="never" class="panel-card replay-card">
      <template #header>
        <div class="card-title">离线缓存回放（replay）</div>
      </template>
      <div style="display: flex; gap: 12px; align-items: flex-start">
        <el-input
          v-model="replayRunId"
          clearable
          placeholder="输入已有运行 ID，例如 20261215-115321"
        />
        <el-button type="primary" :loading="replaying" @click="replay">缓存回放</el-button>
      </div>
      <p class="hint" style="margin-top: 10px">
        从 <code>code-review-mvp/data/runs/&lt;run-id&gt;/</code> 读取已保存的 result/evidence/meta
        产物，不调用 Semgrep 或大模型；断网答辩时可回放已有审查结果，详情页会标注 replay。
      </p>
    </el-card>
  </div>
</template>
