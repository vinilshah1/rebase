import { EditorSelection } from '@codemirror/state'
import type { IdList } from 'articulated'
import type { WireId } from '../protocol/v2'

export interface AnchoredSelection {
  main: number
  ranges: { anchor: WireId | null; head: WireId | null }[]
}

export function captureSelection(ids: IdList, selection: EditorSelection): AnchoredSelection {
  return {
    main: selection.mainIndex,
    ranges: selection.ranges.map(({ anchor, head }) => ({
      anchor: ids.cursorAt(anchor, 'left'), head: ids.cursorAt(head, 'left'),
    })),
  }
}

export function restoreSelection(ids: IdList, selection: AnchoredSelection): EditorSelection | undefined {
  const known = (id: WireId | null) => id === null || ids.isKnown(id)
  if (!selection.ranges.every(({ anchor, head }) => known(anchor) && known(head))) return undefined
  return EditorSelection.create(selection.ranges.map(({ anchor, head }) =>
    EditorSelection.range(ids.cursorIndex(anchor, 'left'), ids.cursorIndex(head, 'left'))), selection.main)
}
