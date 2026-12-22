# Amazon Image Automation

A local, self-hosted pipeline and dashboard for turning Amazon product listings and reference photographs into marketplace-ready image sets using either the **Google Gemini** (`https://gemini.google.com/images`) or **OpenAI ChatGPT** (`https://chatgpt.com/`) website via local Chrome automation. **Neither provider uses a paid image-generation API key.**

It supports:

- **Shared catalogue masters (current marketplace workflow, PR #20–#21)**: Editable `catalog.rules` presets, default `2250×3000` PNG shared masters under `<out_root>/<ASIN>/catalog-master/`, per-shot composition reference examples (`shot_examples/`), shared cross-marketplace human review, and non-mutating multi-marketplace JPEG ZIP export for **Amazon India**, **Myntra**, **Flipkart**, and **AJIO**.
- **Legacy 8-panel workflow**: Canonical `01_hero_white`–`08_detail_closeup` PNG panels (default `1536×2048`, `3:4`) used by CLI commands, `bot.py`, and non-marketplace API calls.
- **Multi-user RBAC & seller isolation (Phases 1–2)**: Individual `scrypt`-hashed accounts, revocable sessions, persistent seller registry, immutable output root binding, and seller-scoped job/file/download/example authorization.
- **Shared or dedicated worker topology (Phase 3)**: One shared Chrome CDP session by default, or opt-in `dedicated` mode (`1–3` concurrent workers, one loopback Chrome profile/port per user ID).
- **One-command secure LAN launcher**: `python run.py serve --lan-ip <private-ipv4>` builds the React dashboard and serves it plus `/api/*` through Caddy 2 HTTPS with a private local CA.

No Redis server is required. Technical validation checks file decoding, geometry, reference echoes, exact pixel duplicates, provenance, and resume state — **it does not establish product fidelity, text accuracy, model identity, or marketplace compliance.** Inspect every generated and exported image manually before publishing.

## Documentation Map

| Document | Contents |
| --- | --- |
| [DOCUMENTATION/ARCHITECTURE.md](DOCUMENTATION/ARCHITECTURE.md) | All 33 `src/` modules, 46-route REST API table, SQLite schemas, worker conflict matrix, security model, and CI overview |
| [DOCUMENTATION/CATALOG_RULES.md](DOCUMENTATION/CATALOG_RULES.md) | `catalog.rules` configuration, default marketplace sizes, 30-shot library, shared `catalog-master/`, `shot_examples/`, and JPEG export |
| [DOCUMENTATION/ANALYSIS.md](DOCUMENTATION/ANALYSIS.md) | Active audit findings (`config.yaml` nesting, `provenance.py`, `api_fetcher.py`, `gemini_web.py`, `api_server.py`, `wm_clean.py`, repo hygiene, frontend bugs, dead code) |
| [DOCUMENTATION/project_flowchart.mmd](DOCUMENTATION/project_flowchart.mmd) | End-to-end architecture Mermaid diagram |
| [frontend/README.md](frontend/README.md) | Dashboard routes, dev/build setup, HTTP integration runner, and UI caveats |
| [DOCUMENTATION/REMEDIATION.md](DOCUMENTATION/REMEDIATION.md) | Historical Gemini-only remediation baseline |

## Project Layout

```text
amazon-image-automation/
├── run.py                    # Main CLI entry point (scrape/generate/serve/api/probe/...)
├── bot.py                    # Local JSON command wrapper (status/generate/clean)
├── *.bat                     # Windows wrappers requiring .venv\Scripts\python.exe
├── config.example.yaml       # Portable configuration template (fallback if config.yaml absent)
├── prompts/aiie_studio.yaml  # Legacy 8-panel slot definitions and rules
├── src/                      # 33 Python backend modules (pipeline, providers, API, RBAC, LAN)
├── frontend/                 # Vite 6 + React 18 + TypeScript dashboard
├── tests/                    # 26 offline Python regression suites (+ gated live E2E / Caddy tests)
└── DOCUMENTATION/            # Architecture, catalogue rules, analysis, flowchart, historical prompts
```

---

## Install & Quick Verification

Use **Python 3.12** (tested in CI on Linux and Windows) and, for the dashboard, **Node.js 22.12 or newer**. Run commands from the repository root unless noted otherwise.

```sh
python -m venv .venv
# Windows PowerShell:
.venv\Scripts\Activate.ps1
# macOS / Linux:
# source .venv/bin/activate

python -m pip install -r requirements.txt
python -m playwright install chromium
```

Copy `config.example.yaml` to `config.yaml` and adjust paths and marketplace settings:

```powershell
# Windows PowerShell
Copy-Item config.example.yaml config.yaml
# macOS / Linux
cp config.example.yaml config.yaml
```

If `config.yaml` does not exist, `load_config()` falls back to `config.example.yaml` automatically. Use `--config other.yaml` to select another file. Relative paths resolve from the repository root.

Verify the install offline (without touching Amazon, Gemini, or ChatGPT):

```sh
python run.py health
python -m pip install -r requirements-dev.txt
python -m pytest -q
```

An optional `.env` file can supply environment variables referenced via `${VAR}` syntax in YAML or Google Sheets credentials (see `.env.example`).

---

## Generation Workflows

### 1. Marketplace shared masters (current dashboard workflow)

The **Generation** page selects a target marketplace (`amazon`, `myntra`, `flipkart`, `ajio`), quality tier (`standard`, `highQuality`, `highRes`), and validated shot IDs derived from scraped `product.json` facts.

- **Dashboard scrape-only collection**: **ASIN workspace** sends `scrapeOnly: true` so employees choose shots before generating.
- **Shared master directory**: `<out_root>/<ASIN>/catalog-master/{prompts/, generated/shot_*.png, manifest.json, README.md}` (default `2250×3000` PNG, `3:4`). Source facts and references stay under `<out_root>/<ASIN>/`.
- **Editable rules**: Admins customize master dimensions, marketplace/category size overrides, and the 30-shot library under **Settings > Catalogue rules** (persisted under `catalog.rules` in `config.yaml`).
- **Composition examples (`src/shot_examples.py`)**: Up to 3 JPEG/PNG/WebP images per shot (≤5 MB each) stored under `<out_root>/<ASIN>/shot_examples/<shot_id>/`. Changing an example invalidates **only that shot**.
- **Shared review & non-mutating JPEG export**: Approve/reject once per shared master, then export ZIP archives targeting one or more marketplaces using `ImageOps.pad` (white padding for `shot_white`, sampled border colour otherwise), sRGB/72 DPI metadata, and per-market byte caps.

| Marketplace | `standard` | `highQuality` | `highRes` (default) | Ratio | White main | Max images | JPEG byte range |
| --- | --- | --- | --- | --- | --- | --- | --- |
| Amazon India | `1600×1920` | `1800×2160` | `2000×2400` | `5:6` | Yes (`shot_white`) | 9 | None |
| Myntra | `1080×1440` | `1800×2400` | `2250×3000` | `3:4` | Yes (`shot_white`) | 8 | `500 KB – 1 MB` |
| Flipkart | `1080×1440` | `1500×2000` | `1800×2400` | `3:4` | No (`shot_hero`) | 8 | None |
| AJIO | `1080×1350` | `1200×1500` | `1600×2000` | `4:5` | No (`shot_hero`) | Unlimited | `200 KB – 1 MB` |

These are editable production presets, not verified marketplace compliance guarantees. Earlier PR #19 per-marketplace directories (`<ASIN>/marketplaces/<mp>/`) remain readable, reviewable, and individually exportable until a `catalog-master/manifest.json` exists. See [DOCUMENTATION/CATALOG_RULES.md](DOCUMENTATION/CATALOG_RULES.md) for full details.

### 2. Legacy 8-panel bundle (`CLI`, `bot.py`, legacy API)

CLI generation and API requests without a `marketplace` produce eight canonical PNG slots (default **`1536×2048`**, `3:4`, white-padded without cropping):

| Slot ID | Purpose |
| --- | --- |
| `01_hero_white` | Main product image on pure white (`#FFFFFF`) |
| `02_back_view` | Supported rear view |
| `03_side_view` | Side or three-quarter view |
| `04_craft_story` | Visible materials, construction, or finish |
| `05_lifestyle` | Natural everyday use setting |
| `06_styling_lookbook` | Complementary styling scenario |
| `07_feature_highlight` | Editorial feature callout (verified listing attributes only) |
| `08_detail_closeup` | Tight macro detail — texture, stitching, hardware, finish (no text/rulers) |

### Dynamic prompts, casting & identity anchor

- With `studio.dynamic_prompts: true` (default), `src/product_brief.py` extracts product type, main colour, materials, details, verified bullets, measurements, and care info from the scraped listing, embedding it as structured data.
- With `studio.ai_planning: true` (default), the active website provider proposes a structured JSON prompt plan, validated by `src/planning.py` and cached per input digest. If planning fails or is disabled, deterministic local prompts are used. `prompts/prompts.json` records `planned_by`.
- With `studio.model_policy: fresh` (default), apparel prompts invent a deterministic, ASIN-seeded model identity (never copied from people in source photos). `parallel_anchor_first: true` generates the first model panel solo and attaches it as the identity reference for remaining model panels. `preserve_reference` requests keeping the reference person. Product-only categories request no people. Seller overrides go under `casting.overrides.<ASIN>`.
- Legacy prompt gallery hints (`src/prompt_gallery.py`) contribute only bounded pose suggestions for adult apparel slots `05`/`06`. Note: `config.example.yaml` sets `gallery.enabled: false`, whereas missing keys default to `True` in code — keep `gallery.enabled: false` explicit in `config.yaml`.

---

## Provider Setup & Chrome Sign-In

Select `generation.provider: gemini` (default) or `generation.provider: chatgpt`. Both attach to an **already running, loopback-only Chrome CDP session** configured under `gemini.*`:

```yaml
gemini:
  browser_mode: existing
  cdp_url: http://127.0.0.1:9222
  user_data_dir: .browser-profile-gemini
  chrome_channel: chrome
  chrome_executable_path: ""   # optional installed Chrome path
```

Chrome 136+ requires a **nondefault user-data directory** for remote debugging (never point this at your everyday Chrome `User Data` folder). Keep the CDP port bound to `127.0.0.1` only.

### Choosing a Google account in a multi-account profile

Pin the account index with `/u/<index>/images` and optionally verify the email:

```yaml
gemini:
  url: https://gemini.google.com/u/1/images
  account_email: you@example.com
```

> [!WARNING]
> See [DOCUMENTATION/ANALYSIS.md](DOCUMENTATION/ANALYSIS.md) (issue H1): `src/provenance.py` currently omits `gemini.url` and `gemini.max_reference_images` from its cache-key contract, so non-default values can cause newly generated slots to display as `stale` until that bug is fixed.

### First sign-in and recovery

1. Run `python run.py login`. Normal installed Google Chrome opens using the dedicated profile **without** Playwright or remote debugging (avoiding Google's automated-browser sign-in block). Sign in to Gemini or ChatGPT normally.
2. Close **all Chrome windows** using that profile. Never delete or copy the profile directory.
3. Run `python run.py browser-start`. Chrome starts with loopback CDP using that same profile.
4. Run `python run.py browser-status` (or `python run.py health --deep`) to confirm reachability and UI readiness.

The generator attaches to Chrome and leaves it open on exit. Neither `login` nor `browser-start` copies cookies or accesses passwords. `gemini.browser_mode: isolated` exists for advanced use, but never sign in to Google inside a Playwright-controlled browser.

### Dedicated Gemini `/images` flow

For `https://gemini.google.com/images` (including `/u/<index>/images`), the driver skips model pickers and Tools menus: it verifies a clean chat, uploads and confirms exact attachment count, fills the rich-textarea editor (`gemini.selectors.images_prompt_box`), clicks submit (`gemini.selectors.images_send_button`), waits for the new image, downloads via overflow menu/lightbox (with fallback capture), validates, normalizes to PNG, and records hashes.

### ChatGPT website provider (`generation.provider: chatgpt`)

Automates the signed-in `https://chatgpt.com/` web UI (no OpenAI API key). Uses the same dedicated Chrome profile and loopback CDP endpoint (`gemini.cdp_url`).

- Opens a separate tab with a fresh empty conversation per request, checks signed-out indicators (`Log in` / `Sign up`), dismisses comparison prompts via **Skip**, and enforces `chatgpt.parallel_tabs` (default `7`, range `1–8`).
- **Plan requirement**: Every request re-uploads up to `chatgpt.max_reference_images` photos (planning + each panel ≈ 54 uploads per 8-panel ASIN at default `6`). Free ChatGPT accounts exhaust daily upload limits quickly; when exhausted, the driver stops the batch with that error.

> [!NOTE]
> Parallel mode for both Gemini and ChatGPT submits each prompt once and stops unsubmitted tabs on uncertain submission. Sequential `GeminiWeb.send_prompt()` currently has `max_retries=2` (tracked in [DOCUMENTATION/ANALYSIS.md](DOCUMENTATION/ANALYSIS.md) as H3).

### Connecting from the dashboard

With the API running locally, open **Settings > Gemini connection** or **Generation > Gemini connection** (admin only, loopback-only by default, rejected while jobs are active):

1. Click **Connect** to open normal installed Chrome on the dedicated profile and sign in.
2. Close all windows for that profile, then click **Start saved session**.
3. Wait for or click **Check login** until the UI reports **ready**.

---

## CLI Workflow (`run.py`, `bot.py`, `.bat`)

Supply ASINs via `--asin`, comma-separated `--asins`, or a file with one ASIN or Amazon URL per line (`#` comments allowed). Use `--out <folder>` to isolate runs under `output/<folder>/<ASIN>/` (same folder name for `scrape`, `generate`, `clean`, and `status`).

```sh
# Browser lifecycle & diagnostics
python run.py login
python run.py browser-start
python run.py browser-status
python run.py health              # add --deep for live UI check
python run.py probe --interactive --steps

# Pipeline stages
python run.py scrape --asin B0DEMO1234
python run.py generate --asin B0DEMO1234
python run.py generate --asin B0DEMO1234 --dry-run
python run.py generate --asin B0DEMO1234 --slots 01_hero_white,03_side_view --force
python run.py generate --asin B0DEMO1234 --notes "Keep the supplied trim pattern visible"
python run.py all --asins data/asin.txt --out seller-a --limit 5
python run.py one --asin B0DEMO1234
python run.py auto --asin B0DEMO1234   # auto-starts Chrome CDP + scrape + generate
python run.py clean --asin B0DEMO1234
python run.py status --asin B0DEMO1234

# Servers
python run.py api                      # loopback FastAPI (recommended over python -m src.api_server)
python run.py dashboard                # Vite dev server
python run.py serve --lan-ip 192.168.0.226 --caddy "C:\Tools\Caddy\caddy.exe"
```

Exit codes: `0` success, `1` operational/partial failure, `2` invalid input/setup, `130` interrupted.

- **Windows wrappers**: `run.bat`, `login.bat`, `scrape.bat`, `generate.bat`, `clean.bat` require `.venv\Scripts\python.exe` and preserve exit codes.
- **Local JSON interface (`bot.py`)**: `python bot.py status <ASIN>`, `python bot.py generate <ASIN...> [--force]`, `python bot.py clean <ASIN>` emit JSON on stdout and logs on stderr.

---

## Dashboard, RBAC, Sellers & Worker Topology

### First-time setup

```sh
python -m pip install -r requirements.txt
python -m src.auth create-admin    # works only when data/auth.sqlite3 is empty
python run.py api
```

Start the dashboard in a second terminal:

```sh
cd frontend
npm ci
npm run dev
```

Open `http://127.0.0.1:5173` and sign in with your administrator account (minimum 15-character password). Forgot the admin password? Run `python -m src.auth reset-admin` locally. Legacy `API_TOKEN`, `api.auth_token`, and `.api-token` credentials are no longer accepted.

> [!NOTE]
> Always prefer `python run.py api` over `python -m src.api_server` behind a reverse proxy: `run.py api` enables `proxy_headers=True` and `forwarded_allow_ips="127.0.0.1"`, whereas `src/api_server.py`'s `__main__` block does not.

### Security & access model (Phases 1–2)

- **User management**: Admins create named employees/admins, assign roles, deactivate accounts, reset temporary passwords (forced change on next login), and review audit logs. Passwords use salted `scrypt`; sessions store SHA-256 token hashes (12 h TTL / 30 min idle); role/active/password changes revoke all sessions and employee seller memberships.
- **Seller management**: Admins create permanent seller folders (`<output.root>/<folder>/<ASIN>`) or explicitly adopt existing folders (**Register an existing output folder**), assign active employees, rename display names, or archive idle sellers (read-only). Once any seller is registered, changing `output.root` is blocked (HTTP 409).
- **Authorization**: Employees access only their assigned active sellers across every route (images, ZIPs, shot examples, plans, reviews, stats, cleanup, jobs). Default folder, unregistered folders, global settings, user/seller management, and browser controls are admin-only.
- **Tracking isolation**: Non-default output folders write to their own `<out_root>/tracking.csv` instead of the global CSV or Google Sheet.

### Dedicated per-user generation browsers (Phase 3)

By default, `api.worker_mode` is `shared` (one worker, one shared Chrome CDP session). To run separate sellers concurrently (up to `3` workers):

1. Create accounts in **User management** and copy each internal user ID from **Generation browsers**.
2. Stop the API and edit the **top-level `api:`** mapping in `config.yaml` (ensure there is **no** nested `api: api:` block):

```yaml
api:
  host: 127.0.0.1
  port: 8000
  allowed_origins: [http://localhost:5173, http://127.0.0.1:5173]
  worker_mode: dedicated
  max_workers: 3
  max_parallel_tabs: 8
  worker_profile_root: ".browser-profile-workers"
  worker_profiles:
    "0123456789abcdef0123456789abcdef": 9301
    "fedcba9876543210fedcba9876543210": 9302
    "abcdef0123456789abcdef0123456789": 9303
```

3. Requirements: unique loopback ports distinct from shared/scraper CDP ports, `gemini.browser_mode: existing`, CSV tracking (not `gspread`), and `worker_profile_root` outside `output.root` and personal Chrome profiles.
4. Restart the API, then in **User management > Generation browsers** on the API host: **Connect** → sign in → close Chrome windows for that profile → **Start saved session** → **Check editor**.
5. Concurrency rules: distinct users on distinct non-default sellers run in parallel; same user, same seller, default folder, or concurrent `scrape` jobs serialize. Tab budget divides conservatively (`floor(max_parallel_tabs / max_workers)`, capped by `<provider>.parallel_tabs`).

Independent Chrome profiles do **not** bypass provider quotas or terms. Keep all CDP ports loopback-only.

### Durable jobs & manual review

Jobs persist in `data/jobs.sqlite3` (`api.jobs_db`, WAL mode) with a single-manager `.worker.lock`. Never run multiple Uvicorn workers against this queue. Pause and cancel apply at safe checkpoints (not mid-request); interrupted jobs require explicit **Retry**. Manual approve/reject decisions bind to the current file SHA-256 and invalidate whenever bytes or input proofs change.

---

## Remote LAN Access (HTTPS Gateway)

The API rejects password and session traffic over non-loopback HTTP. Do not expose port `8000`, `5173`, or Chrome CDP ports to the LAN or internet.

### Recommended: one-command launcher (`run.py serve`)

Install Node.js 22.12+ and [Caddy 2](https://caddyserver.com/download), stop any standalone API/Vite process, and run (substituting your host's private IPv4 address from `ipconfig`):

```powershell
python run.py serve --lan-ip 192.168.0.226 --caddy "C:\Tools\Caddy\caddy.exe"
```

Omit `--caddy` if `caddy` is on `PATH`. The launcher builds the dashboard for same-origin API access, binds FastAPI to `127.0.0.1`, starts Caddy on `https://<lan-ip>:8443` and `https://127.0.0.1:8443`, verifies TLS + API health, and prints the public CA certificate path and SHA-256 fingerprint. Optional flags: `--https-port` (default `8443`), `--api-port`, `--config`.

**One-time CA trust on each participating Windows PC:**

Distribute **only** the printed `amazon-image-workspace-root.cer` (never the CA signing key stored under `%LOCALAPPDATA%\AmazonImageAutomation\lan\...`). Verify its SHA-256 hash matches the host administrator's fingerprint before importing:

```powershell
(Get-FileHash -Algorithm SHA256 -LiteralPath "C:\path\amazon-image-workspace-root.cer").Hash
Import-Certificate -FilePath "C:\path\amazon-image-workspace-root.cer" -CertStoreLocation Cert:\CurrentUser\Root
```

Optionally allow **only** the HTTPS port from the local subnet on a Private network:

```powershell
New-NetFirewallRule -DisplayName "Amazon Image Workspace HTTPS" -Direction Inbound -Action Allow -Protocol TCP -LocalAddress 192.168.0.226 -LocalPort 8443 -RemoteAddress LocalSubnet -Profile Private
```

For an organization-managed reverse proxy instead, build with `VITE_API_URL=same-origin`, proxy `/api/*` to loopback FastAPI (`run.py api`), serve `index.html` for SPA routes, strip untrusted forwarded headers, and list exact HTTPS origins in `api.allowed_origins` if separate.

---

## Optional Watermark Cleanup

Disabled by default. Requires an external remover engine (`wm_core.py`, `cv2`, `numpy`, `onnxruntime`, and `lama_fp32.onnx`) not bundled with this repository:

```yaml
watermark:
  enabled: true
  engine_dir: /absolute/path/to/remover
  python: /absolute/path/to/remover/.venv/bin/python  # .venv\Scripts\python.exe on Windows
  model: /absolute/path/to/remover/models/lama_fp32.onnx
  device: cpu
  threads: 0
  timeout_sec: 180
```

When enabled, slots fail closed unless cleanup returns `removed` or `no-mark` without residual-mark failure. Originals and hash-bound proofs are kept in `generated/_with_watermark/`. Run standalone cleanup via `python run.py clean --asin <ASIN>`.

> [!NOTE]
> `src/wm_clean.py` and the Watermark page currently target legacy 8-panel `SLOT_IDS` directories only and do not yet support `catalog-master/` or `marketplaces/<mp>/` directories (see [DOCUMENTATION/ANALYSIS.md](DOCUMENTATION/ANALYSIS.md), M1).

---

## Output Layout & Tracking

```text
<output.root>/<seller-or-folder>/<ASIN>/
├── product.json                        # Scraped product facts and status
├── base_images/                        # Validated reference images (current scrape)
├── shot_examples/<shot_id>/<sha>.jpg   # Optional composition examples (up to 3 per shot)
├── catalog-master/                     # Current shared marketplace masters (PR #20–#21)
│   ├── prompts/
│   ├── generated/shot_*.png            # Default 2250×3000 PNG masters
│   ├── manifest.json
│   └── README.md
├── marketplaces/<mp>/                  # Legacy PR #19 per-marketplace outputs (read-only/compat)
├── prompts/                            # Legacy 8-panel prompts & planning cache
├── generated/                          # Legacy 8-panel PNGs + _with_watermark/ + clean_report.json
├── manifest.json                       # Legacy 8-panel manifest
└── README.md                           # Technical + human-review checklist
```

Default tracking uses locked atomic CSV (`data/tracking.csv`, or `<out_root>/tracking.csv` when scoped). Optional Google Sheets tracking (`sheet.backend: gspread`) applies to the default folder only. Keep browser profiles, `.env`, `config.yaml`, SQLite DBs, diagnostics (`logs/gemini/`), and product data private.

---

## Verification & Known Issues

```sh
python -m pip install -r requirements-dev.txt
python -m compileall -q src run.py bot.py
python -m pyflakes src run.py bot.py
python -m pytest -q

cd frontend
npm ci
npm run typecheck
npm test -- --run
npm run test:api     # requires active Python env
npm run build
```

- Live end-to-end tests in `tests/test_e2e_workflow.py` are skipped unless `AMZ_LIVE_E2E=1` is set with an authenticated Chrome session.
- The live Caddy TLS test in `tests/test_lan.py` requires `caddy` on `PATH` (enforced in Linux CI via `AMZ_REQUIRE_CADDY=1`).
- Before production batches, run one real ASIN end to end (including marketplace JPEG export) and inspect all outputs visually.

For active bugs and prioritized cleanup items — including the **double-nested `api.api.*` block in local `config.yaml`**, **`provenance.py` omitting `gemini.url`/`max_reference_images`**, **`api_fetcher.py` config/SP-API bugs** (PA-API 5.0 and SP-API credentials are currently ineffective until aligned), **`.gitignore` UTF-16LE corruption**, and **frontend `Settings.tsx` `required` attributes** — see [DOCUMENTATION/ANALYSIS.md](DOCUMENTATION/ANALYSIS.md).
