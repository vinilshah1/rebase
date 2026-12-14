import contract from '../../../shared/protocol_v2.json'

export const bounds = Object.freeze(contract.bounds)
export const protocolVersion = contract.version
export const snapshotFormat = contract.snapshotFormat

export class ProtocolError extends Error {}
export class PresenceProtocolError extends ProtocolError {}

export interface WireId {
  bunchId: string
  counter: number
}

export interface SavedRun {
  bunchId: string
  startCounter: number
  count: number
  isDeleted: boolean
}

export type Operation =
  | { kind: 'insert'; beforeId: WireId | null; newId: WireId; count: number; contentB64: string }
  | { kind: 'delete'; targetIds: WireId[] }

export interface Receipt {
  opId: string
  submissionSeq: number
}

export type Head = Receipt & { op: Operation }
export type HeadReceipt = Receipt & { seq: number }
export type SubmissionResult = Receipt & {
  status: string
  seq?: number
  expectedSubmissionSeq?: number
  retryAfterMs?: number
  errorCode?: string
}

interface Presence {
  confirmedSeq: number
  anchor: WireId | null
  head: WireId | null
}

type Heartbeat = { type: 'ping' | 'pong'; nonce: string }
export type ClientFrame =
  | { type: 'hello'; clientId?: string; resumeSecret?: string; lastSeq?: number;
      hasConfirmedState: boolean; head?: Head }
  | ({ type: 'submit' } & Head)
  | { type: 'sync_ready'; syncId: string; lastSeq: number }
  | { type: 'resync_request'; lastSeq: number; hasConfirmedState: boolean; head?: Head }
  | ({ type: 'presence' } & Presence)
  | Heartbeat

export type ServerFrame =
  | { type: 'session'; clientId: string | null; resumeSecret?: string; canEdit: boolean;
      connectionId: string }
  | { type: 'sync_begin'; syncId: string; mode: 'full' | 'delta'; baseSeq: number;
      highWater: number; nextExpectedSubmissionSeq: number | null;
      headReceipt: HeadReceipt | null; canEdit: boolean; formatVersion: number }
  | { type: 'snapshot_chunk'; syncId: string; chunkIndex: number; textB64?: string;
      idListRuns?: SavedRun[] }
  | { type: 'snapshot_end'; syncId: string; chunkCount: number; textUnits: number;
      runCount: number }
  | { type: 'committed'; seq: number; op: Operation; ownReceipt?: Receipt }
  | { type: 'sync_end'; syncId: string; highWater: number }
  | ({ type: 'submission_result' } & SubmissionResult)
  | ({ type: 'presence'; presenceId: string; displayName: string; color: string;
       expiresAt: number; revision: number } & Presence)
  | Heartbeat
  | { type: 'access_changed'; canEdit: boolean }
  | { type: 'access_changed'; revoked: true }
  | { type: 'error'; code: string }

type InternalIdentity = {
  version: number; requestId: string; connectionId: string; documentId: string; clientId: string
}
export type InternalFrame =
  | ({ type: 'rebase.submit'; replyChannel: string; userId: string;
       credentialHash: string; routeEpoch: number } & InternalIdentity & Head)
  | ({ type: 'rebase.result' } & InternalIdentity & SubmissionResult)

