import { syntaxTree } from '@codemirror/language'
import { Prec, type EditorState, type Range, type SelectionRange } from '@codemirror/state'
import { Decoration, EditorView, keymap, ViewPlugin, WidgetType, type DecorationSet, type ViewUpdate } from '@codemirror/view'
import { decorateTable, navigateTable, placeEmptyCell } from './markdownTables'

const blockStyles: Record<string, string> = {
  ATXHeading1: 'h1', SetextHeading1: 'h1', ATXHeading2: 'h2', SetextHeading2: 'h2',
  ATXHeading3: 'h3', ATXHeading4: 'h4', ATXHeading5: 'h5', ATXHeading6: 'h6',
  Blockquote: 'quote', FencedCode: 'fence', CodeBlock: 'fence', HorizontalRule: 'rule',
}
const inlineStyles: Record<string, string> = {
  StrongEmphasis: 'strong', Emphasis: 'emphasis',
  InlineCode: 'code', HeaderMark: 'syntax', EmphasisMark: 'syntax', LinkMark: 'syntax',
  CodeMark: 'syntax', QuoteMark: 'syntax', ListMark: 'syntax', Strikethrough: 'strike',
}

class Bullet extends WidgetType {
  toDOM() {
    const marker = document.createElement('span')
    marker.className = 'rb-md-marker rb-md-marker-bullet'
    marker.setAttribute('aria-hidden', 'true')
    return marker
  }
}

class TaskCheckbox extends WidgetType {
  readonly checked: boolean
  readonly readOnly: boolean
  constructor(checked: boolean, readOnly: boolean) { super(); this.checked = checked; this.readOnly = readOnly }
  eq(other: TaskCheckbox) { return other.checked === this.checked && other.readOnly === this.readOnly }

  toDOM(view: EditorView) {
    const marker = document.createElement('button')
    marker.type = 'button'
    marker.className = `rb-md-marker rb-md-marker-${this.checked ? 'checked' : 'unchecked'}`
    marker.setAttribute('role', 'checkbox')
    marker.setAttribute('aria-checked', String(this.checked))
    marker.setAttribute('aria-label', this.checked ? 'Completed task' : 'Incomplete task')
    marker.disabled = this.readOnly
    marker.addEventListener('mousedown', event => event.preventDefault())
    marker.addEventListener('click', () => {
      if (view.state.readOnly) return
      const from = view.posAtDOM(marker)
      const token = view.state.sliceDoc(from, from + 3)
      if (!/^\[[ xX]\]$/.test(token)) return
      view.dispatch({
        changes: { from: from + 1, to: from + 2, insert: token === '[ ]' ? 'x' : ' ' },
        userEvent: 'input.task',
      })
      view.focus()
    })
    return marker
  }
}

const hiddenMarker = Decoration.mark({ class: 'rb-marker' })
const bullet = Decoration.replace({ widget: new Bullet() })

function editsMarker(selection: readonly SelectionRange[], from: number, to: number) {
  return selection.some(range => range.from < to && range.to > from)
}

function webUrl(raw: string): string | null {
  try {
    const url = new URL(raw)
    return ['https:', 'http:', 'mailto:'].includes(url.protocol) ? url.href : null
  } catch {
    return null
  }
}

function decorateLink(state: EditorState, node: ReturnType<typeof syntaxTree>['topNode'], editing: boolean, ranges: Range<Decoration>[]) {
  const destination = node.name === 'URL' ? node : node.getChild('URL')
  if (!destination) return
  const href = webUrl(state.sliceDoc(destination.from, destination.to))
  if (!href) return
  const marks = node.getChildren('LinkMark')
  const from = node.name === 'Link' ? marks[0]?.to ?? node.from : destination.from
  const to = node.name === 'Link' ? marks[1]?.from ?? node.to : destination.to
  if (from >= to) return
  ranges.push(Decoration.mark({
    tagName: 'a',
    class: 'rb-md-link',
    attributes: { href, target: '_blank', rel: 'noopener noreferrer', 'data-rb-editing': String(editing) },
  }).range(from, to))
  if (!editing) {
    if (node.from < from) ranges.push(hiddenMarker.range(node.from, from))
    if (to < node.to) ranges.push(hiddenMarker.range(to, node.to))
  }
}

