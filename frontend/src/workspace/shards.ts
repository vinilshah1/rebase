/** The document UUID uses RFC network byte order on both sides of the wire. */
export async function shardFor(documentId: string): Promise<number> {
  if (!/^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$/.test(documentId)) {
    throw new Error('Expected a canonical document UUID')
  }

  const hex = documentId.replaceAll('-', '')
  const bytes = new Uint8Array(16)
  for (let index = 0; index < bytes.length; index += 1) {
    bytes[index] = Number.parseInt(hex.slice(index * 2, index * 2 + 2), 16)
  }

  const digest = await crypto.subtle.digest('SHA-256', bytes)
  return Number(new DataView(digest).getBigUint64(0, false) % 64n)
}
