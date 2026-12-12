# Rebase — Architecture

**Status:** Phase 1 frozen baseline · 5 December 2026 · second-review conditions incorporated (original sign-off: 26 November 2026)  
**Scope:** Horizontal scaling and collaboration architecture for the production implementation. Not an implementation specification or a claim of measured capacity.

![Rebase collaboration architecture](PHASE_1_ARCHITECTURE.svg)

## 1. Purpose and scope

Rebase is a real-time collaborative Markdown editor based on Matthew Weidner's centralized server-reconciliation algorithm, rather than OT or a black-box CRDT library. The objective is a correct, durable, horizontally scalable application that can be implemented and demonstrated within the portfolio project's constraints.

The synchronization PoC is the algorithmic baseline; its original [`PHASE_0_POC_SPEC.md`](../../../PHASE_0_POC_SPEC.md) remains unchanged. That document calls the PoC “Phase 1”; in the subsequent roadmap, **Phase 1 refers to the horizontal-scaling design** recorded here. The PoC's single-process assumptions, in-memory broadcast, reload-only recovery and other PoC-only limitations do not define the production implementation. Phase 2 will specify the production protocol and data model.

## 2. System structure

Use a modular Django monolith with independently runnable process roles, not separate microservice codebases. The frontend remains TypeScript, React, Vite, CodeMirror 6 and `articulated`; the backend remains Python, Django, ASGI and Django Channels. Preserve the cross-language `IdList` implementation and its tests.

| Component | Responsibility |
| --- | --- |
| Browser | Markdown editing, optimistic local changes, pending operations, reconciliation, WebSocket session |
| Django REST API | Ordinary HTTP requests for document/workspace management and other non-live application features |
| WebSocket gateway | Authenticate and authorize connections, route submissions, read committed operations, deliver them to clients, handle presence |
| Sequencer worker | Own logical shards, load canonical rooms, validate and serialize document operations, commit authoritative history |
| Background worker | Separate role for non-interactive jobs when needed; not an authoritative document writer |
| PostgreSQL | Authoritative ownership, operation history, snapshots, deduplication and application data; durable submission progress and committed watermarks |
| Valkey | Django Channels transport for submissions and direct results; Pub/Sub for disposable commit hints, access invalidation hints and ephemeral presence |

A gateway and a sequencer are separate Python process roles. They can run on the same machine or different machines, and can be scaled independently. A gateway is not the document's authoritative owner. Several gateways can serve clients editing the same document.

## 3. Core synchronization invariants

- One authoritative sequence of committed operations per document. There is no required global order across unrelated documents.
- One logical writer per document at a time. A worker can own many documents; a per-document lock serializes operations on each canonical room.
- Preserve the PoC's parallel text and `IdList` representation, stable element IDs, known tombstones, UTF-16 code-unit indexing and insertion-anchor semantics. Same-anchor inserts depend on authoritative server order.
- The client maintains confirmed server state, a FIFO of optimistic `pendingOps`, and `lastSeq`. Local state is the result of replaying pending operations on confirmed state. Replay never generates new element IDs.
- An accepted operation is durably committed before any authoritative acknowledgement or broadcast. The committed operation's per-document `seq` is assigned by the server, never by the client.
- A retry of an already committed operation must not apply it twice or allocate another sequence number. A stable authenticated editing-client identity and a durable per-client/document submission ordinal enforce ingress order independently of the transport. A newly accepted no-op delete still advances the sequence, as in the PoC.
- A missing sequence is never silently skipped. Recover the missing history or resynchronize before continuing to reconcile.

## 4. Logical sharding and ownership

### Shards and workers

Use **64 fixed logical shards** initially. Map a stable document ID deterministically to a shard using SHA-256 (the agreed design uses the first eight digest bytes interpreted as an integer, modulo 64). Phase 2 must pin the document-ID encoding and byte order in cross-language test vectors. Do not use a process-randomized hash or modulo the live worker count.

Document-to-shard mapping stays stable as workers join and leave. Shard-to-worker assignment is independent and mutable. For example, two workers may own 32 shards each and four may own 16 each; these are illustrative distributions, not throughput guarantees. A worker loads active rooms lazily, not every document belonging to its shards.

The scaling unit is the document (distributed via its shard). This is application-level sharding, not PostgreSQL partitioning. One heavily edited document remains constrained by one authoritative sequencer; adding workers primarily increases capacity across documents.