function linkToOpen(event: MouseEvent) {
  if (!(event.target instanceof Element)) return null
  const link = event.target.closest<HTMLAnchorElement>('.rb-md-link[href]')
  if (!link || event.shiftKey || (link.dataset.rbEditing === 'true' && !event.metaKey && !event.ctrlKey)) return null
  return link
}

function markup(view: EditorView): DecorationSet {
  const ranges: Range<Decoration>[] = []
  const lines = new Set<string>()
  const tables = new Set<number>()
  const active = view.state.selection.ranges
  const caretLine = view.state.doc.lineAt(view.state.selection.main.head).number
  for (const visible of view.visibleRanges) {
    syntaxTree(view.state).iterate({
      from: visible.from, to: visible.to,
      enter(node) {
        const onActiveLine = () => {
          const line = view.state.doc.lineAt(node.from)
          return active.some(range => range.from <= line.to && range.to >= line.from)
        }
        if (node.name === 'Table' && !tables.has(node.from)) {
          tables.add(node.from)
          decorateTable(view.state, node.node, view.viewport.from, view.viewport.to, ranges)
        }
        if (node.name === 'ListMark') {
          const line = view.state.doc.lineAt(node.from)
          const unordered = node.node.parent?.parent?.name === 'BulletList'
          const task = Boolean(node.node.parent?.getChild('Task'))
          let depth = 0
          for (let parent = node.node.parent?.parent?.parent; parent; parent = parent.parent) {
            if (parent.name === 'ListItem') depth++
          }
          ranges.push(Decoration.line({
            class: 'rb-md-list',
            attributes: { style: `--rb-list-depth: ${depth}` },
          }).range(line.from))
          if (task || (unordered && !editsMarker(active, node.from, node.to))) {
            ranges.push((task ? hiddenMarker : bullet).range(node.from, node.to))
            return
          }
        }
        if (node.name === 'TaskMarker') {
          const checked = /x/i.test(view.state.sliceDoc(node.from, node.to))
          ranges.push(Decoration.replace({ widget: new TaskCheckbox(checked, view.state.readOnly) }).range(node.from, node.to))
          return
        }
        if (node.name === 'Link' || node.name === 'Autolink' ||
            (node.name === 'URL' && !['Link', 'Image', 'Autolink', 'LinkReference'].includes(node.node.parent?.name ?? ''))) {
          decorateLink(view.state, node.node, onActiveLine(), ranges)
        }
        if (node.name === 'StrikethroughMark' && !onActiveLine()) {
          ranges.push(hiddenMarker.range(node.from, node.to))
        }
        if (node.name === 'HorizontalRule'
            || (node.name === 'CodeMark' && node.node.parent?.name === 'FencedCode')) {
          if (!editsMarker(active, node.from, node.to)) {
            ranges.push(hiddenMarker.range(node.from, node.to))
          }
        }
        const lineClass = blockStyles[node.name]
        if (lineClass) {
          const beginning = view.state.doc.lineAt(Math.max(visible.from, node.from)).number
          const ending = view.state.doc.lineAt(Math.min(node.to, visible.to)).number
          for (let line = beginning; line <= ending; line++) {
            const key = `${line}:${lineClass}`
            if (!lines.has(key)) {
              lines.add(key)
              const activeHeading = line === caretLine && /^h[1-6]$/.test(lineClass) ? ' rb-md-active-heading' : ''
              ranges.push(Decoration.line({ class: `rb-md-${lineClass}${activeHeading}` }).range(view.state.doc.line(line).from))
            }
          }
        }
        // Keep the source in the DOM for copying, composition and native selections.
        if (node.name === 'HeaderMark' || node.name === 'QuoteMark' || node.name === 'EmphasisMark'
          || (node.name === 'CodeMark' && node.node.parent?.name === 'InlineCode')) {
          if (!onActiveLine()) {
            const gap = (node.name === 'HeaderMark' || node.name === 'QuoteMark')
              && view.state.sliceDoc(node.to, node.to + 1) === ' ' ? 1 : 0
            ranges.push(hiddenMarker.range(node.from, node.to + gap))
            return
          }
        }
        const inlineClass = inlineStyles[node.name]
        if (['strong', 'emphasis', 'code', 'strike'].includes(inlineClass ?? '') && onActiveLine()) return
        if (inlineClass && node.from < node.to) {
          ranges.push(Decoration.mark({ class: `rb-md-${inlineClass}` }).range(node.from, node.to))
        }
      },
    })
  }
  return Decoration.set(ranges, true)
}

