import { IdList } from 'articulated'
import {
  bounds,
  decodeOperation,
  decodeSavedRuns,
  decodeText,
  encodeFrame,
  encodeText,
  normalizeEditorText,
  type Head,
  type HeadReceipt,
  type Operation,
  type Receipt,
  type ServerFrame,
  type SubmissionResult,
  type WireId,
} from '../protocol/v2'
import { applyOp, type DocumentState, type LocalChange } from './reconcile'

export interface DurableDocument extends DocumentState { readonly knownIds: number }

export interface DurableState {
  readonly confirmed: DurableDocument
  readonly local: DurableDocument
  readonly lastSeq: number
  readonly generation: number
  readonly pending: readonly Operation[]
  readonly head: Head | null
  readonly nextOrdinal: number | null
  readonly bunchId: string
  readonly nextCounter: number
  readonly canEdit: boolean
  readonly phase: 'ready' | 'recovering' | 'blocked' | 'read_only'
  readonly reason: string | null
  readonly pendingRejection: string | null
  readonly attempts: number
  readonly retryAt: number
  readonly recoverySince: number | null
}

type Committed = Extract<ServerFrame, { type: 'committed' }>
type ChangeResult =
  | { state: DurableState; accepted: true }
  | { state: DurableState; accepted: false; reason: 'not_editable' | 'invalid_change' | 'limit' }

const UUID = /^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$/
const nowOr = (origin: number | null, now: number) => origin ?? now

class DraftLimit extends Error {}

export function loadDurableDocument(text: string, saved: unknown): DurableDocument {
  const runs = decodeSavedRuns(saved)
  const idList = IdList.load(runs)
  if (text.includes('\r') || text.length !== idList.length) throw new Error('Invalid baseline text')
  return { idList, text, knownIds: runs.reduce((count, run) => count + run.count, 0) }
}

export function createDurableState(
  bunchId: string,
  confirmed = loadDurableDocument('', []),
  lastSeq = 0,
  nextOrdinal: number | null = 1,
  generation = 0,
): DurableState {
  if (!UUID.test(bunchId) || !Number.isSafeInteger(lastSeq) || lastSeq < 0
      || !Number.isSafeInteger(generation) || generation < 0
      || (nextOrdinal !== null && (!Number.isSafeInteger(nextOrdinal) || nextOrdinal < 1))) {
    throw new Error('Invalid editing state')
  }
  const canEdit = nextOrdinal !== null
  return {
    confirmed, local: confirmed, lastSeq, generation, pending: [], head: null, nextOrdinal,
    bunchId, nextCounter: 0, canEdit, phase: canEdit ? 'ready' : 'read_only', reason: null,
    attempts: 0, retryAt: 0, recoverySince: null, pendingRejection: null,
  }
}

export function applyDurableOperation(document: DurableDocument, input: Operation): DurableDocument {
  const op = decodeOperation(input)
  let knownIds = document.knownIds
  if (op.kind === 'insert') {
    knownIds += op.count
    if (knownIds > bounds.knownIds || document.text.length + op.count > bounds.documentUnits) {
      throw new DraftLimit()
    }
  }
  const next = applyOp(document.idList, document.text, op.kind === 'insert'
    ? { type: 'insert', beforeId: op.beforeId, newId: op.newId, count: op.count,
        content: decodeText(op.contentB64, bounds.operationUnits) }
    : { type: 'delete', targetIds: op.targetIds })
  if (next.idList.length !== next.text.length) throw new Error('Document identity mismatch')
  return { ...next, knownIds }
}

function sameId(a: WireId | null, b: WireId | null): boolean {
  return a === null || b === null ? a === b : a.bunchId === b.bunchId && a.counter === b.counter
}

export function sameOperation(left: Operation, right: Operation): boolean {
  if (left.kind === 'insert' && right.kind === 'insert') {
    return left.count === right.count && left.contentB64 === right.contentB64
      && sameId(left.beforeId, right.beforeId) && sameId(left.newId, right.newId)
  }
  return left.kind === 'delete' && right.kind === 'delete'
    && left.targetIds.length === right.targetIds.length
    && left.targetIds.every((id, index) => sameId(id, right.targetIds[index]!))
}

