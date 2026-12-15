import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import {
  decodeFrame, encodeFrame, encodeText, snapshotFormat, type ClientFrame, type HeadReceipt,
  type SavedRun, type ServerFrame,
} from '../protocol/v2'
import { DurableSyncClient, type DurableSyncOptions } from './durableSyncClient'
import type { PeerPresence } from './peerPresence'
import { applyDurableOperation } from './durableState'

const DOCUMENT = '11111111-1111-4111-8111-111111111111'
const TAB = '22222222-2222-4222-8222-222222222222'
const CONNECTION = '33333333-3333-4333-8333-333333333333'
const SYNC = '44444444-4444-4444-8444-444444444444'
const BUNCH = '55555555-5555-4555-8555-555555555555'
const SECRET = 'test-signed-tab-credential'
const ORIGIN = 'https://example.test'

class FakeSocket {
  readyState = 0
  onopen: WebSocket['onopen'] = null
  onmessage: WebSocket['onmessage'] = null
  onerror: WebSocket['onerror'] = null
  onclose: WebSocket['onclose'] = null
  sent: ClientFrame[] = []

  send(raw: string) { this.sent.push(decodeFrame(raw, 'client')) }
  close() { this.readyState = 3 }
  open() {
    this.readyState = 1
    this.onopen?.call(this as unknown as WebSocket, new Event('open'))
  }
  message(frame: ServerFrame) {
    this.raw(encodeFrame(frame, 'server'))
  }
  raw(data: string) {
    this.onmessage?.call(this as unknown as WebSocket, new MessageEvent('message', {
      data,
    }))
  }
  lost() {
    this.readyState = 3
    this.onclose?.call(this as unknown as WebSocket, new Event('close') as CloseEvent)
  }
}

function harness(overrides: Partial<DurableSyncOptions> = {}) {
  const sockets: FakeSocket[] = []
  let ids = 0
  const client = new DurableSyncClient({
    documentId: DOCUMENT, origin: ORIGIN, onState: () => {},
    uuid: () => `aaaaaaaa-aaaa-4aaa-8aaa-${(++ids).toString(16).padStart(12, '0')}`,
    random: () => 0.5,
    socket(url, protocol) {
      expect(url).toBe(`wss://example.test/ws/v2/documents/${DOCUMENT}/`)
      expect(protocol).toBe('rebase.v2')
      const socket = new FakeSocket()
      sockets.push(socket)
      return socket
    },
    ...overrides,
  })
  client.start()
  return { client, sockets }
}
function session(socket: FakeSocket, resumed = false) {
  socket.open()
  socket.message({
    type: 'session', clientId: TAB, canEdit: true, connectionId: CONNECTION,
    ...(resumed ? {} : { resumeSecret: SECRET }),
  })
}
function begin(
  socket: FakeSocket, args: Omit<Extract<ServerFrame, { type: 'sync_begin' }>, 'type' | 'syncId' | 'formatVersion' | 'canEdit'>,
) {
  socket.message({ type: 'sync_begin', syncId: SYNC, canEdit: true, formatVersion: snapshotFormat, ...args })
}
function sendSnapshot(socket: FakeSocket, text: string, idListRuns: SavedRun[]) {
  socket.message({ type: 'snapshot_chunk', syncId: SYNC, chunkIndex: 0, textB64: encodeText(text), idListRuns })
  socket.message({
    type: 'snapshot_end', syncId: SYNC, chunkCount: 1, textUnits: text.length, runCount: idListRuns.length,
  })
}
function full(socket: FakeSocket, text = '', highWater = 0, runs: SavedRun[] = [], headReceipt: HeadReceipt | null = null) {
  begin(socket, {
    mode: 'full', baseSeq: highWater, highWater,
    nextExpectedSubmissionSeq: headReceipt === null ? 1 : headReceipt.submissionSeq + 1,
    headReceipt,
  })
  sendSnapshot(socket, text, runs)
  socket.message({ type: 'sync_end', syncId: SYNC, highWater })
}
function submitted(socket: FakeSocket): Extract<ClientFrame, { type: 'submit' }> {
  const frame = socket.sent.filter(message => message.type === 'submit').at(-1)
  if (!frame) throw new Error('Expected a submitted head')
  return frame
}
const insert = (from: number, text: string) => [{ from, insert: text, deleteCount: 0 }]
const run = (bunchId: string, startCounter: number, count: number): SavedRun => ({
  bunchId, startCounter, count, isDeleted: false,
})
const receipt = (head: Extract<ClientFrame, { type: 'submit' }>, seq: number): HeadReceipt => ({
  opId: head.opId, submissionSeq: head.submissionSeq, seq,
})

