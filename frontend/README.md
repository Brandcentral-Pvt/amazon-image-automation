# Image Studio Frontend

Requires Node.js **22.12 or newer** and the repository Python environment.

A Vite 6, React 18, TypeScript 5, and React Router 7 dashboard for the local Amazon Image Automation pipeline (supporting both **Gemini** and **ChatGPT** website providers, shared catalogue masters, multi-user RBAC, seller isolation, and optional dedicated per-user generation browsers). All operational data and mutations go through the authenticated Python REST API. There are no seeded products, simulated jobs, fake notifications, or client-only settings.

## Run locally

From the repository root, install the Python requirements, bootstrap an admin account if the user database is empty, and start the API:

```sh
python -m pip install -r requirements.txt
python -m src.auth create-admin
python run.py api
```

> [!NOTE]
> Prefer `python run.py api` over `python -m src.api_server` when placing the API behind a reverse proxy, because `run.py api` enables `proxy_headers=True` with `forwarded_allow_ips="127.0.0.1"`.

In this directory:

```sh
npm ci
npm run dev
```

Open the printed Vite URL (normally `http://127.0.0.1:5173`). Connect to `http://127.0.0.1:8000` with your dashboard username and password. The legacy shared bearer token (`.api-token` / `API_TOKEN`) is no longer accepted.

Remote sign-in requires trusted HTTPS. Use `python run.py serve --lan-ip <host-private-ip>` from the repository root to build the production dashboard and serve it through a Caddy 2 HTTPS gateway with a loopback-only API. See the root [README.md](../README.md) for Caddy installation and one-time certificate trust setup.

`VITE_API_URL` sets the initial API address. Set it to `same-origin` for a custom same-origin production build; HTTPS dashboards default to `same-origin`. Users can also enter the address on the connection screen. The backend must allow the dashboard origin. Vite includes an `/api` dev proxy (`VITE_API_PROXY`, defaulting to `http://127.0.0.1:8000`) for same-origin development. API image routes and shot examples are fetched as authenticated blobs and object URLs are revoked when previews unmount.

## Pages & Features

| Route | Page | Purpose |
| --- | --- | --- |
| `/dashboard` | Overview | Recorded legacy output metrics, admin system health observations, and recent durable jobs |
| `/asins` | ASIN workspace | Validated ASIN/URL input (text, drag-and-drop, `.txt`/`.csv`/`.tsv`), **scrape-only** collection (`scrapeOnly: true`), product search/filter, bulk selection, and ZIP download |
| `/asins/:asin` | Product detail | Product facts, base reference images, creative plan viewer (`PlanPanel`), marketplace/slot workspace, review, export, and shortcut to Generation |
| `/generation` | Generation | Target marketplace & quality tier (`standard` / `highQuality` / `highRes`), server-derived shot preview (`POST /api/generation/preview`), per-shot composition reference examples (`ShotExamples`, up to 3 JPEG/PNG/WebP ≤5 MB each), explicit replacement (`force`), provider readiness gating, and durable job controls (`pause` / `resume` / `cancel` / `retry`) |
| `/images` | Image library | Authenticated preview/download for **Legacy image set** or marketplace shared masters (`catalog-master`), `PlanPanel`, manual approve/reject bound to file digest, per-slot regeneration, and multi-marketplace JPEG export (`MarketplaceExport`) |
| `/watermark` | Watermark checks | Queued standalone cleanup jobs and per-image engine results (currently legacy `SLOT_IDS` only) |
| `/settings` | Settings (admin) | 10 tabs: `generation`, `chatgpt`, `gemini`, `studio`, `catalog` (**Catalogue rules** editor), `paapi`, `spapi`, `scraper`, `watermark`, `output`, plus provider browser connection controls (`GeminiConnectionPanel`) |
| `/users` | User management (admin) | Account CRUD, roles, deactivation, password resets, activity audit log, and **Generation browsers** panel for dedicated per-user worker profiles (`worker_mode: dedicated`) |
| `/sellers` | Seller management (admin) | Register new or existing (`adoptExisting`) seller folders, assign active employees, rename/archive sellers, and inspect assignment audit history |
| `/account` | My account | Change password (forces sign-out) and sign out |
| `/help` | Operator guide | Static operator guide for setup, sessions, job controls, and review workflow |

All employees access only their assigned active sellers. Global settings, provider browser controls, user management, seller management, unregistered folders, and the default folder are admin-only. Users created with a temporary password must change it before entering the workspace.

## Notable current UI caveats

See [DOCUMENTATION/ANALYSIS.md](../DOCUMENTATION/ANALYSIS.md) for the full tracked list. Key frontend items:

- `Settings.tsx` currently marks `paapi` and `spapi` inputs as HTML `required`, which blocks saving blank write-only credentials on those tabs.
- `Generation.tsx` reads `?asins=` from the URL query string but ignores `?marketplace=` linked from product details.
- `Asins.tsx` (`AsinDetail`) renders `MarketplaceSelect` without `legacy`, so empty state (`""`) displays `"Amazon India"` initially.
- `Dashboard.tsx` only shows the provider connection CTA shortcut when the active provider is Gemini (not ChatGPT).
- `Help.tsx` still contains wording from the single-worker, 8-panel layout.
- `frontend/public/domain-graph.json` (~3.57 MB) and `diff-overlay.json` are unused Graphify exports currently copied into `dist/` during builds.

## Verify and build

```sh
npm ci
npm run typecheck
npm test
# With the repository Python environment active:
npm run test:api
npm run build
npm run preview
```

Unit tests (`vitest`) cover API client transport/envelope/auth behavior, provider connection flows (Gemini and ChatGPT), ASIN extraction, output switching, plan viewing, marketplace preview & queueing, shot example upload/remove, review & blob URL revocation, keyboard tabs, routing/RBAC/mobile drawer, seller registration, and dedicated worker controls.

The separate HTTP integration suite (`npm run test:api` → `scripts/run_api_integration.py` + `src/test/http.integration.test.ts`) starts a disposable Python API with fixture files and temporary SQLite databases (worker disabled) and exercises the real TypeScript client over loopback HTTP. No external scraping or image generation occurs.

The build emits `dist/`. Any static server serving `dist/` must fall back to `index.html` for React Router paths and keep API origin restrictions preserved.