### Leases and fencing

PostgreSQL maintains an ownership record for each shard, logically containing `shard_id`, `owner_id`, `epoch` and `lease_expires_at`. Each sequencer process has a unique identity for its lifetime. Only sequencers hold shard leases; gateways, API processes and background workers do not.

- A lease establishes temporary ownership and is renewed by the current owner using the database clock. A missing renewal permits another worker to take over after expiry.
- Acquiring ownership advances the fencing epoch. A stale owner cannot commit new operations after ownership changes, even if it resumes after a pause.
- The operation transaction must validate ownership, epoch and lease validity under a guard that serializes with ownership changes. A standalone preflight check is insufficient. Use `SELECT ... FOR SHARE` on the shard ownership row (not `FOR KEY SHARE`), then check owner, epoch and expiry using `clock_timestamp()` **after** acquiring the lock. Hold the lock through commit; takeover, lease renewal and release update the same row and conflict with the guard. Acquire/renew/release must check the appropriate identity, epoch and expiry under the row lock; an expired owner cannot renew its old epoch. A guarded transaction admitted before expiry may finish after expiry, but takeover must wait for it to finish; expiry is not a hard commit deadline. Bound transaction and lock duration; Phase 2 must specify SQL, lock order, isolation, timeout and failure tests.
- Loss of ownership stops authoritative sequencing for that shard. A replacement reconstructs canonical rooms from durable state on demand.

Initial lease timing discussed: 15-second lifetime, renewal every 5 seconds, expired-lease discovery approximately every 2 seconds. These are **provisional defaults**, not tested recovery SLAs; transfer and failover also depend on transaction completion, scheduling and state loading.

### Membership-based rebalancing

Automatically rebalance when sequencer membership changes, distributing shard counts approximately evenly. This is **not load-aware balancing**. Equal shard counts need not mean equal load.

Workers register their process identity and heartbeat; membership is a liveness hint, not write authority. Keep the coordinator inside the sequencer role (no new service). Use a PostgreSQL transaction-scoped advisory lock to serialize short assignment-planning transactions. Read a consistent live membership view using the database clock, stabilize changes briefly, and calculate a deterministic quota of floor(64/N) or ceil(64/N) shards per eligible worker (N is the live worker count; if zero, wait). Prefer retaining existing assignments up to quota, then distribute unassigned/excess shards deterministically. Persist a target owner per shard and an assignment generation; workers reconcile actual ownership toward the target. Do not hold the planning lock during room drain, replay or network I/O.

The target is not authority: an existing owner can finish guarded work until release or expiry; only a valid actual lease/epoch authorizes commits. For planned transfers, acquire against the latest target under the same shard row lock and prevent the old owner from reclaiming a shard assigned elsewhere. **Expired-lease failover is independent of the planner:** any eligible live sequencer may claim an expired lease (or recover an orphaned unowned shard) if the target is absent or no longer live, or after a short bounded grace period even if the target appears live but has not claimed it. Check eligibility and expiry atomically under the ownership row lock; advance the epoch. A fallback owner may serve until a later planned transfer; do not revoke it merely for deviating from the target. Membership expiry must be no longer than the lease lifetime, and membership stabilization must not delay emergency acquisition. Replan using current membership; cap the number of shard-owning workers at 64 (additional workers may be idle). Phase 2 must pin the membership expiry, target publication/claim SQL, churn handling and progress guarantees. Quotas alone do not implement rebalancing.

For a planned transfer, the old owner stops admitting new work for the selected shard, finishes in-flight commits and releases ownership. The designated new owner acquires a new epoch, loads rooms as needed, and resumes processing. Gateways refresh routing; clients retry unresolved operations. Ownership changes must not let the old worker immediately reacquire a shard intended for another worker. If the old owner dies, lease expiry and fencing provide the safe takeover path.

Automatic crash failover and automatic membership-based rebalancing are both in scope. Keep an administrative/manual reassignment fallback. Load-aware balancing is deferred.

## 5. Operation lifecycle

### Ingress: browser → gateway → sequencer

