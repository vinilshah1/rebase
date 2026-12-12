# Rules for this repo

The [Phase 0 PoC specification](PHASE_0_POC_SPEC.md) records historical PoC behaviour. The [Phase 1 architecture](docs/architecture/phase-1/PHASE_1_ARCHITECTURE.md) documents the distributed systems design and its rationale. The [Phase 2 production specification](docs/architecture/PHASE_2_PRODUCTION_SPEC.md) governs production implementation. Phase numbers identify when each document was produced. Its requirements continue to apply within its scope.

- Read only the PHASE_0_POC_SPEC.md sections named in the prompt. Don't explore beyond them.
- Verify only with ./scripts/check.sh. Never edit flake.nix, tool settings in pyproject.toml, dependencies, tsconfig*.json, vite.config.ts, core/settings.py or scripts/check.sh.
- Commit after each step. If the same check fails twice, stop and report.
- Never create CSS files. Style with Tailwind classes only; the only stylesheet is src/index.css.
- No new dependencies without asking.
- Work only on the current branch. Never push, merge, rebase, or switch branches.