export type Direction = 'client' | 'server' | 'internal'
type Schema = Readonly<Record<string, string>>
type JsonObject = Record<string, unknown>
const records: Readonly<Record<string, Schema>> = contract.records
const frames: Record<Direction, Readonly<Record<string, Schema | string>>> = {
  client: contract.clientFrames,
  server: contract.serverFrames,
  internal: contract.internalFrames,
}
const integerBounds: Readonly<Record<string, readonly [number, number]>> = {
  natural: [0, bounds.safeInteger],
  positive: [1, bounds.safeInteger],
  operationCount: [1, bounds.operationUnits],
  documentCount: [0, bounds.documentUnits],
  snapshotFormat: [snapshotFormat, snapshotFormat],
  protocolVersion: [protocolVersion, protocolVersion],
}
const patterns: Readonly<Record<string, RegExp>> = {
  uuid: /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/,
  credential: /^[!-~]{1,1024}$/,
  nonce: /^[A-Za-z0-9_-]{1,128}$/,
  code: /^[a-z][a-z0-9_]{0,63}$/,
  color: /^(?:#[0-9a-fA-F]{6}|[a-z][a-z0-9_-]{0,31})$/,
  sha256: /^[0-9a-f]{64}$/,
  replyChannel: /^gw\.[0-9a-f]{32}$/,
}
const enums: Readonly<Record<string, ReadonlySet<string>>> = {
  insertKind: new Set(['insert']),
  deleteKind: new Set(['delete']),
  syncMode: new Set(['full', 'delta']),
  status: new Set(contract.statuses),
}
const base64 = /^[A-Za-z0-9+/]*={0,2}$/
const stringChunk = 8192

export function normalizeEditorText(text: string): string {
  return text.replace(/\r\n?/g, '\n')
}

export function encodeText(text: string): string {
  const chunks: string[] = []
  for (let from = 0; from < text.length; from += stringChunk) {
    const chunk: number[] = []
    for (let index = from; index < Math.min(from + stringChunk, text.length); index += 1) {
      const unit = text.charCodeAt(index)
      chunk.push(unit & 0xff, unit >>> 8)
    }
    chunks.push(String.fromCharCode(...chunk))
  }
  return btoa(chunks.join(''))
}

function wholeMatch(pattern: RegExp, value: string): boolean {
  return pattern.exec(value)?.[0] === value
}

export function decodeText(value: unknown, maxUnits: number): string {
  if (
    typeof value !== 'string' || value.length > 4 * Math.ceil(maxUnits * 2 / 3)
    || value.length % 4 !== 0 || !wholeMatch(base64, value)
  ) {
    throw new ProtocolError('Invalid base64 text')
  }
  let binary: string
  try {
    binary = atob(value)
  } catch {
    throw new ProtocolError('Invalid base64 text')
  }
  if (binary.length % 2 !== 0 || binary.length > maxUnits * 2 || btoa(binary) !== value) {
    throw new ProtocolError('Invalid UTF-16LE text')
  }
  const chunks: string[] = []
  for (let from = 0; from < binary.length; from += stringChunk * 2) {
    const chunk: number[] = []
    for (let index = from; index < Math.min(from + stringChunk * 2, binary.length); index += 2) {
      const unit = binary.charCodeAt(index) | (binary.charCodeAt(index + 1) << 8)
      if (unit === 13) throw new ProtocolError('Text must use LF line endings')
      chunk.push(unit)
    }
    chunks.push(String.fromCharCode(...chunk))
  }
  return chunks.join('')
}

function object(value: unknown): JsonObject {
  if (value === null || typeof value !== 'object' || Array.isArray(value)) {
    throw new ProtocolError('Expected an object')
  }
  return value as JsonObject
}

function array(value: unknown, limit: number): unknown[] {
  if (!Array.isArray(value) || value.length > limit) {
    throw new ProtocolError('Invalid or oversized array')
  }
  return value as unknown[]
}

function rangeEnd(start: number, count: number): number {
  if (count && count - 1 > bounds.safeInteger - start) {
    throw new ProtocolError('Element range exceeds safe integers')
  }
  return start + (count - 1)
}

export function decodeSavedRuns(value: unknown): SavedRun[] {
  const values = array(value, bounds.knownIds)
  const intervals: { bunch: string; start: number; end: number }[] = []
  let known = 0
  let visible = 0
  for (const item of values) {
    record(item, contract.records.savedRun)
    const run = item as SavedRun
    const end = rangeEnd(run.startCounter, run.count)
    known += run.count
    if (!run.isDeleted) visible += run.count
    if (known > bounds.knownIds || visible > bounds.documentUnits) {
      throw new ProtocolError('Saved runs exceed document limits')
    }
    if (run.count) intervals.push({ bunch: run.bunchId, start: run.startCounter, end })
  }
  intervals.sort((a, b) => a.bunch.localeCompare(b.bunch) || a.start - b.start)
  let previous: (typeof intervals)[number] | undefined
  for (const current of intervals) {
    if (previous?.bunch === current.bunch && current.start <= previous.end) {
      throw new ProtocolError('Duplicate saved element IDs')
    }
    previous = current
  }
  return values as SavedRun[]
}

export function decodeSnapshot(textB64: unknown, saved: unknown, formatVersion: unknown) {
  validate('snapshotFormat', formatVersion)
  const text = decodeText(textB64, bounds.documentUnits)
  const runs = decodeSavedRuns(saved)
  if (text.length !== runs.reduce((units, run) => units + (run.isDeleted ? 0 : run.count), 0)) {
    throw new ProtocolError('Snapshot text and visible runs disagree')
  }
  return { text, runs }
}

export function decodeOperation(value: unknown): Operation {
  const op = object(value)
  if (op.kind === 'insert') {
    record(op, contract.records.insert)
    const insert = op as Operation & { kind: 'insert' }
    rangeEnd(insert.newId.counter, insert.count)
    if (decodeText(insert.contentB64, bounds.operationUnits).length !== insert.count) {
      throw new ProtocolError('Insert text and count disagree')
    }
    return insert
  }
  if (op.kind === 'delete') {
    record(op, contract.records.delete)
    return op as Operation
  }
  throw new ProtocolError('Unknown operation kind')
}

function record(value: unknown, schema: Schema): void {
  const obj = object(value)
  for (const field of Object.keys(schema)) {
    if (!field.endsWith('?') && !Object.hasOwn(obj, field)) {
      throw new ProtocolError('Missing object field')
    }
  }
  for (const [field, item] of Object.entries(obj)) {
    const key = Object.hasOwn(schema, field) ? field : field + '?'
    if (!Object.hasOwn(schema, key) || field.endsWith('?')) {
      throw new ProtocolError('Unknown object field')
    }
    validate(schema[key]!, item)
  }
}

function validate(rule: string, value: unknown): void {
  if (rule.endsWith('|null')) {
    if (value !== null) validate(rule.slice(0, -5), value)
    return
  }
  const limits = integerBounds[rule]
  if (limits) {
    if (
      typeof value === 'number' && Number.isSafeInteger(value) && !Object.is(value, -0)
      && value >= limits[0] && value <= limits[1]
    ) return
  } else if (rule === 'boolean') {
    if (typeof value === 'boolean') return
  } else if (rule === 'true') {
    if (value === true) return
  } else if (patterns[rule]) {
    if (typeof value === 'string' && wholeMatch(patterns[rule], value)) return
  } else if (enums[rule]) {
    if (typeof value === 'string' && enums[rule].has(value)) return
  } else if (rule === 'displayName') {
    if (
      typeof value === 'string' && value.length > 0 && Array.from(value).length <= 200
      && !/[\p{Cc}\p{Cs}]/u.test(value)
    ) return
  } else if (rule === 'operation') {
    decodeOperation(value)
    return
  } else if (rule === 'savedRuns') {
    decodeSavedRuns(value)
    return
  } else if (rule === 'operationText' || rule === 'snapshotText') {
    decodeText(value, rule === 'operationText' ? bounds.operationUnits : bounds.documentUnits)
    return
  } else if (rule === 'targets') {
    const targets = array(value, bounds.operationUnits)
    if (targets.length > 0) {
      const keys = new Set<string>()
      for (const item of targets) {
        record(item, contract.records.element)
        const target = item as WireId
        const key = `${target.bunchId}:${target.counter}`
        if (keys.has(key)) throw new ProtocolError('Duplicate deletion targets')
        keys.add(key)
      }
      return
    }
  } else if (records[rule]) {
    record(value, records[rule])
    return
  }
  throw new ProtocolError('Invalid protocol field')
}

function checkFrame(value: unknown, direction: Direction): void {
  const { type, ...fields } = object(value)
  if (typeof type !== 'string' || !Object.hasOwn(frames[direction], type)) {
    throw new ProtocolError('Unknown frame type')
  }
  const shape = frames[direction][type]!
  record(fields, typeof shape === 'string' ? records[shape]! : shape)
  if (
    (type === 'hello' && (
      Object.hasOwn(fields, 'clientId') !== Object.hasOwn(fields, 'resumeSecret')
      || (Object.hasOwn(fields, 'head') && !Object.hasOwn(fields, 'clientId'))
      || (fields.hasConfirmedState === true && !Object.hasOwn(fields, 'lastSeq'))
    ))
    || (type === 'session' && fields.clientId === null && (
      fields.canEdit === true || Object.hasOwn(fields, 'resumeSecret')
    ))
    || (type === 'sync_begin' && (fields.baseSeq as number) > (fields.highWater as number))
    || (type === 'snapshot_chunk' && !('textB64' in fields || 'idListRuns' in fields))
    || (type === 'snapshot_end' && (fields.runCount as number) > bounds.knownIds)
    || (type === 'access_changed' && ('canEdit' in fields) === ('revoked' in fields))
  ) throw new ProtocolError('Inconsistent frame fields')

  if (type === 'sync_begin') {
    const receipt = fields.headReceipt as HeadReceipt | null
    const nextSeq = fields.nextExpectedSubmissionSeq as number | null
    if (
      (fields.canEdit === true && nextSeq === null)
      || (receipt !== null && (
        receipt.seq > (fields.highWater as number)
        || nextSeq === null || receipt.submissionSeq >= nextSeq
      ))
    ) throw new ProtocolError('Inconsistent baseline receipt')
  }
  if (type === 'submission_result' || type === 'rebase.result') {
    const { status } = fields
    if (
      (status === 'committed' || status === 'duplicate') !== ('seq' in fields)
      || (status === 'submission_gap') !== ('expectedSubmissionSeq' in fields)
    ) throw new ProtocolError('Inconsistent result fields')
  }
}

// JSON.parse checks syntax. Examine its source tokens as well to reject duplicate keys
// and decimal/exponent spellings before a rounded JavaScript number can be trusted.
function checkJsonTokens(raw: string): void {
  const tokens = /"(?:[^"\\]|\\.)*"|-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?|[{}\[\]:,]|true|false|null/g
  const frames: (Set<string> | null)[] = []
  for (const match of raw.matchAll(tokens)) {
    const token = match[0]
    if (token === '{' || token === '[') {
      frames.push(token === '{' ? new Set() : null)
      if (frames.length > bounds.jsonDepth + 1) throw new ProtocolError('Excessive JSON nesting')
    } else if (token === '}' || token === ']') {
      frames.pop()
    } else if (token !== ',' && token !== ':') {
      if (frames.length > bounds.jsonDepth) throw new ProtocolError('Excessive JSON nesting')
      if (token.startsWith('"')) {
        const keys = frames.at(-1)
        let after = match.index + token.length
        while (raw[after] !== undefined && /[ \t\r\n]/.test(raw[after]!)) after += 1
        if (keys && raw[after] === ':') {
          const key = JSON.parse(token) as string
          if (keys.has(key)) throw new ProtocolError('Duplicate JSON object key')
          keys.add(key)
        }
      } else if (/^-?\d/.test(token) && (
        token === '-0' || !/^-?\d+$/.test(token) || token.length > 17
      )) {
        throw new ProtocolError('Expected a JSON integer')
      }
    }
  }
}

