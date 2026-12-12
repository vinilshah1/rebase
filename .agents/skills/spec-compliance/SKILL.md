---
name: spec-compliance
description: Trace a Rebase implementation or review to the production specification and verify its correctness requirements.
---

1. Find the affected clauses in [the Phase 2 specification](../../../docs/architecture/PHASE_2_PRODUCTION_SPEC.md). Note dependencies and required failure cases before editing. Use the Phase 1 archive for rationale and the Phase 0 spec for historical PoC evidence.
2. Map each applicable requirement to an observable result and a check. For synchronization changes, trace state before commit, after commit and after retry or reconnect. Check stable identity, durable order, duplicate receipts and draft preservation where applicable. For authorization and lease changes, identify which transaction or fence rejects a stale actor.
3. Run the shared gate and the tests covering those cases. Cite the clauses and evidence in the PR. Surface material contradictions or missing contracts to the owner before implementing a resolution.
