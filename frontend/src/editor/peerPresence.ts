import { bounds, type ServerFrame, type WireId } from '../protocol/v2'
import type { DurableState } from './durableState'

type PresenceFrame = Extract<ServerFrame, { type: 'presence' }>

export interface PeerPresence {
  presenceId: string
  displayName: string
  color: string
  anchor: number
  head: number
}

interface Peer {
  revision: number
  retainUntil: number
  visible: { frame: PresenceFrame; expires: number } | null
}

export function knownCursor(state: DurableState, id: WireId | null): boolean {
  return id === null || state.confirmed.idList.isKnown(id)
}

export class PeerPresenceTracker {
  private readonly peers = new Map<string, Peer>()
  private timer: ReturnType<typeof setTimeout> | undefined
  private readonly state: () => DurableState
  private readonly notify: (peers: readonly PeerPresence[]) => void
  private readonly now: () => number
  private readonly monotonicNow: () => number

  constructor(
    state: () => DurableState,
    notify: (peers: readonly PeerPresence[]) => void,
    now: () => number,
    monotonicNow: () => number,
  ) {
    this.state = state
    this.notify = notify
    this.now = now
    this.monotonicNow = monotonicNow
  }

  receive(frame: PresenceFrame): void {
    const remaining = frame.expiresAt === 1 ? 0 : frame.expiresAt - this.now()
    if (remaining < 0 || remaining > 2 * bounds.presenceTtlMs) return
    const previous = this.peers.get(frame.presenceId)
    if (previous && frame.revision <= previous.revision) return
    if (!previous && this.peers.size >= bounds.presencePeers) return

    const state = this.state()
    const now = this.monotonicNow()
    const valid = frame.confirmedSeq <= state.lastSeq
      && knownCursor(state, frame.anchor) && knownCursor(state, frame.head)
    const visible = remaining <= 0 ? null : valid
      ? { frame, expires: now + Math.min(remaining, bounds.presenceTtlMs) }
      : previous?.visible ?? null
    this.peers.set(frame.presenceId, {
      revision: frame.revision, visible, retainUntil: now + bounds.presenceTtlMs,
    })
    this.schedule()
    if (visible !== (previous?.visible ?? null)) this.project()
  }

  project(): void {
    if (this.peers.size === 0) return
    const { local } = this.state()
    const now = this.monotonicNow()
    const rows: PeerPresence[] = []
    for (const { visible } of this.peers.values()) {
      if (visible === null || visible.expires <= now) continue
      const { anchor, head, presenceId, displayName, color } = visible.frame
      rows.push({
        presenceId, displayName, color,
        anchor: local.idList.cursorIndex(anchor, 'left'),
        head: local.idList.cursorIndex(head, 'left'),
      })
    }
    this.notify(rows)
  }

  clear(): void {
    clearTimeout(this.timer)
    const visible = [...this.peers.values()].some(peer => peer.visible !== null)
    this.peers.clear()
    if (visible) this.notify([])
  }

  private schedule(): void {
    clearTimeout(this.timer)
    let next = Infinity
    for (const peer of this.peers.values()) {
      next = Math.min(next, peer.retainUntil, peer.visible?.expires ?? Infinity)
    }
    if (next === Infinity) return
    this.timer = setTimeout(() => {
      const now = this.monotonicNow()
      let changed = false
      for (const [identity, peer] of this.peers) {
        if (peer.visible !== null && peer.visible.expires <= now) {
          changed = true
          peer.visible = null
        }
        if (peer.retainUntil <= now) this.peers.delete(identity)
      }
      this.schedule()
      if (changed) {
        if (this.peers.size === 0) this.notify([])
        else this.project()
      }
    }, Math.max(1, next - this.monotonicNow()))
  }
}
