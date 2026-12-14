import { describe, expect, it } from 'vitest'
import { bounds, decodeFrame, encodeText, type Operation, type Receipt } from '../protocol/v2'
import {
  applyDurableOperation,
  beginRecovery,
  createDurableState,
  handleSubmissionResult,
  installConsistentBaseline,
  loadDurableDocument,
  prepareSubmission,
  queueLocalChanges,
  receiveCommitted,
  type DurableState,
} from './durableState'
import type { LocalChange } from './reconcile'

const LOCAL = '11111111-1111-4111-8111-111111111111'
const REMOTE = '22222222-2222-4222-8222-222222222222'
const OP = '33333333-3333-4333-8333-333333333333'
const OTHER = '44444444-4444-4444-8444-444444444444'
const start = () => createDurableState(LOCAL)
const id = (counter: number, bunchId = LOCAL) => ({ counter, bunchId })

function edit(state: DurableState, ...changes: LocalChange[]): DurableState {
  const next = queueLocalChanges(state, changes, 0)
  expect(next.accepted).toBe(true)
  return next.state
}
function typeAt(state: DurableState, from: number, insert: string) {
  return edit(state, { from, insert, deleteCount: 0 })
}
function send(state: DurableState, now = 0, opId = OP) {
  const prepared = prepareSubmission(state, now, () => opId)
  expect(prepared.frame).not.toBeNull()
  const decoded = decodeFrame(prepared.frame!, 'client')
  if (decoded.type !== 'submit') throw new Error('Expected a submission')
  return { state: prepared.state, op: decoded.op, receipt: { opId: decoded.opId, submissionSeq: decoded.submissionSeq } }
}
function committed(state: DurableState, seq: number, op: Operation, ownReceipt?: Receipt) {
  return receiveCommitted(state, state.generation, { type: 'committed', seq, op, ownReceipt }, 0)
}
function insertion(content: string, counter = 0): Operation {
  return { kind: 'insert', beforeId: null, newId: id(counter, REMOTE), count: content.length, contentB64: encodeText(content) }
}

describe('durable submission queue', () => {
  it('allocates the head once, coalesces only the suffix, and waits for its ordered echo', () => {
    let state = typeAt(typeAt(start(), 0, 'A'), 1, 'B')
    expect(state.pending).toHaveLength(1)
    expect(state.head).toBeNull()
    const first = send(state)
    expect(first.receipt).toEqual({ opId: OP, submissionSeq: 1 })
    state = typeAt(typeAt(first.state, 2, 'C'), 3, 'D')
    expect(state.pending.map(op => op.kind === 'insert' && op.count)).toEqual([2, 2])
    expect(Object.isFrozen(state.head?.op)).toBe(true)
    const ack = handleSubmissionResult(state, state.generation, { ...first.receipt, status: 'committed', seq: 1 }, 1)
    expect(ack).toBe(state)
    expect(prepareSubmission(ack, 500, () => OTHER).frame).toBeNull()
    expect(send(ack, 1000, OTHER).receipt).toEqual(first.receipt)
    const merged = committed(ack, 1, first.op, first.receipt)
    expect(merged.confirmed.text).toBe('AB')
    expect(merged.local.text).toBe('ABCD')
    expect(send(merged, 1, OTHER).receipt).toEqual({ opId: OTHER, submissionSeq: 2 })
  })

  it('preserves pending edits whose anchors depend on an outstanding local edit', () => {
    const first = send(typeAt(start(), 0, 'A'))
    let state = typeAt(first.state, 1, 'B')
    state = committed(state, 1, insertion('R'))
    expect(state.confirmed.text).toBe('R')
    expect(state.local.text).toBe('ABR')
    state = committed(state, 2, first.op, first.receipt)
    expect(state.confirmed.text).toBe('AR')
    expect(state.local.text).toBe('ABR')
    expect(committed(state, 2, first.op, first.receipt)).toBe(state)
    expect(handleSubmissionResult(state, state.generation, { ...first.receipt, status: 'invalid_operation' }, 0)).toBe(state)
  })

  it('requests recovery for gaps and mismatched own payloads without changing the draft', () => {
    const first = send(typeAt(start(), 0, 'A'))
    const state = typeAt(first.state, 1, 'B')
    expect(committed(state, 2, insertion('R')).reason).toBe('sequence_gap')
    const wrong = committed(state, 1, insertion('R'), first.receipt)
    expect(wrong.reason).toBe('receipt_payload_mismatch')
    expect(wrong.pending).toBe(state.pending)
    expect(wrong.local.text).toBe('AB')
    expect(receiveCommitted(state, 99, { type: 'committed', seq: 1, op: first.op, ownReceipt: first.receipt }, 0)).toBe(state)
  })

  it('backs off retries, ignores old generations and accepts a late ordered echo over a rejection', () => {
    const first = send(typeAt(start(), 0, 'A'))
    let state = handleSubmissionResult(first.state, 0, { ...first.receipt, status: 'overloaded', retryAfterMs: 1999 }, 1)
    expect(prepareSubmission(state, 1999, () => OTHER).frame).toBeNull()
    state = send(state, 2000, OTHER).state
    expect(state.retryAt).toBe(4000)
    const rejected = handleSubmissionResult(state, 0, { ...first.receipt, status: 'client_closed' }, 2001)
    expect(rejected.phase).toBe('recovering')
    expect(queueLocalChanges(rejected, [{ from: 1, insert: 'x', deleteCount: 0 }], 0).accepted).toBe(false)
    expect(prepareSubmission(rejected, 10_000, () => OTHER).frame).toBeNull()
    const echoed = committed(rejected, 1, first.op, first.receipt)
    expect(echoed.phase).toBe('ready')
    expect(echoed.head).toBeNull()
    expect(echoed.pending).toEqual([])
    const reconnect = beginRecovery(rejected, 1, 2100)
    expect(handleSubmissionResult(reconnect, 0, { ...first.receipt, status: 'committed' }, 2101)).toBe(reconnect)
  })

  it('recognizes an exact consistent receipt and preserves a rejected suffix on a proven rejection', () => {
    const first = send(typeAt(start(), 0, 'A'))
    const withDraft = typeAt(first.state, 1, 'B')
    const rejected = handleSubmissionResult(withDraft, 0, { ...first.receipt, status: 'invalid_operation' }, 1)
    const reconnect = beginRecovery(rejected, 1, 2)
    const refused = installConsistentBaseline(reconnect, 1, {
      confirmed: reconnect.confirmed, highWater: 0, nextOrdinal: 1, headReceipt: null, canEdit: true,
    }, 3)
    expect(refused.phase).toBe('blocked')
    expect(refused.pending).toHaveLength(2)
    expect(refused.local.text).toBe('AB')
    const accepted = installConsistentBaseline(reconnect, 1, {
      confirmed: applyDurableOperation(reconnect.confirmed, first.op),
      highWater: 1, nextOrdinal: 2, headReceipt: { ...first.receipt, seq: 1 }, canEdit: true,
    }, 3)
    expect(accepted.phase).toBe('ready')
    expect(accepted.confirmed.text).toBe('A')
    expect(accepted.local.text).toBe('AB')
    expect(accepted.pending).toHaveLength(1)
    expect(accepted.head).toBeNull()
  })
})

