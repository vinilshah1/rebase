import {
  bounds, decodeFrame, encodeFrame, PresenceProtocolError, ProtocolError,
  type ClientFrame, type Operation, type ServerFrame, type WireId,
} from '../protocol/v2'
import {
  beginRecovery,
  createDurableState,
  handleSubmissionResult,
  installConsistentBaseline,
  prepareSubmission,
  queueLocalChanges,
  queueLocalOperations,
  receiveCommitted,
  type DurableDocument,
  type DurableState,
  type LocalOperationBuilder,
} from './durableState'
import type { LocalChange } from './reconcile'
import { knownCursor, PeerPresenceTracker, type PeerPresence } from './peerPresence'
import { SyncStage } from './syncStage'

type Socket = Pick<WebSocket, 'readyState' | 'onopen' | 'onmessage' | 'onerror' | 'onclose' | 'send' | 'close'>
  & Partial<Pick<WebSocket, 'bufferedAmount'>>
type Timer = ReturnType<typeof setTimeout>
type Commit = Extract<ServerFrame, { type: 'committed' }>
type ObserveEdit = (document: DurableDocument, op: Operation) => void

function sameVisibleIds(before: DurableDocument, after: DurableDocument): boolean {
  if (before.text !== after.text) return false
  if (before.idList === after.idList) return true
  // Ignore tombstones, and normalize adjacent runs independent of tree layout.
  const visible = ({ idList }: DurableDocument) => {
    const runs: { bunchId: string; startCounter: number; count: number }[] = []
    for (const { bunchId, startCounter, count, isDeleted } of idList.save()) {
      if (isDeleted || count === 0) continue
      const last = runs.at(-1)
      if (last?.bunchId === bunchId && last.startCounter + last.count === startCounter) last.count += count
      else runs.push({ bunchId, startCounter, count })
    }
    return runs
  }
  const left = visible(before)
  const right = visible(after)
  return left.length === right.length && left.every((run, i) => {
    const other = right[i]!
    return run.bunchId === other.bunchId && run.startCounter === other.startCounter && run.count === other.count
  })
}

export interface DurableSyncOptions {
  documentId: string
  origin: string
  onState: (state: DurableState) => void
  onPresence?: (peers: readonly PeerPresence[]) => void
  socket?: (url: string, protocol: string) => Socket
  fetch?: typeof fetch
  now?: () => number
  monotonicNow?: () => number
  random?: () => number
  uuid?: () => string
  unloadTarget?: Pick<Window, 'addEventListener' | 'removeEventListener'>
}

const OPEN = 1
const UUID = /^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$/
const ACTIVE_SYNC_TIMEOUT = 30_000
const TOTAL_SYNC_TIMEOUT = 300_000

export class DurableSyncClient {
  private readonly options: DurableSyncOptions
  private readonly endpoint: URL
  private readonly now: () => number
  private readonly monotonicNow: () => number
  private readonly random: () => number
  private readonly uuid: () => string
  private readonly unloadTarget: DurableSyncOptions['unloadTarget']
  private readonly peers: PeerPresenceTracker
  private current: DurableState
  private socket: Socket | null = null
  private stage: SyncStage | null = null
  private session: { clientId: string; resumeSecret: string } | null = null
  private sessionSeen = false
  private sessionCanEdit = false
  private hasBaseline = false
  private forceFull = false
  private reconnectAttempt = 0
  private retry: Timer | undefined
  private reconnect: Timer | undefined
  private syncWatch: Timer | undefined
  private syncStarted = 0
  private disposed = false
  private closingIdentity = false
  private closeInFlight = false
  private stopped = false
  private warningInstalled = false
  private selection: { anchor: WireId | null; head: WireId | null } | null = null
  private presenceTimer: Timer | undefined
  private lastPresence = -Infinity
  private composing = false
  private compositionBuffer: Commit[] = []
  private compositionBytes = 0
  private compositionWatch: Timer | undefined
  private deferredReconnect = false
  private detachedDraft: string | null = null