1. The browser applies edits optimistically, generates stable element IDs immediately and appends to `pendingOps`. Assign the wire `opId` and next monotonically increasing `submissionSeq` per logical editing client/document when the head is first prepared for transmission, before any send attempt; freeze its payload, IDs, ordinal and `opId` from that point, including across ambiguous sends and retries. The logical client identity is server-issued or server-bound to an authenticated user and survives a recoverable reconnect; it is not a socket ID or an untrusted `senderId`. Separate tabs get separate identities by default. Resume must prove identity binding; a new identity must not silently replace one with unresolved pending edits.
2. The gateway authenticates and authorizes the connection, stamps trusted identity and document context, and finds the current owner using its locally cached PostgreSQL routing table. The cache is a routing hint, never proof of authority. Include a request correlation ID and a reply channel/connection generation so late replies cannot affect another connection.
3. Forward via a **process-addressed** Valkey-backed Django Channels channel. Channels provides at-most-once delivery; expiry, capacity errors, local buffer drops and stale routes are ordinary cases. Sending successfully is not a commit. For v1, use **one unresolved submitted operation per logical client/document** (stop-and-wait): only send the FIFO head, retry it with identical identity, ordinal, `opId` and content until its committed echo or consistent resync confirms it. Typing remains optimistic; subsequent edits wait locally. **Coalesce compatible adjacent unsent edits** to reduce RTT-limited backlog: merge chained inserts only when the next anchor is the previous run’s final ID and both runs use the same bunch with contiguous counters; merge consecutive deletes by combining target IDs where equivalent. Preserve original element IDs, operation dependency order, tombstones and optimistic replay semantics; never merge mixed operation types, cancel insert/delete pairs, cross the transmitted head, or exceed payload bounds. Leave incompatible edits separate. Phase 2 must define the coalescing/replay rules and test state equivalence; this is client-side coalescing, not pipelining or database transaction batching. A direct committed result may trigger catch-up, but does not remove the pending head or advance the confirmed document sequence. Bounded pipelining is deferred pending latency/throughput measurements.
4. Under the per-document lock and inside the guarded transaction, the sequencer verifies current authority and access and checks that `room.seq` equals the durable document watermark for its current ownership epoch before deciding any authoritative submission outcome, including duplicates, gaps and terminal semantic rejections. A stale or inconsistent room is discarded/reloaded and yields a retryable `not_owner` or `temporarily_unavailable`, not an authoritative rejection. Then check durable deduplication and the client submission ordinal, validate anchors/IDs, and assign `nextSeq = room.seq + 1`. The PoC's same-socket reference rule is replaced by authenticated stable editing identity and canonical known-ID validation; a retry or missing predecessor is not automatically a protocol violation. Validate new element ID ownership/uniqueness; do not allow reconnect to regenerate IDs for pending operations.
5. Commit the operation, document watermark, deduplication record and last accepted client submission ordinal atomically with fencing and authorization. Set the watermark explicitly to `nextSeq` using a conditional update (`WHERE document_id = ... AND committed_seq = room.seq`) and assert exactly one row was updated; enforce uniqueness of `(document_id, seq)` independently. Never blindly increment the durable watermark to mask a stale room. A failed assertion rolls back the entire transaction and forces room recovery. Keep the ownership guard; the sequence assertion does not replace it. Use one transaction per accepted operation; persistence batching is deferred. Update the in-memory room consistently with that result; after a failed or ambiguous commit, resolve from durable state or discard/reload the room before further sequencing.
6. After a known successful commit, send a best-effort direct result and publish a best-effort Valkey Pub/Sub commit hint. Neither is a durable write; failure to send either must not turn a successful commit into a rejection. No uncommitted state may be acknowledged or broadcast. Keep post-commit hint/reply network I/O outside the room lock and bound hint/reply work; a timeout or dropped hint is safe.

**Durable ingress guard:** scope the dedup key to `(document_id, authenticated_editing_client_id, opId)`; bind the client identity to its user and verify identical original operation content and ordinal on retries. Store unique `(document_id, editing_client_id, submissionSeq)` and last accepted ordinal (or derive equivalently from the durable log). Start at 1. Check authorization and fencing first; then exact deduplication before semantic ID checks. An exact retry returns its original committed `seq`. Reuse of an ID or ordinal with different content is a conflict. Only the next ordinal can be newly committed; a higher ordinal returns a retryable gap with the expected ordinal and makes no mutation. An older ordinal without a matching durable receipt is not accepted as new. Unknown anchors after the predecessor guard passes are invalid unless the server detects an inconsistent room, in which case reload/recover rather than blame the client. Do not consume an ordinal on a rejection. Terminal rejection freezes the dependent suffix; preserve the local draft and resynchronize or explicitly abandon that editing session. Never skip a rejected predecessor. This guard also protects against overlapping old/new sockets, late retries and incorrect clients.

