import { EditorSelection } from '@codemirror/state'
import { expect, it } from 'vitest'
import { encodeText, type Operation } from '../protocol/v2'
import { captureSelection, restoreSelection } from './anchoredSelection'
import { createDurableState, prepareSubmission, queueLocalChanges, queueLocalOperations, receiveCommitted } from './durableState'
import { LocalHistory, recordInverse } from './localHistory'
import type { LocalChange } from './reconcile'

const local = '11111111-1111-4111-8111-111111111111'
const peer = '22222222-2222-4222-8222-222222222222'

function harness() {
  let state = createDurableState(local)
  const history = new LocalHistory()
  let selection = EditorSelection.single(0)
  let time = 0
  const paste = (from: number, insert: string, deleteCount = 0) => edit([{ from, insert, deleteCount }])
  function edit(changes: LocalChange[], typing = false) {
    const before = captureSelection(state.local.idList, selection)
    const effects: Parameters<typeof recordInverse>[0] = []
    const result = queueLocalChanges(state, changes, time, (doc, op) => recordInverse(effects, doc, op))
    expect(result.accepted).toBe(true)
    state = result.state
    const { from, insert } = changes.at(-1)!
    selection = EditorSelection.single(from + insert.length)
    history.record(effects, before, typing ? { from, end: from + insert.length, at: time += 80 } : undefined)
  }
  function move(direction: 'undo' | 'redo') {
    const result = history.move(direction, captureSelection(state.local.idList, selection), (build, observe) => {
      const next = queueLocalOperations(state, build, time, observe)
      state = next.state
      return next.accepted
    })
    if (result && result !== 'blocked') selection = restoreSelection(state.local.idList, result)!
    return result
  }
  function remote(op: Operation) {
    state = receiveCommitted(state, 0, { type: 'committed', seq: state.lastSeq + 1, op }, time)
  }
  function settle() {
    while (state.pending.length) {
      const prepared = prepareSubmission(state, time, () => peer)
      const { head } = prepared.state
      if (!head) throw new Error('Missing head')
      state = receiveCommitted(prepared.state, 0, { type: 'committed', seq: state.lastSeq + 1,
        op: head.op, ownReceipt: { opId: head.opId, submissionSeq: head.submissionSeq } }, time)
    }
  }
  return { edit, paste, move, remote, settle, get state() { return state },
    get text() { return state.local.text }, get selection() { return selection },
    freeze() { state = prepareSubmission(state, time, () => peer).state },
    select(next: EditorSelection) { selection = next } }
}

it('undoes a whole typing group with a frozen head and coalesced suffix, with fresh redo IDs', () => {
  const h = harness()
  for (const [from, insert] of [...'word'].entries()) {
    h.edit([{ from, insert, deleteCount: 0 }], true)
    if (from === 0) h.freeze()
  }
  const frozen = h.state.head
  expect(h.state.pending).toHaveLength(2)
  h.move('undo')
  expect(h.text).toBe('')
  expect(h.state.head).toBe(frozen)
  h.move('redo')
  expect(h.text).toBe('word')
  expect(h.state.nextCounter).toBe(8)
  h.move('undo')
  h.settle()
  expect(h.state.confirmed.text).toBe('')
  expect(h.state.confirmed.knownIds).toBe(8)
})

it('restores a replacement across a tombstone without deleting the peer insertion', () => {
  const h = harness()
  h.paste(0, 'abcd')
  h.settle()
  const before = h.state.local.idList
  h.paste(1, 'X', 2)
  h.remote({ kind: 'insert', beforeId: before.at(1), newId: { bunchId: peer, counter: 0 },
    count: 1, contentB64: encodeText('!') })
  h.move('undo')
  expect(h.text).toBe('abc!d')
  h.move('redo')
  expect(h.text).toBe('aX!d')
  h.settle()
  expect(h.state.confirmed.text).toBe('aX!d')
})

it('skips IDs removed by a peer and rewrites earlier history when a backspace is undone', () => {
  const h = harness()
  h.paste(0, 'word')
  h.settle()
  h.remote({ kind: 'delete', targetIds: [h.state.local.idList.at(0)] })
  h.select(EditorSelection.single(3))
  h.paste(2, '', 1)
  h.move('undo')
  expect(h.text).toBe('ord')
  h.move('undo')
  expect(h.text).toBe('')
  h.move('redo')
  expect(h.text).toBe('ord')
  h.move('redo')
  expect(h.text).toBe('or')
})

it('maps all ranges and direction through a remote insert and restores a multicursor replacement', () => {
  const h = harness()
  h.paste(0, 'aa bb')
  h.settle()
  const selection = EditorSelection.create([EditorSelection.range(2, 0), EditorSelection.range(3, 5)], 1)
  h.select(selection)
  const captured = captureSelection(h.state.local.idList, selection)
  h.edit([{ from: 0, deleteCount: 2, insert: 'x' }, { from: 2, deleteCount: 2, insert: 'y' }])
  h.remote({ kind: 'insert', beforeId: null, newId: { bunchId: peer, counter: 0 }, count: 1,
    contentB64: encodeText('!') })
  expect(restoreSelection(h.state.local.idList, captured)?.mainIndex).toBe(1)
  h.move('undo')
  expect(h.text).toBe('aa! bb')
  expect(h.selection.ranges.map(({ anchor, head }) => [anchor, head])).toEqual([[2, 0], [4, 6]])
  expect(h.selection.mainIndex).toBe(1)
})
