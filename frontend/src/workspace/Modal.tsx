import { createContext, useContext, useLayoutEffect, useState, useId, useRef, type ReactNode } from 'react'
import { Icon } from './Brand'

const Visible = createContext(true)

// Keep only the closing surface for the CSS exit. Native modality ends immediately.
export function DialogLayer({ children }: { children: ReactNode }) {
  const [last, setLast] = useState<ReactNode>(null)
  if (children && children !== last) setLast(children)
  useLayoutEffect(() => {
    if (!children && last) {
      const timer = setTimeout(() => setLast(null), 180)
      return () => clearTimeout(timer)
    }
  }, [children, last])
  return <Visible.Provider value={!!children}>{children || last}</Visible.Provider>
}

export function Modal({ title, children, close, busy = false }: {
  title: string
  children: ReactNode
  close: () => void
  busy?: boolean
}) {
  const element = useRef<HTMLDialogElement>(null)
  const titleId = useId()

  const visible = useContext(Visible)
  useLayoutEffect(() => {
    const dialog = element.current
    const trigger = document.activeElement instanceof HTMLElement ? document.activeElement : null
    if (!dialog || !visible) return
    dialog.showModal()
    dialog.querySelector<HTMLElement>('[data-initial-focus]')?.focus()
    return () => {
      dialog.close()
      if (trigger?.isConnected) trigger.focus({ preventScroll: true })
    }
  }, [visible])

  return <dialog aria-hidden={!visible} inert={!visible} ref={element} className="rb-modal" aria-labelledby={titleId} onCancel={event => {
    event.preventDefault()
    if (!busy) close()
  }}>
    <header>
      <h2 id={titleId}>{title}</h2>
      <button className="rb-icon-button" type="button" aria-label="Close dialog" disabled={busy} onClick={close}>
        <Icon name="close" />
      </button>
    </header>
    {children}
  </dialog>
}