beforeEach(() => vi.useFakeTimers({ now: 10_000 }))
afterEach(() => vi.useRealTimers())

describe('access changes and presence', () => {
  it('keeps a frozen draft on downgrade, rejoins read-only and stops on revocation', () => {
    const { client, sockets } = harness()
    const first = sockets[0]!
    session(first)
    full(first)
    expect(client.apply(insert(0, 'draft'))).toBe(true)
    const frozen = submitted(first)
    first.message({ type: 'access_changed', canEdit: false })
    expect(client.apply(insert(5, '!'))).toBe(false)
    expect(client.exportDraft()).toEqual({ text: 'draft', unsynced: true })
    vi.advanceTimersByTime(250)

    const viewer = sockets[1]!
    viewer.open()
    expect(viewer.sent[0]).toMatchObject({ type: 'hello', clientId: TAB, head: {
      opId: frozen.opId, submissionSeq: frozen.submissionSeq, op: frozen.op,
    } })
    viewer.message({ type: 'session', clientId: TAB, canEdit: false, connectionId: CONNECTION })
    viewer.message({
      type: 'sync_begin', syncId: SYNC, mode: 'delta', baseSeq: 0, highWater: 0,
      nextExpectedSubmissionSeq: 1, headReceipt: null, canEdit: false, formatVersion: snapshotFormat,
    })
    viewer.message({ type: 'sync_end', syncId: SYNC, highWater: 0 })
    expect(client.state.phase).toBe('read_only')
    expect(viewer.sent.map(frame => frame.type)).toEqual(['hello', 'sync_ready'])
    viewer.message({ type: 'access_changed', revoked: true })
    expect(client.state).toMatchObject({ phase: 'blocked', reason: 'access_revoked' })
    expect(client.exportDraft()).toEqual({ text: 'draft', unsynced: true })
    vi.advanceTimersByTime(10_000)
    expect(sockets).toHaveLength(2)
    client.dispose()
  })

  it('projects known tombstones and ignores malformed, behind, unknown and older updates', () => {
    let peers: readonly PeerPresence[] = []
    const { client, sockets } = harness({
      onPresence: rows => { peers = rows }, monotonicNow: Date.now,
    })
    const socket = sockets[0]!
    session(socket)
    full(socket, 'ac', 3, [run(BUNCH, 0, 1), { ...run(BUNCH, 1, 1), isDeleted: true }, run(BUNCH, 2, 1)])
    const frame = {
      type: 'presence' as const, confirmedSeq: 3, anchor: { bunchId: BUNCH, counter: 1 },
      head: { bunchId: BUNCH, counter: 2 }, presenceId: DOCUMENT,
      displayName: 'Editor', color: '#2563eb', expiresAt: Date.now() + 6000, revision: 1,
    }
    socket.raw(JSON.stringify({ ...frame, revision: -1 }))
    socket.message({ ...frame, confirmedSeq: 4, revision: 1 })
    socket.message({ ...frame, anchor: { bunchId: TAB, counter: 0 }, revision: 2 })
    expect(peers).toEqual([])
    expect(client.state.phase).toBe('ready')
    socket.message({ ...frame, revision: 3 })
    expect(peers).toEqual([{ presenceId: DOCUMENT, displayName: 'Editor', color: '#2563eb', anchor: 1, head: 2 }])
    socket.message({ ...frame, revision: 2, head: null })
    expect(peers[0]?.head).toBe(2)
    expect(client.apply(insert(0, 'b'))).toBe(true)
    expect(peers[0]?.anchor).toBe(2)
    socket.message({ ...frame, revision: 4, expiresAt: 1, anchor: null, head: null })
    socket.message({ ...frame, revision: 3 })
    expect(peers).toEqual([])
    socket.message({ ...frame, revision: 5 })
    expect(peers).toHaveLength(1)
    vi.advanceTimersByTime(5999)
    expect(peers).toHaveLength(1)
    vi.advanceTimersByTime(1)
    expect(peers).toEqual([])
    client.dispose()
  })

  it('coalesces and refreshes stable local selections without sending optimistic IDs', () => {
    const { client, sockets } = harness({ monotonicNow: Date.now })
    const socket = sockets[0]!
    session(socket)
    full(socket, 'ab', 1, [run(BUNCH, 0, 2)])
    const presence = () => socket.sent.filter(frame => frame.type === 'presence')
    client.setSelection(0, 1)
    client.setSelection(1, 2)
    vi.advanceTimersByTime(1)
    expect(presence()).toEqual([{
      type: 'presence', confirmedSeq: 1, anchor: { bunchId: BUNCH, counter: 0 },
      head: { bunchId: BUNCH, counter: 1 },
    }])
    client.setSelection(0, 0)
    vi.advanceTimersByTime(98)
    expect(presence()).toHaveLength(1)
    vi.advanceTimersByTime(2)
    expect(presence()).toHaveLength(2)
    expect(presence()[1]).toMatchObject({ anchor: null, head: null })
    vi.advanceTimersByTime(2000)
    expect(presence()).toHaveLength(3)
    expect(client.apply(insert(2, 'c'))).toBe(true)
    client.setSelection(3, 3)
    vi.advanceTimersByTime(2000)
    expect(presence()).toHaveLength(3)
    client.dispose()
    vi.advanceTimersByTime(2000)
    expect(presence()).toHaveLength(3)
  })
})

