<script setup lang="ts">
import { useRoute } from 'vue-router'
import { Cpu, DataAnalysis, DocumentAdd, List } from '@element-plus/icons-vue'

const route = useRoute()

const navs = [
  { path: '/', label: '提交审查', icon: DocumentAdd },
  { path: '/reviews', label: '审查历史', icon: List },
  { path: '/eval', label: '批量评测', icon: DataAnalysis },
]

function isActive(path: string): boolean {
  return path === '/' ? route.path === '/' : route.path.startsWith(path)
}
</script>

<template>
  <div class="app-shell">
    <header class="app-header">
      <div class="header-inner">
        <RouterLink to="/" class="brand">
          <span class="brand-mark">
            <el-icon><Cpu /></el-icon>
          </span>
          <span class="brand-text">
            <strong>LLM 代码审查系统</strong>
            <small>Evidence-grounded Code Review</small>
          </span>
        </RouterLink>
        <nav class="nav">
          <RouterLink
            v-for="item in navs"
            :key="item.path"
            :to="item.path"
            class="nav-link"
            :class="{ active: isActive(item.path) }"
          >
            <el-icon><component :is="item.icon" /></el-icon>
            {{ item.label }}
          </RouterLink>
        </nav>
      </div>
    </header>
    <main class="app-main">
      <RouterView />
    </main>
    <footer class="app-footer">
      LLM-Analysis · 毕业设计原型 · Java / Semgrep / DeepSeek
    </footer>
  </div>
</template>
