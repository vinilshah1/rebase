import { useEffect, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { errorMessage, type DocumentDetail } from '../workspace/api'
import { Icon } from '../workspace/Brand'
import { Menu } from '../workspace/Menu'
import { DialogLayer, Modal } from '../workspace/Modal'
import { ShareDialog } from '../workspace/ShareDialog'
import { mountDocumentEditor, type DocumentEditor, type WritingMode } from './documentEditor'
import type { DurableState } from './durableState'
import { downloadMarkdown, hasUnpairedSurrogate } from './markdownExport'

type SessionInfo = Pick<DurableState, 'phase' | 'reason' | 'canEdit'> & { installed: boolean; pending: number; detached: boolean }
interface Person { presenceId: string; displayName: string; slot: string }
const opening: SessionInfo = { phase: 'recovering', reason: null, canEdit: false, installed: false, pending: 0, detached: false }
const warningDelay = 15_000

function useDelayedFlag(active: boolean, enterDelay: number, exitDelay = 0) {
  const [visible, setVisible] = useState(false)
  useEffect(() => {
    if (active === visible) return
    const timer = setTimeout(() => setVisible(active), active ? enterDelay : exitDelay)
    return () => clearTimeout(timer)
  }, [active, visible, enterDelay, exitDelay])
  return exitDelay ? visible : active && visible
}

function initials(name: string): string {
  const words = name.trim().split(/\s+/, 2)
  return words.map(word => Array.from(word)[0]).join('').toLocaleUpperCase()
}

function People({ peers }: { peers: readonly Person[] }) {
  const [displayed, setDisplayed] = useState(peers)
  useEffect(() => {
    if (displayed === peers) return
    const timer = setTimeout(() => setDisplayed(peers), 500)
    return () => clearTimeout(timer)
  }, [peers, displayed])

  if (!displayed.length) return null
  return <div className="rb-people">
    <button type="button" className="rb-people-button" popoverTarget="people"
      aria-label={`${displayed.length} ${displayed.length === 1 ? 'person' : 'people'} in the document`}>
      {displayed.slice(0, 3).map(peer => <span key={peer.presenceId} title={peer.displayName}
        className={`rb-initials rb-peer-${peer.slot}`}>{initials(peer.displayName)}</span>)}
      {displayed.length > 3 && <small>+{displayed.length - 3}</small>}
    </button>
    <Menu id="people" label="People in the document">
      <ul className="rb-people-list">
        {displayed.map(peer => <li key={peer.presenceId}><span className={`rb-initials rb-peer-${peer.slot}`}>{initials(peer.displayName)}</span>{peer.displayName}</li>)}
      </ul>
    </Menu>
  </div>
}

export function WritingPanel({ document: doc, tools, onDirty, leave }: {
  leave: () => void
  document: DocumentDetail
  tools: HTMLElement | null
  onDirty: (dirty: boolean) => void
}) {
  const body = useRef<HTMLDivElement>(null)
  const editor = useRef<DocumentEditor | null>(null)
  const moreButton = useRef<HTMLButtonElement>(null)
  const [info, setInfo] = useState(opening)
  const [peers, setPeers] = useState<readonly Person[]>([])
  const [link, setLink] = useState<string | null>(null)
  const [mode, setMode] = useState<WritingMode>('live')
  const [feedback, setFeedback] = useState('')
  const [dialog, setDialog] = useState<'share' | 'restart' | null>(null)
  const [restarting, setRestarting] = useState(false)
  const dirty = info.pending > 0 || info.detached
  const accessLost = info.reason === 'access_revoked' || info.reason === 'permission_denied'
  const recovering = info.phase === 'recovering'
  const showSaving = useDelayedFlag(dirty, 700, 700)
  const showReconnect = useDelayedFlag(recovering && info.installed, 1200)
  const recoverySlow = useDelayedFlag(recovering, warningDelay)
  const saveSlow = useDelayedFlag(dirty, warningDelay)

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
        setInfo(previous => previous.phase === next.phase && previous.reason === next.reason
          && previous.canEdit === next.canEdit && previous.pending === next.pending
          && previous.installed === next.installed && previous.detached === next.detached ? previous : next)
      },
      onPresence: rows => setPeers(previous => previous.length === rows.length &&
        previous.every((person, i) => person.presenceId === rows[i]?.presenceId
          && person.slot === rows[i]?.slot && person.displayName === rows[i]?.displayName)
        ? previous : rows),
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
    editor.current?.focus()
    setMode(next)
    editor.current?.setMode(next)
  }

  const downgrade = info.phase === 'read_only' && doc.role === 'editor'
  const blocked = info.phase === 'blocked'
  const warning = blocked || downgrade || recoverySlow || saveSlow || info.detached
  const status = accessLost ? { label: 'Access removed', tone: 'failure' }
    : blocked ? { label: 'Editing paused', tone: 'failure' }
    : info.phase === 'read_only' ? { label: 'Read only', tone: 'info' }
    : saveSlow || info.detached ? { label: 'Changes not saved', tone: 'warning' }
    : recoverySlow ? { label: 'Reconnecting…', tone: 'warning' }
    : recovering && !info.installed ? { label: 'Connecting…', tone: 'pending' }
    : showReconnect ? {
      label: info.reason === 'resync' || info.reason === 'composition_recovery' ? 'Synchronizing…' : 'Reconnecting…',
      tone: 'pending',
    }
    : showSaving ? { label: 'Saving…', tone: 'pending' }
    : { label: 'All changes saved', tone: 'synced' }
  const problem = accessLost ? 'Your access to this document was removed.'
    : downgrade ? 'Your access changed to Viewer.'
    : info.reason === 'document_limit' ? 'Document limit reached. Download a copy to continue in a new document.'
    : blocked ? 'Rebase couldn’t confirm all your changes.'
    : dirty ? (saveSlow ? 'Changes haven’t been saved.' : 'Unsaved changes in this tab.')
    : 'Trying to restore the connection.'
  const retryable = recoverySlow || (saveSlow && info.phase === 'ready')
  const toolbar = <>
    <div className="rb-document-state">
      <span className="rb-sync-indicator" data-tone={status.tone} role="status" aria-live={warning ? 'off' : 'polite'}>
        <span className="rb-sync-icon" aria-hidden="true">
          {status.tone === 'synced'
            ? <svg width="16" height="16" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.5"
                strokeLinecap="round" strokeLinejoin="round"><path d="M3.5 8.5l3 3 6-6.5" /></svg>
            : <span className="rb-sync-dot" />}
        </span>
        <span>{status.label}</span>
      </span>
      <People peers={peers} />
    </div>
    <div className="rb-actions">
      {doc.role === 'owner' && !accessLost && <button className="rb-button rb-header-share" type="button"
        onClick={() => setDialog('share')}>Share</button>}
      {(!accessLost || dirty) && <>
        <button ref={moreButton} className={`rb-icon-button${mode === 'source' ? ' rb-source-active' : ''}`} type="button" aria-label="More document actions"
          popoverTarget="writing-actions"><Icon name="more" /></button>
        <Menu id="writing-actions">
          {doc.role === 'owner' && !accessLost && <button type="button" className="rb-menu-share" onClick={() => {
            moreButton.current?.focus(); setDialog('share')
          }}>Share</button>}
          <button type="button" onClick={() => changeMode(mode === 'live' ? 'source' : 'live')}>
            {mode === 'live' ? 'View source' : 'View live Markdown'}
          </button>
          <button type="button" onClick={() => { void copy() }}>Copy Markdown</button>
          <button type="button" onClick={download}>
            {accessLost ? 'Download local draft' : 'Download Markdown'}
          </button>
          {link && <a href={link} target="_blank" rel="noopener noreferrer">Open link</a>}
        </Menu>
      </>}
    </div>
  </>

  return <>
    {tools && createPortal(toolbar, tools)}
    {(warning || feedback) && <div className="rb-messages">
      {warning && <div className="rb-draft-notice" role={blocked || downgrade || dirty ? 'alert' : 'status'}>
        <p>{problem}</p>
        {dirty && (saveSlow || blocked || downgrade) &&
          <p>Keep this tab open. Download a copy before you leave.</p>}
        {dirty && <button type="button" className="rb-button" onClick={download}>Download local draft</button>}
        {retryable && <button type="button" className="rb-button" onClick={() => editor.current?.retry()}>Retry</button>}
        {accessLost && <button type="button" className="rb-button" onClick={leave}>Return to workspace</button>}
        {!accessLost && blocked && dirty && info.reason !== 'document_quarantined' && <button type="button" className="rb-button"
          onClick={() => setDialog('restart')}>Start a fresh editing session</button>}
      </div>}
      {feedback && <div className="rb-editor-feedback"><span role="status">{feedback}</span>
        <button className="rb-icon-button" aria-label="Dismiss message" onClick={() => setFeedback('')}><Icon name="close" /></button>
      </div>}
    </div>}
    <div ref={body} className={`rb-editor rb-editor-${mode}`} hidden={accessLost && !dirty} />
    <DialogLayer>
      {dialog === 'share' ? <ShareDialog id={doc.id} title={doc.title} close={() => setDialog(null)} />
        : dialog === 'restart' && <Modal title="Start a fresh editing session?" close={() => setDialog(null)} busy={restarting}>
      <p>Download any unsaved changes before closing this editing session.</p>
      {feedback && <p role="status">{feedback}</p>}
      <footer>
        <button type="button" className="rb-button" data-initial-focus onClick={() => setDialog(null)} disabled={restarting}>Cancel</button>
        <button type="button" className="rb-button" onClick={download}>Download local draft</button>
        <button type="button" className="rb-button rb-primary" disabled={restarting} onClick={() => { void restart() }}>Start fresh</button>
      </footer>
    </Modal>}
    </DialogLayer>
  </>
}