function sameReceipt(head: Head, receipt: Receipt): boolean {
  return head.opId === receipt.opId && head.submissionSeq === receipt.submissionSeq
}

function freezeOperation(operation: Operation): Operation {
  if (operation.kind === 'insert') {
    if (operation.beforeId !== null) Object.freeze(operation.beforeId)
    Object.freeze(operation.newId)
  } else {
    for (const id of operation.targetIds) Object.freeze(id)
    Object.freeze(operation.targetIds)
  }
  return Object.freeze(operation)
}

function coalesce(left: Operation, right: Operation): Operation | null {
  if (left.kind === 'insert' && right.kind === 'insert') {
    const count = left.count + right.count
    if (count > bounds.operationUnits || !sameId(right.beforeId, {
      bunchId: left.newId.bunchId, counter: left.newId.counter + left.count - 1,
    }) || !sameId(right.newId, {
      bunchId: left.newId.bunchId, counter: left.newId.counter + left.count,
    })) return null
    return { ...left, count, contentB64: encodeText(
      decodeText(left.contentB64, bounds.operationUnits)
      + decodeText(right.contentB64, bounds.operationUnits),
    ) }
  }
  if (left.kind === 'delete' && right.kind === 'delete') {
    const targets = new Map<string, WireId>()
    for (const id of [...left.targetIds, ...right.targetIds]) {
      targets.set(`${id.bunchId}:${id.counter}`, id)
    }
    return targets.size <= bounds.operationUnits
      ? { kind: 'delete', targetIds: [...targets.values()] }
      : null
  }
  return null
}

function units(op: Operation) {
  return op.kind === 'insert' ? op.count : op.targetIds.length
}

function pendingBytes(op: Operation): number {
  // Wire operations are ASCII. Leave room for the submit frame and its receipt fields.
  return JSON.stringify(op).length + 128
}

export type LocalOperationBuilder = (
  document: () => DurableDocument,
  remove: (ids: readonly WireId[]) => void,
  insert: (anchor: WireId | null, text: string) => WireId,
) => void

export function queueLocalOperations(
  state: DurableState, build: LocalOperationBuilder, now: number,
  observe?: (document: DurableDocument, op: Operation) => void,
): ChangeResult {
  if (!state.canEdit || state.phase === 'blocked' || state.phase === 'read_only'
      || state.pendingRejection !== null) {
    return { state, accepted: false, reason: 'not_editable' }
  }
  let local = state.local
  let counter = state.nextCounter
  const pending = [...state.pending]
  let totalUnits = pending.reduce((sum, op) => sum + units(op), 0)
  let totalBytes = pending.reduce((sum, op) => sum + pendingBytes(op), 0)

  const append = (op: Operation) => {
    observe?.(local, op)
    local = applyDurableOperation(local, op)
    const previous = pending.at(-1)
    // pending[0] is frozen once prepared. Only merge unsent operations.
    const merged = previous && pending.length > (state.head ? 1 : 0) ? coalesce(previous, op) : null
    if (merged && previous) {
      totalBytes -= pendingBytes(previous)
      totalUnits -= units(previous)
      pending.pop()
    }
    const draft = freezeOperation(merged ?? op)
    pending.push(draft)
    totalBytes += pendingBytes(draft)
    totalUnits += units(draft)
    if (
      pending.length > bounds.pendingOperations || totalUnits > bounds.pendingUnits
      || totalBytes > bounds.pendingBytes
    ) throw new DraftLimit()
  }

  try {
    build(() => local, ids => {
      if (ids.length > bounds.pendingUnits) throw new DraftLimit()
      for (let offset = 0; offset < ids.length; offset += bounds.operationUnits) {
        append({ kind: 'delete', targetIds: ids.slice(offset, offset + bounds.operationUnits) })
      }
    }, (beforeId, text) => {
      if (text.length > bounds.pendingUnits || counter + text.length - 1 > bounds.safeInteger) {
        throw new DraftLimit()
      }
      const firstId = { bunchId: state.bunchId, counter }
      for (let offset = 0; offset < text.length; offset += bounds.operationUnits) {
        const content = text.slice(offset, offset + bounds.operationUnits)
        const newId = { bunchId: state.bunchId, counter }
        append({ kind: 'insert', beforeId, newId, count: content.length, contentB64: encodeText(content) })
        counter += content.length
        beforeId = { bunchId: state.bunchId, counter: counter - 1 }
      }
      return firstId
    })
  } catch (error) {
    return { state, accepted: false, reason: error instanceof DraftLimit ? 'limit' : 'invalid_change' }
  }
  return { state: {
    ...state, pending, local, nextCounter: counter,
    recoverySince: state.phase === 'recovering' && pending.length ? nowOr(state.recoverySince, now) : state.recoverySince,
  }, accepted: true }
}

