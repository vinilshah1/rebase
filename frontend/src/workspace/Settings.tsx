import { useState } from 'react'
import { applyAppearance, remember } from './appearance'
import { Modal } from './Modal'

export function Settings({ close, username, signOut, busy }: {
  close: () => void; username: string; signOut: () => void; busy: boolean
}) {
  const [theme, setTheme] = useState(document.documentElement.dataset.theme!)
  const [face, setFace] = useState(document.documentElement.dataset.face!)
  return <Modal title="Appearance" close={close} busy={busy}>
    <div className="rb-settings">
      <label>Theme<select data-initial-focus value={theme} onChange={event => {
        setTheme(event.target.value)
        remember('theme', event.target.value)
        applyAppearance(event.target.value, face)
      }}>
        <option>System</option><option>Light</option><option>Dark</option>
      </select></label>
      <label>Writing typeface<select value={face} onChange={event => {
        setFace(event.target.value)
        remember('face', event.target.value)
        applyAppearance(theme, event.target.value)
      }}>
        <option>Sans</option><option>Serif</option>
      </select></label>
      <p className="rb-editor-live">A precise question is a useful outcome of research.</p>
      <footer><span>{username}</span>
        <button type="button" className="rb-text-button" disabled={busy} onClick={signOut}>Sign out</button>
      </footer>
    </div>
  </Modal>
}