Keep process-addressed routing rather than introducing shard-addressed queues: a stale shard consumer could still consume and lose work, so removing the routing cache would not remove retry/fencing requirements. The exact envelope, authentication binding, terminal-error and retry state machine belong in Phase 2. The durable receipt/ordinal history is retained in the baseline; do not prune it without a protocol that preserves retry safety.

### Direct submission results: sequencer → gateway → originating browser

Use the same Channels transport in reverse, with an explicit reply address and request correlation. A result is not an ordered document event and never advances `lastSeq`. Gateway-generated errors (such as `ChannelFull`) follow the same client result contract. All WebSocket sends go through the single writer; control frames may interleave with document events without reordering them. A lost result is handled by timeout, catch-up and retry of the original head, never by assuming rejection. Ignore obsolete connection generations and correlate delayed results to the unresolved submission; an authoritative committed echo supersedes stale errors for that submission, including delayed terminal results; never undo a confirmed edit on a late error.

| Result | Meaning / action |
| --- | --- |
| `committed` / `duplicate` | Durable receipt with original document `seq`; trigger catch-up if echo has not arrived |
| `not_owner` | Refresh route and retry identical submission |
| `submission_gap` | Retry/reconcile from expected ordinal; do not forward a dependent suffix |
| `temporarily_unavailable` / `overloaded` | Back off; ambiguous commit is unresolved, not a terminal rejection |
| `invalid_operation` / `identity_conflict` | Stop sending dependent edits; preserve draft and resync; close for a genuine protocol violation where appropriate |
| `permission_denied` | Stop editing/delivery as authorized, close or resync; preserve unsent local draft |

### Fanout: commit hint → gateway → PostgreSQL log → browsers

**Review revision:** replace transactional PostgreSQL `LISTEN/NOTIFY` with **post-commit Valkey Pub/Sub hints plus ordered PostgreSQL log reads**. Keep PostgreSQL as the sole authoritative operation history. No Valkey Streams, ordered publisher, external outbox or separate publication worker. A hint contains only a document ID and optionally its committed watermark; it is disposable, unordered and not a trusted operation or authorization assertion. Publish only after commit succeeds. Use a per-document channel namespace for targeted hints initially; each gateway subscribes for its locally active documents. Presence and access invalidation use distinct namespaces. Verify subscription churn and read amplification in the benchmark.

Reason: PostgreSQL's notification commit path serializes notifying transactions with a global exclusive notification lock; its impact on Rebase is unmeasured. A post-commit hint avoids that path, and polling was already required for lost final notifications. Pub/Sub may lose the hint between commit and publish, on disconnect or due to overload. This is intentionally harmless to correctness. A Valkey outage can delay immediate hints, but gateways can still recover committed history directly from PostgreSQL if authorization and DB access remain available.

Conceptual catch-up query (not final schema):

```sql
SELECT ... FROM document_operations
WHERE document_id = :document_id AND seq > :last_read_seq
ORDER BY seq
LIMIT :page_size;
```

Each gateway serializes catch-up and live delivery for a given document. Coalesce hints into bounded per-document wake-ups, use bounded reads, and treat the DB watermark as authoritative. Independently poll committed watermarks for all active documents, even if no hint arrives; batch checks where useful, with a bounded cadence and jitter. A missing final hint in a quiet document must be recovered. Duplicate, stale and out-of-order hints (including hints from a previous owner for already committed history) are harmless. A DB result advances a delivery cursor only after the corresponding contiguous operations have been safely admitted for delivery; isolate connections with their own cursors and bounded outgoing FIFOs, and disconnect a connection that cannot keep up rather than skipping its history. `lastSeq` at the browser means actually reconciled, not queued/sent by gateway. Each connection has a single writer coroutine. Fanout includes the originating client. No slow browser may block the sequencer or another connection.

### Join, reconnect and full resynchronization