export function queueLocalChanges(
  state: DurableState, changes: readonly LocalChange[], now: number,
  observe?: (document: DurableDocument, op: Operation) => void,
): ChangeResult {
  return queueLocalOperations(state, (document, remove, insertAt) => {
    for (const { from, deleteCount, insert } of changes) {
      const { idList, text } = document()
      if (!Number.isSafeInteger(from) || !Number.isSafeInteger(deleteCount)
          || from < 0 || deleteCount < 0 || from + deleteCount > text.length) {
        throw new Error('Invalid local range')
      }
      if (insert.length > 2 * bounds.pendingUnits || deleteCount > bounds.pendingUnits) throw new DraftLimit()
      remove(Array.from({ length: deleteCount }, (_, index) => idList.at(from + index)))
      insertAt(idList.cursorAt(from, 'left'), normalizeEditorText(insert))
    }
  }, now, observe)
}

export function prepareSubmission(
  state: DurableState,
  now: number,
  newId: () => string,
  random = 0.5,
): { state: DurableState; frame: string | null } {
  const op = state.pending[0]
  if (state.phase !== 'ready' || !state.canEdit || !op || state.nextOrdinal === null || now < state.retryAt) {
    return { state, frame: null }
  }
  const head = state.head ?? Object.freeze({ opId: newId(), submissionSeq: state.nextOrdinal, op })
  const frame = encodeFrame({ type: 'submit', ...head }, 'client')
  const interval = Math.min(5_000, 1_000 * 2 ** Math.min(state.attempts, 3))
  const jitter = Math.min(5_000, interval * (0.8 + 0.4 * Math.max(0, Math.min(1, random))))
  return {
    state: {
      ...state, head, attempts: state.attempts + 1, retryAt: now + jitter,
      recoverySince: nowOr(state.recoverySince, now),
    },
    frame,
  }
}

function recover(state: DurableState, reason: string, now: number): DurableState {
  return { ...state, phase: 'recovering', reason, recoverySince: nowOr(state.recoverySince, now) }
}

function block(state: DurableState, reason: string, now: number): DurableState {
  return { ...recover(state, reason, now), phase: 'blocked', canEdit: false }
}

export function handleSubmissionResult(
  state: DurableState, generation: number, result: SubmissionResult, now: number,
): DurableState {
  if (generation !== state.generation || !state.head || !sameReceipt(state.head, result)
      || state.phase === 'blocked' || state.phase === 'read_only') return state
  switch (result.status) {
    case 'committed':
    case 'duplicate':
      // Direct results may trigger catch-up, but do not release the head.
      return state
    case 'temporarily_unavailable':
    case 'not_owner':
    case 'overloaded':
      return { ...state, retryAt: Math.max(state.retryAt, now + Math.min(result.retryAfterMs ?? 0, 5_000)),
        recoverySince: nowOr(state.recoverySince, now) }
    case 'submission_gap':
      if (result.expectedSubmissionSeq === state.head.submissionSeq) return state
      return recover(state, result.status, now)
    case 'document_quarantined':
      return block(state, result.status, now)
    case 'permission_denied':
      return recover({ ...state, canEdit: false }, result.status, now)
    case 'invalid_operation':
    case 'identity_conflict':
    case 'client_closed':
      return recover({ ...state, pendingRejection: result.status }, result.status, now)
    default:
      return recover(state, result.status, now)
  }
}

function replay(confirmed: DurableDocument, pending: readonly Operation[]): DurableDocument {
  return pending.reduce(applyDurableOperation, confirmed)
}