describe('durable local application', () => {
  it('normalizes LF, splits replacements, chains inserts and collects the pre-delete IDs', () => {
    const base = loadDurableDocument('x'.repeat(1025), [{
      bunchId: REMOTE, startCounter: 0, count: 1025, isDeleted: false,
    }])
    const state = createDurableState(LOCAL, base)
    const replaced = edit(state, {
      from: 0, deleteCount: 1025, insert: 'A'.repeat(1023) + '\r\n\ud800\0',
    })
    expect(replaced.pending.map(op => op.kind)).toEqual(['delete', 'delete', 'insert', 'insert'])
    const [delete1, delete2,, insert2] = replaced.pending
    expect(delete1?.kind === 'delete' && delete1.targetIds).toHaveLength(1024)
    expect(delete2?.kind === 'delete' && delete2.targetIds).toEqual([id(1024, REMOTE)])
    expect(insert2?.kind === 'insert' && insert2.beforeId).toEqual(id(1023))
    expect(replaced.local.text).toBe('A'.repeat(1023) + '\n\ud800\0')
  })

  it('rejects an entire edit if any of its changes exceeds the pending limits', () => {
    const state = typeAt(start(), 0, 'draft')
    const change = queueLocalChanges(state, [
      { from: 5, insert: 'x', deleteCount: 0 },
      { from: 6, insert: 'x'.repeat(bounds.pendingUnits), deleteCount: 0 },
    ], 0)
    expect(change).toEqual({ state, accepted: false, reason: 'limit' })
    expect(change.state.local.text).toBe('draft')
    expect(change.state.nextCounter).toBe(5)
  })

  it('counts pending operations after coalescing and refuses a whole transaction at the FIFO cap', () => {
    const changes = Array.from({ length: bounds.pendingOperations }, (_, index) => index % 2 === 0
      ? { from: 0, insert: 'x', deleteCount: 0 }
      : { from: 0, insert: '', deleteCount: 1 })
    const queued = edit(start(), ...changes)
    expect(queued.pending).toHaveLength(bounds.pendingOperations)
    expect(queueLocalChanges(queued, [{ from: 0, insert: 'y', deleteCount: 0 }], 0)).toEqual({
      state: queued, accepted: false, reason: 'limit',
    })
  })

  it('coalesces only equivalent inserts and deletes under same-anchor remote inserts', () => {
    const base = applyDurableOperation(start().confirmed, insertion('RL'))
    const combined = typeAt(typeAt(createDurableState(LOCAL, base), 1, 'A'), 2, 'B')
    const remote: Operation = {
      kind: 'insert', beforeId: id(0, REMOTE), newId: id(2, REMOTE), count: 1,
      contentB64: encodeText('!'),
    }
    const unmerged: Operation[] = [
      { kind: 'insert', beforeId: id(0, REMOTE), newId: id(0), count: 1, contentB64: encodeText('A') },
      { kind: 'insert', beforeId: id(0), newId: id(1), count: 1, contentB64: encodeText('B') },
    ]
    const afterRemote = applyDurableOperation(base, remote)
    const forward = unmerged.reduce(applyDurableOperation, afterRemote)
    const coalesced = combined.pending.reduce(applyDurableOperation, afterRemote)
    expect(coalesced.text).toBe(forward.text)
    expect(coalesced.idList.save()).toEqual(forward.idList.save())
    const deletion = edit(createDurableState(LOCAL, forward),
      { from: 1, deleteCount: 1, insert: '' },
      { from: 1, deleteCount: 1, insert: '' })
    const targets = [forward.idList.at(1), forward.idList.at(2)]
    const individuallyDeleted = targets.reduce(
      (document, target) => applyDurableOperation(document, {kind: 'delete', targetIds: [target]}), forward,
    )
    expect(deletion.pending).toHaveLength(1)
    expect(deletion.local.text).toBe(individuallyDeleted.text)
    expect(deletion.local.idList.save()).toEqual(individuallyDeleted.idList.save())
  })

  it('enforces visible and lifetime ID limits even when text is empty after tombstones', () => {
    const runs = [{ bunchId: REMOTE, startCounter: 0, count: bounds.knownIds, isDeleted: true }]
    const state = createDurableState(LOCAL, loadDurableDocument('', runs))
    expect(queueLocalChanges(state, [{ from: 0, insert: 'x', deleteCount: 0 }], 0).accepted).toBe(false)
    const full = createDurableState(LOCAL, loadDurableDocument('x'.repeat(bounds.documentUnits), [{
      bunchId: REMOTE, startCounter: 0, count: bounds.documentUnits, isDeleted: false,
    }]))
    expect(queueLocalChanges(full, [{ from: 0, insert: 'x', deleteCount: 0 }], 0).accepted).toBe(false)
    const reduced = edit(full, { from: 0, insert: '', deleteCount: 1 })
    expect(reduced.local.knownIds).toBe(bounds.documentUnits)
    expect(reduced.local.text.length).toBe(bounds.documentUnits - 1)
  })

  it('applies no-op deletes in order and checks all deletion targets atomically', () => {
    let state = committed(start(), 1, insertion('A'))
    const op: Operation = { kind: 'delete', targetIds: [id(0, REMOTE)] }
    state = committed(state, 2, op)
    state = committed(state, 3, op)
    expect(state.lastSeq).toBe(3)
    expect(state.local.text).toBe('')
    expect(state.confirmed.knownIds).toBe(1)
    const invalid = committed(state, 4, { kind: 'delete', targetIds: [id(0, REMOTE), id(1, REMOTE)] })
    expect(invalid.phase).toBe('blocked')
    expect(invalid.lastSeq).toBe(3)
  })

  it('matches independent replay after seeded interleavings with remote text changes', () => {
    let seed = 42
    let state = start()
    let oracle = state.confirmed
    let serverSeq = 0
    for (let i = 0; i < 120; i++) {
      seed = (Math.imul(seed, 1664525) + 1013904223) >>> 0
      if (seed % 4 === 0 && state.local.text.length) {
        state = edit(state, { from: seed % state.local.text.length, deleteCount: 1, insert: '' })
      } else {
        state = typeAt(state, seed % (state.local.text.length + 1), String.fromCharCode(97 + i % 26))
      }
      if (seed % 6 === 0) {
        const remote = insertion('!', i)
        oracle = applyDurableOperation(oracle, remote)
        state = committed(state, ++serverSeq, remote)
      }
      if (seed % 3 === 0 && state.pending.length) {
        const next = send(state, i)
        oracle = applyDurableOperation(oracle, next.op)
        state = committed(next.state, ++serverSeq, next.op, next.receipt)
      }
      const replay = state.pending.reduce(applyDurableOperation, oracle)
      expect(state.confirmed.text).toBe(oracle.text)
      expect(state.local.idList.save()).toEqual(replay.idList.save())
      expect(state.local.text).toBe(replay.text)
      expect(state.local.text.length).toBe(state.local.idList.length)
    }
  })
})
