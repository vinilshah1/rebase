import { readFileSync } from 'node:fs'
import { test, expect } from 'vitest'
import { shardFor } from './shards'

interface Vector {
  documentId: string
  shardId: number
}

test('matches the shared RFC UUID byte-order vectors for every shard', async () => {
  const fixture = new URL('../../../shared/fixtures/shard_vectors.json', import.meta.url)
  const { vectors } = JSON.parse(readFileSync(fixture, 'utf8')) as { vectors: Vector[] }
  expect(new Set(vectors.map(({ shardId }) => shardId)).size).toBe(64)
  for (const { documentId, shardId } of vectors) {
    expect(await shardFor(documentId), documentId).toBe(shardId)
  }
})

test('requires a canonical UUID', async () => {
  await expect(shardFor('00112233-4455-6677-8899-AABBCCDDEEFF')).rejects.toThrow()
})
