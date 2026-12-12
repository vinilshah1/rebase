# Rebase — Phase 1 review record and Phase 2 handover

**Date:** 5 December 2026  
**Status:** Second review complete; three conditions incorporated into the frozen architecture.
**Goal:** Carry the accepted design and remaining implementation checklist into Phase 2. The first-review material below is historical; no third review is required.

## Context and source of truth

Rebase is a portfolio-oriented real-time collaborative Markdown editor using Matthew Weidner's centralized server reconciliation, TypeScript/React/Vite/CodeMirror 6 with `articulated`, and Django/ASGI/Channels with a Python IdList port. The working single-process PoC is on the `poc` branch; its spec is historical, not the production protocol. The project targets AWS, preferably a modest K3s-on-EC2 showcase; there is a limited AWS credit budget and a desire to ship quickly. The developer wants to preserve the interesting distributed-system features without expanding scope further.

Read the supplied files in this order:

1. `PHASE_1_ARCHITECTURE.md` — **revised** target architecture, including invariants and review corrections.
2. `PHASE_1_ARCHITECTURE.svg` — revised collaboration data paths, not a full deployment or security diagram. Grouped arrows apply to every relevant gateway/worker, and the gateway-side fanout box is logic inside each gateway, not another process.
3. `PHASE_1_FUTURE.md` — updated deferred work and unresolved baseline decisions.
4. `PHASE_0_POC_SPEC.md` — unchanged PoC algorithm, data representation and tests. Its Phase 1 label refers to the PoC, not this architecture-design phase.

Weidner's algorithm, stable element IDs, tombstones and UTF-16 indexing are to remain unchanged. Do not substitute OT/CRDTs or redesign the product unless there is a demonstrated correctness blocker. The revised documents describe a proposed production design, not tested or deployed code.

## Disposition of your first review

| Finding in your review | Change in revised architecture | Remaining verification |
| --- | --- | --- |
| Transactional NOTIFY serializes notifying commits | Replace with **post-commit Valkey Pub/Sub hints**, per-document namespace initially; PostgreSQL ordered log + periodic watermark polling are authoritative. No Streams, external outbox or separate publication worker. | Pin deployed versions; early comparison of no-notify, NOTIFY and Pub/Sub with concurrent documents and realistic subscriber counts. No performance claims yet. |
| At-most-once Channels can lose dependent ingress | Stable authenticated logical client identity, durable per-client/document `submissionSeq`, atomic receipt + ordinal + op commit; **stop-and-wait** one unresolved head per client/document; optimistic typing continues. Gap, duplicate, conflict and terminal errors separated. | Phase 2 message/state machine, reconnect identity binding, loss/reroute tests, RTT/backlog benchmark. |
| Shard-addressed queue alternative | **Not adopted.** Keep process-addressed Channels and 64-entry routing cache; stale consumers could still dequeue and lose ops. | Check whether this retained choice causes an actual correctness blocker given fencing and retry. |
| No rejection/response path | Direct reverse Channels messages correlated to the originating connection generation; explicit status taxonomy; committed result only after commit, never advances confirmed doc sequence. | Verify delayed/lost results, ambiguous commit, terminal failure and client suffix recovery. |
| Fencing lock / clock | `FOR SHARE` and `clock_timestamp()` after lock acquisition; takeover/renewal update the same row. Admitted commit may finish after expiry, but before ownership transfer; bound lock duration. | SQL/lock-order and concurrency tests, contention benchmark. |
| Presence skew | Stable anchors + sender confirmed seq; drop behind/unknown anchors, including optimistic uncommitted IDs; refresh/TTL. | Test unknown ID never reaches indexOf. |
| Rebalancing scope | Keep automatic membership-based, not load-aware. In-process planner serialized with a short PG advisory transaction lock; deterministic balanced quotas, persist target/generation, reconcile actual leases separately. | Exact membership, target/claim SQL, progress and churn tests. No separate coordinator service. |
| Security | Authenticated identity stamped at gateway and bound to resume; dedup by doc/client/opId with original payload validation; sequencer permission check in commit transaction; private TLS/auth/ACLs; access invalidation hints + periodic fail-closed gateway revalidation. | Permission-lock/revocation contract, resume binding, security and deployment settings. Asynchronous read revocation has a bounded lag, not instantaneous. |
| Failover freeze | Preserve bounded pending work; visible unsynced state; stop accepting new collaborative edits at bound and preserve draft. | Specify limits, test long recovery. Lease timings remain provisional. |
| Join handoff | Subscribe/register before baseline; snapshot + contiguous tail through H, then catch up; receipts for pending ops reconciled against same H, replay only unresolved suffix. | Exact read isolation, handoff and receipt framing. |
| Lone surrogates | UTF-16LE `bytea` for snapshot text and inserted content, safe metadata/transport encoding. Preserve PoC units, NUL and lone surrogates. | Cross-language codec and round-trip tests. |
| Diagram contrast / missing return path | Transparent vector with opaque high-contrast label backgrounds and bidirectional Channels paths. | Review actual SVG on both themes if possible. |

