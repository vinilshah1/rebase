import type { Operation, WireId } from '../protocol/v2'
import type { AnchoredSelection } from './anchoredSelection'
import type { DurableDocument, LocalOperationBuilder } from './durableState'

interface IdRun { first: WireId; count: number }
type Effect =
  | { kind: 'remove'; runs: IdRun[] }
  | { kind: 'restore'; runs: IdRun[]; anchor: WireId | null; text: string }

function* idsOf(runs: readonly IdRun[]): IterableIterator<WireId> {
  for (const { first, count } of runs) {
    for (let offset = 0; offset < count; offset++) {
      yield { bunchId: first.bunchId, counter: first.counter + offset }
    }
  }
}

function pack(ids: Iterable<WireId>): IdRun[] {
  const runs: IdRun[] = []
  for (const id of ids) {
    const last = runs.at(-1)
    if (last?.first.bunchId === id.bunchId && last.first.counter + last.count === id.counter) last.count++
    else runs.push({ first: id, count: 1 })
  }
  return runs
}

interface Action {
  effects: Effect[]
  selection: AnchoredSelection
  typing?: { end: number; at: number }
}

type Replacements = Map<string, WireId>
const key = (id: WireId) => `${id.bunchId}:${id.counter}`
const mapId = (id: WireId, replacements: Replacements) => replacements.get(key(id)) ?? id

export function recordInverse(effects: Effect[], { idList, text }: DurableDocument, op: Operation): void {
  if (op.kind === 'insert') {
    effects.push({ kind: 'remove', runs: [{ first: op.newId, count: op.count }] })
    return
  }

  const positions = op.targetIds.filter(id => idList.has(id))
    .map(id => ({ id, position: idList.indexOf(id) })).sort((a, b) => a.position - b.position)
  for (let start = 0; start < positions.length;) {
    let end = start + 1
    while (end < positions.length && positions[end]!.position === positions[end - 1]!.position + 1) end++
    const from = positions[start]!.position
    effects.push({
      kind: 'restore', runs: pack(positions.slice(start, end).map(({ id }) => id)),
      anchor: idList.cursorAt(from, 'left'), text: text.slice(from, positions[end - 1]!.position + 1),
    })
    start = end
  }
}

function remapSelection(selection: AnchoredSelection, replacements: Replacements): AnchoredSelection {
  return {
    main: selection.main,
    ranges: selection.ranges.map(({ anchor, head }) => ({
      anchor: anchor && mapId(anchor, replacements), head: head && mapId(head, replacements),
    })),
  }
}

function remap(action: Action, replacements: Replacements): Action {
  if (replacements.size === 0) return action
  return {
    ...action, selection: remapSelection(action.selection, replacements),
    effects: action.effects.map(effect => {
      const runs = pack(Array.from(idsOf(effect.runs), id => mapId(id, replacements)))
      return effect.kind === 'restore'
        ? { ...effect, runs, anchor: effect.anchor && mapId(effect.anchor, replacements) }
        : { ...effect, runs }
    }),
  }
}

function size(action: Action): number {
  return 128 + action.selection.ranges.length * 256 + action.effects.reduce((sum, effect) =>
    sum + 256 + effect.runs.length * 128 + (effect.kind === 'restore' ? effect.text.length * 2 : 0), 0)
}

export class LocalHistory {
  private undo: Action[] = []
  private redo: Action[] = []

  clear(): void { this.undo = []; this.redo = [] }

  breakTyping(): void {
    const previous = this.undo.at(-1)
    if (previous) delete previous.typing
  }

  record(effects: Effect[], selection: AnchoredSelection, typing?: { from: number; end: number; at: number }): void {
    if (!effects.length) return
    const previous = this.undo.at(-1)
    const following = typing && { end: typing.end, at: typing.at }
    const action: Action = { effects, selection, typing: following }
    if (typing && previous?.typing && previous.typing.end === typing.from && typing.at - previous.typing.at <= 500
        && size(previous) + size(action) <= 2 * 1024 * 1024) {
      previous.effects.push(...effects)
      previous.typing = following
    } else this.undo.push(action)
    this.redo = []
    this.trim(this.undo)
  }

  reconcile(document: DurableDocument): void {
    const known = (id: WireId | null) => id === null || document.idList.isKnown(id)
    if (![...this.undo, ...this.redo].every(action =>
      action.selection.ranges.every(({ anchor, head }) => known(anchor) && known(head))
      && action.effects.every(effect => Array.from(idsOf(effect.runs)).every(known)
        && (effect.kind === 'remove' || known(effect.anchor))))) this.clear()
  }

  move(
    direction: 'undo' | 'redo', current: AnchoredSelection,
    apply: (build: LocalOperationBuilder, observe: (document: DurableDocument, op: Operation) => void) => boolean,
  ): AnchoredSelection | 'blocked' | undefined {
    const source = direction === 'undo' ? this.undo : this.redo
    const action = source.at(-1)
    if (!action) return undefined
    const effects: Effect[] = []
    const replacements: Replacements = new Map()
    const accepted = apply((document, remove, insert) => {
      for (let i = action.effects.length - 1; i >= 0; i--) {
        const effect = action.effects[i]!
        if (effect.kind === 'remove') {
          const { idList } = document()
          const ids = Array.from(idsOf(effect.runs), id => mapId(id, replacements))
          if (ids.some(id => !idList.isKnown(id))) throw new Error('Unknown history ID')
          remove(ids.filter(id => idList.has(id)))
        } else {
          const anchor = effect.anchor && mapId(effect.anchor, replacements)
          const first = insert(anchor, effect.text)
          let counter = first.counter
          for (const id of idsOf(effect.runs)) replacements.set(key(id), { bunchId: first.bunchId, counter: counter++ })
        }
      }
    }, (document, op) => recordInverse(effects, document, op))
    if (!accepted) return 'blocked'

    // A fresh restoration can stand in for an ID referenced by earlier actions.
    source.pop()
    this.breakTyping()
    this.undo = this.undo.map(entry => remap(entry, replacements))
    this.redo = this.redo.map(entry => remap(entry, replacements))
    const inverse = { effects, selection: remapSelection(current, replacements) }
    const updated = direction === 'undo' ? this.redo : this.undo
    updated.push(inverse)
    this.trim(updated, direction === 'undo' ? this.undo : this.redo)
    return remapSelection(action.selection, replacements)
  }

  private trim(stack: Action[], other: Action[] = []): void {
    let remaining = 2 * 1024 * 1024 - other.reduce((sum, action) => sum + size(action), 0)
    let keep = 0
    for (let i = stack.length - 1; i >= 0 && keep < 100 - other.length; i--) {
      remaining -= size(stack[i]!)
      if (remaining < 0) break
      keep++
    }
    stack.splice(0, stack.length - keep)
  }
}
