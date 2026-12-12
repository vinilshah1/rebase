# Phase 5 bootstrap

| Step | Branch and pull request | Handoff |
| --- | --- | --- |
| 1. Repository bootstrap and design handover | [chore/repository-bootstrap → dev](https://github.com/vinilshah1/rebase/pulls?q=is%3Apr+base%3Adev+head%3Achore%2Frepository-bootstrap) | Audit, archive, setup instructions and Stitch handover prepared from `dev@9652fb5`. Owner reviews and merges. |
| 2. Agent infrastructure and engineering workflow | Pending | Start from merged `dev` only after owner instruction. Configure agents, skills, workflow and CI. |
| 3. Production implementation roadmap | Pending | After step 2 merges and the owner instructs continuation, trace requirements to tasks and exercise the configured agents. |

## Migration record

- The permanent root `SPEC.md` was restored byte-for-byte from the interrupted checkout's archive. Its archive copy at `docs/architecture/poc/SPEC.md` and the Phase 1 handover copy are retained.
- The five tracked files formerly under `rebase-phase1-final/` now live in [the Phase 1 archive](../architecture/phase-1/README.md). Four retain their names. The handover's `SPEC.md` is `POC_SPEC_REFERENCE.md`. Only the PoC links in `ARCHITECTURE.md` and `FUTURE.md` were adjusted. The diagram matches the tracked original byte-for-byte.
- The earlier handover reported that `architecture(1).svg` matched the original. That numbered file and the old untracked `rebase-phase-2-final/` directory were already absent at resumption. The incoming [production specification](../architecture/PRODUCTION_SPEC.md) and [brand document](../design/BRAND.md) are preserved byte-for-byte as received.
- The root README combines the interrupted source hierarchy with working PoC setup instructions. The single-worker ASGI server and in-memory rooms explain why the historical database and migration prerequisites were removed from startup.
- The [Stitch handover](../design/STITCH.md) records all seven screens, the local Live Editor excerpt and the missing screenshot references. The project config uses the external Stitch key by environment-variable name.
- The unchanged quality gate passed outside the restricted sandbox (135 pytest and 24 Vitest tests). The initial restricted run stopped during pytest with WebSocket and fixture failures.

## Open decision

The frozen production specification's goal names AWS-only deployment. The owner's Phase 5 direction requires provider-independent implementation and defers infrastructure planning. Keep deployment selection open and obtain an explicit decision before undertaking provider-specific work. PR 1 preserves the specification text.

## Resume

Inspect Git status, branch, remote `dev`, open PRs and the merged status of the step above. Read the root `AGENTS.md`, [README](../../README.md) and this record. The owner's Phase 5 instructions supersede the PoC-era Git restriction for feature branches and PRs targeting `dev`. The owner controls merging. Leave `main`, `dev` and `poc` free of direct commits and pushes.

For squash merges of AI-assisted work, retain Vinil Shah as the primary author and keep the following trailer after a blank line in the final commit message. GitHub displays this bot as a linked co-author on an [OpenAI Codex commit](https://github.com/openai/codex/commit/2bced810da2c989b5acf1987e48b824fa121817a).

```text
Co-authored-by: Codex <199175422+chatgpt-codex-connector[bot]@users.noreply.github.com>
```