const markdownRendering = ViewPlugin.fromClass(class {
  decorations: DecorationSet

  constructor(view: EditorView) { this.decorations = markup(view) }

  update(update: ViewUpdate) {
    if (update.docChanged || update.viewportChanged || update.selectionSet || update.startState.readOnly !== update.state.readOnly
        || syntaxTree(update.startState) !== syntaxTree(update.state)) {
      this.decorations = markup(update.view)
    }
  }
}, { decorations: plugin => plugin.decorations })

export const liveMarkdown = [
  markdownRendering,
  EditorView.atomicRanges.of(view => view.plugin(markdownRendering)?.decorations.update({
    filter: (_from, _to, decoration) => decoration.spec.widget instanceof TaskCheckbox
      || decoration.spec.class === 'rb-marker rb-md-table-syntax',
  }) ?? Decoration.none),
  EditorView.domEventHandlers({
    mousedown(event, view) {
      if (event.button !== 0) return false
      if (!linkToOpen(event) && !(event.target instanceof HTMLElement && placeEmptyCell(view, event.target))) return false
      event.preventDefault()
      return true
    },
    click(event) {
      if (event.button !== 0) return false
      const link = linkToOpen(event)
      if (!link) return false
      window.open(link.href, '_blank', 'noopener,noreferrer')
      event.preventDefault()
      return true
    },
  }),
  Prec.highest(keymap.of([
    { key: 'Tab', run: view => navigateTable(view, 'next'), shift: view => navigateTable(view, 'previous') },
    { key: 'Enter', run: view => navigateTable(view, 'down') },
    { key: 'Mod-Enter', run: view => navigateTable(view, 'insert') },
  ])),
]

export function indentListItem(view: EditorView, outdent: boolean): boolean {
  const { state } = view
  const selection = state.selection.main
  if (state.readOnly || state.selection.ranges.length !== 1) return false
  const line = state.doc.lineAt(selection.head)
  let item = syntaxTree(state).resolveInner(line.from + line.text.search(/\S|$/), 1)
  while (item.name !== 'ListItem') {
    if (!item.parent) return false
    item = item.parent
  }
  const sibling = item.prevSibling
  const parent = item.parent?.parent
  if (state.sliceDoc(state.doc.lineAt(item.from).from, item.from).trim()) return false
  let columns: number
  if (outdent) {
    if (parent?.name !== 'ListItem') return false
    columns = item.from - state.doc.lineAt(item.from).from - (parent.from - state.doc.lineAt(parent.from).from)
  } else {
    const mark = sibling?.getChild('ListMark')
    if (!mark) return false
    const markerLine = state.doc.lineAt(mark.from)
    const spaces = /^ */.exec(state.sliceDoc(mark.to, markerLine.to))![0].length
    columns = mark.to - mark.from + Math.max(1, spaces)
  }
  if (columns < 1) return false
  const changes = []
  for (let number = state.doc.lineAt(item.from).number; number <= state.doc.lineAt(item.to).number; number++) {
    const row = state.doc.line(number)
    if (!row.text.trim()) continue
    const spaces = /^ */.exec(row.text)![0].length
    changes.push(outdent ? { from: row.from, to: row.from + Math.min(columns, spaces) }
      : { from: row.from, insert: ' '.repeat(columns) })
  }
  view.dispatch({ changes, scrollIntoView: true, userEvent: outdent ? 'delete.dedent' : 'input.indent' })
  return true
}

export function linkAtSelection(state: EditorState): string | null {
  let node = syntaxTree(state).resolveInner(state.selection.main.head, -1)
  if (node.name === 'URL' && !['Link', 'Image', 'Autolink', 'LinkReference'].includes(node.parent?.name ?? '')) {
    return webUrl(state.sliceDoc(node.from, node.to))
  }
  while (node.name !== 'Link' && node.name !== 'Autolink') {
    if (!node.parent) return null
    node = node.parent
  }
  const destination = node.getChild('URL')
  if (!destination) return null
  return webUrl(state.sliceDoc(destination.from, destination.to))
}
