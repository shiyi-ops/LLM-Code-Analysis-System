<script setup lang="ts">
import { nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import type * as Monaco from 'monaco-editor'
import { monaco } from '@/utils/monacoSetup'
import type { Finding } from '@/types/review'

const props = withDefaults(
  defineProps<{
    source: string
    language?: string
    findings?: Finding[]
    selectedLine?: number | null
    addedLines?: number[]
  }>(),
  {
    language: 'java',
    findings: () => [],
    selectedLine: null,
    addedLines: () => [],
  },
)

const container = ref<HTMLDivElement | null>(null)
let editor: Monaco.editor.IStandaloneCodeEditor | null = null
let decorations: Monaco.editor.IEditorDecorationsCollection | null = null

function applyDecorations(): void {
  if (!editor) return
  const model = editor.getModel()
  if (!model) return
  const maxLine = model.getLineCount()
  const list: Monaco.editor.IModelDeltaDecoration[] = []
  const seen = new Set<number>()

  const addedSeen = new Set<number>()
  for (const line of props.addedLines) {
    if (
      !Number.isInteger(line) ||
      line < 1 ||
      line > maxLine ||
      addedSeen.has(line)
    ) {
      continue
    }
    addedSeen.add(line)
    list.push({
      range: new monaco.Range(line, 1, line, 1),
      options: {
        isWholeLine: true,
        className: 'diff-added-line',
      },
    })
  }

  for (const finding of props.findings) {
    if (
      !Number.isInteger(finding.line) ||
      finding.line < 1 ||
      finding.line > maxLine ||
      seen.has(finding.line)
    ) {
      continue
    }
    seen.add(finding.line)
    list.push({
      range: new monaco.Range(finding.line, 1, finding.line, 1),
      options: {
        isWholeLine: true,
        className: 'finding-line',
        linesDecorationsClassName: 'finding-glyph',
          after: {
          content: `  ⚠ ${finding.title}`,
          inlineClassName: 'finding-inline',
        },
        hoverMessage: { value: `**${finding.title}**\n\n${finding.reason}` },
      },
    })
  }

  if (props.selectedLine && props.selectedLine >= 1 && props.selectedLine <= maxLine) {
    list.push({
      range: new monaco.Range(props.selectedLine, 1, props.selectedLine, 1),
      options: {
        isWholeLine: true,
        className: 'finding-line-selected',
      },
    })
  }

  decorations?.set(list)
}

function revealLine(line: number): void {
  if (!editor) return
  const model = editor.getModel()
  if (!model || line < 1 || line > model.getLineCount()) return
  editor.revealLineInCenter(line)
  editor.setPosition({ lineNumber: line, column: 1 })
  editor.focus()
}

function syncModel(): void {
  if (!editor) return
  const model = editor.getModel()
  if (!model) return
  if (model.getValue() !== props.source) {
    model.setValue(props.source)
  }
  monaco.editor.setModelLanguage(model, props.language)
  applyDecorations()
}

watch(() => props.source, syncModel)
watch(() => props.language, syncModel)
watch(() => props.findings, applyDecorations, { deep: true })
watch(() => props.addedLines, applyDecorations, { deep: true })
watch(
  () => props.selectedLine,
  (line) => {
    applyDecorations()
    if (line) {
      void nextTick(() => revealLine(line))
    }
  },
)

onMounted(() => {
  if (!container.value) return
  editor = monaco.editor.create(container.value, {
    value: props.source,
    language: props.language,
    theme: 'vs',
    readOnly: true,
    automaticLayout: true,
    minimap: { enabled: false },
    fontSize: 13,
    lineHeight: 20,
    glyphMargin: true,
    renderLineHighlight: 'none',
    scrollBeyondLastLine: false,
    smoothScrolling: true,
    padding: { top: 12, bottom: 12 },
    scrollbar: { verticalScrollbarSize: 10, horizontalScrollbarSize: 10 },
  })
  decorations = editor.createDecorationsCollection([])
  applyDecorations()
  if (props.selectedLine) revealLine(props.selectedLine)
})

onBeforeUnmount(() => {
  editor?.dispose()
  editor = null
  decorations = null
})

defineExpose({ revealLine })
</script>

<template>
  <div ref="container" class="source-viewer" />
</template>
