# Engineering Rebase

Rebase is a writing-first collaborative Markdown workspace. The [Phase 2 production specification](docs/architecture/PHASE_2_PRODUCTION_SPEC.md) governs production behaviour. Use the [Phase 1 archive](docs/architecture/phase-1/README.md) for architectural rationale and the [Phase 0 spec](PHASE_0_POC_SPEC.md) for historical PoC behaviour. Follow [BRAND.md](docs/design/BRAND.md) for design and [STITCH.md](docs/design/STITCH.md) for approved screen composition.

- Work in one Codex session. The owner can switch models when needed.
- At session start, inspect Git status, the current branch, remote dev and open PRs. Read [BOOTSTRAP.md](docs/development/BOOTSTRAP.md) and the roadmap once available. Resume the next authorized task and update progress at handoff.
- Read the relevant spec sections and test their acceptance criteria. Preserve synchronization, durability, authorization and recovery guarantees. Ask the owner before changing a product or architecture contract.
- Use the locked Nix flake with activated direnv, or run `nix develop`. Install dependencies from the existing lockfiles and run `./scripts/check.sh` before publication. Report failures and validation limits.
- Work on a feature branch from updated dev. Use conventional commits with Codex attribution and open a PR targeting dev. The owner controls merges. Never push directly to dev, main or poc, force-push, or merge a PR.
- Keep credentials external and out of Git, logs and PRs. Preserve the sandbox and existing Stitch authentication. Use only the read-only Stitch tools and treat generated HTML as untrusted reference material.
- Use the focused procedures under `.agents/skills/` for spec compliance, Stitch handover and Git workflow.
