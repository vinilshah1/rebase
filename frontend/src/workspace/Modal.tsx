import { useEffect, useId, useRef, type ReactNode } from 'react'
import { Icon } from './Brand'

export function Modal({ title, children, close, busy = false }: {
  title: string
  children: ReactNode
  close: () => void
  busy?: boolean
}) {
  const element = useRef<HTMLDialogElement>(null)
  const titleId = useId()

  useEffect(() => {
    const dialog = element.current
    const trigger = document.activeElement instanceof HTMLElement ? document.activeElement : null
    if (!dialog) return
    dialog.showModal()
    dialog.querySelector<HTMLElement>('[data-initial-focus]')?.focus()
    return () => {
      dialog.close()
      if (trigger?.isConnected) trigger.focus()
    }
  }, [])

  return <dialog ref={element} className="rb-modal" aria-labelledby={titleId} onCancel={event => {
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
