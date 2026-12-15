import { syntaxTree } from '@codemirror/language'
import type { EditorState, Range } from '@codemirror/state'
import { Decoration, ViewPlugin, type DecorationSet, type EditorView, type ViewUpdate } from '@codemirror/view'

const blockStyles: Record<string, string> = {
  ATXHeading1: 'h1', SetextHeading1: 'h1', ATXHeading2: 'h2', SetextHeading2: 'h2',
  ATXHeading3: 'h3', ATXHeading4: 'h4', ATXHeading5: 'h5', ATXHeading6: 'h6',
  Blockquote: 'quote', FencedCode: 'fence', CodeBlock: 'fence', HorizontalRule: 'rule',
  ListItem: 'list',
}
const inlineStyles: Record<string, string> = {
  StrongEmphasis: 'strong', Emphasis: 'emphasis', Link: 'link', Autolink: 'link',
  InlineCode: 'code', HeaderMark: 'syntax', EmphasisMark: 'syntax', LinkMark: 'syntax',
  CodeMark: 'syntax', QuoteMark: 'syntax', ListMark: 'syntax',
}

function markup(view: EditorView): DecorationSet {
  const ranges: Range<Decoration>[] = []
  const lines = new Set<string>()
  const active = view.state.selection.ranges
  for (const visible of view.visibleRanges) {
    syntaxTree(view.state).iterate({
      from: visible.from, to: visible.to,
      enter(node) {
        const lineClass = blockStyles[node.name]
        if (lineClass) {
          const beginning = view.state.doc.lineAt(Math.max(visible.from, node.from)).number
          const ending = view.state.doc.lineAt(Math.min(node.to, visible.to)).number
          for (let line = beginning; line <= ending; line++) {
            const key = `${line}:${lineClass}`
            if (!lines.has(key)) {
              lines.add(key)
              ranges.push(Decoration.line({ class: `rb-md-${lineClass}` }).range(view.state.doc.line(line).from))
            }
          }
        }
        // Keep the source in the DOM for copying, composition and native selections.
        if (node.name === 'HeaderMark' || node.name === 'QuoteMark' || node.name === 'EmphasisMark'
          || (node.name === 'CodeMark' && node.node.parent?.name === 'InlineCode')) {
          const line = view.state.doc.lineAt(node.from)
          if (!active.some(range => range.from <= line.to && range.to >= line.from)) {
            const gap = (node.name === 'HeaderMark' || node.name === 'QuoteMark')
              && view.state.sliceDoc(node.to, node.to + 1) === ' ' ? 1 : 0
            ranges.push(Decoration.mark({ class: 'rb-marker' }).range(node.from, node.to + gap))
            return
          }
        }
        const inlineClass = inlineStyles[node.name]
        if (inlineClass && node.from < node.to) {
          ranges.push(Decoration.mark({ class: `rb-md-${inlineClass}` }).range(node.from, node.to))
        }
      },
    })
  }
  return Decoration.set(ranges, true)
}

export const liveMarkdown = ViewPlugin.fromClass(class {
  decorations: DecorationSet

  constructor(view: EditorView) { this.decorations = markup(view) }

  update(update: ViewUpdate) {
    if (update.docChanged || update.viewportChanged || update.selectionSet || syntaxTree(update.startState) !== syntaxTree(update.state)) {
      this.decorations = markup(update.view)
    }
  }
}, { decorations: plugin => plugin.decorations })

export function linkAtSelection(state: EditorState): string | null {
  let node = syntaxTree(state).resolveInner(state.selection.main.head, -1)
  while (node.name !== 'Link' && node.name !== 'Autolink') {
    if (!node.parent) return null
    node = node.parent
  }
  const destination = node.getChild('URL')
  if (!destination) return null
  try {
    const url = new URL(state.sliceDoc(destination.from, destination.to))
    return ['https:', 'http:', 'mailto:'].includes(url.protocol) ? url.href : null
  } catch {
    return null
  }
}