  constructor(options: DurableSyncOptions) {
    if (!UUID.test(options.documentId)) throw new Error('Invalid document identifier')
    this.options = options
    this.endpoint = new URL(`/ws/v2/documents/${options.documentId}/`, options.origin)
    if (this.endpoint.protocol !== 'https:' && this.endpoint.protocol !== 'http:') {
      throw new Error('Invalid application origin')
    }
    if (this.endpoint.protocol === 'http:' && !['localhost', '127.0.0.1', '[::1]'].includes(this.endpoint.hostname)) {
      throw new Error('Insecure editing requires a loopback origin')
    }
    this.endpoint.protocol = this.endpoint.protocol === 'https:' ? 'wss:' : 'ws:'
    this.now = options.now ?? Date.now
    this.monotonicNow = options.monotonicNow ?? (() => performance.now())
    this.random = options.random ?? Math.random
    this.uuid = options.uuid ?? (() => crypto.randomUUID())
    this.unloadTarget = options.unloadTarget ?? (typeof window === 'undefined' ? undefined : window)
    this.current = createDurableState(this.uuid())
    this.peers = new PeerPresenceTracker(
      () => this.current, peers => options.onPresence?.(peers), this.now, this.monotonicNow,
    )
  }

  get state(): DurableState { return this.current }
  get hasDetachedDraft(): boolean { return this.detachedDraft !== null }
  get hasInstalledBaseline(): boolean { return this.hasBaseline }
  get editable(): boolean {
    return this.hasBaseline && !this.disposed && !this.closingIdentity && !this.stopped
      && this.current.canEdit && this.current.phase !== 'blocked' && this.current.phase !== 'read_only'
      && this.current.pendingRejection === null
  }

  start(): void {
    if (this.disposed || this.closingIdentity || this.socket !== null || this.reconnect !== undefined) return
    this.stopped = false
    this.open()
  }

  apply(changes: readonly LocalChange[], observe?: ObserveEdit, expected?: string): boolean {
    return this.applyEdit(queueLocalChanges, changes, observe, expected)
  }

  compensate(build: LocalOperationBuilder, observe: ObserveEdit): boolean {
    return this.applyEdit(queueLocalOperations, build, observe)
  }

  private applyEdit<T>(
    queue: (state: DurableState, input: T, now: number, observe?: ObserveEdit) => ReturnType<typeof queueLocalChanges>,
    input: T, observe?: ObserveEdit, expected?: string,
  ): boolean {
    if (!this.editable) return false
    const result = queue(this.current, input, this.now(), observe)
    if (!result.accepted || (expected !== undefined && result.state.local.text !== expected)) return false
    this.update(result.state)
    this.flush()
    return true
  }

  beginComposition(): void {
    if (this.composing || this.disposed) return
    this.composing = true
    if (this.syncWatch !== undefined || this.reconnect !== undefined) this.scheduleReconnect('composition_recovery')
  }

  endComposition(): void {
    if (!this.composing) return
    this.composing = false
    const events = this.compositionBuffer
    this.clearCompositionBuffer()
    if (this.deferredReconnect) {
      this.deferredReconnect = false
      if (!this.stopped && !this.disposed) this.open()
      return
    }
    const generation = this.current.generation
    for (const event of events) {
      if (this.current.phase !== 'ready') break
      this.commit(receiveCommitted(this.current, generation, event, this.now()))
    }
    this.flush()
  }

  preserveCompositionDraft(text: string): void {
    this.detachedDraft = text
    this.stop('composition_draft')
  }

  setSelection(anchor: number, head: number): void {
    const { idList } = this.current.local
    if (!this.hasBaseline || this.disposed || ![anchor, head].every(
      index => Number.isInteger(index) && index >= 0 && index <= idList.length,
    )) return
    this.selection = { anchor: idList.cursorAt(anchor, 'left'), head: idList.cursorAt(head, 'left') }
    this.schedulePresence(Math.max(0, this.lastPresence
      + 1000 / bounds.presenceUpdatesPerSecond - this.monotonicNow()))
  }

  exportDraft(): { text: string; unsynced: boolean } {
    return { text: this.detachedDraft ?? this.current.local.text,
      unsynced: this.detachedDraft !== null || this.current.pending.length !== 0 }
  }

  retryNow(): void {
    if (this.disposed || this.closingIdentity || this.detachedDraft !== null) return
    if (this.composing) { this.scheduleReconnect(); return }
    this.stopped = false
    clearTimeout(this.reconnect)
    this.reconnect = undefined
    if (this.socket?.readyState === OPEN && this.current.phase === 'ready') {
      this.update({ ...this.current, retryAt: 0 })
      this.flush()
    } else {
      this.disconnect()
      this.open()
    }
  }

