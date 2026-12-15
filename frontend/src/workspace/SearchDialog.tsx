import { useEffect, useId, useRef, useState, type KeyboardEvent } from 'react'
import { errorMessage, workspaceApi, type Folder } from './api'
import { Modal } from './Modal'
import { folderPath, type NodeEntry } from './tree'

interface Result { id: string; title: string; context: string; kind: NodeEntry['kind'] }
const LIMIT = 100

export function SearchDialog({ nodes, folders, close, open }: {
  nodes: readonly NodeEntry[]
  folders: ReadonlyMap<string, Folder>
  close: () => void
  open: (item: Pick<Result, 'id' | 'kind'>) => void
}) {
  const listId = useId()
  const input = useRef<HTMLInputElement>(null)
  const [query, setQuery] = useState('')
  const [active, setActive] = useState(0)
  const [found, setFound] = useState<{ query: string; shared: Result[]; error?: string } | null>(null)
  const cleaned = query.trim().toLocaleLowerCase()
  const owned = cleaned ? nodes.filter(node => node.title.toLocaleLowerCase().includes(cleaned)) : []
  const results: Result[] = owned.slice(0, LIMIT).map(node => ({
    ...node, context: folderPath(folders, node.parentId).map(folder => folder.name).join(' / ') || 'Your documents',
  }))
  if (found?.query === cleaned) results.push(...found.shared.slice(0, LIMIT - results.length))

  useEffect(() => {
    if (!cleaned || owned.length >= LIMIT) return
    const controller = new AbortController()
    async function searchShared() {
      const shared: Result[] = []
      let cursor: string | null = null
      do {
        const page = await workspaceApi.shared(cursor, controller.signal)
        for (const doc of page.items) {
          if (doc.title.toLocaleLowerCase().includes(cleaned)) {
            shared.push({ id: doc.id, title: doc.title, kind: 'document', context: doc.ownerUsername })
          }
        }
        cursor = page.nextCursor
      } while (cursor && shared.length < LIMIT - owned.length)
      if (!controller.signal.aborted) setFound({ query: cleaned, shared })
    }
    const timer = setTimeout(() => {
      void searchShared().catch(error => {
        if (!controller.signal.aborted) setFound({ query: cleaned, shared: [], error: errorMessage(error) })
      })
    }, 150)
    return () => { clearTimeout(timer); controller.abort() }
  }, [cleaned, owned.length])

  function handleKey(event: KeyboardEvent<HTMLInputElement>) {
    if (event.key === 'Enter' && results[active]) {
      event.preventDefault()
      open(results[active])
    } else if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
      event.preventDefault()
      setActive(Math.max(0, Math.min(results.length - 1, active + (event.key === 'ArrowDown' ? 1 : -1))))
    }
  }

  useEffect(() => {
    document.getElementById(`${listId}-${active}`)?.scrollIntoView({ block: 'nearest' })
  }, [listId, active])

  return <Modal title="Search" close={close}>
    <label>Search documents and folders<input ref={input} value={query} data-initial-focus role="combobox"
      aria-controls={listId} aria-expanded={results.length > 0} aria-autocomplete="list"
      aria-activedescendant={results[active] ? `${listId}-${active}` : undefined}
      onChange={event => { setQuery(event.target.value); setActive(0) }} onKeyDown={handleKey} /></label>
    <ul id={listId} role="listbox" aria-label="Search results" className="rb-search-results">
      {results.map((result, index) => <li key={result.id} id={`${listId}-${index}`} role="option"
        aria-selected={index === active} onClick={() => open(result)}>
        <span>{result.title}</span><small>{result.context}</small>
      </li>)}
    </ul>
    {cleaned && owned.length < LIMIT && found?.query !== cleaned && <p role="status">Searching shared documents…</p>}
    {found?.query === cleaned && found.error && <p role="alert" className="rb-error">{found.error}</p>}
    {found?.query === cleaned && !found.error && !results.length && <>
      <p role="status">No documents match “{query.trim()}”.</p>
      <button type="button" className="rb-button" onClick={() => { setQuery(''); setActive(0); input.current?.focus() }}>Clear search</button>
    </>}
  </Modal>
}
