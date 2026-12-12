# Rebase — Deferred work

**Status:** Phase 1 frozen baseline · 5 December 2026

This is a decision backlog, not a commitment to build every item. Keep the first production implementation small, correct and demonstrable. Revisit these items only after the baseline works, or when an explicit product requirement or measured bottleneck justifies them.

The accepted baseline is recorded in [`PHASE_1_ARCHITECTURE.md`](PHASE_1_ARCHITECTURE.md). The historical PoC limitations in [`PHASE_0_POC_SPEC.md`](../../../PHASE_0_POC_SPEC.md) are not automatically production deferrals.

## 1. Deliberately deferred architecture and scaling work

| Item | Why deferred / when to revisit |
| --- | --- |
| Persistence batching | Start with one transaction per accepted operation. Batch only if profiling shows commit overhead or database round trips are limiting throughput; preserve per-document order and acknowledgement-after-commit. |
| Valkey Streams for committed fanout | Post-commit Valkey Pub/Sub hints and ordered PostgreSQL log reads are simpler. Revisit if measured fanout read pressure warrants a dedicated distribution path. A future stream design must address commit-to-publication gaps and replay. |
| Separate publication worker / transactional outbox for external fanout | Not needed by the selected disposable-hint fanout design; polling repairs missing hints. Revisit if a durable external event-delivery requirement or Streams migration appears. |
| Pipelined client submissions | Baseline stop-and-wait with safe unsent-edit coalescing and a durable submission ordinal. Revisit if RTT-limited throughput/backlog remains unacceptable after coalescing; preserve predecessor enforcement and durable deduplication. |
| Transactional PostgreSQL LISTEN/NOTIFY | Superseded by post-commit Pub/Sub hints plus polling to avoid serializing notifying commits. Compare in the early Phase 2 spike; reconsider only on evidence. |
| Shard-addressed ingress queues | Keep process-addressed Channels and a small routing cache; stale consumers would still need fencing, retry and deduplication. Revisit only if measured routing complexity warrants it. |
| Load-aware shard rebalancing | Membership-based balancing is enough for v1. Consider per-shard CPU/latency/queue measurements, migration costs and hysteresis only when uneven workloads are a demonstrated issue. |
| Intra-document sharding or multiple simultaneous writers | Retain a single authoritative sequencer per document. A hot document has an intentional ceiling; splitting it is a fundamentally different coordination problem. |
| Shard-count expansion / dynamic resharding | Keep 64 stable logical shards for now. Increasing the count requires a controlled mapping migration; don't change the modulo during live scaling. |
| Multi-region collaboration / consensus-backed sequencing | Single-region PostgreSQL authority and leases/fencing suffice for this project. Revisit only with an explicit multi-region availability or latency requirement. No custom Raft implementation. |
| Adaptive/progressive backpressure | Start with bounded queues, retry/backoff, and slow-client disconnect/recovery. Add adaptive policies only when measurements justify their complexity. |
| Offline-first editing with durable browser pending queue | Recoverable connection loss with bounded in-memory pending operations is in scope; IndexedDB-backed crash/reload recovery and prolonged offline editing are not. Revisit with an explicit offline product requirement. |

## 2. Deployment and operational enhancements

| Item | Why deferred / when to revisit |
| --- | --- |
| Custom-metric HPA and fully automated load-driven sequencing scale | Manual replica changes plus automatic membership-based reassignment are the baseline. Basic CPU-based HPA is optional; workload-aware policies need measured, stable scaling signals. |
| Automatic node provisioning | Add/resize cluster nodes manually at first. Revisit Cluster Autoscaler or Karpenter only with an appropriate multi-node environment and a demonstrated need. |
| PostgreSQL read replicas, clustering, partitioning or sharding | Start with one authoritative database. Optimize and benchmark before splitting reads/writes; replicas require explicit handling of replication lag and committed-history visibility. |
| Valkey clustering / HA | Start with a single logical service. Add replication/failover or clustering only when deployment availability or messaging capacity warrants it. |
| Multi-node infrastructure HA | A single-node K3s showcase intentionally does not tolerate node loss. Revisit a redundant cluster, database HA and failover architecture if budget and availability requirements change. Backups and restoration testing are not deferred. |
| Permanent Amazon EKS deployment | The preferred budget-conscious deployment is K3s on EC2. A temporary EKS demo is optional; continuous EKS operation requires a separate budget decision. |
| Service mesh, custom Kubernetes operators, Argo CD and elaborate Helm packaging | Standard manifests and straightforward infrastructure automation are sufficient initially. Introduce platform tooling only to solve a real operational problem. |

## 3. Open design decisions, not approved deferrals

The following belong in Phase 2 or later baseline planning. They are listed here to prevent confusing an unresolved design question with permission to omit it.

- Operation/snapshot schemas, snapshot thresholds and history retention; deduplication lifetime and tombstone garbage collection must be designed together before any unsafe pruning. Do not assume snapshots make earlier operation IDs or anchors disposable.
- UTF-16-safe persistence and an explicit policy for malformed Unicode/surrogate-level edits. Preserve the PoC indexing semantics until a deliberate change is specified.
- Editor reconciliation changes for undo/redo, selection preservation, IME and live Markdown. The PoC's whole-document replacement and disabled history are limitations, not the final product decision.
- Authentication, authorization, workspace/document tree, reconnect/resync, payload/rate limits, transactional fencing, automatic membership-based rebalancing, commit-hint catch-up, durable submission ordinals, direct results and permission revalidation and observability are baseline work, not future enhancements.
- AWS cost controls, deployment sizing, TLS, backups, restore testing, CI/CD and security hardening belong to subsequent implementation/deployment phases.

**Rule:** add an item to the implementation scope only through an explicit architecture decision or a demonstrated need. Keep the benchmark evidence and rationale when revisiting an optimization.
