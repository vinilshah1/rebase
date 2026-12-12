# Rebase

Rebase is a writing-first, real-time collaborative Markdown workspace for prompts, system instructions, agent skills and research context. This checkout runs the collaborative editing proof of concept. Phase 5 prepares the repository for production development.

## Which document governs a decision?

Phase numbers record when each document was produced. Its authority continues across later phases according to its scope.

1. The [Phase 2 production specification](docs/architecture/PHASE_2_PRODUCTION_SPEC.md) governs production technical behaviour.
2. The [Phase 1 archive](docs/architecture/phase-1/README.md) records the distributed systems architecture, its rationale, review and handover.
3. The permanent [Phase 0 PoC specification](PHASE_0_POC_SPEC.md) and the PoC implementation record the foundational editing behaviour validated so far.
4. [BRAND.md](docs/design/BRAND.md) governs visual identity and interaction design.
5. The [approved Stitch screens](docs/design/STITCH.md) govern the composition of the application views they cover.
6. Generated Stitch HTML provides implementation reference material. The handover identifies its source and limitations.
7. Accepted implementation decisions can supplement these documents. Record conflicts and obtain an owner decision before implementing anything that would override a specification.

See the [bootstrap record](docs/development/BOOTSTRAP.md) for migration details, open decisions and how to resume Phase 5.

## Run the PoC locally

The Nix flake provides Python 3.13, uv, Node.js 22 and the repository's quality tools on x86_64-linux. Run `nix develop` from the repository root in each terminal. With direnv, review the repository's `.envrc`, copy `.env.example` to `.env` on a fresh checkout, and run `direnv allow`. The external Stitch credential is optional for running the PoC.

For a conventional setup, use Python 3.13.x, uv and Node.js 22 with npm. Use the same startup commands below. The PoC stores rooms in process memory. Restarting the backend clears documents. PostgreSQL and Valkey are planned for production.

In one terminal, start the ASGI server. Keep a single worker and leave automatic reload off.

```sh
cd backend
uv sync --locked
uv run uvicorn core.asgi:application --host 127.0.0.1 --port 8000
```

To activate the installed backend environment for interactive work, use `source .venv/bin/activate` from `backend/`.

In another terminal, start the frontend.

```sh
cd frontend
npm ci
npm run dev
```

Open Vite's local URL in two tabs with the same `?room=demo` query. The frontend proxies WebSockets to port 8000. Both clients should see edits to that room.

## Quality checks

After installing the locked dependencies, run `./scripts/check.sh` from the repository root in the Nix shell. A conventional environment also needs `ruff` and `basedpyright` on PATH. It runs Ruff, basedpyright, pytest, the frontend's `tsc --noEmit` command and Vitest. The production build is a separate frontend package script.

## Repository layout

| Path | Contents |
| --- | --- |
| `backend/` | Django Channels ASGI application and synchronization tests |
| `frontend/` | React, TypeScript, CodeMirror and Vite client |
| `shared/fixtures/` | Editing vectors shared across languages |
| `PHASE_0_POC_SPEC.md` | Permanent historical PoC specification |
| `docs/architecture/` | Production specification and historical archives |
| `docs/design/` | Brand rules, approved Stitch views and design handover |
| `docs/development/` | Bootstrap progress and session recovery |
| `scripts/check.sh` | Repository quality gate |
| `flake.nix`, `flake.lock`, `.envrc`, `.env.example` | Development environment and local setup |