  async abandon(csrfToken: string): Promise<{ text: string; unsynced: boolean }> {
    if (this.disposed || !this.session || this.closeInFlight) throw new Error('No editing identity to close')
    this.closingIdentity = true
    this.closeInFlight = true
    clearTimeout(this.retry)
    clearTimeout(this.reconnect)
    this.reconnect = undefined
    const { clientId, resumeSecret } = this.session
    const request = this.options.fetch ?? globalThis.fetch
    this.update({ ...this.current, phase: 'recovering', reason: 'closing_identity' })
    try {
      const response = await request(new URL(
        `/api/v1/documents/${this.options.documentId}/editing-clients/${clientId}/close`,
        this.options.origin,
      ), {
        method: 'POST', credentials: 'same-origin',
        headers: { 'Content-Type': 'application/json', 'X-CSRFToken': csrfToken },
        body: JSON.stringify({ resumeSecret }),
      })
      if (response.status !== 204) throw new Error('Editing identity close was not confirmed')
      const draft = this.exportDraft()
      if (this.disposed) return draft
      this.disconnect()
      this.detachedDraft = null
      this.session = null
      this.selection = null
      this.hasBaseline = false
      this.forceFull = false
      this.closingIdentity = false
      this.update(createDurableState(this.uuid(), undefined, 0, 1, this.current.generation))
      this.start()
      return draft
    } catch (error) {
      if (!this.disposed) this.update({ ...this.current, phase: 'blocked', reason: 'close_unconfirmed' })
      throw error
    } finally {
      this.closeInFlight = false
    }
  }

  dispose(): void {
    this.disposed = true
    clearTimeout(this.reconnect)
    this.reconnect = undefined
    this.disconnect()
    if (this.warningInstalled) this.unloadTarget?.removeEventListener('beforeunload', this.warnUnload)
    this.warningInstalled = false
  }

  private readonly warnUnload = (event: BeforeUnloadEvent): void => {
    event.preventDefault()
    event.returnValue = ''
  }

  private update(state: DurableState): void {
    const changed = this.current.local !== state.local
    this.current = state
    const dirty = this.detachedDraft !== null || state.pending.length > 0
    if (dirty !== this.warningInstalled) {
      if (dirty) this.unloadTarget?.addEventListener('beforeunload', this.warnUnload)
      else this.unloadTarget?.removeEventListener('beforeunload', this.warnUnload)
      this.warningInstalled = dirty
    }
    this.options.onState(state)
    if (changed) this.peers.project()
  }

  private open(): void {
    this.sessionSeen = false
    this.sessionCanEdit = false
    const generation = this.current.generation + 1
    this.update(beginRecovery(this.current, generation, this.now()))
    if (this.disposed || this.closingIdentity) return
    let socket: Socket
    try {
      const create = this.options.socket ?? ((url, protocol) => new WebSocket(url, protocol))
      socket = create(this.endpoint.href, 'rebase.v2')
    } catch {
      this.scheduleReconnect()
      return
    }
    this.socket = socket
    this.syncStarted = this.now()
    this.watchSync(5_000)
    const active = () => this.socket === socket && this.current.generation === generation && !this.disposed
    socket.onopen = () => {
      if (!active()) return
      const hasConfirmedState = this.hasBaseline && !this.forceFull
      const frame: Extract<ClientFrame, { type: 'hello' }> = { type: 'hello', hasConfirmedState }
      if (hasConfirmedState) frame.lastSeq = this.current.lastSeq
      if (this.session !== null) {
        frame.clientId = this.session.clientId
        frame.resumeSecret = this.session.resumeSecret
      }
      if (this.current.head !== null) frame.head = this.current.head
      try {
        this.send(frame)
        this.syncStarted = this.now()
        this.watchSync(ACTIVE_SYNC_TIMEOUT)
      } catch {
        this.scheduleReconnect()
      }
    }
    socket.onmessage = (event: MessageEvent) => {
      if (!active()) return
      try {
        const raw: unknown = event.data
        if (typeof raw !== 'string') throw new ProtocolError('Expected JSON text')
        this.receive(decodeFrame(raw, 'server'), generation, raw)
      } catch (error) {
        if (error instanceof PresenceProtocolError) return
        this.forceFull = true
        this.scheduleReconnect('invalid_sync')
      }
    }
    socket.onclose = event => {
      if (!active()) return
      if (event.code === 4403) this.stop('access_revoked')
      else if (event.reason === 'access_changed') this.accessChanged()
      else this.scheduleReconnect()
    }
    socket.onerror = () => { if (active()) this.scheduleReconnect() }
  }