describe('durable websocket synchronization', () => {
  it('keeps a staged snapshot private if sync_end is lost', () => {
    const { client, sockets } = harness()
    const first = sockets[0]!
    session(first)
    begin(first, { mode: 'full', baseSeq: 1, highWater: 1, headReceipt: null, nextExpectedSubmissionSeq: 1 })
    sendSnapshot(first, 'hidden', [run(BUNCH, 0, 6)])
    expect(client.state.local.text).toBe('')
    expect(client.apply(insert(0, 'draft'))).toBe(false)
    first.lost()
    vi.advanceTimersByTime(250)
    const second = sockets[1]!
    session(second, true)
    expect(second.sent[0]).toMatchObject({ type: 'hello', hasConfirmedState: false, clientId: TAB })
    full(second, 'shown', 1, [run(BUNCH, 0, 5)])
    expect(client.state.local.text).toBe('shown')
    expect(second.sent.at(-1)).toEqual({ type: 'sync_ready', syncId: SYNC, lastSeq: 1 })
    client.dispose()
  })

  it('keeps typing while disconnected and sends sync_ready before the suffix after a checkpoint receipt', () => {
    const { client, sockets } = harness()
    const first = sockets[0]!
    session(first)
    full(first)
    expect(client.apply(insert(0, 'A'))).toBe(true)
    const head = submitted(first)
    if (head.op.kind !== 'insert') throw new Error('Expected insertion')
    const oldMessage = first.onmessage!
    first.lost()
    expect(client.apply(insert(1, 'B'))).toBe(true)
    oldMessage.call(first as unknown as WebSocket, new MessageEvent('message', {data: encodeFrame({
      type: 'committed', seq: 1, op: head.op, ownReceipt: { opId: head.opId, submissionSeq: head.submissionSeq },
    }, 'server')}))
    expect(client.state.pending).toHaveLength(2)
    vi.advanceTimersByTime(250)
    const second = sockets[1]!
    session(second, true)
    expect(second.sent[0]).toMatchObject({type: 'hello', resumeSecret: SECRET, head: {opId: head.opId}})
    const id = head.op.newId
    full(second, 'A', 1, [run(id.bunchId, id.counter, 1)], receipt(head, 1))
    expect(second.sent.map(frame => frame.type)).toEqual(['hello', 'sync_ready', 'submit'])
    expect(submitted(second).submissionSeq).toBe(2)
    expect(client.state.confirmed.text).toBe('A')
    expect(client.state.local.text).toBe('AB')
    client.dispose()
  })

  it('verifies an exact head receipt in the delta tail before clearing pending state', () => {
    const { client, sockets } = harness()
    session(sockets[0]!)
    full(sockets[0]!)
    client.apply(insert(0, 'X'))
    const head = submitted(sockets[0]!)
    sockets[0]!.lost()
    vi.advanceTimersByTime(250)
    const next = sockets[1]!
    session(next, true)
    begin(next, { mode: 'delta', baseSeq: 0, highWater: 1, headReceipt: receipt(head, 1), nextExpectedSubmissionSeq: 2 })
    next.message({ type: 'committed', seq: 1, op: head.op, ownReceipt: { opId: head.opId, submissionSeq: head.submissionSeq } })
    expect(client.state.confirmed.text).toBe('')
    expect(client.state.head?.opId).toBe(head.opId)
    next.message({ type: 'sync_end', syncId: SYNC, highWater: 1 })
    expect(client.state.confirmed.text).toBe('X')
    expect(client.state.pending).toEqual([])
    expect(next.sent.map(frame => frame.type)).toEqual(['hello', 'sync_ready'])
    client.dispose()
  })

  it('resubmits the same unresolved head if the baseline has no receipt and agrees on the ordinal', () => {
    const { client, sockets } = harness()
    session(sockets[0]!)
    full(sockets[0]!)
    client.apply(insert(0, 'draft'))
    const head = submitted(sockets[0]!)
    sockets[0]!.lost()
    vi.advanceTimersByTime(250)
    const next = sockets[1]!
    session(next, true)
    full(next)
    expect(next.sent.map(frame => frame.type)).toEqual(['hello', 'sync_ready', 'submit'])
    expect(submitted(next)).toEqual(head)
    client.dispose()
  })

  it('refuses an ordinal conflict on an otherwise unchanged delta without sending sync_ready', () => {
    const { client, sockets } = harness()
    session(sockets[0]!)
    full(sockets[0]!)
    client.apply(insert(0, 'draft'))
    sockets[0]!.lost()
    vi.advanceTimersByTime(250)
    const next = sockets[1]!
    session(next, true)
    begin(next, {mode: 'delta', baseSeq: 0, highWater: 0, headReceipt: null, nextExpectedSubmissionSeq: 2})
    next.message({type: 'sync_end', syncId: SYNC, highWater: 0})
    expect(next.sent.map(frame => frame.type)).toEqual(['hello'])
    expect(client.state.reason).toBe('ordinal_mismatch')
    expect(client.exportDraft()).toEqual({text: 'draft', unsynced: true})
    client.dispose()
  })

  it.each(['duplicate_chunk', 'tail_gap'] as const)('reconnects without installing a %s', (failure) => {
    const { client, sockets } = harness()
    const socket = sockets[0]!
    session(socket)
    begin(socket, { mode: 'full', baseSeq: 0, highWater: 2, headReceipt: null, nextExpectedSubmissionSeq: 1 })
    if (failure === 'duplicate_chunk') {
      const chunk = { type: 'snapshot_chunk', syncId: SYNC, chunkIndex: 0, textB64: encodeText('x') } as const
      socket.message(chunk)
      socket.message(chunk)
    } else {
      sendSnapshot(socket, '', [])
      socket.message({ type: 'committed', seq: 2, op: {
        kind: 'insert', beforeId: null, newId: { bunchId: BUNCH, counter: 0 }, count: 1, contentB64: encodeText('x'),
      } })
    }
    expect(client.state.local.text).toBe('')
    expect(socket.sent.map(frame => frame.type)).toEqual(['hello'])
    vi.advanceTimersByTime(250)
    expect(sockets).toHaveLength(2)
    client.dispose()
  })

  it('retains the previous editable draft when a validated snapshot cannot replay its anchors', () => {
    const { client, sockets } = harness()
    session(sockets[0]!)
    full(sockets[0]!, 'a', 1, [run(BUNCH, 0, 1)])
    client.apply(insert(1, 'b'))
    sockets[0]!.lost()
    vi.advanceTimersByTime(250)
    const next = sockets[1]!
    session(next, true)
    full(next, 'r', 1, [run(DOCUMENT, 0, 1)])
    expect(client.state.reason).toBe('replay_failed')
    expect(client.state.local.text).toBe('ab')
    expect(next.sent.map(frame => frame.type)).toEqual(['hello'])
    client.dispose()
  })

  it('does not extend a stalled sync on heartbeat frames', () => {
    const { client, sockets } = harness()
    const first = sockets[0]!
    session(first)
    begin(first, { mode: 'full', baseSeq: 0, highWater: 0, headReceipt: null, nextExpectedSubmissionSeq: 1 })
    vi.advanceTimersByTime(29_000)
    first.message({ type: 'ping', nonce: 'ping' })
    expect(first.sent.at(-1)?.type).toBe('pong')
    vi.advanceTimersByTime(1250)
    expect(sockets).toHaveLength(2)
    client.dispose()
  })

  it('keeps the draft after an unconfirmed close and starts a fresh session only after 204', async () => {
    const request = vi.fn<typeof fetch>()
      .mockResolvedValueOnce(new Response(null, { status: 503 }))
      .mockResolvedValueOnce(new Response(null, { status: 204 }))
    const unloadTarget = { addEventListener: vi.fn(), removeEventListener: vi.fn() }
    const { client, sockets } = harness({ fetch: request, unloadTarget })
    session(sockets[0]!)
    full(sockets[0]!)
    client.apply(insert(0, 'draft'))
    expect(unloadTarget.addEventListener).toHaveBeenCalledWith('beforeunload', expect.any(Function))
    await expect(client.abandon('csrf')).rejects.toThrow('not confirmed')
    expect(client.exportDraft()).toEqual({ text: 'draft', unsynced: true })
    expect(client.apply(insert(5, '!'))).toBe(false)
    await expect(client.abandon('csrf')).resolves.toEqual({ text: 'draft', unsynced: true })
    expect(request.mock.calls[0]?.[0].toString()).toBe(
      `${ORIGIN}/api/v1/documents/${DOCUMENT}/editing-clients/${TAB}/close`,
    )
    expect(request.mock.calls[0]?.[1]?.headers).toMatchObject({ 'X-CSRFToken': 'csrf' })
    expect(unloadTarget.removeEventListener).toHaveBeenCalledWith('beforeunload', expect.any(Function))
    session(sockets[1]!)
    expect(sockets[1]!.sent[0]).toEqual({ type: 'hello', hasConfirmedState: false })
    full(sockets[1]!)
    expect(client.exportDraft()).toEqual({ text: '', unsynced: false })
    client.dispose()
  })
})

