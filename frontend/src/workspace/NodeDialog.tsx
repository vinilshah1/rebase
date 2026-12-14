import { useRef, useState, type FormEvent } from 'react'
import { errorMessage, workspaceApi, type Folder } from './api'
import { Modal } from './Modal'
import { folderPath, type NodeEntry } from './tree'

export type NodeAction = { action: 'create'; kind: NodeEntry['kind']; parentId: string | null }
  | { action: 'rename' | 'move' | 'delete'; node: NodeEntry }

export function NodeDialog({ action, folders, close, updated }: {
  action: NodeAction
  folders: ReadonlyMap<string, Folder>
  close: () => void
  updated: (createdId?: string) => void
}) {
  const node = action.action === 'create' ? null : action.node
  const kind = action.action === 'create' ? action.kind : action.node.kind
  const parentId = action.action === 'create' ? action.parentId : action.node.parentId
  const [name, setName] = useState(node?.title ?? '')
  const [destination, setDestination] = useState(parentId ?? '')
  const [pending, setPending] = useState(false)
  const [problem, setProblem] = useState('')
  const busy = useRef(false)
  const title = action.action === 'create' ? `New ${kind}`
    : `${action.action[0]!.toUpperCase()}${action.action.slice(1)} ${kind}`

  async function run(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (busy.current) return
    busy.current = true
    setPending(true)
    setProblem('')
    let createdId: string | undefined
    try {
      if (action.action === 'create') {
        if (kind === 'document') createdId = (await workspaceApi.createDocument({ title: name.trim(), folderId: parentId })).id
        else await workspaceApi.createFolder({ name: name.trim(), parentId })
      } else if (action.action === 'delete') {
        if (kind === 'document') await workspaceApi.deleteDocument(action.node.id)
        else await workspaceApi.deleteFolder(action.node.id)
      } else if (action.action === 'rename') {
        if (kind === 'document') await workspaceApi.updateDocument(action.node.id, { title: name.trim() })
        else await workspaceApi.updateFolder(action.node.id, { name: name.trim() })
      } else {
        if (kind === 'document') await workspaceApi.updateDocument(action.node.id, { folderId: destination || null })
        else await workspaceApi.updateFolder(action.node.id, { parentId: destination || null })
      }
    } catch (error) {
      setProblem(errorMessage(error))
      busy.current = false
      setPending(false)
      return
    }
    updated(createdId)
  }

  const moving = action.action === 'move'
  const deleting = action.action === 'delete'
  const confirm = deleting ? `Delete ${kind}` : moving ? 'Move here' : action.action === 'create' ? `Create ${kind}` : 'Save name'
  return <Modal title={title} close={close} busy={pending}>
    <form onSubmit={event => { void run(event) }}>
      {deleting && <p>{kind === 'document'
        ? <>Permanently delete <strong>{node?.title}</strong>? This removes access for everyone.</>
        : <>Delete <strong>{node?.title}</strong>? Only an empty folder can be deleted.</>}</p>}
      {moving && <label>Destination folder<select data-initial-focus value={destination}
        onChange={event => setDestination(event.target.value)}>
        <option value="">Your documents</option>
        {[...folders.values()].filter(folder => kind !== 'folder'
          || !folderPath(folders, folder.id).some(entry => entry.id === node?.id))
          .map(folder => <option value={folder.id} key={folder.id}>
            {folderPath(folders, folder.id).map(entry => entry.name).join(' / ')}
          </option>)}
      </select></label>}
      {!moving && !deleting && <label>{kind === 'document' ? 'Filename' : 'Folder name'}
        <input data-initial-focus value={name} onChange={event => setName(event.target.value)} maxLength={200} required
          onFocus={event => {
            if (action.action !== 'rename' || kind !== 'document') return
            const extension = name.lastIndexOf('.')
            event.target.setSelectionRange(0, extension > 0 ? extension : name.length)
          }} />
      </label>}
      {problem && <p role="alert" className="rb-error">{problem}</p>}
      <footer>
        <button className="rb-button" type="button" data-initial-focus={deleting ? '' : undefined}
          onClick={close} disabled={pending}>Cancel</button>
        <button className={`rb-button ${deleting ? 'rb-destructive' : 'rb-primary'}`} type="submit"
          disabled={pending || (moving ? destination === (parentId ?? '') : !deleting && !name.trim())}>
          {pending ? 'Working…' : confirm}
        </button>
      </footer>
    </form>
  </Modal>
}
