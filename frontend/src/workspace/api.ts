import type { components } from './schema'

type Schemas = components['schemas']

export type Folder = Schemas['Folder']
export type OwnedDocument = Schemas['TreeDocument']
export type DocumentDetail = Schemas['DocumentDetail']
export type WorkspaceTree = Schemas['WorkspaceTree']
export type SharedDocument = Schemas['SharedListItem']
export type GrantRole = Schemas['GrantRole']
export type Grant = Schemas['GrantListItem']

export interface Account {
  id: string
  username: string
  email: string
  workspaceId: string
}

export class ApiError extends Error {
  readonly status: number
  readonly code: string

  constructor(status: number, problem: Schemas['Error']) {
    super(problem.message)
    this.name = 'ApiError'
    this.status = status
    this.code = problem.code
  }
}

async function get<T>(route: string, init: RequestInit = {}): Promise<T> {
  const response = await fetch(`/api/v1${route}`, { credentials: 'same-origin', ...init })
  if (!response.ok) {
    const payload: unknown = await response.json().catch(() => null)
    if (typeof payload === 'object' && payload !== null && 'code' in payload
        && 'message' in payload && typeof payload.code === 'string' && typeof payload.message === 'string') {
      throw new ApiError(response.status, { code: payload.code, message: payload.message })
    }
    throw new ApiError(response.status, { code: 'request_failed', message: 'The request could not be completed.' })
  }
  if (response.status === 204) return undefined as T
  return await response.json() as T
}

export async function readCsrfToken(): Promise<string> {
  return (await get<{ csrfToken: string }>('/auth/csrf')).csrfToken
}

async function write<T>(method: 'POST' | 'PUT' | 'PATCH' | 'DELETE', route: string, body?: object): Promise<T> {
  const token = await readCsrfToken()
  return get<T>(route, {
    method,
    headers: { 'Content-Type': 'application/json', 'X-CSRFToken': token },
    body: body === undefined ? undefined : JSON.stringify(body),
  })
}

const documentPath = (id: string) => `/documents/${encodeURIComponent(id)}`
const folderPath = (id: string) => `/folders/${encodeURIComponent(id)}`
const paging = (cursor?: string | null) => cursor ? `?cursor=${encodeURIComponent(cursor)}` : ''

export const workspaceApi = {
  account: (signal?: AbortSignal) => get<Account>('/auth/me', { signal }),
  signIn: (credentials: { username: string; password: string }) => write<Account>('POST', '/auth/login', credentials),
  signUp: (credentials: { username: string; email: string; password: string; turnstileToken: string }) => (
    write<Account>('POST', '/auth/signup', credentials)
  ),
  signOut: () => write<void>('POST', '/auth/logout'),
  tree: (signal?: AbortSignal) => get<WorkspaceTree>('/workspace/tree', { signal }),
  shared: (cursor?: string | null, signal?: AbortSignal) => (
    get<Schemas['SharedList']>(`/documents/shared${paging(cursor)}`, { signal })
  ),
  document: (id: string, signal?: AbortSignal) => get<DocumentDetail>(documentPath(id), { signal }),
  createDocument: (body: Schemas['DocumentCreate']) => write<Schemas['OwnedDocument']>('POST', '/documents', body),
  updateDocument: (id: string, body: Schemas['PatchedDocumentPatch']) => (
    write<Schemas['OwnedDocument']>('PATCH', documentPath(id), body)
  ),
  deleteDocument: (id: string) => write<void>('DELETE', documentPath(id)),
  createFolder: (body: Schemas['FolderCreate']) => write<Folder>('POST', '/folders', body),
  updateFolder: (id: string, body: Schemas['PatchedFolderPatch']) => write<Folder>('PATCH', folderPath(id), body),
  deleteFolder: (id: string) => write<void>('DELETE', folderPath(id)),
  grants: (id: string, cursor?: string | null, signal?: AbortSignal) => (
    get<Schemas['GrantList']>(`${documentPath(id)}/permissions${paging(cursor)}`, { signal })
  ),
  user: (username: string) => get<Schemas['UserLookup']>(`/users/lookup?username=${encodeURIComponent(username)}`),
  setGrant: (id: string, userId: string, role: GrantRole) => (
    write<Schemas['Grant']>('PUT', `${documentPath(id)}/permissions/${encodeURIComponent(userId)}`, { role })
  ),
  removeGrant: (id: string, userId: string) => (
    write<void>('DELETE', `${documentPath(id)}/permissions/${encodeURIComponent(userId)}`)
  ),
}

export function errorMessage(error: unknown): string {
  return error instanceof ApiError ? error.message : 'Could not connect. Try again.'
}
