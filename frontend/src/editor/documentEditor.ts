import { defaultKeymap } from '@codemirror/commands'
import { markdown, markdownLanguage } from '@codemirror/lang-markdown'
import { Annotation, Compartment, EditorState, Prec, StateEffect, StateField, Transaction } from '@codemirror/state'
import { Decoration, EditorView, WidgetType, drawSelection, keymap } from '@codemirror/view'
import { readCsrfToken } from '../workspace/api'
import { DurableSyncClient } from './durableSyncClient'
import { captureSelection, restoreSelection } from './anchoredSelection'
import { LocalHistory, recordInverse } from './localHistory'
import type { DurableDocument, DurableState } from './durableState'
import { indentListItem, linkAtSelection, liveMarkdown } from './liveMarkdown'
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
    const name = document.createElement('span')
    name.className = 'rb-peer-name'
    name.dataset.name = this.peer.displayName
    caret.append(name)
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

function assignSlots(peers: readonly PeerPresence[], previous: ReadonlyMap<string, PresentedPeer>): PresentedPeer[] {
  const used = new Set<Slot>()
  const assigned = new Map<string, Slot>()
  for (const peer of peers) {
    const slot = previous.get(peer.presenceId)?.slot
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
  onState: (state: DurableState, installed: boolean, detached: boolean) => void
  onPresence: (peers: readonly PresentedPeer[]) => void
  onLink: (url: string | null) => void
  onEditRejected: (message?: string) => void
}

export interface DocumentEditor {
  focus: () => void
  dispose: () => void
  exportDraft: () => { text: string; unsynced: boolean }
  retry: () => void
  abandon: () => Promise<void>
  setMode: (mode: WritingMode) => void
}

export function mountDocumentEditor(options: EditorOptions): DocumentEditor {
  const access = new Compartment()
  const appearance = new Compartment()
  const history = new LocalHistory()
  let rendered: DurableDocument
  let identity: string
  let composing = false
  let compositionEnd: ReturnType<typeof setTimeout> | undefined
  let disposed = false
  let renderQueued = false
  let editable = false
  let didFocus = false
  let peers: readonly PresentedPeer[] = []
  let paintedPeers = peers
  const editExtensions = (canEdit: boolean) => [EditorState.readOnly.of(!canEdit), EditorView.editable.of(canEdit)]

  function queueRender() {
    if (disposed || renderQueued) return
    renderQueued = true
    queueMicrotask(() => {
      renderQueued = false
      if (disposed || composing) return
      const local = client.state.local
      const effects: StateEffect<unknown>[] = []
      if (editable !== client.editable) {
        editable = client.editable
        effects.push(access.reconfigure(editExtensions(editable)))
      }
      if (paintedPeers !== peers) {
        paintedPeers = peers
        effects.push(presentPeers.of(peers))
      }
      const draft = client.hasDetachedDraft
      const changed = !draft && rendered !== local
      const selection = changed ? restoreSelection(local.idList, captureSelection(rendered.idList, view.state.selection)) : undefined
      const changes = changed ? markdownChange(view.state.doc.toString(), local.text) : undefined
      if (changes) history.breakTyping()
      if (changed) rendered = local
      if (changes || effects.length || (selection && !selection.eq(view.state.selection))) {
        view.dispatch({ changes, selection, effects, annotations: [remoteUpdate.of(true), Transaction.addToHistory.of(false)] })
      }
      if (changed && (view.state.doc.length !== local.idList.length || view.state.doc.toString() !== local.text)) {
        client.preserveCompositionDraft(view.state.doc.toString())
        return
      }
      if (!didFocus && client.hasInstalledBaseline) {
        didFocus = true
        const { anchor, head } = view.state.selection.main
        client.setSelection(anchor, head)
        if (editable && !options.parent.closest('[inert]') && !document.querySelector('dialog[open], :popover-open')) {
          view.focus()
        }
      }
    })
  }

  const client = new DurableSyncClient({
    documentId: options.documentId,
    origin: location.origin,
    onState: state => {
      if (disposed) return
      if (state.bunchId !== identity) {
        identity = state.bunchId
        history.clear()
      }
      if (client.hasInstalledBaseline && state.phase !== 'recovering' && state.generation !== historyGeneration) {
        history.reconcile(state.local)
        historyGeneration = state.generation
      }
      options.onState(state, client.hasInstalledBaseline, client.hasDetachedDraft)
      queueRender()
    },
    onPresence: rows => {
      if (disposed) return
      const next = assignSlots(rows, new Map(peers.map(peer => [peer.presenceId, peer])))
      if (next.length === peers.length && next.every((peer, index) => {
        const before = peers[index]
        return before && peer.presenceId === before.presenceId && peer.displayName === before.displayName
          && peer.slot === before.slot && peer.anchor === before.anchor && peer.head === before.head
      })) return
      peers = next
      options.onPresence(peers)
      queueRender()
    },
  })

  rendered = client.state.local
  identity = client.state.bunchId
  let historyGeneration = client.state.generation

  function runHistory(direction: 'undo' | 'redo'): boolean {
    if (composing || !client.editable || rendered !== client.state.local) return true
    const result = history.move(direction, captureSelection(rendered.idList, view.state.selection),
      (build, observe) => client.compensate(build, observe))
    if (result === 'blocked') options.onEditRejected('That history action could not be applied. Your draft and history are still available.')
    else if (result) {
      const local = client.state.local
      const changes = markdownChange(view.state.doc.toString(), local.text)
      const selection = restoreSelection(local.idList, result)
      rendered = local
      view.dispatch({ changes, selection, scrollIntoView: true,
        annotations: [remoteUpdate.of(true), Transaction.addToHistory.of(false)] })
    }
    return true
  }

  function startComposition() {
    clearTimeout(compositionEnd)
    composing = true
    history.breakTyping()
    client.beginComposition()
  }

  function endComposition() {
    clearTimeout(compositionEnd)
    // CodeMirror may still dispatch the final DOM mutation after compositionend.
    compositionEnd = setTimeout(() => {
      if (disposed) return
      composing = false
      client.endComposition()
      queueRender()
    }, 0)
  }

  const view = new EditorView({
    parent: options.parent,
    state: EditorState.create({ extensions: [
      markdown({ base: markdownLanguage, extensions: {
        parseBlock: [{ name: 'DashRule', endLeaf: (_, line) => /^-{3,}[ \t]*$/.test(line.text.slice(line.pos)) }],
      } }),
      appearance.of(liveMarkdown),
      access.of(editExtensions(false)),
      peerDecorations,
      EditorView.lineWrapping,
      EditorView.contentAttributes.of({ 'aria-label': 'Markdown editor', spellcheck: 'true', tabindex: '0' }),
      EditorState.allowMultipleSelections.of(true),
      drawSelection({ cursorBlinkRate: 0 }),
      Prec.highest(keymap.of([
        { key: 'Mod-z', run: () => runHistory('undo'), shift: () => runHistory('redo') },
        { key: 'Mod-y', run: () => runHistory('redo') },
      ])),
      keymap.of(defaultKeymap),
      keymap.of([
        { key: 'Tab', run: view => indentListItem(view, false), shift: view => indentListItem(view, true) },
      ]),
      Prec.highest(EditorView.domEventHandlers({
        compositionstart: startComposition,
        compositionend: endComposition,
        blur: () => { if (composing) endComposition() },
        beforeinput: event => {
          if (event.inputType === 'historyUndo' || event.inputType === 'historyRedo') {
            return runHistory(event.inputType === 'historyUndo' ? 'undo' : 'redo')
          }
          return false
        },
      })),
      EditorView.updateListener.of(update => {
        if (update.selectionSet && !update.docChanged
            && update.transactions.some(tr => !tr.annotation(remoteUpdate))) history.breakTyping()
        if (update.selectionSet || update.docChanged) {
          const { anchor, head } = update.state.selection.main
          if (!client.hasDetachedDraft) client.setSelection(anchor, head)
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
          const expected = transaction.newDoc.toString()
          const effects: Parameters<typeof recordInverse>[0] = []
          const before = client.state.local
          const accepted = before.text === transaction.startState.doc.toString()
            && client.apply(changes, (document, op) => recordInverse(effects, document, op), expected)
          if (!accepted) {
            if (composing || transaction.isUserEvent('input.type.compose')) {
              client.preserveCompositionDraft(expected)
              currentView.update([transaction])
            }
            options.onEditRejected()
            queueRender()
            return
          }
          const selection = captureSelection(before.idList, transaction.startState.selection)
          const change = changes.length === 1 ? changes[0] : undefined
          const caret = transaction.startState.selection
          const typing = !composing && transaction.isUserEvent('input.type') && change?.deleteCount === 0
            && caret.ranges.length === 1 && caret.main.empty && caret.main.head === change.from
            && /^[\p{L}\p{N}\p{M}_]+$/u.test(change.insert)
            ? { from: change.from, end: change.from + change.insert.length, at: performance.now() } : undefined
          history.record(effects, selection, typing)
          rendered = client.state.local
        }
        currentView.update([transaction])
      }
    },
  })
  // Compensate for the notice area and keep the insertion point above the keyboard.
  let top = view.scrollDOM.getBoundingClientRect().top
  const resize = new ResizeObserver(() => {
    const box = view.scrollDOM.getBoundingClientRect()
    if (box.top !== top && view.scrollDOM.scrollTop > 0) view.scrollDOM.scrollTop += box.top - top
    top = box.top
    if (view.hasFocus && !composing && view.state.selection.main.empty) {
      const cursor = view.coordsAtPos(view.state.selection.main.head)
      if (cursor && cursor.bottom > box.bottom) view.scrollDOM.scrollTop += cursor.bottom - box.bottom + 12
    }
  })
  resize.observe(view.scrollDOM)
  client.start()

  return {
    focus: () => view.focus(),
    dispose() { disposed = true; resize.disconnect(); clearTimeout(compositionEnd); client.dispose(); view.destroy() },
    exportDraft: () => client.exportDraft(),
    retry: () => client.retryNow(),
    abandon: async () => { await client.abandon(await readCsrfToken()) },
    setMode(mode) {
      const box = view.scrollDOM.getBoundingClientRect()
      const head = view.state.selection.main.head
      const caret = view.coordsAtPos(head)
      const position = caret && caret.top >= box.top && caret.bottom <= box.bottom
        ? head : view.posAtCoords({ x: box.left + 4, y: box.top + 8 }) ?? view.viewport.from
      const before = view.coordsAtPos(position)?.top
      const effects: StateEffect<unknown>[] = [appearance.reconfigure(mode === 'live' ? liveMarkdown : [])]
      if (before !== undefined) {
        effects.push(EditorView.scrollIntoView(position, { y: 'start', yMargin: before - box.top }))
      }
      view.dispatch({ effects })
    },
  }
}