describe('ordered IME reconciliation', () => {
  it('consumes safe own echoes, then buffers a disruptive commit and all later echoes', () => {
    const { client, sockets } = harness()
    const socket = sockets[0]!
    session(socket)
    full(socket)
    client.beginComposition()
    client.apply(insert(0, 'あ'))
    const first = submitted(socket)
    socket.message({ type: 'committed', seq: 1, op: first.op, ownReceipt: { opId: first.opId, submissionSeq: first.submissionSeq } })
    expect(client.state.lastSeq).toBe(1)
    expect(client.state.head).toBeNull()
    expect(client.state.local.text).toBe('あ')

    client.apply(insert(1, 'い'))
    const second = submitted(socket)
    socket.message({ type: 'committed', seq: 2, op: { kind: 'insert', beforeId: null,
      newId: { bunchId: BUNCH, counter: 0 }, count: 1, contentB64: encodeText('!') } })
    socket.message({ type: 'committed', seq: 3, op: second.op, ownReceipt: { opId: second.opId, submissionSeq: second.submissionSeq } })
    expect(client.state.lastSeq).toBe(1)
    expect(client.state.head?.opId).toBe(second.opId)
    expect(client.state.local.text).toBe('あい')
    client.endComposition()
    expect(client.state.lastSeq).toBe(3)
    expect(client.state.head).toBeNull()
    expect(client.state.confirmed.text).toBe('!あい')
    expect(client.state.local.text).toBe('!あい')
    client.dispose()
  })

  it.each(['timeout', 'frame count', 'byte limit'])('keeps composing offline on %s and reconnects only after end', limit => {
    const { client, sockets } = harness()
    const socket = sockets[0]!
    session(socket)
    full(socket)
    client.beginComposition()
    client.apply(insert(0, 'draft'))
    const head = submitted(socket)
    const remote = (seq: number): ServerFrame => ({
      type: 'committed', seq, op: { kind: 'insert', beforeId: null,
        newId: { bunchId: BUNCH, counter: seq }, count: 1, contentB64: encodeText('!') },
    })
    if (limit === 'timeout') {
      socket.message(remote(1))
      vi.advanceTimersByTime(5_000)
    } else if (limit === 'frame count') {
      for (let seq = 1; seq <= 129; seq++) socket.message(remote(seq))
    } else {
      for (let seq = 1; seq <= 18; seq++) {
        socket.raw(encodeFrame(remote(seq), 'server') + ' '.repeat(125_000))
      }
    }
    expect(socket.readyState).toBe(3)
    expect(client.state.lastSeq).toBe(0)
    expect(client.apply(insert(5, '!'))).toBe(true)
    vi.advanceTimersByTime(5_000)
    expect(sockets).toHaveLength(1)
    expect(client.exportDraft()).toEqual({ text: 'draft!', unsynced: true })
    client.endComposition()
    const next = sockets[1]!
    session(next, true)
    expect(next.sent[0]).toMatchObject({ type: 'hello', lastSeq: 0, head: { opId: head.opId } })
    client.dispose()
  })

  it('retains the actual composing draft after an input exceeds the optimistic queue', () => {
    const { client, sockets } = harness()
    session(sockets[0]!)
    full(sockets[0]!)
    client.beginComposition()
    const rawDraft = '界'.repeat(20_001)
    expect(client.apply(insert(0, rawDraft))).toBe(false)
    client.preserveCompositionDraft(rawDraft)
    client.endComposition()
    expect(client.state.phase).toBe('blocked')
    expect(client.state.local.text).toBe('')
    expect(client.exportDraft()).toEqual({ text: rawDraft, unsynced: true })
    vi.advanceTimersByTime(10_000)
    expect(sockets).toHaveLength(1)
    client.dispose()
  })
})