export function receiveCommitted(
  state: DurableState, generation: number, event: Committed, now: number,
): DurableState {
  const lateHeadEcho = state.pendingRejection !== null && state.head !== null
    && event.ownReceipt !== undefined && sameReceipt(state.head, event.ownReceipt)
  if (generation !== state.generation || event.seq <= state.lastSeq
      || (state.phase === 'blocked' && !lateHeadEcho)) return state
  if (event.seq !== state.lastSeq + 1) return recover(state, 'sequence_gap', now)
  let pending = state.pending
  let head = state.head
  let nextOrdinal = state.nextOrdinal
  let acceptedHead = false
  if (event.ownReceipt) {
    if (head && sameReceipt(head, event.ownReceipt)) {
      if (!sameOperation(head.op, event.op)) return recover(state, 'receipt_payload_mismatch', now)
      nextOrdinal = head.submissionSeq < bounds.safeInteger ? head.submissionSeq + 1 : null
      head = null
      pending = pending.slice(1)
      acceptedHead = true
    } else if (nextOrdinal !== null && event.ownReceipt.submissionSeq >= nextOrdinal) {
      return recover(state, 'receipt_identity_mismatch', now)
    }
  }
  try {
    const confirmed = applyDurableOperation(state.confirmed, event.op)
    const local = replay(confirmed, pending)
    const canEdit = state.canEdit && nextOrdinal !== null
    const resume = acceptedHead && state.pendingRejection !== null && canEdit
    return {
      ...state, confirmed, local, pending, head, nextOrdinal, canEdit, lastSeq: event.seq,
      phase: nextOrdinal === null && state.canEdit ? 'read_only' : resume ? 'ready' : state.phase,
      reason: resume ? null : state.reason,
      pendingRejection: acceptedHead ? null : state.pendingRejection,
      attempts: acceptedHead ? 0 : state.attempts, retryAt: acceptedHead ? 0 : state.retryAt,
      recoverySince: acceptedHead && (state.phase === 'ready' || resume) ? null : state.recoverySince,
    }
  } catch {
    return block(state, 'replay_failed', now)
  }
}

export function beginRecovery(state: DurableState, generation: number, now: number): DurableState {
  if (generation <= state.generation) return state
  return recover({ ...state, generation }, 'reconnect', now)
}

export interface ConsistentBaseline {
  readonly confirmed: DurableDocument
  readonly highWater: number
  readonly nextOrdinal: number | null
  readonly headReceipt: HeadReceipt | null
  readonly canEdit: boolean
}

export function installConsistentBaseline(
  state: DurableState, generation: number, baseline: ConsistentBaseline, now: number,
): DurableState {
  if (generation !== state.generation) return state
  let { head, pending } = state
  if (!Number.isSafeInteger(baseline.highWater) || baseline.highWater < state.lastSeq) {
    return block(state, 'watermark_regression', now)
  }
  if (baseline.headReceipt !== null) {
    if (!head || !sameReceipt(head, baseline.headReceipt)
        || baseline.headReceipt.seq < 1 || baseline.headReceipt.seq > baseline.highWater) {
      return block(state, 'receipt_identity_mismatch', now)
    }
    const following = head.submissionSeq < bounds.safeInteger ? head.submissionSeq + 1 : null
    if (baseline.nextOrdinal !== following) return block(state, 'ordinal_mismatch', now)
    head = null
    pending = pending.slice(1)
  } else if (head && baseline.nextOrdinal !== head.submissionSeq) {
    return block(state, 'ordinal_mismatch', now)
  }
  try {
    const local = replay(baseline.confirmed, pending)
    const rejection = head === null ? null : state.pendingRejection
    return {
      ...state, confirmed: baseline.confirmed, local, lastSeq: baseline.highWater,
      head, pending, nextOrdinal: baseline.nextOrdinal, canEdit: baseline.canEdit,
      phase: rejection !== null ? 'blocked' : baseline.canEdit ? 'ready' : 'read_only',
      reason: rejection, attempts: 0, retryAt: 0,
      recoverySince: rejection === null ? null : nowOr(state.recoverySince, now),
      pendingRejection: rejection,
    }
  } catch {
    return block(state, 'replay_failed', now)
  }
}
