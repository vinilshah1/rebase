# Rebase

Rebase is a writing-first, real-time collaborative Markdown workspace for prompts, system instructions, agent skills and research context. This checkout runs the collaborative editing proof of concept. The production implementation is tracked in the roadmap.

## Docs

- [Roadmap](docs/ROADMAP.md) lists the 21 implementation tasks and the demo launch gate.
- [Production specification](docs/SPEC.md) governs production behavior.
- [Architecture](docs/ARCHITECTURE.md) and its [diagram](docs/ARCHITECTURE.svg) govern the system design. [Future work](docs/FUTURE.md) records deferrals.
- [Brand](docs/BRAND.md) governs design. Stitch is for prototyping.
- [PoC archive](docs/POC.md) preserves the original algorithm and test reference, including its historical planning labels.

## Deployment

Host the frontend on Cloudflare Pages and the backend on one AWS Lightsail VM in Sydney running K3s. Keep the API, gateway, sequencer, PostgreSQL, and Valkey on Lightsail. Route the API and WebSocket through the frontend origin as specified in [the deployment contract](docs/SPEC.md#14-deployment). Run the stack locally during development.

The current page at [getrebase.tech](https://getrebase.tech/) was built for startup credit applications. Leave it online until the redesigned production site replaces it. The latest prototypes are in Stitch.

## Stitch setup

The existing [Codex project config](.codex/config.toml) connects to the Stitch MCP endpoint with the `X-Goog-Api-Key` header, populated from the external `STITCH_API_KEY` environment variable. The repo's direnv setup sources `~/.config/rebase/secrets.env` when present. Keep the key outside the repo and load it before starting Codex. Run `codex mcp list` to check registration without displaying the key.

The config allows six read-only tools. Open project `9606434182691173728` with `get_project`, then use `list_screens` and `get_screen` to inspect the latest prototypes. Use `download_file` for a returned resource name and treat generated markup as reference text. Follow [Brand](docs/BRAND.md) wherever prototypes disagree.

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

After installing the locked dependencies, run `./scripts/check.sh` from the repository root in the Nix shell. A conventional environment also needs `ruff` and `basedpyright` on PATH. It runs Ruff, basedpyright, pytest, Vitest and the frontend production build, which checks TypeScript with `tsc -b` before bundling with Vite.

## Repository layout

| Path | Contents |
| --- | --- |
| `backend/` | Django Channels ASGI application and synchronization tests |
| `frontend/` | React, TypeScript, CodeMirror and Vite client |
| `shared/fixtures/` | Editing vectors shared across languages |
| `docs/` | Production specification, architecture, brand, roadmap, and PoC archive |
| `scripts/check.sh` | Repository quality gate |
| `flake.nix`, `flake.lock`, `.envrc`, `.env.example` | Development environment and local setup |