Subscribe/register the document for periodic catch-up before obtaining a baseline. Read a consistent snapshot at N and a bounded authoritative high-water mark H from PostgreSQL; deliver snapshot plus contiguous tail through H in order, then catch up from H+1 using the same serialized delivery machinery. If there is no snapshot, use the initial state. The browser can reconstruct the state using the existing `applyOp`; gateways do not need a canonical room. A reconnect may instead request history after its last confirmed sequence. Do not rely on hint arrival to close the join race. Keep the connection in initialization until the handoff is complete; account for concurrent live reads using per-connection delivery state and bounded buffering or DB catch-up. On full resync, reconcile durable receipts for pending operations against the **same baseline** (only remove the committed prefix included through H, not later commits), then replay the remaining pending suffix with original IDs. Resolve receipts beyond H through ordered catch-up. Pause fresh submissions during resync. Exact message framing, read isolation, receipt handoff and buffer bounds are Phase 2 requirements.

### Presence

Presence is ephemeral and separate from authoritative history. Use Valkey Pub/Sub, throttling/coalescing and expiry. Carry stable cursor anchors and the sender's confirmed document sequence. If the receiver is behind or an anchor is unknown (including a sender's optimistic uncommitted ID), drop the update or retain only the latest bounded update until resolvable; v1 prefers dropping. Never call `indexOf` on an unknown ID. Presence uses no document sequence numbers and does not become a durable operation. Refresh presence periodically while connected so a dropped final update is not permanent; TTL clears stale state.

### Security boundary

Authenticate sessions at the gateway and check document permissions on join and submission. Stamp trusted internal identity instead of accepting a browser's `senderId`; authorize resumes and bind replies to their origin. The sequencer must recheck write permission against authoritative access data in its commit transaction; Phase 2 defines the permission/revocation locking contract so an admitted write and a revocation have a well-defined order. Do not trust Valkey as an authorization oracle. Publish best-effort invalidation hints on access changes, revalidate active gateway permissions periodically (including during Valkey outages), and stop delivery/close affected sockets and discard queued unsent document frames when revocation is observed. Pin a maximum revalidation interval, fail closed when required checks cannot run, and document that previously delivered data cannot be revoked and in-flight bytes cannot be recalled. Do not promise instantaneous read revocation via an asynchronous hint.

Valkey and PostgreSQL are private services, never directly browser-accessible. Require authenticated service connections, TLS where traversing networks, restricted network reachability and least-privilege credentials/ACLs. Valkey is a trusted internal write-path transport: a compromised producer could forge envelopes, so restrict which processes can publish them and validate all envelopes at the sequencer. Apply payload, ID and rate bounds; do not trust hints or client claims to bypass permission checks. Exact ACLs, session policy and access schema are Phase 2/deployment tasks.

## 6. Persistence and recovery

PostgreSQL is the source of truth. In-memory rooms, gateway caches and Valkey messages are reconstructible or transient.

| Logical record | Contents / purpose |
| --- | --- |
| Document | Identity, persisted shard ID, metadata and current committed sequence; access/tree schema to be specified |
| Operation log | Document ID, authoritative `seq`, stable `opId`, authenticated editing-client identity, `submissionSeq`, original operation data; ordered replay and deduplication |
| Editing client / submission progress | Authenticated identity binding and durable last accepted submission ordinal; receipt mapping can be backed by the operation log |
| Snapshot | Document ID, snapshot `seq`, canonical text, serialized `IdList` including tombstones, creation time and format version |
| Shard ownership | Owner identity, fencing epoch and lease expiry |
| Worker membership | Live worker identities and heartbeat information for rebalancing |

A snapshot is a consistent canonical checkpoint at sequence N, not just Markdown text, a user-facing version history or a database backup. To recover a room, load its latest snapshot and replay committed operations with `seq > N` in order. An empty/initial document is the baseline when no checkpoint exists. This supports restart, takeover, eviction and full client resynchronization without replaying an entire lifetime of edits.

Prefer a simple operation-count snapshot trigger initially. Thresholds, serialization, retention and snapshot consistency are Phase 2 decisions. Storage must round-trip the existing UTF-16 representation, including lone surrogate units and NUL. Baseline: raw UTF-16LE `bytea` for snapshot text and inserted content (Python `surrogatepass`); use ASCII-safe validated ID metadata and JSON only for compatible fields, or encode binary payloads as base64 where needed. Ordinary PostgreSQL `text` / `jsonb` cannot represent all such values. Phase 2 pins the exact schema and cross-language codec, including Channels/Pub/Sub transport encoding where necessary; do not assume a serializer handles lone surrogates. Preserve code units, not normalized text. Snapshots alone do not authorize pruning history, dropping deduplication records or garbage-collecting tombstones.

