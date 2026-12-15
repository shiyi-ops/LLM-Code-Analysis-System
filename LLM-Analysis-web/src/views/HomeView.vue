<script setup lang="ts">
import { reactive, ref } from 'vue'
import { useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'
import type { UploadFile } from 'element-plus'
import { UploadFilled } from '@element-plus/icons-vue'

import { createReview } from '@/api/review'

const router = useRouter()
const mode = ref<'upload' | 'path'>('upload')
const selectedFile = ref<File | null>(null)
const form = reactive({ path: 'samples/BuggyService.java' })
const submitting = ref(false)

function handleChange(file: UploadFile): void {
  selectedFile.value = file.raw ?? null
}

function handleRemove(): void {
  selectedFile.value = null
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
  submitting.value = true
  try {
    const task = await createReview(
      mode.value === 'upload'
        ? { file: selectedFile.value as File }
        : { path: form.path.trim() },
    )
    ElMessage.success('审查任务已提交')
    await router.push({ name: 'review-detail', params: { id: task.task_id } })
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : '提交失败')
  } finally {
    submitting.value = false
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

        <div v-else class="path-area">
          <el-input
            v-model="form.path"
            placeholder="例如 samples/BuggyService.java 或绝对路径"
            clearable
          />
          <p class="hint">相对路径以 <code>code-review-mvp</code> 目录为基准。</p>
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
          <li><b>4</b><span>校验通过的结果写入 SQLite 与运行产物目录，前端展示摘要、证据链与源码高亮。</span></li>
        </ul>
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
  </div>
</template>
