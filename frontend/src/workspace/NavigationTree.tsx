import { useEffect, useId, useState, type KeyboardEvent } from 'react'
import { Icon } from './Brand'
import type { NodeAction } from './NodeDialog'
import { visibleNodes, type NodeEntry, type VisibleNode } from './tree'

export function NavigationTree({ nodes, expanded, selected, activate, toggle, perform }: {
  nodes: readonly NodeEntry[]
  expanded: ReadonlySet<string>
  selected: string | null
  activate: (node: NodeEntry) => void
  toggle: (id: string, open: boolean) => void
  perform: (action: NodeAction) => void
}) {
  const treeId = useId()
  const [focused, setFocused] = useState<string | null>(null)
  const [menu, setMenu] = useState<string | null>(null)
  const rows = visibleNodes(nodes, expanded)
  const tabStop = rows.some(row => row.id === focused) ? focused : rows[0]?.id

  useEffect(() => {
    if (!menu) return
    const dismiss = (event: PointerEvent) => {
      const active = document.getElementById(`${treeId}-${menu}-menu`)
      if (event.target instanceof Node && !active?.parentElement?.contains(event.target)) setMenu(null)
    }
    document.addEventListener('pointerdown', dismiss)
    return () => document.removeEventListener('pointerdown', dismiss)
  }, [menu, treeId])

  function focus(id: string | null | undefined) {
    if (id) document.getElementById(`${treeId}-${id}`)?.focus()
  }

  function key(event: KeyboardEvent<HTMLDivElement>, node: VisibleNode, index: number) {
    if (event.target !== event.currentTarget) return
    switch (event.key) {
      case 'ArrowUp': focus(rows[index - 1]?.id); break
      case 'ArrowDown': focus(rows[index + 1]?.id); break
      case 'Home': focus(rows[0]?.id); break
      case 'End': focus(rows.at(-1)?.id); break
      case 'ArrowLeft':
        if (expanded.has(node.id)) toggle(node.id, false)
        else focus(node.parentId)
        break
      case 'ArrowRight':
        if (node.kind === 'folder' && !expanded.has(node.id)) toggle(node.id, true)
        else if (rows[index + 1]?.parentId === node.id) focus(rows[index + 1]?.id)
        break
      case 'Enter':
      case ' ': activate(node); break
      default: return
    }
    event.preventDefault()
  }

  const performAndClose = (action: NodeAction) => {
    setMenu(null)
    const id = action.action === 'create' ? action.parentId : action.node.id
    if (id) document.getElementById(`${treeId}-${id}-actions`)?.focus()
    perform(action)
  }

  return <div role="tree" aria-label="Your documents" className="rb-tree">
    {rows.map((node, index) => <div key={node.id} role="treeitem" aria-label={node.title}
      aria-level={node.level} aria-selected={selected === node.id}
      aria-expanded={node.kind === 'folder' ? expanded.has(node.id) : undefined}
      id={`${treeId}-${node.id}`} tabIndex={node.id === tabStop ? 0 : -1}
      className="rb-tree-row" onFocus={() => setFocused(node.id)}
      onKeyDown={event => key(event, node, index)}>
      <button className="rb-tree-label" type="button" tabIndex={-1} title={node.title}
        style={{ paddingInlineStart: `${(node.level - 1) * 16 + 5}px` }} onClick={() => { activate(node); focus(node.id) }}>
        <span className={`rb-disclosure${expanded.has(node.id) ? ' rb-expanded' : ''}`}>
          {node.kind === 'folder' && <Icon name="chevron" />}
        </span>
        <Icon name={node.kind === 'folder' ? 'folder' : 'file'} />
        <span className="rb-truncate">{node.title}</span>
      </button>
      <div className="rb-row-actions" onKeyDown={event => {
        if (event.key !== 'Escape' || !menu) return
        event.stopPropagation()
        setMenu(null)
        document.getElementById(`${treeId}-${node.id}-actions`)?.focus()
      }}>
        <button className="rb-icon-button" type="button" id={`${treeId}-${node.id}-actions`}
          aria-label={`Actions for ${node.title}`} aria-expanded={menu === node.id} tabIndex={node.id === tabStop ? 0 : -1}
          onClick={() => setMenu(menu === node.id ? null : node.id)}><Icon name="more" /></button>
        {menu === node.id && <div className="rb-menu" id={`${treeId}-${node.id}-menu`}>
          {node.kind === 'folder' && <>
            <button type="button" onClick={() => performAndClose({ action: 'create', kind: 'document', parentId: node.id })}>New document</button>
            <button type="button" onClick={() => performAndClose({ action: 'create', kind: 'folder', parentId: node.id })}>New folder</button>
          </>}
          <button type="button" onClick={() => performAndClose({ action: 'rename', node })}>Rename</button>
          <button type="button" onClick={() => performAndClose({ action: 'move', node })}>Move</button>
          <button className="rb-menu-danger" type="button" onClick={() => performAndClose({ action: 'delete', node })}>Delete</button>
        </div>}
      </div>
    </div>)}
  </div>
}