### Two recovery primitives

| Failure | Recovery behavior |
| --- | --- |
| Ingress message lost, stale route, missing acknowledgement | Refresh routing as needed; retry the same operation ID in submission order; deduplicate durably |
| Sequencer crash or lease loss | Stop stale commits; take over after safe release/expiry; recover rooms; retry unresolved submissions |
| PostgreSQL unavailable | Stop authoritative commits; recover durable state before resuming |
| Valkey unavailable | Pause/retry submissions and direct replies; immediate hints, presence and access invalidations may be unavailable; committed fanout and access revalidation continue via PostgreSQL polling if healthy |
| Commit hint missed, publisher dies or subscriber disconnects | Read missing committed history in sequence order; periodically check watermarks and restore subscriptions |
| Gateway crash or slow connection | Reconnect, recover from last confirmed sequence or a consistent snapshot, then resume/retry pending edits |
| Duplicate committed delivery | Suppress already-applied sequences without applying twice; never skip a missing sequence |

The two fundamental recovery mechanisms are **retry submission using the original `opId`** and **catch up using the last confirmed document sequence**. Client pending edits must be retained during recoverable disconnects, within configured bounds. Design for the provisional lease-expiry + detection + room-load window, not just typical RTT; display unsynced/reconnecting state immediately and stop accepting new collaborative edits at the configured bound while preserving the local draft (offer local copy/export if recovery is not possible). No unbounded offline queue or promise of a fixed recovery time. Full resync must distinguish pending operations already included in the snapshot from genuinely uncommitted ones. Crash-proof/offline-first browser persistence is not a v1 guarantee.

## 7. Backpressure and isolation

Use bounded ingress buffers, bounded per-connection outgoing FIFOs and bounded client pending work. Define count/byte/age limits and retry timing in Phase 2. Do not silently drop durable document operations. Apply backpressure or return a retryable failure at ingress; channel expiry, loss and `ChannelFull` do not imply rejection; disconnect an individual slow client if its outgoing queue cannot keep up, allowing it to catch up later. Coalesce or drop obsolete presence updates. Use bounded retries with backoff and avoid unbounded read/fanout work. Correctness takes precedence over availability.

## 8. Deployment and scaling

Continue using the existing Nix/direnv development environment. Develop and test application roles independently before making Kubernetes part of deployment. Containerize the backend; the API, gateway, sequencer and background worker can share one image with different startup commands. Deploy them as independently scalable Kubernetes workloads when applicable.

**Deployment direction:** AWS only. Prefer a low-cost K3s-on-EC2 showcase cluster; validate locally with Kubernetes first. A temporary EKS demonstration is optional, not required. Choose the exact AWS topology, sizing, networking, TLS, storage, backups, observability and budget safeguards in later phases. A single-node cluster is not machine-level HA; multiple pods on it do not create extra physical capacity.

| Pressure | Scaling response |
| --- | --- |
| HTTP requests | More API replicas |
| Concurrent WebSockets / network or memory pressure | More gateway replicas; existing connections remain on their original gateway until disconnected |
| More actively edited documents | More sequencer replicas; membership-based rebalancing distributes shard ownership |
| Job backlog | More background workers if that role is needed |
| Database bottleneck | Measure/optimize queries and connection usage, then scale PostgreSQL appropriately |
| Routing/presence bottleneck | Scale Valkey independently when justified |
| Node capacity exhausted | Add or resize nodes; increasing pod count alone cannot create capacity |

Start with one gateway and one sequencer for ordinary development and at least two of each for distributed integration tests. Use manual Kubernetes replica scaling for the baseline demonstration; basic HPA is optional. When sequencers join or leave, Rebase automatically rebalances shard ownership. Kubernetes manages process lifecycle, not document ownership or fencing. Keep node provisioning, stateful HA and workload-aware migration outside the baseline.

## 9. Validation / Phase 1 design acceptance criteria

The second review cleared Phase 2 subject to three conditions, incorporated above. Phase 1 design is frozen; implementation and these tests are still pending. Preserve the existing PoC unit, differential, property, Unicode and convergence tests and extend them with:

