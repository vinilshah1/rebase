import { useEffect, useId, useState, type FormEvent } from 'react'
import { ApiError, errorMessage, workspaceApi, type Grant, type GrantRole } from './api'
import { Modal } from './Modal'

export function ShareDialog({ id, title, close }: { id: string; title: string; close: () => void }) {
  const [username, setUsername] = useState('')
  const [role, setRole] = useState<GrantRole>('viewer')
  const [grants, setGrants] = useState<Grant[] | null>(null)
  const [cursor, setCursor] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [loadAttempt, setLoadAttempt] = useState(0)
  const roleLabel = useId()

  function merge(items: readonly Grant[]) {
    setGrants(previous => {
      const byUser = new Map(previous?.map(grant => [grant.userId, grant]))
      for (const entry of items) byUser.set(entry.userId, entry)
      return [...byUser.values()]
    })
  }

  useEffect(() => {
    const controller = new AbortController()
    void workspaceApi.grants(id, null, controller.signal).then(page => {
      if (!controller.signal.aborted) {
        merge(page.items)
        setCursor(page.nextCursor)
      }
    }).catch(problem => {
      if (!controller.signal.aborted) setError(errorMessage(problem))
    })
    return () => controller.abort()
  }, [id, loadAttempt])

  async function act(message: string, operation: () => Promise<void>) {
    if (busy) return
    setBusy(true)
    setNotice('')
    setError('')
    try {
      await operation()
      setNotice(message)
    } catch (problem) {
      setError(errorMessage(problem))
    } finally {
      setBusy(false)
    }
  }

  function add(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (!username.trim()) return
    void act('Access updated.', async () => {
      let user: Awaited<ReturnType<typeof workspaceApi.user>>
      try {
        user = await workspaceApi.user(username.trim())
      } catch (problem) {
        if (problem instanceof ApiError && problem.status === 404) {
          throw new ApiError(404, { code: 'user_not_found', message: 'No user has that username.' })
        }
        throw problem
      }
      const grant = await workspaceApi.setGrant(id, user.id, role)
      merge([{ ...grant, username: user.username }])
      setUsername('')
      setRole('viewer')
    })
  }

  return <Modal title={`Share ${title}`} close={close} busy={busy}>
    <form onSubmit={add}>
      <label>Username<input value={username} required maxLength={150} data-initial-focus
        onChange={event => setUsername(event.target.value)} autoCapitalize="none" /></label>
      <label><span id={roleLabel}>Access</span><select aria-labelledby={roleLabel} value={role} onChange={event => setRole(event.target.value as GrantRole)}>
        <option value="viewer">Viewer</option><option value="editor">Editor</option>
      </select></label>
      <p className="rb-share-note">Viewers can read this document. Editors can change its text.</p>
      <footer><button type="submit" className="rb-button rb-primary" disabled={busy || !username.trim()}>Share</button></footer>
    </form>
    <section className="rb-grants" aria-label="People with access">
      <h3>People with access</h3>
      {grants?.length === 0 && <p>Only you have access.</p>}
      {grants === null && (error ? <button className="rb-button" type="button" onClick={() => {
        setError('')
        setLoadAttempt(value => value + 1)
      }}>Retry loading access</button> : <p role="status">Loading access…</p>)}
      {grants?.map(grant => <div className="rb-grant-row" key={grant.userId}>
        <span className="rb-truncate" title={grant.username}>{grant.username}</span>
        <select aria-label={`Role for ${grant.username}`} disabled={busy} value={grant.role}
          onChange={event => {
            const selected = event.target.value as GrantRole
            void act('Role updated.', async () => {
              merge([{ ...await workspaceApi.setGrant(id, grant.userId, selected), username: grant.username }])
            })
          }}>
          <option value="viewer">Viewer</option><option value="editor">Editor</option>
        </select>
        <button className="rb-text-button rb-destructive" type="button" aria-label={`Remove access for ${grant.username}`}
          disabled={busy} onClick={() => { void act('Access removed.', async () => {
            await workspaceApi.removeGrant(id, grant.userId)
            setGrants(previous => previous?.filter(item => item.userId !== grant.userId) ?? null)
          }) }}>Remove</button>
      </div>)}
      {cursor && <button className="rb-button" disabled={busy} type="button" onClick={() => { void act('', async () => {
        const page = await workspaceApi.grants(id, cursor)
        merge(page.items)
        setCursor(page.nextCursor)
      }) }}>Load more people</button>}
    </section>
    {error && <p className="rb-error" role="alert">{error}</p>}
    {notice && <p role="status">{notice}</p>}
  </Modal>
}
