// Import only the editor core plus Java tokenization: this avoids bundling the
// language services (JSON/CSS/HTML/TS) and every basic-language grammar.
import * as monaco from 'monaco-editor/esm/vs/editor/editor.api'
import editorWorker from 'monaco-editor/esm/vs/editor/editor.worker?worker'
import 'monaco-editor/esm/vs/basic-languages/java/java.contribution'

const environment = {
  getWorker(_workerId: string, _label: string): Worker {
    return new editorWorker()
  },
}

;(self as unknown as { MonacoEnvironment: typeof environment }).MonacoEnvironment = environment

export { monaco }
