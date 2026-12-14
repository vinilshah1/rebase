import { defaultKeymap } from '@codemirror/commands'
import { markdown } from '@codemirror/lang-markdown'
import { Annotation, Compartment, EditorState, StateEffect, StateField, Transaction } from '@codemirror/state'
import { Decoration, EditorView, WidgetType, keymap } from '@codemirror/view'
import { readCsrfToken } from '../workspace/api'
import { DurableSyncClient } from './durableSyncClient'
import type { DurableState } from './durableState'
import { linkAtSelection, liveMarkdown } from './liveMarkdown'
import type { PeerPresence } from './peerPresence'
import type { LocalChange } from './reconcile'

const remoteUpdate = Annotation.define<boolean>()
const palette = ['lake', 'mulberry', 'pine', 'ochre'] as const
type Slot = typeof palette[number]
export type WritingMode = 'live' | 'source'

interface PresentedPeer extends PeerPresence { slot: Slot }
const presentPeers = StateEffect.define<readonly PresentedPeer[]>()

class PeerCaret extends WidgetType {
  readonly peer: PresentedPeer

  constructor(peer: PresentedPeer) { super(); this.peer = peer }

  eq(other: PeerCaret): boolean {
    return this.peer.presenceId === other.peer.presenceId && this.peer.displayName === other.peer.displayName
      && this.peer.slot === other.peer.slot
  }

  toDOM(): HTMLElement {
    const caret = document.createElement('span')
    caret.className = `rb-peer-caret rb-peer-${this.peer.slot}`
    caret.title = this.peer.displayName
    caret.setAttribute('aria-hidden', 'true')
    return caret
  }
}

const peerDecorations = StateField.define({
  create: () => Decoration.none,
  update(previous, transaction) {
    const effect = transaction.effects.find(value => value.is(presentPeers))
    if (!effect?.is(presentPeers)) return previous.map(transaction.changes)
    const documentLength = transaction.newDoc.length
    return Decoration.set(effect.value.flatMap(peer => {
      const anchor = Math.min(peer.anchor, documentLength)
      const head = Math.min(peer.head, documentLength)
      const caret = Decoration.widget({ widget: new PeerCaret(peer), side: 1 }).range(head)
      if (anchor === head) return [caret]
      const selection = Decoration.mark({ class: `rb-peer-selection rb-peer-${peer.slot}` })
        .range(Math.min(anchor, head), Math.max(anchor, head))
      return [selection, caret]
    }), true)
  },
  provide: field => EditorView.decorations.from(field),
})

function assignSlots(peers: readonly PeerPresence[], previous: ReadonlyMap<string, Slot>): PresentedPeer[] {
  const used = new Set<Slot>()
  const assigned = new Map<string, Slot>()
  for (const peer of peers) {
    const slot = previous.get(peer.presenceId)
    if (slot && !used.has(slot)) {
      assigned.set(peer.presenceId, slot)
      used.add(slot)
    }
  }
  return peers.map(peer => {
    const preferred = palette.find(slot => slot === peer.color) ?? 'lake'
    const slot = assigned.get(peer.presenceId)
      ?? (used.has(preferred) ? palette.find(value => !used.has(value)) ?? preferred : preferred)
    used.add(slot)
    return { ...peer, slot }
  })
}

export function markdownChange(previous: string, next: string) {
  if (previous === next) return undefined
  let from = 0
  const shorter = Math.min(previous.length, next.length)
  while (from < shorter && previous.charCodeAt(from) === next.charCodeAt(from)) from += 1
  let beforeEnd = previous.length
  let afterEnd = next.length
  while (beforeEnd > from && afterEnd > from
      && previous.charCodeAt(beforeEnd - 1) === next.charCodeAt(afterEnd - 1)) {
    beforeEnd -= 1
    afterEnd -= 1
  }
  return { from, to: beforeEnd, insert: next.slice(from, afterEnd) }
}

interface EditorOptions {
  parent: HTMLElement
  documentId: string
  onState: (state: DurableState, installed: boolean) => void
  onPresence: (peers: readonly PresentedPeer[]) => void
  onLink: (url: string | null) => void
  onEditRejected: () => void
}

