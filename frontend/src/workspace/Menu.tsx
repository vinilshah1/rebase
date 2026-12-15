import { useLayoutEffect, useRef, type ReactNode } from 'react'

// Native popovers handle light dismissal, focus return, Escape and top-layer clipping.
export function Menu({ id, children, label }: { id: string; children: ReactNode; label?: string }) {
  const ref = useRef<HTMLDivElement>(null)
  useLayoutEffect(() => {
    const menu = ref.current!
    const button = menu.previousElementSibling as HTMLButtonElement
    function place() {
      if (!menu.matches(':popover-open')) return
      const box = button.getBoundingClientRect()
      const top = window.visualViewport?.offsetTop ?? 0
      const bottom = top + (window.visualViewport?.height ?? innerHeight)
      const above = box.bottom + menu.offsetHeight + 12 > bottom && box.top - top > bottom - box.bottom
      menu.style.transformOrigin = above ? 'right bottom' : 'right top'
      menu.style.left = Math.max(8, Math.min(innerWidth - 8, box.right) - menu.offsetWidth) + 'px'
      menu.style.top = Math.max(top + 8, Math.min(bottom - 8 - menu.offsetHeight,
        above ? box.top - menu.offsetHeight - 4 : box.bottom + 4)) + 'px'
    }
    function toggle() {
      place()
      if (menu.matches(':popover-open')) (Array.from(menu.querySelectorAll('button')).find(item => item.offsetWidth) ?? menu).focus({ preventScroll: true })
    }
    menu.addEventListener('toggle', toggle)
    window.addEventListener('resize', place)
    window.addEventListener('scroll', place, true)
    return () => {
      menu.removeEventListener('toggle', toggle)
      window.removeEventListener('resize', place)
      window.removeEventListener('scroll', place, true)
    }
  }, [])
  return <div ref={ref} id={id} popover="auto" className="rb-menu" tabIndex={-1} aria-label={label}
    onBlur={event => {
      if (event.relatedTarget && !event.currentTarget.contains(event.relatedTarget)
        && event.relatedTarget !== event.currentTarget.previousElementSibling) event.currentTarget.hidePopover()
    }}
    onKeyDown={event => {
      if (event.key === 'Escape') {
        event.preventDefault()
        event.stopPropagation()
        event.currentTarget.hidePopover()
        return
      }
      const items = Array.from(event.currentTarget.querySelectorAll<HTMLElement>('button:not(:disabled), a'))
        .filter(item => item.offsetWidth)
      const index = items.indexOf(document.activeElement as HTMLElement)
      const next = { ArrowDown: index + 1, ArrowUp: index - 1, Home: 0, End: items.length - 1 }[event.key]
      if (next !== undefined && items.length) {
        event.preventDefault()
        items[(next + items.length) % items.length]?.focus()
      }
    }}
    onClickCapture={event => {
      if ((event.target as Element).closest('button, a')) event.currentTarget.hidePopover()
    }}>{children}</div>
}