The additional design choices (stop-and-wait plus ordinal, per-document hint channel, planner/target assignment, raw UTF-16LE storage) were chosen during this revision to make the original findings actionable. They are baseline proposals for this review; exact implementation is Phase 2 work. In particular, the extra ordinal is retained even with stop-and-wait to guard against incorrect clients/overlapping sockets and distinguish gaps from invalid references. The confirmed echo or consistent resync, not a direct result, releases the FIFO head. This deliberately limits per-client throughput at higher RTTs; pipelining is deferred pending measurements.

## Historical second-review request

Focus on **fatal or material architectural issues**, not another exhaustive wish list. In particular:

- Does the durable ordinal + receipt + stop-and-wait contract preserve dependency order under loss, reroute, duplicate retries, reconnect and overlapping sockets? Can a stale error or full resync cause lost edits, double application or an invalid pending suffix? Is there a simpler equally safe baseline?
- Does the Pub/Sub hint + DB log + periodic watermark design catch a lost final hint, initialization races and concurrent gateway deliveries without a hidden ordered publication subsystem? Can a bounded queue drop lead to a silent sequence skip?
- Is the guarded commit / lease takeover model sound, including lease expiry during an in-flight transaction and worker rebalancing? Is the coordinator/target approach a reasonable minimal scope, and is there an obvious progress hole that must be addressed at architecture level?
- Does the rejection path and identity/access contract handle the earlier findings? Are snapshot/tail/receipt consistency and UTF-16 persistence sufficient architectural commitments for a Phase 2 protocol spec?
- Are there remaining contradictions across the diagram, architecture, FUTURE and historical PoC spec? Distinguish a deliberate production change from a contradiction.

Check vendor behavior against official docs or source where needed; links in PHASE_1_ARCHITECTURE.md are starting points, not benchmark evidence. No claim of completed tests, deployed versions or measured performance is made. Do not spend time proving speculative scalability or re-litigating choices unless they create a concrete blocker.

## Historical requested review format

1. **Verdict:** ready for Phase 2 / ready with named conditions / blocked.
2. **Original findings:** mark each resolved, partially resolved, or unresolved, with a short reason.
3. **Must-fix before Phase 2:** only concrete architectural blockers. For each, provide an execution/failure trace, the violated invariant and the smallest fix. If none, say none.
4. **Phase 2 checklist:** unresolved SQL, schemas, protocol details, limits and tests that can safely be specified during Phase 2. Avoid treating all pending implementation details as Phase 1 blockers.
5. **Optional / future:** at most a few measured-bottleneck-dependent suggestions; do not broaden baseline scope.

Keep the review concise. The objective is to freeze the architecture after this pass and begin the production specification, not optimize every possible future workload.


## Second review disposition (5 December 2026)

The independent reviewer found no fatal blocker and cleared Phase 2 with three conditions. All are incorporated in PHASE_1_ARCHITECTURE.md; no topology changes were required.

1. Guard authoritative outcomes as well as writes: verify current ownership, access and room/watermark equality inside the transaction; assign next sequence from the room and assert the old durable watermark on update. Unique document sequence is a second check, not a replacement for shard fencing. Stale room failures are retryable.
2. Expired-lease recovery must not wait for a planner replan: allow an eligible live worker to claim on missing/dead target or bounded grace expiry; membership timeout no longer than lease lifetime.
3. Coalesce compatible adjacent unsent edits, preserve element IDs, and assign/freeze wire opId and submissionSeq at first send preparation. Never alter an attempted head. Pipelining remains deferred.

The two wording corrections (global exclusive NOTIFY lock and post-commit I/O outside the room lock) are incorporated. The original PHASE_0_POC_SPEC.md and the revised PHASE_1_ARCHITECTURE.svg are unchanged.

## Phase 2 checklist — open implementation work, not Phase 1 blockers

- Guarded transaction: minimize DB round trips (evaluate a single-round-trip implementation without sacrificing guard/validation semantics), define lock order and isolation, idle-in-transaction and lock timeouts, keepalives and transaction bounds. Test partitioned connections holding locks, renewal starvation and guard contention. Persist and verify document shard ID.
- Ingress: pin Channels versions/capacity/expiry and reply sizing; process-addressed receive loop; jittered retries; explicit gap/duplicate/terminal/ambiguous outcomes. Define and property-test safe unsent coalescing, immutable head, ordinal assignment and backlog at realistic RTT.
- Fanout: detect subscription loss, resubscribe and catch up every active document; pin polling cadence and measure read amplification. Benchmark no notification vs NOTIFY vs Pub/Sub on deployed versions.
- Resync: snapshot N, high-water H and receipts in one consistent DB snapshot; nextExpectedSubmissionSeq; explicit abandon/resume ordinal semantics.
- Identity: separate secret resume credential from public editing-client ID; minimize echo identity exposure; bind bunchId to first authenticated editing client and enforce ownership; permission checks/revocation and transport security.
- Operations: SIGTERM drain/release and planned transfer where possible; define bounded fallback acquisition grace and membership timeout; test stale targets, churn and planner delay. Estimate operation/receipt storage growth and preserve dedup history until safe pruning is designed.
- Tests: fault-inject higher ordinal despite stop-and-wait; treat gaps in normal traffic as anomaly metrics. Test stale room rejection and watermark assertion, coalescing equivalence, lease fallback, plus existing acceptance tests.

Do not remove the shard guard based solely on a sequence assertion; any future change needs a new correctness proof and measured bottleneck. All implementation choices, timings and performance remain unvalidated.
