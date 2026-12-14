import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import {
  decodeFrame, encodeFrame, encodeText, snapshotFormat, type ClientFrame, type HeadReceipt,
  type SavedRun, type ServerFrame,
} from '../protocol/v2'
import { DurableSyncClient, type DurableSyncOptions } from './durableSyncClient'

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
    this.onmessage?.call(this as unknown as WebSocket, new MessageEvent('message', {
      data: encodeFrame(frame, 'server'),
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