it('measures mixed typing and backspace at 400 ms RTT without violating replay invariants', () => {
  const { client, sockets } = harness()
  const socket = sockets[0]!
  session(socket)
  full(socket)
  let seq = 0
  let sent = 0
  let peakPending = 0
  const send = socket.send.bind(socket)
  socket.send = raw => {
    send(raw)
    const frame = socket.sent.at(-1)
    if (frame?.type !== 'submit') return
    sent++
    setTimeout(() => {
      socket.message({ type: 'committed', seq: ++seq, op: frame.op,
        ownReceipt: { opId: frame.opId, submissionSeq: frame.submissionSeq } })
    }, 400)
  }
  let expected = ''
  for (let i = 0; i < 100; i++) {
    const deleting = i % 5 === 4
    const from = expected.length - Number(deleting)
    expect(client.apply([{ from, deleteCount: Number(deleting), insert: deleting ? '' : 'x' }])).toBe(true)
    expected = expected.slice(0, from) + (deleting ? '' : 'x')
    peakPending = Math.max(peakPending, client.state.pending.length)
    expect(client.state.local.text).toBe(expected)
    expect(client.state.local.idList.length).toBe(expected.length)
    expect(client.state.confirmed.idList.length).toBe(client.state.confirmed.text.length)
    const replayed = client.state.pending.reduce(applyDurableOperation, client.state.confirmed)
    expect(replayed.text).toBe(expected)
    expect(replayed.idList.save()).toEqual(client.state.local.idList.save())
    vi.advanceTimersByTime(80)
  }
  vi.advanceTimersByTime(60_000)
  expect(client.state.pending).toHaveLength(0)
  expect(client.state.local.text).toBe(expected)
  expect(client.state.confirmed.text).toBe(expected)
  expect(client.state.confirmed.knownIds).toBe(80)
  console.info({ rttMs: 400, transactions: 100, sent, peakPending, visible: expected.length, known: client.state.confirmed.knownIds })
  client.dispose()
})
