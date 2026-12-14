import { describe, expect, it } from 'vitest'
import { encodeMarkdownDownload, hasUnpairedSurrogate } from './markdownExport'

describe('Markdown export', () => {
  it('keeps ordinary Markdown, emoji and final whitespace in UTF-8', () => {
    const text = '# Notes\n\n*Emoji 🌿*\n \n'
    const file = encodeMarkdownDownload(text)
    expect(file.charset).toBe('utf-8')
    expect(new TextDecoder().decode(file.bytes)).toBe(text)
  })

  it('keeps isolated UTF-16 units verbatim with a little-endian BOM', () => {
    expect(hasUnpairedSurrogate('🌿')).toBe(false)
    expect(hasUnpairedSurrogate('\ud800\n\udfff')).toBe(true)
    const file = encodeMarkdownDownload('A\ud800\n\udfff\0')
    expect(file.charset).toBe('utf-16le')
    expect([...file.bytes]).toEqual([255, 254, 65, 0, 0, 216, 10, 0, 255, 223, 0, 0])
  })
})
