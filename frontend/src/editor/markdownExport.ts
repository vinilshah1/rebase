export function hasUnpairedSurrogate(text: string): boolean {
  for (const character of text) {
    const unit = character.charCodeAt(0)
    if (character.length === 1 && unit >= 0xd800 && unit <= 0xdfff) return true
  }
  return false
}

export function encodeMarkdownDownload(text: string): { bytes: Uint8Array<ArrayBuffer>; charset: string } {
  if (!hasUnpairedSurrogate(text)) return { bytes: new TextEncoder().encode(text), charset: 'utf-8' }
  const buffer = new ArrayBuffer((text.length + 1) * 2)
  const units = new DataView(buffer)
  units.setUint16(0, 0xfeff, true)
  for (let index = 0; index < text.length; index++) {
    units.setUint16((index + 1) * 2, text.charCodeAt(index), true)
  }
  return { bytes: new Uint8Array(buffer), charset: 'utf-16le' }
}

export function downloadMarkdown(filename: string, text: string): string {
  const { bytes, charset } = encodeMarkdownDownload(text)
  const name = filename.replace(/[<>:"/\\|?*]/g, '_').trim() || 'document'
  const blob = new Blob([bytes], { type: `text/markdown;charset=${charset}` })
  const url = URL.createObjectURL(blob)
  const link = document.createElement('a')
  link.href = url
  link.download = /\.md$/i.test(name) ? name : `${name}.md`
  document.body.append(link)
  try {
    link.click()
  } finally {
    link.remove()
    setTimeout(() => URL.revokeObjectURL(url), 1000)
  }
  return charset
}
