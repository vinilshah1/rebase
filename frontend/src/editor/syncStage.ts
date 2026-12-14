import { bounds, decodeText, ProtocolError, type SavedRun, type ServerFrame } from '../protocol/v2'
import {
  applyDurableOperation,
  loadDurableDocument,
  sameOperation,
  type ConsistentBaseline,
  type DurableDocument,
  type DurableState,
} from './durableState'

type SyncBegin = Extract<ServerFrame, { type: 'sync_begin' }>
type SyncPart = Extract<ServerFrame, {
  type: 'snapshot_chunk' | 'snapshot_end' | 'committed' | 'sync_end'
}>

/** Build a candidate baseline privately. The live editor changes only after sync_end. */
export class SyncStage {
  private readonly begin: SyncBegin
  private readonly head: DurableState['head']
  private document: DurableDocument | null
  private cursor: number
  private tailReceiptSeen = false
  private snapshotChunks: string[] = []
  private snapshotRuns: SavedRun[] = []
  private bytes = 0
  private units = 0
  private known = 0
  private chunkCount = 0
  private complete = false

  constructor(begin: SyncBegin, state: DurableState, hasConfirmedState: boolean) {
    if (begin.baseSeq > begin.highWater || begin.highWater < state.lastSeq) {
      throw new ProtocolError('Invalid synchronization watermark')
    }
    if (begin.canEdit && begin.nextExpectedSubmissionSeq === null) {
      throw new ProtocolError('Editable synchronization has no submission ordinal')
    }
    if (begin.mode === 'delta' && (!hasConfirmedState || begin.baseSeq !== state.lastSeq)) {
      throw new ProtocolError('Delta does not match the confirmed baseline')
    }
    this.begin = begin
    this.head = state.head
    this.cursor = begin.baseSeq
    this.document = begin.mode === 'delta' ? state.confirmed : null
    if (begin.headReceipt && (
      !state.head || begin.headReceipt.opId !== state.head.opId
      || begin.headReceipt.submissionSeq !== state.head.submissionSeq
      || begin.headReceipt.seq > begin.highWater || begin.headReceipt.seq < 1
    )) throw new ProtocolError('Unexpected head receipt')
  }

  receive(frame: SyncPart, encodedBytes: number): ConsistentBaseline | null {
    if (this.complete) throw new ProtocolError('Synchronization already ended')
    if (frame.type !== 'committed' && frame.syncId !== this.begin.syncId) {
      throw new ProtocolError('Synchronization ID mismatch')
    }
    switch (frame.type) {
      case 'snapshot_chunk': {
        if (this.begin.mode !== 'full' || this.document || frame.chunkIndex !== this.chunkCount) {
          throw new ProtocolError('Unexpected snapshot chunk')
        }
        this.bytes += encodedBytes
        if (this.bytes > bounds.snapshotBytes) throw new ProtocolError('Snapshot exceeds byte limit')
        const text = frame.textB64 === undefined ? '' : decodeText(frame.textB64, bounds.documentUnits)
        const runs = frame.idListRuns ?? []
        this.units += text.length
        this.known += runs.reduce((sum, run) => sum + run.count, 0)
        if (this.units > bounds.documentUnits || this.known > bounds.knownIds
            || this.snapshotRuns.length + runs.length > bounds.knownIds) {
          throw new ProtocolError('Snapshot exceeds document limits')
        }
        this.chunkCount++
        if (text.length) this.snapshotChunks.push(text)
        for (const run of runs) this.snapshotRuns.push(run)
        return null
      }
      case 'snapshot_end':
        if (this.begin.mode !== 'full' || this.document || frame.chunkCount !== this.chunkCount
            || frame.textUnits !== this.units || frame.runCount !== this.snapshotRuns.length) {
          throw new ProtocolError('Snapshot summary mismatch')
        }
        this.document = loadDurableDocument(this.snapshotChunks.join(''), this.snapshotRuns)
        this.snapshotChunks = []
        this.snapshotRuns = []
        return null

      case 'committed': {
        if (!this.document || frame.seq !== this.cursor + 1 || frame.seq > this.begin.highWater) {
          throw new ProtocolError('Synchronization tail is not contiguous')
        }
        const own = frame.ownReceipt
        const expected = this.begin.headReceipt
        if (this.head && (own?.opId === this.head.opId || own?.submissionSeq === this.head.submissionSeq
          || expected?.seq === frame.seq)) {
          if (!own || !expected || frame.seq !== expected.seq
              || own.opId !== this.head.opId || own.submissionSeq !== this.head.submissionSeq
              || !sameOperation(frame.op, this.head.op)) {
            throw new ProtocolError('Head receipt and ordered tail disagree')
          }
          this.tailReceiptSeen = true
        } else if (this.head && own && own.submissionSeq > this.head.submissionSeq) {
          throw new ProtocolError('Own receipt is ahead of the submitted head')
        }
        this.document = applyDurableOperation(this.document, frame.op)
        this.cursor = frame.seq
        return null
      }
      case 'sync_end': {
        const expected = this.begin.headReceipt
        if (!this.document || frame.highWater !== this.begin.highWater || this.cursor !== frame.highWater
            || (expected && expected.seq > this.begin.baseSeq && !this.tailReceiptSeen)) {
          throw new ProtocolError('Incomplete synchronization')
        }
        this.complete = true
        return {
          confirmed: this.document, highWater: this.cursor,
          nextOrdinal: this.begin.nextExpectedSubmissionSeq,
          headReceipt: expected, canEdit: this.begin.canEdit,
        }
      }
    }
  }
}
