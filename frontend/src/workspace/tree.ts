import type { Folder, WorkspaceTree } from './api'

export interface NodeEntry {
  id: string
  title: string
  kind: 'folder' | 'document'
  parentId: string | null
}

export interface VisibleNode extends NodeEntry { level: number }

export function nodesIn(tree: WorkspaceTree): NodeEntry[] {
  return [
    ...tree.folders.map(folder => ({ id: folder.id, title: folder.name, kind: 'folder' as const, parentId: folder.parentId })),
    ...tree.documents.map(doc => ({ id: doc.id, title: doc.title, kind: 'document' as const, parentId: doc.folderId })),
  ]
}

export function visibleNodes(nodes: readonly NodeEntry[], expanded: ReadonlySet<string>): VisibleNode[] {
  const byParent = new Map<string | null, NodeEntry[]>()
  for (const node of nodes) {
    const siblings = byParent.get(node.parentId)
    if (siblings) siblings.push(node)
    else byParent.set(node.parentId, [node])
  }
  const visible: VisibleNode[] = []
  const visit = (parentId: string | null, level: number) => {
    for (const node of byParent.get(parentId) ?? []) {
      visible.push({ ...node, level })
      if (node.kind === 'folder' && expanded.has(node.id)) visit(node.id, level + 1)
    }
  }
  visit(null, 1)
  return visible
}

export function folderPath(folders: ReadonlyMap<string, Folder>, id: string | null): Folder[] {
  const path: Folder[] = []
  let next = id
  while (next !== null) {
    const folder = folders.get(next)
    if (!folder) break
    path.unshift(folder)
    next = folder.parentId
  }
  return path
}