  private receive(frame: ServerFrame, generation: number, raw: string): void {
    switch (frame.type) {
      case 'ping':
        this.send({ type: 'pong', nonce: frame.nonce })
        return
      case 'session':
        if (this.sessionSeen) throw new ProtocolError('Duplicate session frame')
        if (this.session !== null) {
          if (frame.clientId !== this.session.clientId || frame.resumeSecret !== undefined) {
            this.stop('resume_identity_rejected')
            return
          }
        } else if (frame.clientId !== null) {
          if (!frame.resumeSecret) throw new ProtocolError('Missing session credential')
          this.session = { clientId: frame.clientId, resumeSecret: frame.resumeSecret }
        }
        this.sessionSeen = true
        this.sessionCanEdit = frame.canEdit
        return
      case 'sync_begin':
        if (!this.sessionSeen || this.stage !== null || this.syncWatch === undefined
            || (frame.canEdit && !this.sessionCanEdit)) throw new ProtocolError('Unexpected sync_begin')
        this.stage = new SyncStage(frame, this.current, this.hasBaseline && !this.forceFull)
        return
      case 'snapshot_chunk':
      case 'snapshot_end':
      case 'sync_end':
      case 'committed':
        if (this.stage !== null) {
          const bytes = frame.type === 'snapshot_chunk' ? new TextEncoder().encode(raw).length : 0
          const completed = this.stage.receive(frame, bytes)
          if (completed !== null && frame.type === 'sync_end') {
            const next = installConsistentBaseline(this.current, generation, completed, this.now())
            if (next.confirmed !== completed.confirmed || next.lastSeq !== completed.highWater
                || (next.phase === 'blocked' && (next.pendingRejection === null
                  || next.reason !== next.pendingRejection))) {
              this.update(next)
              this.stop(next.reason ?? 'baseline_rejected')
              return
            }
            this.send({ type: 'sync_ready', syncId: frame.syncId, lastSeq: frame.highWater })
            this.stage = null
            this.hasBaseline = true
            this.forceFull = false
            this.reconnectAttempt = 0
            clearTimeout(this.syncWatch)
            this.syncWatch = undefined
            this.update(next)
            this.flush()
            this.schedulePresence(0)
          } else if (frame.type === 'snapshot_chunk' || frame.type === 'committed') {
            this.watchSync(ACTIVE_SYNC_TIMEOUT)
          }
        } else if (frame.type === 'committed' && this.hasBaseline && this.syncWatch === undefined) {
          this.receiveLiveCommit(frame, generation, raw)
        } else throw new ProtocolError('Unexpected synchronization frame')
        return
      case 'submission_result': {
        const previous = this.current
        const next = handleSubmissionResult(previous, generation, frame, this.now())
        if (next === previous) return
        this.update(next)
        if (next.phase === 'recovering') this.requestRecovery()
        else if (next.phase === 'blocked') this.stop(next.reason ?? frame.status)
        else this.flush()
        return
      }
      case 'access_changed':
        if ('revoked' in frame) this.stop('access_revoked')
        else this.accessChanged()
        return
      case 'error':
        if (['document_quarantined', 'permission_denied', 'client_closed', 'invalid_resume'].includes(frame.code)) {
          this.stop(frame.code)
        } else this.scheduleReconnect(frame.code)
        return
      case 'presence':
        if (this.presenceReady()) this.peers.receive(frame)
        return
      case 'pong':
        return
    }
  }

  private receiveLiveCommit(event: Commit, generation: number, raw: string): void {
    // Keeping every visible ID in place also keeps selection and composition anchors in place.
    // Once an event is buffered, a later own echo must wait behind it.
    if (event.seq <= this.current.lastSeq) return
    if (!this.compositionBuffer.length) {
      const next = receiveCommitted(this.current, generation, event, this.now())
      if (!this.composing || next.lastSeq !== event.seq || sameVisibleIds(this.current.local, next.local)) {
        this.commit(next)
        return
      }
    }
    const bytes = new TextEncoder().encode(raw).length
    const last = this.compositionBuffer.at(-1)?.seq ?? this.current.lastSeq
    if (event.seq !== last + 1 || this.compositionBuffer.length >= 128
        || this.compositionBytes + bytes > 2 * 1024 * 1024) {
      this.scheduleReconnect('composition_recovery')
      return
    }
    this.compositionBuffer.push(event)
    this.compositionBytes += bytes
    this.compositionWatch ??= setTimeout(() => this.scheduleReconnect('composition_recovery'), 5_000)
  }

  private commit(next: DurableState): void {
    this.update(next)
    if (next.phase === 'recovering') this.requestRecovery()
    else if (next.phase === 'blocked' && next.reason === 'replay_failed') this.stop('replay_failed')
    else this.flush()
  }

  private clearCompositionBuffer(): void {
    clearTimeout(this.compositionWatch)
    this.compositionWatch = undefined
    this.compositionBuffer = []
    this.compositionBytes = 0
  }

  private accessChanged(): void {
    this.scheduleReconnect('access_changed', false)
  }