export function decodeFrame(raw: string, direction: 'client'): ClientFrame
export function decodeFrame(raw: string, direction: 'server'): ServerFrame
export function decodeFrame(raw: string, direction: 'internal'): InternalFrame
export function decodeFrame(raw: string, direction: Direction): ClientFrame | ServerFrame | InternalFrame
export function decodeFrame(raw: string, direction: Direction): ClientFrame | ServerFrame | InternalFrame {
  if (raw.length > bounds.frameBytes || new TextEncoder().encode(raw).length > bounds.frameBytes) {
    throw new ProtocolError('Frame exceeds byte limit')
  }
  let value: unknown
  try {
    value = JSON.parse(raw)
  } catch {
    throw new ProtocolError('Invalid JSON frame')
  }
  checkJsonTokens(raw)
  try {
    checkFrame(value, direction)
  } catch (error) {
    if (direction === 'server' && error instanceof ProtocolError && typeof value === 'object'
        && value !== null && 'type' in value && value.type === 'presence') {
      throw new PresenceProtocolError(error.message)
    }
    throw error
  }
  return value as ClientFrame | ServerFrame | InternalFrame
}

export function encodeFrame(value: ClientFrame, direction: 'client'): string
export function encodeFrame(value: ServerFrame, direction: 'server'): string
export function encodeFrame(value: InternalFrame, direction: 'internal'): string
export function encodeFrame(value: ClientFrame | ServerFrame | InternalFrame, direction: Direction): string
export function encodeFrame(value: unknown, direction: Direction): string {
  checkFrame(value, direction)
  const raw = JSON.stringify(value).replace(/[\u007f-\uffff]/g, (character) => (
    '\\u' + character.charCodeAt(0).toString(16).padStart(4, '0')
  ))
  if (raw.length > bounds.frameBytes) throw new ProtocolError('Frame exceeds byte limit')
  return raw
}
