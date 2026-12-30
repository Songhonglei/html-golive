# html-golive

[![CI](https://github.com/Songhonglei/html-golive/actions/workflows/ci.yml/badge.svg)](https://github.com/Songhonglei/html-golive/actions)
[![PyPI](https://img.shields.io/pypi/v/html-golive)](https://pypi.org/project/html-golive/)
[![Python](https://img.shields.io/pypi/pyversions/html-golive)](https://pypi.org/project/html-golive/)
[![License: MIT](https://img.shields.io/github/license/Songhonglei/html-golive)](https://github.com/Songhonglei/html-golive/blob/main/LICENSE)

**Publish HTML on your own server.** Share a report, restrict a team ledger to selected members or review an update against isolated test data.

**New in 0.10.0** · Private sites, version-aware Agent updates and protected previews. Promote the exact HTML your team reviewed and keep the production URL, permissions and data.

[Release notes](https://github.com/Songhonglei/html-golive/blob/main/docs/release-0.10.0.md) · [Install on a Mac](https://github.com/Songhonglei/html-golive/blob/main/docs/verify-mac.zh-CN.md) · [Agent guide](https://github.com/Songhonglei/html-golive/blob/main/docs/agents.md) · [Roadmap](https://github.com/Songhonglei/html-golive/blob/main/docs/roadmap.md) · [中文](https://github.com/Songhonglei/html-golive/blob/main/README.zh-CN.md)

### 30-second quickstart

```bash
python3 -m pip install html-golive==0.10.0 && golive init
```

That sets up everything and prints live URLs — open one and you're done.
Then publish your own page:

```bash
golive publish report.html --name "Q3 Report" --slug q3
# → http://localhost:8787/q3
```

<p align="center">
  <img src="https://raw.githubusercontent.com/Songhonglei/html-golive/main/docs/assets/demo.svg" alt="install, publish and serve an HTML page in three commands" width="760">
</p>

Something not working? Run `golive verify` and paste the output into an issue.
For optional real-browser, SQL and restart checks, see [full acceptance and diagnostics](https://github.com/Songhonglei/html-golive/blob/main/docs/acceptance.md).

---

## Table of contents

- [Why html-golive](#why-html-golive)
- [Quickstart](#quickstart)
- [Team publishing](#team-publishing)
- [Upgrading](#upgrading)
- [Features](#features)
- [Architecture](#architecture)
- [Configuration](#configuration)
- [Data layer](#data-layer-give-static-pages-a-database)
- [Security scanning](#security-scanning)
- [Docker](#docker)
- [Roadmap](#roadmap)

> 📖 **Full user manual**: [docs/manual.md](https://github.com/Songhonglei/html-golive/blob/main/docs/manual.md) — every feature,
> organised by task (publishing, editor, access control, data, security,
> identity, migration, FAQ).

![The admin portal — light theme](https://raw.githubusercontent.com/Songhonglei/html-golive/main/docs/assets/admin-portal.png)

<details>
<summary>Dark theme</summary>

![The admin portal — dark theme](https://raw.githubusercontent.com/Songhonglei/html-golive/main/docs/assets/admin-workspace/dark-en.png)

</details>

<sub>The built-in admin portal at `/admin`: sites, data, permissions,
stats, audit log, identity, data backend, security and settings —
dark/light themes, English and Chinese (toggle top-right).</sub>

## Why html-golive

- **One command, one URL.** No build step, no server code, no cloud
  account. `golive publish` → share the link.
- **Everything becomes a single file.** Folders and zips are bundled —
  CSS/JS inlined, images compressed and embedded (or uploaded through
  your own image host).
- **Static pages, real data.** Publish a plain HTML file that reads and
  writes a real database via `window.TemplateAPI` /
  `window.SupabaseAPI` — no backend code required.
- **Own your stack.** Runs entirely on your infrastructure. No outbound
  calls at publish/serve time ([details](#network-behavior)).
- **Production habits built in.** Slug collision checks, 10-snapshot
  rollback, credential/PII scanning on every publish, audit log.

## Quickstart

### 1 · Install

```bash
pip install html-golive              # core
pip install 'html-golive[oidc]'      # + SSO / OpenID Connect login
pip install 'html-golive[image]'     # + image compression (Pillow)
pip install 'html-golive[s3]'        # + S3-compatible backends (boto3)
pip install 'html-golive[postgres]' # + self-hosted Postgres (psycopg3)
pip install 'html-golive[mysql]'    # + MySQL 8.4+ (PyMySQL)
```

### 2 · Publish

```bash
golive publish index.html --name Demo --slug demo
golive publish ./my-project/ --slug app      # folder → bundled single HTML
golive publish site.zip                      # zip / tar.gz work too
golive publish page.html --style apple       # apply one of 19 CSS styles
```

### 3 · Serve

```bash
golive serve --port 8787          # foreground; Ctrl+C stops it
# → http://<your-host>:8787/demo

golive serve start                # or run it in the background
golive serve status               # pid, port, version
golive serve logs -f
golive serve stop
```

### Everyday commands

```bash
golive list                                  # all published sites
golive publish new.html --update demo        # overwrite update
golive rollback demo --dry-run               # inspect snapshots, then --yes
golive preview draft.html                    # live preview + style panel
golive clone https://example.com --save-only # snapshot a public page
golive styles                                # list the 19 CSS styles
golive doctor                                # one-screen health check
golive serve status                          # is a server running? which version?
golive skill install                         # teach your AI agent to drive golive

# v0.3 — online editing & watermark
golive publish page.html --enable-editor --owner you@example.com
golive maintainer add demo teammate@example.com
golive publish page.html --watermark "CONFIDENTIAL"
```

### Online editing (v0.3)

```bash
export GOLIVE_EDITOR_TOKEN=$(openssl rand -hex 16)
golive publish report.html --slug q3 --enable-editor --owner you@example.com
golive serve
# open http://localhost:8787/q3?editor_token=<token>&editor_user=you@example.com
# click ✏️ → edit text inline → 💾 save (snapshot taken automatically)
```

Saves go through the same security scanner as publishes, are limited to
the site owner + maintainers, and every overwrite is preceded by a
rollback snapshot. With `auth.provider: oidc` the editor accepts the
login session instead of the token+header pair.

### SSO quickstart (v0.8.0)

Enable OpenID Connect login — Google, Keycloak, Authentik, Auth0, or any
IdP with a discovery document:

```yaml
auth:
  provider: oidc
  oidc:
    preset: google          # or auth0 / okta / azure / keycloak / authentik
    client_id: your-client-id
    redirect_uri: https://pages.example.com/auth/callback
```

Set the client secret via `GOLIVE_OIDC_CLIENT_SECRET` and a stable
`GOLIVE_COOKIE_SECRET` in production. Since v0.8.0 every `id_token` is
signature-verified against the IdP's published keys (requires `pip install
'html-golive[oidc]'`).

> **Login ≠ admin.** Signing in proves who someone is; it does not grant
> management access. List superadmin emails separately:
> ```yaml
> admin:
>   admins: [alice@corp.example]
> ```
> A common slip is putting `admins:` at the top level — it has no effect
> there. See [manual §16](https://github.com/Songhonglei/html-golive/blob/main/docs/manual.md#16-identity--login) for details.

---

## Team publishing

Use the local CLI on the publishing host. Public pages remain the default. Private pages require local storage, verified OIDC and separate HTTPS hosts. Set page and data grants independently from editing permissions.

| Setup | Choose it for | Data |
| --- | --- | --- |
| Personal | Public reports and one-command publishing | SQLite by default |
| Team | Private pages with view, submit, edit or manage access | SQLite, PostgreSQL or MySQL 8.4+ |
| Professional | A protected review link and exact promotion | Static HTML or SQLite, with a separate preview host |

![Preview, publish and manage access](https://raw.githubusercontent.com/Songhonglei/html-golive/main/docs/assets/admin-workspace/team-en.png)

Check an existing site before publishing a revision. After review, use the candidate ID from the result.

```sh
golive access ledger
golive stage ledger updated.html --dry-run --json
golive stage ledger updated.html --expect BASELINE --json
golive promote ledger CANDIDATE_ID --json
```

Replace BASELINE with the stage preflight's baseline. Verify the preview before promotion. The local `preview` command remains available for single-file development. Agents can use `link`, `checkout`, `diff` and `publish --linked` to detect conflicting edits. Use `status OPERATION_ID` when a receipt is lost.

[Team setup](https://github.com/Songhonglei/html-golive/blob/main/docs/release-0.10.0.md) · [Agent commands](https://github.com/Songhonglei/html-golive/blob/main/docs/agents.md) · [Database guide](https://github.com/Songhonglei/html-golive/blob/main/docs/backend-validation.md)

## Upgrading

```bash
pip install -U html-golive
golive serve restart     # a running server keeps the OLD code until restarted
golive doctor            # confirms CLI version == running service version
```

Two things bite people:

- **Updating the code does not update a running server.** Restart it, then
  let `golive doctor` confirm the two versions match.
- **Clones made before v0.7.0 cannot `git pull`.** That release
  force-pushed `main` and rewrote history. Recovery commands are in the
  guide below (force pushes to `main` are now blocked).

📖 **[docs/upgrading.md](https://github.com/Songhonglei/html-golive/blob/main/docs/upgrading.md)** — PyPI / pipx / git paths, the
v0.7.0 history-rewrite recovery (with and without local changes), the
0.6→0.7 SQLite data-layer default change, and how to roll back.

## Features

**Publishing & content**
- Single HTML / directory / zip / tar.gz publishing with asset bundling
- 19 built-in CSS beautification styles (`--style`, custom font CDN via
  `GOLIVE_FONT_CDN_BASE`)
- Image compression (`--compress`) and pluggable image upload
  (`GOLIVE_UPLOADER_CMD` command template, or native S3 uploader)
- Website cloning (`golive clone <url>`) with static snapshot mode

**Operations**
- Short slugs with reserved-word and collision checks
- Rollback with 10 snapshots per site
- Built-in static server with JSON API and health endpoint
- Live preview with hot reload and style-switch panel
- `golive doctor` one-screen report: CLI vs running-service version,
  all three backends with paths and sizes, skill status, audit log
- Background service management: `golive serve start|status|stop|restart|logs`

**Data & backends** *(v0.2, SQLite data layer in v0.7)*
- `window.TemplateAPI` / `window.SupabaseAPI` injection — static pages
  get a real database with zero backend code
- Three independent backend layers, each switchable on its own:
  - **storage** (site HTML): `local` *(default)* / `s3` / `supabase`
  - **registry** (site metadata): `sqlite` *(default)* / `postgres` / `mysql` / `supabase`
  - **data** (TemplateAPI rows): `sqlite` *(default)* / `postgres` / `mysql` /
    `supabase` / `none`
  Defaults are fully local — SQLite files under `GOLIVE_HOME`, nothing
  to register. One Supabase project can back all three when you want
  them shared across machines.
- `golive migrate-check` — port pages from other golive deployments
- Docker Compose deployment (+ optional MinIO profile)

**Editing, identity & watermarking** *(v0.3, signature-verified OIDC in v0.8)*
- In-browser inline editor (`publish --enable-editor`): contenteditable
  text editing with a save API that re-runs the full security pipeline,
  snapshots before every overwrite, and enforces owner/maintainer ACLs
  (`golive maintainer add/remove/list`)
- Page watermarking (`--watermark [text]`): canvas-tiled identity
  watermark — OIDC user, static text, or page meta tag; optional
  view-report webhook; `GOLIVE_WATERMARK_OFF=1` kill switch
- **Signature-verified OIDC login** (v0.8.0): `auth.provider: oidc`
  with Google / Keycloak / Authentik / any discovery-document IdP;
  PKCE + signed session cookies; every `id_token` checked against IdP
  signing keys (iss/aud/exp/nonce, `alg: none` refused); presets for
  common providers; sessions accepted by the management and editor APIs
- Optional **LLM security review** of weak scan hits via any
  OpenAI-compatible endpoint (`security.llm.*`), with a conservative
  degrade path and a `strict_mode` gate

**Admin portal** *(v0.5, config-store in v0.8)*
- Web management portal at `/admin`: site list/search, metadata editing,
  maintainer & ownership management, snapshot rollback, delete with
  slug confirmation — role-scoped (owner / maintainer / superadmin via
  `admin.admins` or `GOLIVE_ADMINS`), plus superadmin stats dashboard
  and a JSONL audit trail (`/api/admin/*` JSON API for scripting)
- **9-page admin console** (v0.8.0): identity, data backends, security,
  global parameters — all configurable through the web UI with
  **config-store**: settings saved to the registry are live on next
  restart, no yaml editing required

**AI agent skill** *(v0.7)*
- `golive skill install` drops a ready-made AgentSkill into your agent's
  skills directory (auto-detected), teaching it to probe the environment
  before acting, publish and update by slug, wire up `TemplateAPI`, and
  never confuse this self-hosted CLI with a hosted deployment service
- Ships inside the wheel, so installation works offline;
  `golive skill status` flags version drift

**Safety**
- Credential / PII scanning on every publish (YAML-extensible rules)
- Refusals identify the credential without reprinting it; `redact_mode:
  strict` withholds the host/database metadata too, for CI logs *(v0.9)*
- Per-publish manifests + `golive doctor --site` to detect a page changed
  outside golive *(v0.9)*
- Path-traversal-hardened server and archive extraction
- Token-protected management API (`GOLIVE_TOKEN`)

## Architecture

```
┌────────────── golive core (pure logic) ───────────────────┐
│ bundle / image compress / CSS styles / clone / preview /  │
│ security scanner / slug checker                           │
└──────┬──────────────────┬──────────────────┬──────────────┘
  StorageBackend    RegistryBackend     DataBackend
  site HTML/assets  site metadata       TemplateAPI/SupabaseAPI
       │                  │                  │
  local-fs / s3 /    sqlite / postgres / mysql /   sqlite (local file) /
  supabase storage   supabase             postgres / mysql / supabase (PostgREST) / none
       │
  AuthProvider: none (default) / token (GOLIVE_TOKEN) / oidc (generic OIDC)
```

All data lives under `GOLIVE_HOME` (default `~/.golive/`):

```
~/.golive/
├── sites/<site_id>/index.html   published content
├── backups/<site_id>/           rollback snapshots (max 10)
├── registry.db                  SQLite registry + managed superadmins
├── data.db                      SQLite data layer (TemplateAPI rows)
├── audit.log                    admin action trail
├── logs/                        operation log
└── cache/                       style backups etc.
```

With the default backends the three SQLite/filesystem entries above are
the entire persistence story — no external service is involved. Pages
using `TemplateAPI` reach `data.db` through `golive serve`'s
`/api/data` endpoint, so they must be loaded from the server rather than
opened as `file://`. See [docs/data-layer.md](https://github.com/Songhonglei/html-golive/blob/main/docs/data-layer.md).

## Configuration

Everything works with zero config. Two layers of knobs, **env always
wins over yaml**:

### golive.yaml (backend selection)

Lookup order: `--config <path>` → `$GOLIVE_CONFIG` → `./golive.yaml` →
`$GOLIVE_HOME/golive.yaml`. Full annotated example:
[golive.example.yaml](https://github.com/Songhonglei/html-golive/blob/main/golive.example.yaml) · backend combinations:
[docs/backends.md](https://github.com/Songhonglei/html-golive/blob/main/docs/backends.md)

### Environment variables

| Variable | Purpose |
|---|---|
| `GOLIVE_HOME` | data directory (default `~/.golive/`) |
| `GOLIVE_TOKEN` | protect `/api/sites` (Bearer or `X-Golive-Token`) |
| `GOLIVE_EDITOR_TOKEN` | online-editor save token (falls back to `GOLIVE_TOKEN`) |
| `GOLIVE_WATERMARK_TEXT` / `GOLIVE_WATERMARK_OFF` | watermark text / global kill switch |
| `GOLIVE_OIDC_CLIENT_SECRET` / `GOLIVE_COOKIE_SECRET` | OIDC client secret / session-cookie HMAC key |
| `GOLIVE_LLM_BASE_URL` / `GOLIVE_LLM_MODEL` / `GOLIVE_LLM_API_KEY` | LLM security review endpoint |
| `GOLIVE_FONT_CDN_BASE` | swap `fonts.googleapis.com` for your font mirror |
| `GOLIVE_UPLOADER_CMD` | image-upload command template (`mytool up {file}`) |
| `GOLIVE_SUPABASE_URL` / `_ANON_KEY` / `_SERVICE_KEY` | Supabase backends |
| `GOLIVE_S3_AK` / `GOLIVE_S3_SK` | S3-compatible backends |
| `FIRECRAWL_API_KEY` | optional JS-heavy-page fallback for `golive clone` |

### Network behavior

golive makes **no outbound calls** at publish/serve time. Exceptions:
`golive clone <url>` fetches the target page; `golive preview` downloads
a one-time Tailwind cache from `cdn.tailwindcss.com` on first run (fails
silently offline); injected styles reference public font CDNs
(override with `GOLIVE_FONT_CDN_BASE`); your own uploader command and
configured backends.

## Data layer: give static pages a database

No server code to write. SQLite by default, so this works out of the box;
point it at your own PostgreSQL or a Supabase project when you outgrow that:

```bash
golive publish app.html --data-model myapp_v1   # sqlite: nothing to set up
golive serve
```

Your page then simply calls:

```js
// namespaced record store
await TemplateAPI.upsert({ name: 'vote:alice', content: {n: 1} });
const { total, list } = await TemplateAPI.listAll();

// or direct table access
const { rows } = await SupabaseAPI.query('feedback', { limit: 50 });
```

Four backends, two shapes:

| Backend | Shape | Setup |
|---|---|---|
| `sqlite` | server-proxied | none — the default |
| `postgres` | server-proxied | `pip install 'html-golive[postgres]'` + `GOLIVE_PG_DSN` |
| `mysql` | server-proxied | `pip install 'html-golive[mysql]'` + `GOLIVE_MYSQL_DSN` (MySQL 8.4+) |
| `supabase` | page-direct | Supabase project + anon key |

**Server-proxied** backends keep the database connection on the server; the
page calls golive's `/api/data` and no credentials (no database DSN) ever
reach the browser. **Page-direct** (Supabase) embeds the anon key in the
HTML, so RLS is mandatory there.

API signatures are **stable contracts** — pages built on any golive
deployment run unchanged on yours. Full guide, including the RLS notes:
[docs/data-layer.md](https://github.com/Songhonglei/html-golive/blob/main/docs/data-layer.md).

> **Note**: if no data backend is configured, `--data-model` publishes
> still succeed — the page gets a stub API that raises a clear
> "data backend not configured" error at call time (a warning is also
> printed at publish time).

Porting pages from another deployment?
`golive migrate-check page.html` reports anything deployment-specific
([migration guide](https://github.com/Songhonglei/html-golive/blob/main/docs/migrate-from-intranet.md)).

## Security scanning

Every publish is scanned against built-in rules — API keys, private
keys, database connection strings, PII patterns. Strong hits block the
publish; weak hits warn — and can optionally get a semantic second pass
from any OpenAI-compatible LLM (`security.llm.base_url`; works with
OpenAI / Azure / Ollama / self-hosted gateways). Unconfigured installs
keep pure rule verdicts; `strict_mode: true` refuses to publish without
AI review. Extend with your own YAML rules, or bypass a false positive
for content warnings with `--skip-content-scan`; credentials always block. Details: [docs/security.md](https://github.com/Songhonglei/html-golive/blob/main/docs/security.md)

## Docker

```bash
docker compose up -d golive                 # golive serve on :8787
docker compose --profile minio up -d        # + local S3 stack for images
```

## Roadmap

Version 0.10.0 delivers M1–M4, covering preflight, private sites, Agent collaboration and isolated preview promotion. Next validation targets include a second Mac, enterprise OIDC and reverse proxies. Support for additional preview databases depends on isolation and rollback tests.

[Roadmap](https://github.com/Songhonglei/html-golive/blob/main/docs/roadmap.md) · [Acceptance results](https://github.com/Songhonglei/html-golive/blob/main/docs/team-publishing-results.zh-CN.md)

## Contributing

Issues and pull requests are welcome — see
[CONTRIBUTING.md](https://github.com/Songhonglei/html-golive/blob/main/CONTRIBUTING.md) for the development setup, code
conventions and what a good bug report looks like. The whole test suite
runs offline with no cloud account:

```bash
pip install -e '.[image,dev]'
python -m pytest tests/ -q
```

## License

[MIT](https://github.com/Songhonglei/html-golive/blob/main/LICENSE) © 2026 Songhonglei

---

中文文档请见 [README.zh-CN.md](https://github.com/Songhonglei/html-golive/blob/main/README.zh-CN.md)。

[Four-backend setup and acceptance guide](https://github.com/Songhonglei/html-golive/blob/main/docs/backend-validation.md).
