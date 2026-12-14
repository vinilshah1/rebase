# Rebase

Rebase is a writing-first, real-time collaborative Markdown workspace for prompts, system instructions, agent skills and research context. The workspace runs against the production API. The original collaborative editing proof of concept remains available in local development. The [roadmap](docs/ROADMAP.md) tracks implementation and verification.

## Docs

- [Roadmap](docs/ROADMAP.md) lists the 21 implementation tasks and the demo launch gate.
- [Production specification](docs/SPEC.md) governs production behavior.
- [Architecture](docs/ARCHITECTURE.md) and its [diagram](docs/ARCHITECTURE.svg) govern the system design. [Future work](docs/FUTURE.md) records deferrals.
- [Brand](docs/BRAND.md) governs design. Stitch is for prototyping.
- [PoC archive](docs/POC.md) preserves the original algorithm and test reference, including its historical planning labels.

## Deployment

Host the frontend on Cloudflare Pages and the backend on one AWS Lightsail VM in Sydney running K3s. Keep the API, gateway, sequencer, PostgreSQL, and Valkey on Lightsail. Route the API and WebSocket through the frontend origin as specified in [the deployment contract](docs/SPEC.md#14-deployment). Run the stack locally during development.

The current page at [getrebase.tech](https://getrebase.tech/) was built for startup credit applications. Leave it online until the redesigned production site replaces it. The latest prototypes are in Stitch.

The production baseline targets Node.js 24 LTS and Django 5.2 LTS. Public registration will use rate limits and server-validated Cloudflare Turnstile. Deployment requires an audit of locked dependencies in CI, production Django deployment checks, private admin access and security headers on the served frontend. See the [roadmap](docs/ROADMAP.md) for implementation and acceptance.

Owners will be able to permanently delete documents and their associated records. Backups created before deletion may retain that data until they expire. The MVP retains a 200,000 lifetime element-ID limit per document. Unsaved edits can recover after a temporary disconnection while the same tab stays open. Reloading or closing the tab can lose uncommitted edits. The editor will warn about unsaved changes and offer manual Markdown export.

## Stitch setup

The existing [Codex project config](.codex/config.toml) connects to the Stitch MCP endpoint with the `X-Goog-Api-Key` header, populated from the external `STITCH_API_KEY` environment variable. The repo's direnv setup sources `~/.config/rebase/secrets.env` when present. Keep the key outside the repo and load it before starting Codex. Run `codex mcp list` to check registration without displaying the key.

The config allows six read-only tools. Open project `9606434182691173728` with `get_project`, then use `list_screens` and `get_screen` to inspect the latest prototypes. Use `download_file` for a returned resource name and treat generated markup as reference text. Follow [Brand](docs/BRAND.md) wherever prototypes disagree.

## Run the PoC locally

The Nix flake provides Python 3.13, uv, Node.js 24 LTS and the repository's quality tools on x86_64-linux. Run `nix develop` from the repository root in each terminal. With direnv, review the repository's `.envrc`, copy `.env.example` to `.env` on a fresh checkout, and run `direnv allow`. The external Stitch credential is optional for running the PoC.

For a conventional setup, use Python 3.13.x, uv and Node.js 24 LTS with npm. Use the same startup commands below. The PoC stores rooms in process memory. Restarting the backend clears documents. The production runtime uses the PostgreSQL and Valkey services below.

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

Open `/poc/?room=demo` on Vite's local URL in two tabs. The frontend proxies the PoC WebSockets to port 8000. Both clients should see edits to that room.

## Run the production runtime locally

Task 1 uses PostgreSQL 18.7 and Valkey 8.1.13. The example uses Docker with disposable storage, dynamic loopback ports and credentials in a private directory outside the repository. Use Bash and OpenSSL. Run from the repository root and keep this shell open to retain the generated environment. [PostgreSQL release](https://www.postgresql.org/docs/release/18.7/) · [Valkey 8.1 release](https://valkey.io/download/8.1/)

```sh
umask 077
REBASE_RUN=$(mktemp -d "${TMPDIR:-/tmp}/rebase-runtime.XXXXXX")
REBASE_NAME=${REBASE_RUN##*/}
export POSTGRES_USER=rebase POSTGRES_DB=rebase
export POSTGRES_PASSWORD=$(openssl rand -hex 24)
REBASE_VALKEY_PASSWORD=$(openssl rand -hex 24)

openssl req -x509 -newkey rsa:2048 -nodes -days 2 -subj /CN=localhost \
  -addext 'subjectAltName=DNS:localhost,IP:127.0.0.1' \
  -keyout "$REBASE_RUN/valkey.key" -out "$REBASE_RUN/valkey.crt"

cat > "$REBASE_RUN/valkey.conf" <<EOF_VALKEY
port 0
tls-port 6379
tls-cert-file /run/rebase/valkey.crt
tls-key-file /run/rebase/valkey.key
tls-ca-cert-file /run/rebase/valkey.crt
tls-auth-clients no
user default off
user rebase on >$REBASE_VALKEY_PASSWORD ~rebase:v2* &rebase:v2:* +@all
save ""
appendonly no
EOF_VALKEY

docker run -d --name "$REBASE_NAME-pg" -p 127.0.0.1::5432 \
  --tmpfs /var/lib/postgresql -e POSTGRES_USER -e POSTGRES_DB -e POSTGRES_PASSWORD \
  postgres:18.7-alpine@sha256:160c9d77c84f677c94b26bd4756374f9e5a482a2d225b727776e4d8ad864bf58
docker run -d --name "$REBASE_NAME-valkey" --user "$(id -u):$(id -g)" \
  -p 127.0.0.1::6379 -v "$REBASE_RUN:/run/rebase:ro" \
  valkey/valkey:8.1.13-alpine@sha256:bed06242130285d540e3ab29a3a4128b72a05aeef0753d89320d5c1bd9a3998f \
  valkey-server /run/rebase/valkey.conf

export REBASE_DB_NAME=rebase REBASE_DB_USER=rebase REBASE_DB_HOST=127.0.0.1
export REBASE_DB_PASSWORD=$POSTGRES_PASSWORD
export REBASE_DB_PORT=$(docker port "$REBASE_NAME-pg" 5432/tcp | cut -d: -f2)
export REBASE_TEST_VALKEY_HOST=127.0.0.1
export REBASE_TEST_VALKEY_PORT=$(docker port "$REBASE_NAME-valkey" 6379/tcp | cut -d: -f2)
export REBASE_TEST_VALKEY_CA="$REBASE_RUN/valkey.crt"
export REBASE_VALKEY_URL="rediss://rebase:$REBASE_VALKEY_PASSWORD@127.0.0.1:$REBASE_TEST_VALKEY_PORT/0?ssl_ca_certs=$REBASE_TEST_VALKEY_CA&ssl_check_hostname=True"
export REBASE_SECRET_KEY=$(openssl rand -hex 48) REBASE_PUBLIC_ORIGIN=https://localhost
export REBASE_EDITING_SIGNING_KEY=$(openssl rand -hex 32)
export DJANGO_SETTINGS_MODULE=core.production
```

Check PostgreSQL readiness and run the production settings and service tests. The runtime tests use Valkey only through the isolated instance and take about 20 seconds.

```sh
docker exec "$REBASE_NAME-pg" pg_isready -U rebase -d rebase -h 127.0.0.1
(
  cd backend
  uv sync --locked
  uv run --locked python manage.py check --deploy --fail-level WARNING
  REBASE_TEST_RUNTIME=1 uv run --locked pytest -q test_runtime.py
)
```

Start each role as a separate process from `backend/` using the same environment. The API and gateway are startup entry points. The sequencer reports its process channel after PostgreSQL and Valkey probes succeed.

```sh
uv run --locked uvicorn core.api:application --host 127.0.0.1 --port 8010 --no-proxy-headers
uv run --locked uvicorn core.gateway:application --host 127.0.0.1 --port 8011 --no-proxy-headers
uv run --locked python manage.py runsequencer
```

Run more sequencer processes with the same settings to distribute the 64 shards. The planner observes membership changes before publishing targets. Each process drains its active writes before releasing leases it can safely hand over. `SIGTERM` starts a five-second shutdown window. If a process exits before releasing a lease, another eligible sequencer can take over after its database deadline.

```sh
uv run --locked python manage.py shard_status
uv run --locked python manage.py rebalance_shards
```

`shard_status` reports actual owners, targets, epochs and uncovered shards. `rebalance_shards` runs one planner tick under the same lock and stabilization rules as the worker loops.

For production HTTPS behind ingress, enable Uvicorn proxy headers with an explicit allowlist of ingress addresses and have ingress overwrite client-supplied forwarding headers. Keep admin private. Run the same deploy check with the actual production settings and environment before deployment.

### Review the workspace locally

Use the disposable PostgreSQL and TLS Valkey services described above. Export `REBASE_PUBLIC_ORIGIN=https://localhost:8044` in the backend shell before starting the reviewer. For browser registration, use a Turnstile site key that allows `localhost` and its matching server secret. Export the public key as `VITE_TURNSTILE_SITE_KEY` before building the frontend and the private key as `REBASE_TURNSTILE_SECRET_KEY` before starting Django.

```sh
(cd frontend && npm ci && npm run build)
cd backend
uv run --locked python manage.py migrate
REBASE_PREVIEW_CERTS=$(mktemp -d)
openssl req -x509 -newkey rsa:2048 -noenc -days 3 -subj '/CN=localhost' \
  -addext 'subjectAltName=DNS:localhost' -keyout "$REBASE_PREVIEW_CERTS/key.pem" \
  -out "$REBASE_PREVIEW_CERTS/cert.pem"
uv run --locked uvicorn core.local_preview:application --host 127.0.0.1 --port 8044 \
  --ssl-certfile "$REBASE_PREVIEW_CERTS/cert.pem" --ssl-keyfile "$REBASE_PREVIEW_CERTS/key.pem" \
  --no-proxy-headers
```

Open `https://localhost:8044` and accept the self-signed certificate for this local origin. Run `uv run --locked python manage.py runsequencer` in a second backend terminal with the same runtime environment to enable editing. The local reviewer serves the built app, API and WebSocket gateway through one HTTPS origin.

For a disposable local review without Turnstile keys, create an account directly in the local database. Run this once from `backend/` after migrating, then sign in as `reviewer` with the password you entered.

```sh
uv run --locked python manage.py shell -c '
from getpass import getpass
from accounts.models import User, Workspace
from django.db import transaction

password = getpass("Local reviewer password: ")
with transaction.atomic():
    user = User.objects.create_user(username="reviewer", email="reviewer@example.test", password=password)
    Workspace.objects.create(owner=user, name="Personal")
'
```

### Run the workspace browser checks

Use a disposable database whose name starts with `rebase_browser_`, set `REBASE_TURNSTILE_SECRET_KEY=browser-fixture-key`, and build the frontend with `VITE_TURNSTILE_SITE_KEY=browser-fixture-sitekey`. In the preview command above, replace `core.local_preview:application` with `--app-dir ../scripts browser_fixture:application` and add `PYTHONPATH="$PWD"` before `uv run`. Start the sequencer in a second terminal with the same database settings. The browser and Siteverify use fixture responses. Django still checks the challenge response and redeems the token. Restart the fixture server between suite runs so each suite has a fresh signup rate-limit window.

```sh
REBASE_BROWSER_ACCOUNTS_FILE=$(mktemp -d)/accounts.json
(cd backend && PYTHONPATH="$PWD" uv run --locked python ../scripts/browser_fixture.py "$REBASE_BROWSER_ACCOUNTS_FILE")
docker run --rm --init --network host --ipc=host --user "$(id -u):$(id -g)" \
  -e HOME=/tmp -e REBASE_BROWSER_ACCOUNTS=/run/rebase-test-accounts.json \
  -v "$PWD/frontend:/work" -v "$REBASE_BROWSER_ACCOUNTS_FILE:/run/rebase-test-accounts.json:ro" -w /work \
  mcr.microsoft.com/playwright:v1.66.0-noble npm run test:browser
```

Regenerate the checked-in workspace client types with `npm run schema:workspace` from `frontend/` after changing the OpenAPI schema.

Stop the three role processes before teardown. To reset the disposable runtime, remove these containers and their local credential directory, then repeat startup.

```sh
docker rm -f "$REBASE_NAME-pg" "$REBASE_NAME-valkey"
rm -- "$REBASE_RUN/valkey.conf" "$REBASE_RUN/valkey.key" "$REBASE_RUN/valkey.crt"
rmdir -- "$REBASE_RUN"
unset POSTGRES_PASSWORD REBASE_DB_PASSWORD REBASE_VALKEY_PASSWORD REBASE_VALKEY_URL REBASE_SECRET_KEY
unset DJANGO_SETTINGS_MODULE REBASE_EDITING_SIGNING_KEY
```

## Accounts API and private administration

Django views handle the account and session endpoints. Apply the production migrations before starting the API. Set `REBASE_TURNSTILE_SECRET_KEY` externally for public signup. Configure the Turnstile widget for the public app hostname and the `signup` action. The API sends verification to Siteverify and uses the existing Valkey service to reject concurrent reuse. Signup fails closed when verification or its replay check is unavailable. [Cloudflare token validation](https://developers.cloudflare.com/turnstile/get-started/server-side-validation/)

- `GET /api/v1/auth/csrf` returns `csrfToken`. Send it in `X-CSRFToken` with same-origin cookies for signup, login and logout. Obtain a fresh token after successful signup or login.
- `POST /api/v1/auth/signup` accepts `username`, `email`, `password` and `turnstileToken`. It creates the account and personal workspace, returns 201 and establishes a session.
- `POST /api/v1/auth/login` accepts `username` and `password`. Successful login rotates the session. `GET /api/v1/auth/me` returns the current `id`, `username`, `email` and `workspaceId`. `POST /api/v1/auth/logout` clears the session and returns 204.
- Public auth sessions expire seven days after sign-in. Signup and login have separate process-local limits with a burst of five attempts and one attempt refilled every 12 seconds. Limits apply by client address and normalized account identifier. Configure Uvicorn to trust only the ingress addresses that overwrite forwarding headers.

Run Django admin on its own private listener. Set `REBASE_PRIVATE_ADMIN_ORIGIN` to a distinct HTTPS administration hostname and keep this listener out of the public Pages proxy and Lightsail ingress routes. Expose it through authorized private access only. Use the private TLS endpoint to serve the collected static assets and reach `/admin/`. Create the initial admin account interactively.

```sh
cd backend
uv run --locked python manage.py migrate --settings=core.production
uv run --locked python manage.py createsuperuser --settings=core.private_admin
uv run --locked python manage.py collectstatic --noinput --settings=core.private_admin
uv run --locked python manage.py check --deploy --fail-level WARNING --settings=core.private_admin
DJANGO_SETTINGS_MODULE=core.private_admin uv run --locked uvicorn core.api:application \
  --host 127.0.0.1 --port 8012 --proxy-headers --forwarded-allow-ips=127.0.0.1
```

The example trusts a private TLS proxy on loopback. Use the actual private proxy address in deployment. Keep its listener separate from the public proxy and overwrite forwarded headers at the proxy.

Run the account acceptance tests using the disposable services from the preceding section. Pytest creates an isolated PostgreSQL test database. Siteverify replies are simulated and the replay check uses the real Valkey instance.

```sh
cd backend
DJANGO_SETTINGS_MODULE=core.production uv run --locked pytest -q accounts/test_accounts.py
```

## Workspace and sharing API

Django REST Framework handles workspace, document and sharing endpoints. Requests use the same Django session cookie as the account API. Send `X-CSRFToken` with same-origin cookies for writes. For create, update and grant requests, send a UTF-8 `application/json` object of at most 8 KiB.

The production API exposes the owner’s folder tree at `GET /api/v1/workspace/tree`. The response includes `workspaceId`, `folders` with `parentId`, and `documents` with `folderId`. A null parent or folder places the item at the root. Within each list the API orders names case-insensitively, then by UUID. Clients display folders before documents among siblings.

- Create folders with `name` and optional `parentId`, or create documents with `title` and optional `folderId`. Use the same fields on PATCH to rename or move an item. Folder deletion requires an empty folder. Document deletion permanently removes its grants inside the same transaction.
- Editors and viewers may read authorized document metadata. Their responses and `GET /api/v1/documents/shared` omit workspace and folder identifiers.
- Shared documents and owner-only permission lists accept `limit` and `cursor` and return `items` and `nextCursor`. The default page size is 50 and the maximum is 100. Pass back the returned UUID cursor for the next page.
- Look up eligible users by exact username at `GET /api/v1/users/lookup?username=...`. An owner can PUT an `editor` or `viewer` role or DELETE the grant at `/api/v1/documents/{id}/permissions/{userId}`.

The [workspace OpenAPI schema](docs/workspace-api.openapi.yaml) covers all workspace, document and sharing routes. Regenerate it after changing those routes or their payloads. Run the workspace acceptance tests against the disposable services after applying migrations.

```sh
cd backend
DJANGO_SETTINGS_MODULE=core.production uv run --locked python manage.py spectacular \
  --validate --fail-on-warn --file ../docs/workspace-api.openapi.yaml
DJANGO_SETTINGS_MODULE=core.production uv run --locked pytest -q documents/test_workspace.py
```

## Durable editing schema and codecs

Production migrations add editing clients, bunch ownership, the operation log and receipts, snapshots, and a document quarantine timestamp. Deleting a document removes these records and grants in the same transaction. Existing documents keep their operation history and tombstones.

The [versioned wire contract](shared/protocol_v2.json) is shared by the Python and TypeScript codecs. The quality gate runs shared vectors and seeded replays. Use the disposable services to verify database constraints, byte storage and deletion rollback.

```sh
cd backend
DJANGO_SETTINGS_MODULE=core.production uv run --locked pytest -q editing/test_durable_schema.py
```

## Guarded editing transactions

The internal sequencer helper uses a PostgreSQL shard lease to fence each edit. It locks the document and the registered editing client, then commits the operation and receipt, any new bunch ownership, and both watermarks in one transaction. The caller receives a commit result only after PostgreSQL confirms it. An interrupted or uncertain edit discards the in-memory room so it can be recovered from durable state.

The guarded path accepts verified identities and recovers room state on demand. Task 10 connects this path to authenticated public submission.

Run its transaction, process-crash and cancellation tests with the disposable production services. The tests terminate a test-owned PostgreSQL connection and short-lived sequencer subprocesses to verify rollback and recovery.

```sh
cd backend
DJANGO_SETTINGS_MODULE=core.production uv run --locked pytest -q sequencing/test_guarded_commit.py
```

## Editing identity and explicit close

Set `REBASE_EDITING_SIGNING_KEY` to a separate random key shared by the API and gateways. Keep it stable across restarts. When rotating the key, list previous editing signing keys in `REBASE_EDITING_SIGNING_KEY_FALLBACKS` as comma-separated values for the seven-day credential lifetime. The first accepted edit registers the tab's editing identity with a hash of its credential.

Call `POST /api/v1/documents/{documentId}/editing-clients/{clientId}/close` with `{"resumeSecret":"…"}`, the authenticated session cookie and the CSRF token. A successful close returns 204, including an idempotent repeat. Closing before the first edit records the identity as closed so a delayed submit cannot register it. A closed identity with current read access can still recover its exact receipt.

```sh
cd backend
DJANGO_SETTINGS_MODULE=core.production uv run --locked pytest -q editing/test_identity.py
```

## Room recovery and checkpoints

The sequencer loads one room per document and lease epoch. It restores the latest valid checkpoint, replays the ordered log, and checks the current lease and watermark before admitting an edit. Checkpoints are written in the background after each 1,000 operations. Two checkpoints and the full operation history are retained.

When guarded recovery verifies corrupt history, the document is quarantined. After restoring the authoritative history, an operator can run `validate_editing_repair` with the current worker and epoch. This replays the full log and rebuilds the checkpoint before clearing quarantine.

```sh
cd backend
DJANGO_SETTINGS_MODULE=core.production uv run --locked pytest -q sequencing/test_recovery.py
uv run --locked python manage.py validate_editing_repair --settings=core.production DOCUMENT_UUID WORKER_UUID EPOCH
```

## Production client synchronization

The v2 client stages full checkpoints and delta tails before sending `sync_ready`. It keeps one submitted edit in flight and retains the draft in memory while the same tab reconnects. Explicit close waits for the server's confirmation before starting a fresh session. The client exposes the draft for manual export and warns before leaving with pending edits.

## Authenticated WebSocket ingress

The production gateway serves `/ws/v2/documents/{documentId}/` with the `rebase.v2` subprotocol. It checks the Django session cookie, the configured origin and current document access. Start the gateway and sequencer against the same private PostgreSQL and TLS Valkey services. The gateway forwards only the verified editing identity and matches replies to the connection and unresolved submission. Each gateway shares ordered catch-up work among its local connections. Commit hints wake delivery, and a PostgreSQL watermark poll recovers lost hints. An independent, bounded writer disconnects a peer that stops reading.

Run the ingress tests with the disposable production services. They exercise two independently addressed gateways, a sequencer, session revocation, stale routes and missing replies.

```sh
cd backend
DJANGO_SETTINGS_MODULE=core.production uv run --locked pytest -q gateway/test_ingress.py
```

## Quality checks

After installing the locked dependencies, run `./scripts/check.sh` from the repository root in the Nix shell. A conventional environment also needs `ruff` and `basedpyright` on PATH. It runs Ruff, basedpyright, pytest, Vitest and the frontend production build, which checks TypeScript with `tsc -b` before bundling with Vite.

## Repository layout

| Path | Contents |
| --- | --- |
| `backend/` | Django HTTP API with DRF workspace views, Channels WebSockets and backend tests |
| `frontend/` | React, TypeScript, CodeMirror and Vite client |
| `shared/fixtures/` | Editing vectors shared across languages |
| `docs/` | Production specification, architecture, brand, roadmap, and PoC archive |
| `scripts/check.sh` | Repository quality gate |
| `flake.nix`, `flake.lock`, `.envrc`, `.env.example` | Development environment and local setup |
