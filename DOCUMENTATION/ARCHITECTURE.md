# Architecture Reference

Technical reference for `amazon-image-automation` reflecting the repository state as of PR #21 (`518e033`).

See also: [README.md](../README.md) · [CATALOG_RULES.md](CATALOG_RULES.md) · [ANALYSIS.md](ANALYSIS.md) · [project_flowchart.mmd](project_flowchart.mmd) · [REMEDIATION.md](REMEDIATION.md) (historical baseline).

---

## 1. System Overview

`amazon-image-automation` is a local, self-hosted product-image studio combining:

- **Product acquisition**: Optional PA-API 5.0 / SP-API client (`src/api_fetcher.py`, see [ANALYSIS.md](ANALYSIS.md) for current defects) with Playwright Amazon scraping (`src/scraper.py`) and an SSRF-hardened image downloader (`src/downloader.py`).
- **Dynamic planning & casting**: Local product brief extraction (`src/product_brief.py`), deterministic ASIN-seeded casting (`src/casting.py`), editable marketplace catalogue rules (`src/catalog_rules.py`), optional AI structured planning (`src/planning.py`) via the active web provider with deterministic local fallback, and self-contained prompt assembly (`src/prompts.py`).
- **Dual website image providers**: Automated browser sessions against either **Google Gemini** (`https://gemini.google.com/images`) or **OpenAI ChatGPT** (`https://chatgpt.com/`) using an existing loopback Chrome CDP session (`src/gemini_session.py`, `src/gemini_web.py`, `src/chatgpt_web.py`). **Neither provider uses a paid API key.**
- **Three generation/storage layouts**:
  1. **Shared catalogue masters (`catalog-master/`, PR #20–#21, current marketplace workflow)**: Default `2250×3000` PNG masters shared across Amazon, Myntra, Flipkart, and AJIO, with per-shot composition examples (`shot_examples/`) and non-mutating multi-marketplace JPEG ZIP exports.
  2. **Legacy per-marketplace (`marketplaces/<mp>/`, PR #19)**: Read-only/reviewable/exportable if no `catalog-master/manifest.json` exists.
  3. **Legacy 8-panel (`generated/01_hero_white.png` .. `08_detail_closeup.png`)**: Default `1536×2048` PNG bundle used by CLI (`run.py generate`/`all`/`one`/`auto`), `bot.py`, and legacy API requests without `marketplace`.
- **Multi-user RBAC & seller isolation (Phase 1–2)**: Salted `scrypt` authentication, revocable SHA-256 session tokens, seller registry, immutable output root binding, and seller-scoped job/file/download/example authorization (`src/auth.py`, `src/sellers.py`).
- **Worker topology (Phase 3)**: `shared` (1 worker, 1 shared Chrome CDP profile) or `dedicated` (1–3 workers, 1 unique loopback CDP port/profile per user ID, floor-divided tab budget) managed by a durable SQLite queue (`src/jobs.py`, `src/worker_profiles.py`).
- **Secure LAN gateway**: `run.py serve --lan-ip <private-ipv4>` builds the React SPA and serves it plus `/api/*` through Caddy 2 with an internal CA stored outside the repo (`src/lan.py`).

---

## 2. Backend Modules (`src/`, 33 Python files)

| Module | Responsibility |
| --- | --- |
| `__init__.py` | Package marker |
| `api_fetcher.py` | Async PA-API 5.0 / SP-API client with `scrape_many()` fallback *(has config-prefix and SP-API bugs; see [ANALYSIS.md](ANALYSIS.md))* |
| `api_server.py` | FastAPI app (46 routes), auth/RBAC/seller guards, CORS, `no-store` middleware, job dispatch, ZIP streaming, settings & browser control endpoints |
| `api_settings.py` | Strict Pydantic settings schema (`extra="forbid"`), write-only private credentials, atomic YAML persistence (`0o600`, `fsync`, `os.replace`) |
| `auth.py` | `data/auth.sqlite3` user/session/audit/attempt store, `scrypt` hashing (`n=2^15, r=8, p=3`), rate limiting, `create-admin` / `reset-admin` CLI |
| `backends.py` | Provider selector (`gemini` / `chatgpt`), URL lookup, driver factory, merged `image_check` config |
| `bot_commands.py` | Local JSON command handlers for `bot.py` and `run.py status` *(legacy `SLOT_IDS` only)* |
| `browser.py` | Playwright browser helpers for Amazon scraper (`launch_context`) and Gemini/ChatGPT attachment (`launch_gemini_context`, loopback CDP only in `existing` mode) |
| `casting.py` | Deterministic ASIN-seeded fictional model identity (`fresh`) vs `preserve_reference`, product-only detection, `casting.overrides.<ASIN>` |
| `catalog_rules.py` | `CatalogRules` / `SizeRule` / `ShotRule` Pydantic schemas, `DEFAULT_SIZES`, 30 `DEFAULT_SHOTS`, `effective_rules()`, `resolve_size()`, `size_ratio()` |
| `chatgpt_web.py` | `chatgpt.com` Playwright driver: signed-out detection, comparison-screen skip, multi-markup support, upload-limit detection, single-attempt submit, parallel tabs (default 7, max 8) |
| `config.py` | YAML loader + `.env` / `${ENV}` expansion, `Config` wrapper, strict `validate()`, `set_out_folder()`, `source_asin_dir()`, `asin_dir()` |
| `downloader.py` | SSRF-guarded Amazon CDN downloader (HTTPS allowlist, manual 4-hop redirect checks, 30 MB cap, PIL decode, dedupe, atomic gallery swap) |
| `gemini_session.py` | Normal installed Chrome sign-in launcher (no Playwright/CDP), CDP automation launcher, `browser_status()`, UI readiness checks for Gemini and ChatGPT |
| `gemini_web.py` | Gemini web Playwright driver: `/images` direct flow, `/u/<index>/images` email verification, overflow/lightbox native downloads, parallel tabs (default 8, max 8), selector diagnostics (`probe`) |
| `jobs.py` | Durable SQLite `JobStore` (WAL, `BEGIN IMMEDIATE`), `FileLock` single-manager guard, `JobManager` thread pool, conflict-aware claiming, cooperative pause/cancel, atomic scrape→generate follow-up |
| `lan.py` | RFC 1918 validation, Caddy 2 config generation, external CA storage (`%LOCALAPPDATA%\AmazonImageAutomation\lan\...`), strict TLS readiness probe, public `.cer` export + SHA-256 fingerprint |
| `marketplaces.py` | Marketplace category classifier (`apparel`, `kids_apparel`, `footwear`, `jewellery`, `bags`, `accessories`, `beauty`, `food`, `electronics`, `home`, `general`), `profile_for()`, `master_profile()`, `preview_digest()`, `export_jpeg()` |
| `models.py` | Dataclasses: `ProductData`, `SlotSpec`, `JobResult` |
| `pipeline.py` | End-to-end `scrape()` / `generate()` / `run()`, source & input SHA-256 digests, prompt caching, anchor-first identity propagation, parallel execution, validation gates, manifest persistence |
| `planning.py` | Structured JSON prompt planning request/parser/validator (`MIN_PANEL_CHARS=40`, `MAX_PANEL_CHARS=8000`), `plan_input_digest()`, fidelity wrapping |
| `product_brief.py` | Deterministic listing brief extraction (product type, main colour, materials, details, verified bullets, measurements, care, use context) and dynamic slot requirements |
| `prompt_gallery.py` | Optional bounded pose-hint loader from `DOCUMENTATION/all_prompts_compilation.json` (adult apparel slots `05`/`06` only; no raw instruction injection) |
| `prompts.py` | YAML slot loader (`prompts/aiie_studio.yaml`), self-contained prompt builder, composition-example rules |
| `provenance.py` | Read-only lineage verification shared by API, CLI, and cleanup (`lru_cache` keyed by content hashes; see [ANALYSIS.md](ANALYSIS.md) for `gemini.url`/`max_reference_images` omission) |
| `scraper.py` | Playwright Amazon product page scraper (`ImageBlockATF` parsed via `ast.literal_eval` / `json.JSONDecoder`), CAPTCHA detection (`BlockedError`) |
| `sellers.py` | Seller registry, case-insensitive folder uniqueness, `adopt_existing`, employee assignments, audit log, immutable `storage_root` check |
| `shot_examples.py` | Per-shot composition example storage (`≤3` JPEG/PNG/WebP, `≤5 MB`, normalized to `1600×1600` JPEG q=90), SHA-256 digesting |
| `tracker.py` | Locked atomic `CsvTracker` (formula-injection escaping, per-folder `tracking.csv` when scoped) and optional `SheetsTracker` (`gspread`, default folder only) |
| `utils.py` | Path safety (`direct_child` / `safe_child`, symlink/junction/case-alias checks), atomic writes, `operation_lock()`, ASIN parsing, pixel fingerprints, image QA |
| `wm_clean.py` | Optional external watermark cleaner wrapper, atomic replacement, hash-bound `_with_watermark/` provenance, residual-mark rollback *(legacy `SLOT_IDS` only)* |
| `wm_worker.py` | Subprocess runner invoking external `wm_core.py` + `lama_fp32.onnx` with residual ghost QA |
| `worker_profiles.py` | Dedicated worker validation, conservative floor-divided tab budget, `psutil`-based loopback CDP + `--user-data-dir` ownership attestation |

Root entry points: `run.py` (CLI: `login`, `browser-start`, `browser-status`, `scrape`, `generate`, `all`, `one`, `clean`, `status`, `health`, `auto`, `api`, `serve`, `dashboard`, `probe`), `bot.py` (local JSON interface: `status`, `generate`, `clean`).

---

## 3. REST API Inventory (`src/api_server.py`, 46 routes)

FastAPI runs with `docs_url=None, redoc_url=None, openapi_url=None`. All `/api/*` responses include `Cache-Control: private, no-store` and use the envelope `{"success": bool, "data": ..., "error": ..., "message": ...}` (except `/health` and binary responses).

**Auth tiers:**
- **None**: unauthenticated liveness check.
- **Transport**: `require_secure_transport` (requires HTTPS unless client IP is loopback; validates `Origin`).
- **Session** (`authorize`): Bearer token required; allows `mustChangePassword=True`.
- **Workspace** (`require_workspace`): Bearer token + password already changed.
- **Admin** (`protected`): Workspace + `role == "admin"`.
- **Local browser** (`require_local_gemini_action`): Admin + matching `worker_mode` + loopback client (unless `api.allow_remote_browser_controls: true`) + `active_count() == 0` + `gemini.browser_mode: existing`.

| Method | Path | Auth Tier | Seller Scope / Notes | Response |
| --- | --- | --- | --- | --- |
| `GET` | `/health` | None | Liveness probe (hidden from OpenAPI) | Raw `{"status":"ok"}` |
| `POST` | `/api/auth/login` | Transport | `{username, password}` (throttled) | `{token, user, expiresAt}` |
| `GET` | `/api/auth/me` | Session | Current user profile | User JSON |
| `POST` | `/api/auth/logout` | Session | Deletes current session token | `null` |
| `POST` | `/api/auth/password` | Session | `{currentPassword, password}` (revokes all sessions) | `null` |
| `GET` | `/api/users` | Admin | List all accounts | User list |
| `POST` | `/api/users` | Admin | Create user (`password` 15–128 chars) | 201 Created user |
| `POST` | `/api/users/{user_id}/update` | Admin | Update `name`, `role`, `active` (revokes sessions & assignments on role/active change) | Updated user |
| `POST` | `/api/users/{user_id}/reset-password` | Admin | Temporary password reset (blocked for self) | `null` |
| `GET` | `/api/users/audit` | Admin | Last 200 `auth_audit` rows | Audit list |
| `GET` | `/api/sellers` | Workspace | Admin: all; employee: assigned active sellers | Seller list |
| `GET` | `/api/sellers/audit` | Admin | Last 200 `seller_audit` rows | Audit list |
| `POST` | `/api/sellers` | Admin | Create or adopt existing folder (rejects unfinished jobs in folder) | 201 Seller |
| `POST` | `/api/sellers/{seller_id}/update` | Admin | Rename, archive (no unfinished jobs), or reassign employees | Seller |
| `GET` | `/api/outputs` | Workspace | Available output folders / assigned sellers | `OutputFolders` |
| `POST` | `/api/outputs` | Admin | Create unregistered folder (rejects registered seller collisions) | 201 Outputs + `created` |
| `GET` | `/api/workspace/options` | Workspace | `?out=` — provider, watermark flag, worker mode/assignment | Options JSON |
| `POST` | `/api/generation/preview` | Workspace | Per-ASIN master + marketplace export profile, `profileDigest`, slot states, examples | Preview JSON |
| `POST` | `/api/asins/{asin}/shots/{shot}/examples` | Workspace (write) | Base64 upload (`≤5 MB` image), blocked if active job on ASIN | Example list |
| `POST` | `/api/asins/{asin}/shots/{shot}/examples/remove` | Workspace (write) | Remove example by SHA-256 ID, blocked if active job | Example list |
| `GET` | `/api/asins/{asin}/shots/{shot}/examples/{example_id}` | Workspace | Served with `nosniff`, `no-store` | `image/jpeg` |
| `GET` | `/api/asins/{asin}/export-options` | Workspace | Shared-master compatibility across 4 marketplaces | Export options |
| `POST` | `/api/download` | Workspace | Up to 200 ASINs; PNG masters or JPEG `exportTargets` (up to 4 markets) | `application/zip` (`ZIP_STORED`) |
| `GET` | `/api/asins/{asin}/plan` | Workspace | `?out=&marketplace=` — saved plan (or synthetic fallback if `product.json` exists) | Plan JSON |
| `GET` | `/api/asins` | Workspace | `?out=&search=&status=&brand=&date_from=&date_to=` | ASIN list |
| `GET` | `/api/asins/{asin}` | Workspace | `?out=` — single product summary | ASIN JSON |
| `POST` | `/api/asins` | Workspace (write) | Queue scrape job (`asins≤1000`, `scrapeOnly` defaults `false`) | 202 `{jobId}` |
| `GET` | `/api/asins/{asin}/slots` | Workspace | `?out=&marketplace=` — slot states & review status | Slot list |
| `GET` | `/api/asins/{asin}/slots/{slot_id}/image` | Workspace | `?out=&marketplace=` — served with `nosniff`, `no-store` | Image bytes |
| `POST` | `/api/asins/{asin}/review` | Workspace (write) | Approve/reject with notes, bound to file digest; blocked if active job | Updated slots |
| `POST` | `/api/generate` | Workspace (write) | Queue legacy 8-panel or marketplace shared-master generation | 202 `{jobId}` |
| `GET` | `/api/jobs` | Workspace | `?limit=200&out=` — admin: all; employee: assigned sellers | Job list |
| `GET` | `/api/jobs/{job_id}` | Workspace | Visible to admin or assigned seller member | Job JSON |
| `POST` | `/api/jobs/control` | Workspace | `pause`/`resume`/`cancel`/`retry` (owner or admin) | Job JSON |
| `GET` | `/api/watermark/jobs` | Workspace | Legacy `SLOT_IDS` cleanup status | Watermark list |
| `POST` | `/api/watermark/clean` | Workspace (write) | Queue standalone cleanup job | 202 `{jobId}` |
| `GET` | `/api/stats` | Workspace | Aggregate metrics (legacy `SLOT_IDS` only) | Stats JSON |
| `GET` | `/api/gemini/connection` | Admin | Shared provider browser/UI status | Connection JSON |
| `POST` | `/api/gemini/connect` | Local browser (`shared`) | Open normal installed Chrome for sign-in | Connection JSON |
| `POST` | `/api/gemini/start` | Local browser (`shared`) | Launch Chrome with loopback CDP on same profile | Connection JSON |
| `POST` | `/api/gemini/verify` | Local browser (`shared`) | Verify provider editor readiness | Connection JSON |
| `GET` | `/api/workers` | Admin | Worker topology, tab budget, profile states | Workers JSON |
| `POST` | `/api/workers/{user_id}/{action}` | Local browser (`dedicated`) | `action`: `connect` \| `start` \| `verify` | Worker JSON |
| `GET` | `/api/health` | Admin | Scraper, provider, Gemini, watermark, storage, jobs summary | Health JSON |
| `GET` | `/api/settings` | Admin | Curated public settings (secrets omitted) | Settings JSON |
| `POST` | `/api/settings` | Admin | Validate & atomically persist `config.yaml` (blocked if active jobs; validates `output.root` lock) | Saved settings |

---

## 4. Database Schemas

### `data/auth.sqlite3` (`api.auth_db`, `src/auth.py` + `src/sellers.py`)

Created with `0o600` file permissions and `PRAGMA foreign_keys=ON` (default journal mode; WAL not enabled):

- `users`: `id` (PK), `username` (UNIQUE, `^[a-z0-9][a-z0-9._-]{2,63}$`), `name`, `role` (`admin` | `employee`), `active` (`0` | `1`), `salt` (16 B BLOB), `password_hash` (32 B `scrypt` BLOB), `must_change` (`0` | `1`), `created_at`, `version` (monotonic revocation counter).
- `sessions`: `token_hash` (PK, SHA-256 hex), `user_id` (FK → `users`), `expires_at` (12 h TTL), `last_seen` (30 min idle expiry). Indexed on `user_id`.
- `login_attempts`: `key` (PK, IP or username bucket), `count`, `reset_at` (15 min window; IP cap `60`, account cap `8`, password-change cap `8`).
- `auth_audit`: `id` (PK), `at`, `actor_id`, `target_id`, `action`.
- `sellers`: `id` (PK), `name`, `folder`, `folder_key` (UNIQUE casefold), `active` (`0` | `1`), `created_at`, `created_by` (FK → `users`), `storage_root` (immutable `normcase(resolve(output.root))`).
- `seller_members`: `seller_id` (FK → `sellers`), `user_id` (FK → `users`), composite PK `(seller_id, user_id)`. Indexed on `user_id`.
- `seller_audit`: `id` (PK), `at`, `actor_id` (FK → `users`), `seller_id` (FK → `sellers`), `action`, `detail`.

### `data/jobs.sqlite3` (`api.jobs_db`, `src/jobs.py`)

WAL mode (`PRAGMA journal_mode=WAL`, `PRAGMA busy_timeout=10000`), writes wrapped in `BEGIN IMMEDIATE`, manager exclusivity via `<jobs_db>.worker.lock` (`FileLock`):

- `jobs`: `id` (PK), `status`, `created_at`, `record` (JSON payload including `ownerId`, `sellerId`, `outputFolder`, `marketplace`, `retryOf`, `parentJobId`, `childJobId`, progress counters, `payload`, and `results`). Indexed on `(status, created_at)`. `public_job()` strips `payload` and `results`.

---

## 5. Worker Claiming & Conflict Matrix

In `JobStore.claim()`, a queued job can start only if no started unfinished job (`running`, `pausing`, `paused`, `cancelling` with `startedAt != null`) conflicts on any of:

1. Same `ownerId` (one running job per user).
2. Either job targets the default folder (`""`).
3. Same `outputFolder` (case-insensitive).
4. Both jobs have `kind == "scrape"` (shared scraper session).

In `dedicated` mode (`max_workers` 1–3, `max_parallel_tabs` `max_workers..24`), distinct employees working on distinct assigned sellers can run `generate` (or `watermark`) concurrently. Each worker's tab limit is capped to `min(max_parallel_tabs // max_workers, <provider>.parallel_tabs)`. A started paused job holds its worker, owner, and folder locks until resumed or cancelled. On process restart, started unfinished jobs become `interrupted` and require explicit operator retry.

---

## 6. Security Model

- **Authentication**: Password length 15–128 chars; `scrypt` (`n=2^15, r=8, p=3, maxmem=64 MiB`) bounded to 4 concurrent derivations (`BoundedSemaphore(4)`), constant-time comparison even for unknown usernames; tokens stored only as SHA-256 digests; role/active/password changes bump `users.version` and wipe all sessions (role/active changes also revoke all `seller_members`).
- **Transport**: Non-loopback HTTP logins and session traffic are rejected. `run.py serve` binds FastAPI to `127.0.0.1` and puts Caddy 2 in front with `tls internal`, `admin off`, security headers (`nosniff`, `DENY`, `no-referrer`, CSP), and stripped/rewritten forwarded headers.
- **Authorization**: Every operational route re-checks seller membership (`403` generic message to prevent folder enumeration). Unbound legacy jobs, default folder, unregistered folders, global settings, and browser controls are admin-only.
- **Filesystem & SSRF**: `direct_child()` / `safe_child()` reject traversal, symlinks, Windows junctions, and case aliases. `downloader.py` allows HTTPS only on `*.media-amazon.com` and `*.ssl-images-amazon.com` with manual 4-hop redirect validation, 30 MB cap, and full PIL decode. `CsvTracker` neutralizes formula prefixes (`=`, `+`, `-`, `@`).
- **Browser isolation**: CDP endpoints must be loopback-only (`127.0.0.1` / `::1`; note `open_automation_chrome()` accepts `127.0.0.1` only). Dedicated workers verify via `psutil` that exactly one Chrome process listens on the assigned port with the exact `--user-data-dir`. No cookies are copied or stored in the database.

---

## 7. Frontend Architecture (`frontend/`)

- **Stack**: Vite 6.4.6, React 18.3.1, TypeScript 5.9.3 (strict), React Router 7.18.7, TanStack Query 5.90.12, Lucide icons.
- **Session/Query state (`src/context.tsx`)**: Stores connection & selected output folder in `sessionStorage` only (`image-studio.connection.v1`, `image-studio.output.v1`). `ApiClient` sends `credentials: "omit"` and Bearer token only, validates `body.success === true`, enforces `/api/` path prefix, and fetches images/examples as authenticated blobs with `URL.revokeObjectURL` cleanup.
- **9 pages** (`Dashboard`, `Asins`, `Generation`, `Images`, `Watermark`, `Settings`, `Users` + `AccountPage`, `Sellers`, `Help`) and **14 components** (`AsinInput`, `CatalogRules`, `Common`, `Connection`, `Downloads`, `GeminiConnection`, `Images`, `Jobs`, `MarketplaceExport`, `MarketplaceSelect`, `OutputSwitcher`, `PlanPanel`, `ShotExamples`, `Tabs`).
- See [frontend/README.md](../frontend/README.md) for routes, scripts, and UI caveats.

---

## 8. Validation & CI (`.github/workflows/validation.yml`)

- **Python matrix (`ubuntu-latest`, `windows-latest`, Python 3.12)**: installs `requirements-dev.txt`, runs `compileall`, `pyflakes src run.py bot.py`, installs Caddy on Linux, runs `pytest -q` (`AMZ_REQUIRE_CADDY=1` on Linux, `0` on Windows).
- **Frontend (`ubuntu-latest`, Node 22 + Python 3.12)**: installs `requirements.txt`, `npm ci`, `npm run typecheck`, `npm test -- --run`, `npm run test:api`, `npm run build`.
- **Test inventory**: 26 Python `test_*.py` files (312 `def test_*` functions: 219 top-level + 93 class methods; `test_e2e_workflow.py` gated on `AMZ_LIVE_E2E=1`, Caddy TLS test gated on `caddy` / `AMZ_REQUIRE_CADDY=1`, symlink test skips on OS `OSError`) plus 5 Vitest files (`api`, `gemini-connection`, `studio`, `workspace`, and live loopback `http.integration`).
