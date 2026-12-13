import { readFileSync } from 'node:fs'
import { IdList } from 'articulated'
import { expect, test } from 'vitest'
import { applyOp, type ClientOp } from '../editor/reconcile'
import {
  bounds, decodeFrame, decodeOperation, decodeSavedRuns, decodeSnapshot, decodeText, encodeFrame,
  encodeText, normalizeEditorText, ProtocolError, type Direction,
} from './v2'

interface Fixtures {
  frames: { name: string; direction: Direction; valid: boolean; value?: unknown; raw?: string }[]
  snapshots: {
    name: string; valid: boolean; textB64: string; runs: unknown; formatVersion?: number
  }[]
  traces: {
    seed: number; operations: unknown[]; visible: number[];
    known: { counter: number; isDeleted: boolean }[]
  }[]
}
const fixture = new URL('../../../shared/fixtures/protocol_v2_vectors.json', import.meta.url)
const data = JSON.parse(readFileSync(fixture, 'utf8')) as Fixtures

test.each(data.frames)('wire vector: $name', ({ direction, value, raw, valid }) => {
  const input = raw ?? JSON.stringify(value)
  if (valid) {
    const frame = decodeFrame(input, direction)
    expect(frame).toEqual(value)
    expect(decodeFrame(encodeFrame(frame, direction), direction)).toEqual(frame)
  } else {
    expect(() => decodeFrame(input, direction)).toThrow(ProtocolError)
  }
})

test.each(data.snapshots)('snapshot vector: $name', ({ textB64, runs, formatVersion, valid }) => {
  const parse = () => decodeSnapshot(textB64, runs, formatVersion ?? 1)
  if (valid) {
    const snapshot = parse()
    expect(snapshot.runs).toEqual(runs)
    expect(encodeText(snapshot.text)).toBe(textB64)
  } else {
    expect(parse).toThrow(ProtocolError)
  }
})

test.each(data.traces)('seeded replay: $seed', ({ operations, visible, known }) => {
  let current = { idList: IdList.new(), text: '' }
  for (const [index, input] of operations.entries()) {
    const op = decodeOperation(input)
    const identity = { opId: String(index), clientId: 'fixture' }
    const adapted: ClientOp = op.kind === 'insert'
      ? { ...identity, type: 'insert', beforeId: op.beforeId, newId: op.newId,
          count: op.count, content: decodeText(op.contentB64, bounds.operationUnits) }
      : { ...identity, type: 'delete', targetIds: op.targetIds }
    current = applyOp(current.idList, current.text, adapted)
    expect(current.idList.length).toBe(current.text.length)
  }
  const expanded = decodeSavedRuns(current.idList.save()).flatMap((run) => (
    Array.from({ length: run.count }, (_, index) => ({
      counter: run.startCounter + index, isDeleted: run.isDeleted,
    }))
  ))
  expect(expanded).toEqual(known)
  expect(current.text).toBe(String.fromCharCode(...visible))
})

test('enforces byte limits and normalizes LF without losing UTF-16 units', () => {
  const ping = '{"type":"ping","nonce":"ready"}'.padEnd(bounds.frameBytes)
  expect(decodeFrame(ping, 'client')).toEqual({ type: 'ping', nonce: 'ready' })
  expect(() => decodeFrame(ping + ' ', 'client')).toThrow('byte limit')
  const normalized = normalizeEditorText('x\r\ny\rz😀\ud800\0\n')
  expect(normalized).toBe('x\ny\nz😀\ud800\0\n')
  expect(decodeText(encodeText(normalized), 10)).toBe(normalized)
  expect(decodeText(encodeText('\u0dff\u0100'), 2)).toBe('\u0dff\u0100')
})

test('enforces the operation limit on inserts and deletes', () => {
  const newId = { bunchId: '00112233-4455-6677-8899-aabbccddeeff', counter: 0 }
  const insert = { kind: 'insert', beforeId: null, newId, count: bounds.operationUnits,
    contentB64: encodeText('x'.repeat(bounds.operationUnits)) }
  expect(decodeOperation(insert)).toEqual(insert)
  expect(() => decodeOperation({ ...insert, count: bounds.operationUnits + 1 })).toThrow()
  const targetIds = Array.from({ length: bounds.operationUnits + 1 }, (_, counter) => ({
    bunchId: newId.bunchId, counter,
  }))
  expect(decodeOperation({ kind: 'delete', targetIds: targetIds.slice(0, -1) }).kind).toBe('delete')
  expect(() => decodeOperation({ kind: 'delete', targetIds })).toThrow()
})
