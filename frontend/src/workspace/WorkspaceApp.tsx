import { lazy, Suspense, useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { ApiError, errorMessage, workspaceApi, type Account, type DocumentDetail, type SharedDocument, type WorkspaceTree } from './api'
import { AuthScreen } from './AuthScreen'
import { BrandMark, Icon, OnboardingLines } from './Brand'
import { NavigationTree } from './NavigationTree'
import { NodeDialog, type NodeAction } from './NodeDialog'
import { SearchDialog } from './SearchDialog'
import { folderPath, nodesIn, type NodeEntry } from './tree'

const DOCUMENT_PATH = /^\/documents\/([0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})\/?$/
const routeDocument = () => DOCUMENT_PATH.exec(location.pathname)?.[1] ?? null
const documentUrl = (id: string | null) => id ? `/documents/${id}` : '/'
const confirmLeavingDraft = () => window.confirm('Leave this document with unsaved changes? Download a local draft first to keep a copy.')
const WritingPanel = lazy(() => import('../editor/WritingPanel').then(module => ({ default: module.WritingPanel })))

function Workspace({ account, onSignOut }: { account: Account; onSignOut: () => void }) {
  const [tree, setTree] = useState<WorkspaceTree | null>(null)
  const [shared, setShared] = useState<SharedDocument[]>([])
  const [nextShared, setNextShared] = useState<string | null>(null)
  const [sharedBusy, setSharedBusy] = useState(false)
  const [selected, setSelected] = useState<string | null>(routeDocument)
  const selectedRef = useRef(selected)
  const dirtyRef = useRef(false)
  const [tools, setTools] = useState<HTMLDivElement | null>(null)
  const recordDirty = useCallback((dirty: boolean) => { dirtyRef.current = dirty }, [])
  const [activeFolder, setActiveFolder] = useState<string | null>(null)
  const [detail, setDetail] = useState<{ id: string; document?: DocumentDetail; error?: string } | null>(null)
  const [expanded, setExpanded] = useState<ReadonlySet<string>>(() => new Set())
  const [dialog, setDialog] = useState<NodeAction | 'search' | null>(null)
  const [drawer, setDrawer] = useState(false)
  const [revision, setRevision] = useState(0)
  const [failure, setFailure] = useState('')
  const [signingOut, setSigningOut] = useState(false)
  const folders = useMemo(() => new Map(tree?.folders.map(folder => [folder.id, folder] as const)), [tree])
  const nodes = useMemo(() => tree ? nodesIn(tree) : [], [tree])

  useEffect(() => {
    const controller = new AbortController()
    void workspaceApi.tree(controller.signal).then(value => {
      if (!controller.signal.aborted) setTree(value)
    }).catch(error => {
      if (controller.signal.aborted) return
      if (error instanceof ApiError && error.status === 401) onSignOut()
      else setFailure(errorMessage(error))
    })
    return () => controller.abort()
  }, [onSignOut, revision])

  useEffect(() => {
    const controller = new AbortController()
    void workspaceApi.shared(null, controller.signal).then(page => {
      if (controller.signal.aborted) return
      setShared(page.items)
      setNextShared(page.nextCursor)
    }).catch(error => {
      if (!controller.signal.aborted) setFailure(errorMessage(error))
    })
    return () => controller.abort()
  }, [])

  useEffect(() => {
    if (!selected) return
    const controller = new AbortController()
    void workspaceApi.document(selected, controller.signal).then(document => {
      if (!controller.signal.aborted) setDetail({ id: selected, document })
    }).catch(error => {
      if (!controller.signal.aborted) setDetail(previous => ({
        id: selected, document: previous?.id === selected ? previous.document : undefined, error: errorMessage(error),
      }))
    })
    return () => controller.abort()
  }, [selected, revision])

  useEffect(() => {
    function fromHistory() {
      const id = routeDocument()
      if (id !== selectedRef.current && dirtyRef.current && !confirmLeavingDraft()) {
        history.pushState(null, '', documentUrl(selectedRef.current))
        return
      }
      selectedRef.current = id
      setSelected(id)
      setActiveFolder(null)
    }
    function search(event: KeyboardEvent) {
      if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === 'k') {
        event.preventDefault()
        setDialog(current => current ?? 'search')
      }
      if (event.key === 'Escape' && !event.defaultPrevented) setDrawer(false)
    }
    window.addEventListener('popstate', fromHistory)
    window.addEventListener('keydown', search)
    return () => {
      window.removeEventListener('popstate', fromHistory)
      window.removeEventListener('keydown', search)
    }
  }, [])

  function toggle(id: string, open: boolean) {
    setExpanded(before => {
      const next = new Set(before)
      if (open) next.add(id)
      else next.delete(id)
      return next
    })
  }

  function showDocument(id: string | null) {
    if (id !== selectedRef.current) {
      if (dirtyRef.current && !confirmLeavingDraft()) return false
      history.pushState(null, '', documentUrl(id))
      selectedRef.current = id
    }
    setSelected(id)
    setActiveFolder(null)
    setDrawer(false)
    return true
  }

  function showFolder(id: string) {
    if (!showDocument(null)) return
    setActiveFolder(id)
    setExpanded(before => new Set([...before, ...folderPath(folders, id).map(folder => folder.id)]))
  }

  function activate(node: NodeEntry) {
    if (node.kind === 'document') showDocument(node.id)
    else {
      toggle(node.id, !expanded.has(node.id))
      if (!selected) setActiveFolder(node.id)
    }
  }

  async function signOut() {
    if (signingOut || (dirtyRef.current && !confirmLeavingDraft())) return
    setSigningOut(true)
    try {
      await workspaceApi.signOut()
      onSignOut()
    } catch (error) {
      setFailure(errorMessage(error))
      setSigningOut(false)
    }
  }

  async function moreShared() {
    if (!nextShared || sharedBusy) return
    setSharedBusy(true)
    try {
      const page = await workspaceApi.shared(nextShared)
      setShared(previous => [...previous, ...page.items])
      setNextShared(page.nextCursor)
    } catch (error) {
      setFailure(errorMessage(error))
    } finally {
      setSharedBusy(false)
    }
  }

  function refresh() {
    setFailure('')
    setRevision(value => value + 1)
  }

  const current = detail?.id === selected ? detail.document : undefined
  const currentError = detail?.id === selected ? detail.error : undefined
  const selectedNode = nodes.find(node => node.id === selected)
  const sharedNode = shared.find(node => node.id === selected)
  const parent = current && 'folderId' in current ? current.folderId : null
  const activePath = folderPath(folders, parent)
  const filename = current?.title ?? selectedNode?.title ?? sharedNode?.title
  const defaultFolder = activeFolder ?? parent
  const focusedFolder = activeFolder ? folders.get(activeFolder) : undefined
  const inFolder = nodes.filter(node => node.parentId === activeFolder)
  const newDocument = () => setDialog({ action: 'create', kind: 'document', parentId: defaultFolder })

  return <main className={`rb-shell${drawer ? ' rb-drawer-open' : ''}`}>
    <button className="rb-sidebar-scrim" type="button" aria-label="Close navigation" onClick={() => setDrawer(false)} />
    <aside className="rb-sidebar" aria-label="Workspace navigation" id="workspace-navigation">
      <div className="rb-sidebar-heading"><button type="button" className="rb-text-button" aria-label="Your documents"
        onClick={() => showDocument(null)}><BrandMark /></button>
        <button className="rb-icon-button rb-mobile-only" type="button" aria-label="Close navigation"
          onClick={() => setDrawer(false)}><Icon name="close" /></button>
      </div>
      <div className="rb-sidebar-content">
        <div className="rb-new-row">
          <button type="button" className="rb-button rb-primary" onClick={newDocument}><Icon name="plus" />New document</button>
          <button type="button" className="rb-icon-button" aria-label="New folder" title="New folder"
            onClick={() => setDialog({ action: 'create', kind: 'folder', parentId: defaultFolder })}><Icon name="folder" /></button>
        </div>
        <button className="rb-search-button" type="button" onClick={() => setDialog('search')}>
          <Icon name="search" />Search <kbd>{navigator.platform.startsWith('Mac') ? '⌘' : 'Ctrl'} K</kbd>
        </button>
        <section aria-label="Personal workspace">
          <h2 className="rb-sidebar-label">Your documents</h2>
          {tree && <NavigationTree nodes={nodes} expanded={expanded} selected={selected ?? activeFolder}
            activate={activate} toggle={toggle} perform={setDialog} />}
        </section>
        <section aria-label="Shared with me" className="rb-shared">
          <h2 className="rb-sidebar-label">Shared with me</h2>
          {shared.map(doc => <button key={doc.id} className="rb-shared-doc" aria-current={selected === doc.id ? 'page' : undefined}
            type="button" onClick={() => showDocument(doc.id)} title={doc.title}>
            <Icon name="file" /><span><span className="rb-truncate">{doc.title}</span><small>{doc.ownerUsername} · {doc.role}</small></span>
          </button>)}
          {nextShared && <button className="rb-text-button" type="button" disabled={sharedBusy}
            onClick={() => { void moreShared() }}>Load more shared documents</button>}
        </section>
      </div>
      <div className="rb-sidebar-foot"><span className="rb-truncate">{account.username}</span>
        <button type="button" className="rb-text-button" disabled={signingOut} onClick={() => { void signOut() }}>Sign out</button></div>
    </aside>
    <div className="rb-writing">
      <header className="rb-document-header">
        <button className="rb-icon-button rb-mobile-only" type="button" aria-label="Open navigation" aria-expanded={drawer}
          aria-controls="workspace-navigation" onClick={() => setDrawer(!drawer)}><Icon name="panel" /></button>
        <div className="rb-breadcrumb rb-truncate">
          {activePath.map(folder => <span key={folder.id}><button type="button" onClick={() => showFolder(folder.id)}>{folder.name}</button> / </span>)}
          <span title={filename ?? focusedFolder?.name}>{filename ?? focusedFolder?.name ?? 'Your documents'}</span>
        </div>
        <div ref={setTools} className="rb-document-tools" />
      </header>
      {failure && <div className="rb-column rb-workspace-error" role="alert">
        <p>{failure}</p><button className="rb-button" type="button" onClick={refresh}>Retry</button>
      </div>}
      <section className="rb-column rb-document-body" aria-label={filename ?? 'Workspace'}>
        {selected ? current ? <Suspense fallback={<p role="status">Opening editor…</p>}>
          <WritingPanel key={current.id} document={current} tools={tools} onDirty={recordDirty} />
        </Suspense>
          : currentError ? <div><h1>Document unavailable</h1><p>{currentError}</p></div>
            : <p role="status">Opening document…</p>
          : !tree ? <p role="status">Opening workspace…</p>
          : focusedFolder ? <>
            <h1>{focusedFolder.name}</h1>
            {inFolder.length === 0 ? <p>This folder is empty.</p> : <ul className="rb-folder-items">
              {inFolder.map(node => <li key={node.id}><button type="button" className="rb-text-button"
                onClick={() => node.kind === 'folder' ? showFolder(node.id) : showDocument(node.id)}>{node.title}</button></li>)}
            </ul>}
            <button className="rb-button rb-primary" type="button" onClick={newDocument}>New document</button>
          </> : <>
            {tree.documents.length === 0 && <OnboardingLines />}
            <h1>Your documents</h1>
            {tree.documents.length === 0 && <p>Keep the instructions and context you write for AI together.</p>}
            <button className="rb-button rb-primary" type="button" onClick={newDocument}>New document</button>
          </>}
      </section>
    </div>
    {dialog === 'search' && <SearchDialog nodes={nodes} folders={folders} close={() => setDialog(null)} open={item => {
      if (item.kind === 'folder') showFolder(item.id)
      else {
        const node = nodes.find(entry => entry.id === item.id)
        if (node) setExpanded(before => new Set([...before, ...folderPath(folders, node.parentId).map(folder => folder.id)]))
        showDocument(item.id)
      }
      setDialog(null)
    }} />}
    {dialog && dialog !== 'search' && <NodeDialog action={dialog} folders={folders} close={() => setDialog(null)} updated={createdId => {
      if (dialog.action === 'create' && dialog.parentId) toggle(dialog.parentId, true)
      if (createdId) showDocument(createdId)
      if (dialog.action === 'delete' && dialog.node.id === (selected ?? activeFolder)) showDocument(null)
      refresh()
      setDialog(null)
    }} />}
  </main>
}

export function WorkspaceApp() {
  const [account, setAccount] = useState<Account | null | undefined>(undefined)
  const [problem, setProblem] = useState('')
  const [attempt, setAttempt] = useState(0)
  const signedOut = useCallback(() => {
    history.replaceState(null, '', '/')
    setAccount(null)
  }, [])

  useEffect(() => {
    const controller = new AbortController()
    void workspaceApi.account(controller.signal).then(value => {
      if (!controller.signal.aborted) setAccount(value)
    }).catch(error => {
      if (controller.signal.aborted) return
      if (error instanceof ApiError && error.status === 401) setAccount(null)
      else setProblem(errorMessage(error))
    })
    return () => controller.abort()
  }, [attempt])

  if (account === undefined) return <main className="rb-auth" aria-label="Rebase">
    <div className="rb-auth-content"><BrandMark />
      {problem ? <><p role="alert">{problem}</p><button className="rb-button" type="button"
        onClick={() => { setProblem(''); setAttempt(value => value + 1) }}>Retry</button></> : <p role="status">Opening Rebase…</p>}
    </div>
  </main>
  if (account === null) return <AuthScreen onAccount={setAccount} />
  return <Workspace key={account.id} account={account} onSignOut={signedOut} />
}