- Multiple gateways serving the same document: clients converge with identical contiguous committed history; independent documents are sequenced by different workers.
- Dependent client edits retain ingress order across lost/expired ingress, `ChannelFull`, stale routes, overlapping reconnects and retries; use a fault-injecting client to force a higher ordinal to arrive first and verify gap (not fatal unknown anchor). Test coalesced versus original unsent edits for equivalent replay, contiguous IDs, payload limits, immutable transmitted heads, and realistic RTT typing bursts. Repeated `opId` with identical payload never causes a second commit; mismatched payload/ordinal conflicts. Lose direct replies, distinguish retryable vs terminal outcomes, and verify ordered echoes alone advance confirmed state.
- Kill a sequencer before commit, after commit and before any client receives the result; replacement reconstructs the exact committed state. A stale owner cannot commit or issue a terminal semantic rejection based on a stale room after takeover; inject a room/watermark mismatch and assert the entire transaction rolls back and the room is recovered. Failed/ambiguous transactions do not leak speculative canonical state.
- Scale from two sequencers to four and back; automatic membership rebalancing transfers only needed shards, preserves single-writer safety and eventually covers all 64 shards. Test overlapping joins/leaves, a crash during transfer and expired ownership with a stale or nonresponsive target while the planner is delayed.
- Drop, duplicate and reorder hints; kill a sequencer after commit but before hint/reply; miss the final edit in a quiet document, reconnect a subscriber, and join during live edits. Catch-up and initialization remain contiguous. Test receipt reconciliation against the same snapshot/tail baseline while commits continue.
- Slow client isolation and bounded queues; reconnect with pending dependent edits and recover without loss or duplicate application. Validate consistent snapshot + tail equivalence.
- Verify unknown/optimistic presence anchors do not throw; reject forged identities/resume tokens; revoke access during queued submissions/delivery with lost invalidation hints; test UTF-16LE round trips for lone surrogates, NUL, emoji and tombstones.
- Interrupt PostgreSQL and Valkey separately; verify safe recovery and the absence of acknowledged edit loss. If deploying on Kubernetes, demonstrate pod restart and replica scaling.
- Early Phase 2 spike: pin the actual PostgreSQL/Valkey/Channels versions and compare concurrent per-document writes with no notification, transactional NOTIFY and post-commit Pub/Sub (same data, writer/listener counts, commit/fencing settings, machine). Measure throughput, p95/p99 commit latency, lock waits, gateway catch-up latency and DB read load at multiple subscriber counts. Also benchmark merged stop-and-wait submission throughput and pending backlog at realistic RTT, 64 ownership rows under renewals, recovery time and memory for multiple documents and a hot document. Pub/Sub is the baseline, not contingent on a speculative benchmark result; revisit only on evidence. Publish measured limits, not hypothetical capacity claims.

## 10. Handoff to Phase 2

This document locks the architecture, not the database DDL, network message schema or exact process implementation. Next specify: document/workspace tree and access model, operation and snapshot schema, safe UTF-16 encoding, lease/fencing SQL, membership coordination, hint/poll and initial-sync handoff, durable ingress ordinal and direct result protocol, deduplication/reconnect protocol, bounds and rate limits, undo/redo and live Markdown/editor behavior. Authentication/session security, deployment details and operational safeguards also need their own implementation decisions.

See [`PHASE_1_FUTURE.md`](PHASE_1_FUTURE.md) for explicitly deferred scope. Do not introduce those enhancements by default; revisit them only when a requirement or measured bottleneck justifies the change.

## 11. Review references (behavior, not Rebase benchmarks)

- [PostgreSQL notification implementation](https://doxygen.postgresql.org/async_8c_source.html) (`PreCommit_Notify`, global serialization).
- [Channels channel-layer contract](https://channels.readthedocs.io/en/stable/channel_layer_spec.html) and [channels_redis configuration/source](https://github.com/django/channels_redis) (at-most-once, capacity, expiry).
- [Valkey Pub/Sub delivery semantics](https://valkey.io/topics/pubsub/).
- PostgreSQL [row locks](https://www.postgresql.org/docs/19/explicit-locking.html), [clock semantics](https://www.postgresql.org/docs/19/functions-datetime.html), and [JSON encoding constraints](https://www.postgresql.org/docs/17/datatype-json.html).

These sources establish behavior; deployed versions and actual performance remain unverified. The [review handover](PHASE_1_HANDOVER.md) records both review dispositions and the outstanding Phase 2 checklist.
