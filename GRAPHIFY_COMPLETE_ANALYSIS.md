# Repository Architecture & Maintenance Index

> [!NOTE]
> This file previously held an older summary of the repository architecture. Detailed, up-to-date references are now organized under `DOCUMENTATION/`:

- **[README.md](README.md)** — Setup, Chrome sign-in, CLI, dashboard, LAN HTTPS deployment, shared catalogue masters, and verification commands.
- **[DOCUMENTATION/ARCHITECTURE.md](DOCUMENTATION/ARCHITECTURE.md)** — Full module map (33 `src/` modules), 46-route REST API table, SQLite schemas, worker conflict matrix, security model, frontend layout, and CI summary.
- **[DOCUMENTATION/CATALOG_RULES.md](DOCUMENTATION/CATALOG_RULES.md)** — `catalog.rules` schema, default marketplace presets (`amazon`, `myntra`, `flipkart`, `ajio`), 30-shot library, shared `catalog-master/` PNGs, per-shot `shot_examples/`, and multi-marketplace JPEG ZIP export.
- **[DOCUMENTATION/ANALYSIS.md](DOCUMENTATION/ANALYSIS.md)** — Complete audit of active issues (`config.yaml` nesting, `provenance.py`, `api_fetcher.py`, `gemini_web.py`, `api_server.py`, `wm_clean.py`, `.gitignore` corruption, unused Graphify/SDK assets, frontend bugs, dead code, and test gaps).
- **[DOCUMENTATION/project_flowchart.mmd](DOCUMENTATION/project_flowchart.mmd)** — End-to-end architecture Mermaid flowchart.
- **[DOCUMENTATION/REMEDIATION.md](DOCUMENTATION/REMEDIATION.md)** — Historical Gemini-only remediation baseline.
- **[frontend/README.md](frontend/README.md)** — Dashboard routes, setup, API integration test runner, and UI caveats.

## High-level Summary

`amazon-image-automation` turns Amazon product listings and reference photos into marketplace-ready image sets using either the signed-in **Gemini** (`/images`) or **ChatGPT** (`chatgpt.com`) website via local loopback Chrome CDP — requiring no image-generation API keys.

- **Current marketplace workflow (PR #20–#21)**: Generates shared `2250×3000` PNG masters under `<out_root>/<ASIN>/catalog-master/` using editable `catalog.rules` presets, optional composition-only `shot_examples/`, and non-mutating multi-marketplace JPEG ZIP exports (`amazon`, `myntra`, `flipkart`, `ajio`).
- **Legacy workflows**: Retains the 8-panel PNG workflow (`01_hero_white`–`08_detail_closeup`, default `1536×2048`) for CLI/`bot.py`/legacy API requests and read-only compatibility for PR #19 `marketplaces/<mp>/` directories.
- **Operations & RBAC (Phases 1–3)**: FastAPI + SQLite (`auth.sqlite3`, `jobs.sqlite3`), salted `scrypt` auth, seller-scoped access control, immutable output root binding, optional dedicated per-user Chrome worker profiles (`1–3` workers), and a one-command Caddy 2 HTTPS LAN launcher (`python run.py serve --lan-ip <ip>`).