  private presenceReady(): boolean {
    return this.socket?.readyState === OPEN && this.hasBaseline && this.syncWatch === undefined
      && this.stage === null && !this.closingIdentity && !this.stopped && !this.disposed
  }

  private schedulePresence(delay: number): void {
    clearTimeout(this.presenceTimer)
    if (this.selection === null || !this.presenceReady()) return
    this.presenceTimer = setTimeout(() => {
      const selection = this.selection
      if (selection === null || !this.presenceReady()) return
      if (this.socket?.bufferedAmount || !knownCursor(this.current, selection.anchor)
          || !knownCursor(this.current, selection.head)) {
        this.schedulePresence(bounds.presenceRefreshMs)
        return
      }
      try {
        this.send({ type: 'presence', confirmedSeq: this.current.lastSeq, ...selection })
        this.lastPresence = this.monotonicNow()
      } catch {
        this.scheduleReconnect()
        return
      }
      this.schedulePresence(bounds.presenceRefreshMs)
    }, delay)
  }

  private requestRecovery(): void {
    if (this.closingIdentity) return
    try {
      const resync: Extract<ClientFrame, { type: 'resync_request' }> = {
        type: 'resync_request', hasConfirmedState: this.hasBaseline && !this.forceFull,
        lastSeq: this.current.lastSeq,
      }
      if (this.current.head !== null) resync.head = this.current.head
      this.send(resync)
    } catch {
      // Reconnect still carries the same head if the recovery request is lost.
    }
    this.scheduleReconnect(this.current.reason ?? 'resync')
  }

  private send(frame: ClientFrame): void {
    if (this.socket?.readyState !== OPEN) throw new Error('Socket is unavailable')
    this.socket.send(encodeFrame(frame, 'client'))
  }

  private flush(): void {
    clearTimeout(this.retry)
    this.retry = undefined
    if (this.disposed || this.closingIdentity || this.stopped || this.socket?.readyState !== OPEN
        || this.syncWatch !== undefined || this.current.phase !== 'ready' || !this.current.pending.length) return
    try {
      const prepared = prepareSubmission(this.current, this.now(), this.uuid, this.random())
      if (prepared.frame !== null) {
        // Freeze before handing bytes to WebSocket, even if send() fails.
        this.update(prepared.state)
        if (this.socket?.readyState !== OPEN || this.closingIdentity) return
        this.socket.send(prepared.frame)
      }
      this.retry = setTimeout(() => this.flush(), Math.max(1, this.current.retryAt - this.now()))
    } catch {
      this.scheduleReconnect()
    }
  }

  private watchSync(progressLimit: number): void {
    clearTimeout(this.syncWatch)
    const remaining = Math.min(progressLimit, TOTAL_SYNC_TIMEOUT - (this.now() - this.syncStarted))
    this.syncWatch = setTimeout(() => this.scheduleReconnect('sync_timeout'), Math.max(0, remaining))
  }

  private disconnect(): void {
    this.clearCompositionBuffer()
    clearTimeout(this.retry)
    clearTimeout(this.syncWatch)
    clearTimeout(this.presenceTimer)
    this.retry = this.syncWatch = undefined
    this.stage = null
    const socket = this.socket
    this.socket = null
    this.peers.clear()
    if (socket !== null) {
      socket.onopen = socket.onmessage = socket.onerror = socket.onclose = null
      if (socket.readyState < 2) socket.close()
    }
  }

  private scheduleReconnect(reason = 'disconnected', canEdit = this.current.canEdit): void {
    this.disconnect()
    if (this.disposed || this.closingIdentity || this.stopped) return
    if (this.composing) {
      clearTimeout(this.reconnect)
      this.reconnect = undefined
      this.deferredReconnect = true
    } else if (this.reconnect !== undefined) return
    this.update({
      ...this.current, phase: 'recovering', reason, canEdit,
      recoverySince: this.current.recoverySince ?? this.now(),
    })
    if (this.composing) return
    const interval = Math.min(5_000, 250 * 2 ** Math.min(this.reconnectAttempt++, 5))
    const jitter = Math.min(5_000, interval * (0.8 + 0.4 * this.random()))
    this.reconnect = setTimeout(() => {
      this.reconnect = undefined
      if (!this.disposed && !this.closingIdentity && !this.stopped) this.open()
    }, jitter)
  }

  private stop(reason: string): void {
    this.stopped = true
    this.disconnect()
    clearTimeout(this.reconnect)
    this.reconnect = undefined
    this.update({ ...this.current, phase: 'blocked', reason, canEdit: false })
  }
}
