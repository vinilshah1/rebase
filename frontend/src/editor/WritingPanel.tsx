import { useEffect, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { errorMessage, type DocumentDetail } from '../workspace/api'
import { Icon } from '../workspace/Brand'
import { Modal } from '../workspace/Modal'
import { ShareDialog } from '../workspace/ShareDialog'
import { mountDocumentEditor, type DocumentEditor, type WritingMode } from './documentEditor'
import type { DurableState } from './durableState'
import { downloadMarkdown, hasUnpairedSurrogate } from './markdownExport'

type SessionInfo = Pick<DurableState, 'phase' | 'reason' | 'canEdit'> & { installed: boolean; pending: number; detached: boolean }
interface Person { presenceId: string; displayName: string; slot: string }
const opening: SessionInfo = { phase: 'recovering', reason: null, canEdit: false, installed: false, pending: 0, detached: false }

function syncText(info: SessionInfo): string {
  if (info.reason === 'access_revoked' || info.reason === 'permission_denied') return 'Access removed'
  if (info.phase === 'blocked') return 'Editing paused'
  if (info.phase === 'read_only') return 'View only'
  if (info.reason === 'temporarily_unavailable') return 'Document temporarily unavailable'
  if (info.phase === 'recovering') return info.installed ? 'Reconnecting' : 'Opening document…'
  return info.pending ? 'Saving changes' : 'Synced'
}

function initials(name: string): string {
  const words = name.trim().split(/\s+/, 2)
  return words.map(word => Array.from(word)[0]).join('').toLocaleUpperCase()
}

function People({ peers }: { peers: readonly Person[] }) {
  const [open, setOpen] = useState(false)
  if (!peers.length) return null
  return <div className="rb-people" onKeyDown={event => {
    if (event.key === 'Escape' && open) { event.stopPropagation(); setOpen(false) }
  }}>
    <button type="button" className="rb-people-button" onClick={() => setOpen(!open)} aria-expanded={open}
      aria-label={`${peers.length} ${peers.length === 1 ? 'person' : 'people'} in the document`}>
      {peers.slice(0, 3).map(peer => <span key={peer.presenceId} title={peer.displayName}
        className={`rb-initials rb-peer-${peer.slot}`}>{initials(peer.displayName)}</span>)}
      {peers.length > 3 && <small>+{peers.length - 3}</small>}
    </button>
    {open && <ul className="rb-menu rb-people-list" aria-label="People in the document">
      {peers.map(peer => <li key={peer.presenceId}><span className={`rb-initials rb-peer-${peer.slot}`}>{initials(peer.displayName)}</span>{peer.displayName}</li>)}
    </ul>}
  </div>
}

export function WritingPanel({ document: doc, tools, onDirty }: {
  document: DocumentDetail
  tools: HTMLElement | null
  onDirty: (dirty: boolean) => void
}) {
  const body = useRef<HTMLDivElement>(null)
  const editor = useRef<DocumentEditor | null>(null)
  const moreButton = useRef<HTMLButtonElement>(null)
  const moreArea = useRef<HTMLDivElement>(null)
  const [info, setInfo] = useState(opening)
  const [peers, setPeers] = useState<readonly Person[]>([])
  const [link, setLink] = useState<string | null>(null)
  const [mode, setMode] = useState<WritingMode>('live')
  const [feedback, setFeedback] = useState('')
  const [stalled, setStalled] = useState(false)
  const [menu, setMenu] = useState(false)
  const [dialog, setDialog] = useState<'share' | 'restart' | null>(null)
  const [restarting, setRestarting] = useState(false)
  const dirty = info.pending > 0 || info.detached
  const accessLost = info.reason === 'access_revoked' || info.reason === 'permission_denied'

  useEffect(() => {
    if (!body.current) return
    const view = mountDocumentEditor({
      documentId: doc.id,
      parent: body.current,
      onState(state, installed, detached) {
        const next: SessionInfo = {
          phase: state.phase, reason: state.reason, canEdit: state.canEdit,
          pending: state.pending.length, installed, detached,
        }
        onDirty(next.pending > 0 || detached)
        if (!next.pending) setStalled(false)
        setInfo(previous => previous.phase === next.phase && previous.reason === next.reason
          && previous.canEdit === next.canEdit && previous.pending === next.pending
          && previous.installed === next.installed && previous.detached === next.detached ? previous : next)
      },
      onPresence: setPeers,
      onLink: setLink,
      onEditRejected: message => setFeedback(message ?? 'That edit could not be applied. Your draft is still available.'),
    })
    editor.current = view
    return () => {
      editor.current = null
      view.dispose()
      onDirty(false)
    }
  }, [doc.id, onDirty])

  useEffect(() => {
    if (!dirty) return
    const timer = setTimeout(() => setStalled(true), 15_000)
    return () => clearTimeout(timer)
  }, [dirty])

  useEffect(() => {
    if (!menu) return
    const dismiss = (event: PointerEvent) => {
      if (event.target instanceof Node && !moreArea.current?.contains(event.target)) setMenu(false)
    }
    document.addEventListener('pointerdown', dismiss)
    return () => document.removeEventListener('pointerdown', dismiss)
  }, [menu])

  function download() {
    const draft = editor.current?.exportDraft()
    if (!draft) return
    try {
      const encoding = downloadMarkdown(doc.title, draft.text)
      setFeedback(`Download started${encoding === 'utf-16le' ? ' in UTF-16LE' : ''}.${draft.unsynced ? ' The copy includes unsaved edits.' : ''}`)
    } catch {
      setFeedback('The download did not start. Select and copy the Markdown to save a copy.')
    }
  }

  async function copy() {
    const draft = editor.current?.exportDraft()
    if (!draft) return
    if (hasUnpairedSurrogate(draft.text)) {
      setFeedback('Download the Markdown to keep every character.')
      return
    }
    try {
      await navigator.clipboard.writeText(draft.text)
      setFeedback(draft.unsynced ? 'Copied. The copy includes unsaved edits.' : 'Copied')
    } catch {
      setFeedback('Could not copy. Select and copy the Markdown, or download a copy.')
    }
  }

  async function restart() {
    const current = editor.current
    if (!current || restarting) return
    setRestarting(true)
    try {
      await current.abandon()
      setDialog(null)
    } catch (error) {
      setFeedback(errorMessage(error))
    } finally {
      setRestarting(false)
    }
  }

  function changeMode(next: WritingMode) {
    setMode(next)
    editor.current?.setMode(next)
  }

  const toolbar = <>
    <span className="rb-sync-status" role="status" title={dirty ? `${info.pending} pending ${info.pending === 1 ? 'edit' : 'edits'}` : undefined}>
      {syncText(info)}
    </span>
    <People peers={peers} />
    {doc.role === 'owner' && !accessLost && <button className="rb-button rb-header-share" type="button"
      onClick={() => setDialog('share')}>Share</button>}
    {(!accessLost || dirty) && <div ref={moreArea} className="rb-writing-more" onKeyDown={event => {
      if (event.key === 'Escape' && menu) { event.stopPropagation(); setMenu(false); moreButton.current?.focus() }
    }}>
      <button ref={moreButton} className="rb-icon-button" type="button" aria-label="More document actions"
        aria-expanded={menu} onClick={() => setMenu(!menu)}><Icon name="more" /></button>
      {menu && <div className="rb-menu">
        {doc.role === 'owner' && !accessLost && <button type="button" className="rb-menu-share" onClick={() => {
          setMenu(false); moreButton.current?.focus(); setDialog('share')
        }}>Share</button>}
        <button type="button" onClick={() => { setMenu(false); moreButton.current?.focus(); changeMode(mode === 'live' ? 'source' : 'live') }}>
          {mode === 'live' ? 'View source' : 'View live Markdown'}
        </button>
        <button type="button" onClick={() => { setMenu(false); moreButton.current?.focus(); void copy() }}>Copy Markdown</button>
        <button type="button" onClick={() => { setMenu(false); moreButton.current?.focus(); download() }}>
          {accessLost ? 'Download local draft' : 'Download Markdown'}
        </button>
        {link && <a href={link} target="_blank" rel="noopener noreferrer" onClick={() => { setMenu(false); moreButton.current?.focus() }}>Open link</a>}
      </div>}
    </div>}
  </>

  return <>
    {tools && createPortal(toolbar, tools)}
    {(accessLost || info.phase === 'blocked' || (dirty && (stalled || !info.canEdit))) && <div className="rb-draft-notice" role="alert">
      <p>{accessLost ? 'Your access to this document was removed.' : info.phase === 'blocked'
        ? 'Rebase couldn’t confirm all your changes.' : 'Your changes haven’t been saved.'}</p>
      {dirty && <p>Unsaved changes are still in this tab. Download a copy before you leave.</p>}
      {dirty && <button type="button" className="rb-button" onClick={download}>Download local draft</button>}
      {!accessLost && (info.reason === 'temporarily_unavailable' || info.phase === 'recovering')
        && <button type="button" className="rb-button" onClick={() => editor.current?.retry()}>Retry</button>}
      {!accessLost && info.phase === 'blocked' && dirty && <button type="button" className="rb-button"
        onClick={() => setDialog('restart')}>Start a fresh editing session</button>}
    </div>}
    {feedback && <p role="status" className="rb-editor-feedback">{feedback}</p>}
    <div ref={body} className={`rb-editor rb-editor-${mode}`} hidden={accessLost && !dirty} />
    {dialog === 'share' && <ShareDialog id={doc.id} title={doc.title} close={() => setDialog(null)} />}
    {dialog === 'restart' && <Modal title="Start a fresh editing session?" close={() => setDialog(null)} busy={restarting}>
      <p>Download any unsaved changes before closing this editing session.</p>
      {feedback && <p role="status">{feedback}</p>}
      <footer>
        <button type="button" className="rb-button" data-initial-focus onClick={() => setDialog(null)} disabled={restarting}>Cancel</button>
        <button type="button" className="rb-button" onClick={download}>Download local draft</button>
        <button type="button" className="rb-button rb-primary" disabled={restarting} onClick={() => { void restart() }}>Start fresh</button>
      </footer>
    </Modal>}
  </>
}
