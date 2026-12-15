import { syntaxTree } from '@codemirror/language'
import type { EditorState, Range } from '@codemirror/state'
import { Decoration, WidgetType, type EditorView } from '@codemirror/view'

type Node = ReturnType<typeof syntaxTree>['topNode']

function cells(state: EditorState, row: Node) {
  const separators = row.getChildren('TableDelimiter')
  const starts = [row.from, ...separators.map(pipe => pipe.to)]
  const ends = [...separators.map(pipe => pipe.from), row.to]
  const first = separators[0]?.from === row.from ? 1 : 0
  const end = separators.at(-1)?.to === row.to ? ends.length - 1 : ends.length
  return starts.slice(first, end).map((from, index) => {
    const to = ends[first + index]!
    const text = state.sliceDoc(from, to)
    const at = text.trim() ? from + text.length - text.trimStart().length : Math.min(from + 1, to)
    return { from, to, at }
  })
}

function tableAt(state: EditorState, position: number) {
  for (let node: Node | null = syntaxTree(state).resolveInner(position, -1); node; node = node.parent) {
    if (node.name === 'Table') return node
  }
  for (let node: Node | null = syntaxTree(state).resolveInner(position, 1); node; node = node.parent) {
    if (node.name === 'Table') return node
  }
  return null
}

function tableRows(table: Node) {
  return [...table.getChildren('TableHeader'), ...table.getChildren('TableRow')]
}

function tableAlignment(state: EditorState, divider: Node) {
  return state.sliceDoc(divider.from, divider.to).trim().replace(/^\||\|$/g, '').split('|').map(column => {
    const marker = column.trim()
    return marker.endsWith(':') ? (marker.startsWith(':') ? 'center' : 'end') : 'start'
  })
}

function moveToCell(view: EditorView, row: Node, column: number) {
  const { state } = view
  const entries = cells(state, row)
  const cell = entries[column]
  if (cell) {
    view.dispatch({ selection: { anchor: cell.at }, scrollIntoView: true })
  } else if (!state.readOnly) {
    const prefix = row.getChildren('TableDelimiter').at(-1)?.to === row.to ? '' : ' |'
    const missing = column - entries.length
    view.dispatch({
      changes: { from: row.to, insert: prefix + '   |'.repeat(missing + 1) },
      selection: { anchor: row.to + prefix.length + missing * 4 + 1 },
      scrollIntoView: true,
      userEvent: 'input.table',
    })
  }
}

class EmptyTableCell extends WidgetType {
  readonly column: number
  constructor(column: number) { super(); this.column = column }
  eq(other: EmptyTableCell) { return other.column === this.column }

  toDOM(view: EditorView) {
    const cell = document.createElement('span')
    cell.className = 'rb-md-table-cell rb-md-table-empty'
    cell.dataset.rbTableEmpty = String(this.column)
    cell.setAttribute('aria-hidden', 'true')
    cell.addEventListener('mousedown', event => {
      if (event.button === 0 && placeEmptyCell(view, cell)) {
        event.preventDefault()
        event.stopPropagation()
      }
    })
    return cell
  }
}

const tableSyntax = Decoration.mark({ class: 'rb-marker rb-md-table-syntax' })

export function placeEmptyCell(view: EditorView, target: HTMLElement) {
  const empty = target.closest<HTMLElement>('[data-rb-table-empty]')
  if (!empty) return false
  const position = view.posAtDOM(empty)
  const table = tableAt(view.state, position)
  const line = view.state.doc.lineAt(position)
  const row = table && tableRows(table).find(candidate => candidate.from >= line.from && candidate.from <= line.to)
  if (!row) return false
  moveToCell(view, row, Number(empty.dataset.rbTableEmpty))
  view.focus()
  return true
}

export function decorateTable(state: EditorState, table: Node, from: number, to: number, ranges: Range<Decoration>[]) {
  const divider = table.getChild('TableDelimiter')
  if (!divider) return
  const alignments = tableAlignment(state, divider)
  for (const row of [...tableRows(table), divider]) {
    if (row.to < from || row.from > to) continue
    const line = state.doc.lineAt(row.from)
    const variant = row.name === 'TableHeader' ? 'header' : row.name === 'TableDelimiter' ? 'divider' : 'body'
    ranges.push(Decoration.line({
      class: `rb-md-table rb-md-table-${variant}`,
      attributes: { style: `--rb-table-columns: ${alignments.length}` },
    }).range(line.from))
    if (variant === 'divider') {
      ranges.push(tableSyntax.range(line.from, line.to))
      continue
    }

    const entries = cells(state, row)
    let position = line.from
    for (const [index, alignment] of alignments.entries()) {
      const cell = entries[index] ?? { from: row.to, to: row.to }
      if (position < cell.from) ranges.push(tableSyntax.range(position, cell.from))
      if (cell.from < cell.to) {
        const empty = !state.sliceDoc(cell.from, cell.to).trim()
        ranges.push(Decoration.mark({
          class: empty ? 'rb-md-table-cell rb-md-table-empty' : 'rb-md-table-cell',
          attributes: {
            style: `text-align: ${alignment}`,
            ...(empty ? { 'data-rb-table-empty': String(index) } : {}),
          },
        }).range(cell.from, cell.to))
      } else {
        ranges.push(Decoration.widget({ widget: new EmptyTableCell(index), side: 1 }).range(cell.from))
      }
      position = cell.to
    }
    if (position < line.to) ranges.push(tableSyntax.range(position, line.to))
  }
}

export function navigateTable(view: EditorView, direction: 'next' | 'previous' | 'down' | 'insert'): boolean {
  const { state } = view
  if (state.readOnly || state.selection.ranges.length !== 1 || !state.selection.main.empty) return false
  const { head } = state.selection.main
  const table = tableAt(state, head)
  const divider = table?.getChild('TableDelimiter')
  if (!table || !divider) return false
  const rows = tableRows(table)
  const line = state.doc.lineAt(head)
  const rowIndex = rows.findIndex(row => row.from >= line.from && row.from <= line.to)
  const row = rows[rowIndex]
  if (!row) return false
  const count = tableAlignment(state, divider).length
  const entries = cells(state, row)
  const match = entries.findIndex(cell => head <= cell.to)
  const column = Math.min(count - 1, match < 0 ? Math.max(0, entries.length - 1) : match)
  const current = rowIndex * count + column

  if (direction === 'next' || direction === 'previous') {
    const target = current + (direction === 'next' ? 1 : -1)
    if (target < 0) return false
    const nextRow = rows[Math.floor(target / count)]
    if (nextRow) {
      moveToCell(view, nextRow, target % count)
      return true
    }
  }

  if (direction === 'down') {
    const nextRow = rows[rowIndex + 1]
    if (nextRow) moveToCell(view, nextRow, column)
    else view.dispatch({
      changes: { from: line.to, insert: state.lineBreak.repeat(2) },
      selection: { anchor: line.to + state.lineBreak.length * 2 },
      scrollIntoView: true, userEvent: 'input.table',
    })
    return true
  }

  const after = direction === 'insert' ? (rowIndex === 0 ? divider : row) : rows.at(-1)!
  const prefix = state.sliceDoc(state.doc.lineAt(row.from).from, row.from)
  const insert = state.lineBreak + prefix + '|' + '   |'.repeat(count)
  const at = after.to + state.lineBreak.length + prefix.length + 2 + (direction === 'insert' ? column * 4 : 0)
  view.dispatch({
    changes: { from: after.to, insert },
    selection: { anchor: at },
    scrollIntoView: true, userEvent: 'input.table',
  })
  return true
}