export interface DocumentEditor {
  dispose: () => void
  exportDraft: () => { text: string; unsynced: boolean }
  retry: () => void
  abandon: () => Promise<void>
  setMode: (mode: WritingMode) => void
}

export function mountDocumentEditor(options: EditorOptions): DocumentEditor {
  const access = new Compartment()
  const appearance = new Compartment()
  let disposed = false
  let renderQueued = false
  let editable = false
  let didFocus = false
  let peers: readonly PresentedPeer[] = []
  let paintedPeers = peers
  let colors = new Map<string, Slot>()
  const editExtensions = (canEdit: boolean) => [EditorState.readOnly.of(!canEdit), EditorView.editable.of(canEdit)]

  function queueRender() {
    if (disposed || renderQueued) return
    renderQueued = true
    queueMicrotask(() => {
      renderQueued = false
      if (disposed || view.composing) return
      const change = markdownChange(view.state.doc.toString(), client.state.local.text)
      const effects: StateEffect<unknown>[] = []
      if (editable !== client.editable) {
        editable = client.editable
        effects.push(access.reconfigure(editExtensions(editable)))
      }
      if (paintedPeers !== peers) {
        paintedPeers = peers
        effects.push(presentPeers.of(peers))
      }
      if (change || effects.length) {
        view.dispatch({ changes: change, effects, annotations: [remoteUpdate.of(true), Transaction.addToHistory.of(false)] })
      }
      if (!didFocus && client.hasInstalledBaseline) {
        didFocus = true
        const { anchor, head } = view.state.selection.main
        client.setSelection(anchor, head)
        if (editable && !view.state.doc.length && !document.querySelector('dialog[open]')) view.focus()
      }
    })
  }

  const client = new DurableSyncClient({
    documentId: options.documentId,
    origin: location.origin,
    onState: state => {
      if (disposed) return
      options.onState(state, client.hasInstalledBaseline)
      queueRender()
    },
    onPresence: rows => {
      if (disposed) return
      peers = assignSlots(rows, colors)
      colors = new Map(peers.map(peer => [peer.presenceId, peer.slot]))
      options.onPresence(peers)
      queueRender()
    },
  })

  const view = new EditorView({
    parent: options.parent,
    state: EditorState.create({ extensions: [
      markdown(),
      appearance.of(liveMarkdown),
      access.of(editExtensions(false)),
      peerDecorations,
      EditorView.lineWrapping,
      EditorView.contentAttributes.of({ 'aria-label': 'Markdown editor', spellcheck: 'true', tabindex: '0' }),
      keymap.of(defaultKeymap),
      EditorView.domEventHandlers({ compositionend: () => { setTimeout(queueRender, 0) } }),
      EditorView.updateListener.of(update => {
        if (update.selectionSet || update.docChanged) {
          const { anchor, head } = update.state.selection.main
          client.setSelection(anchor, head)
          options.onLink(linkAtSelection(update.state))
        }
      }),
    ] }),
    dispatchTransactions(transactions, currentView) {
      for (const transaction of transactions) {
        if (transaction.docChanged && !transaction.annotation(remoteUpdate)) {
          const changes: LocalChange[] = []
          transaction.changes.iterChanges((from, to, destination, _, inserted) => {
            changes.push({ from: destination, deleteCount: to - from, insert: inserted.toString() })
          })
          if (client.state.local.text !== transaction.startState.doc.toString() || !client.apply(changes)) {
            options.onEditRejected()
            queueRender()
            return
          }
        }
        currentView.update([transaction])
      }
    },
  })
  client.start()

  return {
    dispose() { disposed = true; client.dispose(); view.destroy() },
    exportDraft: () => client.exportDraft(),
    retry: () => client.retryNow(),
    abandon: async () => { await client.abandon(await readCsrfToken()) },
    setMode(mode) {
      const position = view.state.selection.main.head
      const before = view.coordsAtPos(position)?.top
      view.dispatch({ effects: appearance.reconfigure(mode === 'live' ? liveMarkdown : []) })
      if (before !== undefined) view.requestMeasure({
        read: editor => editor.coordsAtPos(position)?.top,
        write: (after, editor) => { if (after !== undefined) editor.scrollDOM.scrollTop += after - before },
      })
    },
  }
}
