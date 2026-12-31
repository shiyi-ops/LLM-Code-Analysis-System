export type DiffLineKind = 'add' | 'del' | 'ctx'

export interface DiffLine {
  kind: DiffLineKind
  oldLine: number | null
  newLine: number | null
  content: string
}

export interface DiffHunkView {
  header: string
  oldStart: number
  oldCount: number
  newStart: number
  newCount: number
  lines: DiffLine[]
}

export interface DiffFileView {
  oldPath: string | null
  newPath: string | null
  path: string
  hunks: DiffHunkView[]
}

function normalizePath(path: string): string {
  return path.replace(/\\/g, '/').replace(/^\.\//, '').replace(/^\/+/, '')
}

function decodePathToken(token: string): string {
  const text = token.trim()
  if (text.length >= 2 && text.startsWith('"') && text.endsWith('"')) {
    try {
      return JSON.parse(text) as string
    } catch {
      return text.slice(1, -1)
    }
  }
  return text
}

function cleanDiffPath(raw: string): string | null {
  const tabIndex = raw.indexOf('\t')
  const token = decodePathToken(tabIndex >= 0 ? raw.slice(0, tabIndex) : raw)
  if (!token || token === '/dev/null') return null
  return normalizePath(token.replace(/^[ab]\//, ''))
}

function parseDiffGitLine(line: string): { oldPath: string | null; newPath: string | null } {
  const rest = line.slice('diff --git '.length).trim()
  const match = rest.match(/^("(?:[^"\\]|\\.)*"|\S+) ("(?:[^"\\]|\\.)*"|\S+)$/)
  if (!match) return { oldPath: null, newPath: null }
  return {
    oldPath: cleanDiffPath(match[1]),
    newPath: cleanDiffPath(match[2]),
  }
}

/**
 * Parse a unified diff into per-file hunks with old/new line numbers.
 * Files without hunks (binary / rename-only / mode-only) are omitted.
 */
export function parseUnifiedDiff(raw: string): DiffFileView[] {
  const lines = raw.replace(/\r\n/g, '\n').replace(/\r/g, '\n').split('\n')
  const files: DiffFileView[] = []
  let pendingOld: string | null = null
  let pendingNew: string | null = null
  let current: DiffFileView | null = null
  let hunk: DiffHunkView | null = null
  let oldCursor = 0
  let newCursor = 0
  let oldSeen = 0
  let newSeen = 0
  let oldCount = 0
  let newCount = 0
  let index = 0

  while (index < lines.length) {
    const line = lines[index]
    if (hunk) {
      if (line.startsWith('\\')) {
        index += 1
        continue
      }
      const prefix = line[0]
      if (prefix === '+' || prefix === '-' || prefix === ' ' || line === '') {
        if (prefix === '+') {
          hunk.lines.push({ kind: 'add', oldLine: null, newLine: newCursor, content: line.slice(1) })
          newCursor += 1
          newSeen += 1
        } else if (prefix === '-') {
          hunk.lines.push({ kind: 'del', oldLine: oldCursor, newLine: null, content: line.slice(1) })
          oldCursor += 1
          oldSeen += 1
        } else {
          hunk.lines.push({
            kind: 'ctx',
            oldLine: oldCursor,
            newLine: newCursor,
            content: line.slice(1),
          })
          oldCursor += 1
          newCursor += 1
          oldSeen += 1
          newSeen += 1
        }
        index += 1
        if (oldSeen >= oldCount && newSeen >= newCount) hunk = null
        continue
      }
      // Unexpected line inside a hunk: stop the hunk and re-process it.
      hunk = null
      continue
    }

    if (line.startsWith('diff --git ')) {
      const paths = parseDiffGitLine(line)
      pendingOld = paths.oldPath
      pendingNew = paths.newPath
      current = null
      index += 1
      continue
    }
    if (line.startsWith('--- ')) {
      pendingOld = cleanDiffPath(line.slice(4))
      pendingNew = null
      current = null
      index += 1
      continue
    }
    if (line.startsWith('+++ ')) {
      pendingNew = cleanDiffPath(line.slice(4))
      const path = pendingNew ?? pendingOld ?? ''
      const file: DiffFileView = { oldPath: pendingOld, newPath: pendingNew, path, hunks: [] }
      files.push(file)
      current = file
      pendingOld = null
      pendingNew = null
      index += 1
      continue
    }
    if (line.startsWith('@@ ')) {
      const match = line.match(/^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@(.*)$/)
      if (!match) {
        index += 1
        continue
      }
      if (!current) {
        const path = pendingNew ?? pendingOld ?? ''
        current = { oldPath: pendingOld, newPath: pendingNew, path, hunks: [] }
        files.push(current)
        pendingOld = null
        pendingNew = null
      }
      oldCursor = Number(match[1])
      oldCount = match[2] === undefined ? 1 : Number(match[2])
      newCursor = Number(match[3])
      newCount = match[4] === undefined ? 1 : Number(match[4])
      oldSeen = 0
      newSeen = 0
      hunk = {
        header: line,
        oldStart: oldCursor,
        oldCount,
        newStart: newCursor,
        newCount,
        lines: [],
      }
      current.hunks.push(hunk)
      index += 1
      continue
    }
    index += 1
  }

  return files.filter((file) => file.hunks.length > 0)
}

/** Pick the file section matching a task's diff path (or the only file). */
export function findDiffFile(
  files: DiffFileView[],
  targetPath?: string | null,
): DiffFileView | null {
  if (!files.length) return null
  if (!targetPath) return files[0] ?? null
  const target = normalizePath(targetPath)
  const targetBase = target.split('/').pop() ?? target
  const matched = files.find((file) => {
    const candidates = [file.newPath, file.oldPath].filter(
      (item): item is string => Boolean(item),
    )
    return candidates.some((candidate) => {
      const path = normalizePath(candidate)
      return (
        path === target ||
        path.endsWith(`/${target}`) ||
        target.endsWith(`/${path}`) ||
        path.split('/').pop() === targetBase
      )
    })
  })
  return matched ?? (files.length === 1 ? files[0] : null)
}
