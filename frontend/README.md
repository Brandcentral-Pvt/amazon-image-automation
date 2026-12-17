# Image Studio frontend

Requires Node.js 22.12 or newer and the repository Python environment.

A Vite, React and TypeScript dashboard for the local Gemini image pipeline. All
operational data and mutations use the authenticated Python REST API. There are
no seeded products, simulated jobs, fake notifications, or client-only settings.

## Run locally

From the repository root, install the Python requirements and start the API:

```sh
python -m src.api_server
```

In this directory:

```sh
npm ci
npm run dev
```

Open the printed Vite URL, normally http://127.0.0.1:5173. Connect to
http://127.0.0.1:8000 with your individual dashboard username and password.
First create an administrator on the backend host using
`python -m src.auth create-admin`. The previous shared token no longer works.
Remote sign-in requires a trusted HTTPS deployment. Use the repository's
`python run.py serve --lan-ip <host-private-ip>` command from the root directory
for the production HTTPS dashboard and loopback API; see the root README
for the prerequisite Caddy installation and certificate trust procedure.

`VITE_API_URL` can set the initial API address. Set it to `same-origin` for a
custom same-origin production build; HTTPS dashboards default to same-origin. Users can also enter the address
on the connection screen. The backend must allow the dashboard origin. Vite has
an `/api` development proxy for same-origin deployments; the default connection
uses the explicit local API address. API image routes are fetched as authenticated
blobs and object URLs are revoked when previews unmount.

## Pages

- Overview: recorded output metrics, system observations, recent durable jobs.
- ASIN workspace: validated ASIN or Amazon URL input, queued scrape jobs, product
  search and status filter, individual product references and generated slots.
- Generation: slot selection, creative notes, explicit replacement option, job
  history and real checkpoint pause/resume/cancel/retry controls.
- Image library: authenticated preview and download, separate human approval or
  rejection with notes, and individual-slot regeneration.
- Watermark checks: queued cleanup and actual per-image engine results.
- Settings: current server configuration with validated persisted changes.
- User management: create, edit, disable and reset accounts; inspect account activity.
- Seller management (admin only): register new or existing folders, assign employees, rename/archive sellers and inspect assignment audit history.
- My account: change passwords and sign out. Employees access only their assigned active sellers. The picker, product data, jobs, reviews and binary downloads are seller-scoped. Global settings and provider connection controls remain admin-only.
- Operator guide: current Gemini session, job and review behavior.

All mutations display API errors. Empty or failed data is never replaced with
invented success. Browser CDP reachability does not establish login or successful
generation. Image review is distinct from technical completion.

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

Tests cover authenticated calls, error propagation, ASIN validation, job actions,
connection behavior, generation request payloads, settings persistence, manual
review, every application route, and keyboard/mobile navigation. The separate
HTTP integration suite starts the actual Python API with temporary fixture files
and a temporary SQLite database, then uses the TypeScript client over HTTP. Its
worker stays disabled, so no external scraping or image generation occurs. The build emits `dist/`. A static server
serving this app must fall back to `index.html` for React Router paths. Deploy
behind authenticated/local access with the API's origin restrictions preserved.
