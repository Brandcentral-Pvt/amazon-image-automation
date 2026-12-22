# Project Analysis & Active Issues

Comprehensive audit of `amazon-image-automation` at commit `518e033` (PR #21). This file tracks **active defects, configuration issues, repo hygiene problems, dead code, and test gaps** discovered during code analysis. No application code or local secret/config files were modified as part of this documentation update.

See also: [ARCHITECTURE.md](ARCHITECTURE.md) · [CATALOG_RULES.md](CATALOG_RULES.md) · [README.md](../README.md).

---

## Summary by Severity

| Severity | Count | Key areas |
| --- | --- | --- |
| **CRITICAL** | 1 | Double-nested `api.api.*` in local `config.yaml` (all API/worker settings ignored) |
| **HIGH** | 5 | `provenance.py` digest mismatch, `api_fetcher.py` config/SP-API/SigV4 bugs, sequential Gemini prompt resend, `_GeminiTab._ref_hashes` race, `api_server.__main__` missing proxy headers |
| **MEDIUM** | 9 | Legacy `SLOT_IDS` / wrong path scans in `api_server.py` & `wm_clean.py`, `.gitignore` UTF-16LE corruption & tracked SDK/zip, unused 3.57 MB Graphify export in `frontend/public/`, `Settings.tsx` blocking blank write-only creds, `prompts/aiie_studio.yaml` leftover text & flag, `Generation.tsx`/`Asins.tsx` UI bugs, `gallery.enabled` default mismatch |
| **LOW** | 7+ | Dead code/unused exports, minor edge cases (`disk_usage`, rate-limit IP bucket, `get_asin` re-hash cost, `Dashboard` CTA, unused root npm deps, leftover `.ua` helper scripts, test gaps) |

---

## 1. Critical & High-Severity Issues

### C1. CRITICAL — Local `config.yaml` double-nests `api.api.*`
- **Location**: `config.yaml` (local, gitignored — not committed)
- **Observed structure**: Top-level `api` contains only one key `api`, which holds `allow_remote_browser_controls`, `allowed_origins`, `host`, `max_parallel_tabs`, `max_workers`, `port`, `worker_mode`, `worker_profile_root`, and `worker_profiles`.
- **Impact**: Every `cfg.get("api.*")` lookup silently falls back to defaults (`worker_mode: shared`, `max_workers: 1`, `host: 127.0.0.1`, `port: 8000`, default `allowed_origins`). Dedicated multi-user workers and custom LAN/origin settings are completely inactive until flattened under top-level `api:`.

### H1. HIGH — `provenance.py` omits `gemini.url` and `gemini.max_reference_images`
- **Locations**: [src/provenance.py](../src/provenance.py#L40-L44), [src/provenance.py](../src/provenance.py#L95-L101) vs [src/pipeline.py](../src/pipeline.py#L52-L57)
- **Cause**: `_expected_digest()` rebuilds `Config(json.loads(config_json))` from a `contract` dict whose `gemini` entry contains only `{"image_check": ...}`, omitting `gemini.url` and `gemini.max_reference_images`.
- **Impact**: Whenever `gemini.url` is pinned to a non-default account (e.g. `/u/1/images`) or `gemini.max_reference_images != 6`, `current_proof()` computes a different `input_digest` than `pipeline.py` saved — immediately flagging freshly generated slots as `stale` in the dashboard, `bot.py`, and cleanup.
- **Fix**: Include `"url"` and `"max_reference_images"` under `contract["gemini"]` to match `chatgpt` and `pipeline.py`.

### H2. HIGH — `src/api_fetcher.py` config mismatch, signing bugs & SP-API parser defects
- **Location**: [src/api_fetcher.py](../src/api_fetcher.py#L22-L29), [L80-L117](../src/api_fetcher.py#L80-L117), [L133-L162](../src/api_fetcher.py#L133-L162), [L378](../src/api_fetcher.py#L378), [L468-L490](../src/api_fetcher.py#L468-L490), [L520-L528](../src/api_fetcher.py#L520-L528)
- **Issues**:
  1. Reads `amazon.paapi.*` and `amazon.spapi.*`, while `config.example.yaml` and `src/api_settings.py` store `paapi.*` and `spapi.*` at top level — saved credentials are never loaded.
  2. Hardcodes `PAAPI_HOST = "webservices.amazon.in"`, `Marketplace: "www.amazon.in"`, and SigV4 region `us-east-1` (India `webservices.amazon.in` requires `eu-west-1`).
  3. Hardcodes `SPAPI_BASE = "https://sellingpartnerapi-fe.amazon.com"` even though the default region is `"eu"` (India uses `sellingpartnerapi-eu.amazon.com`).
  4. `_spapi_item_to_product()` overwrites `attributes = {}` immediately after reading `item.get("attributes", {})`, erasing all SP-API attributes; also assumes `product_type` list schema and indexes `summaries[0]` without empty-list check.
  5. Redundant `item.get("asin") or item.get("asin")`.
  6. Calls synchronous `scrape_many()` inside `async def fetch_products()` without checkpoints, per-ASIN progress events, or manifest updates (and even when no API creds are configured, `Pipeline.scrape()` routes through it).
  7. `asyncio.get_event_loop().run_until_complete()` fallback fails inside an already running event loop on Python 3.12+.
- **Fix**: Align config paths with `paapi.*`/`spapi.*`, skip `APIFetcher` when neither credential set is configured, use per-region endpoint/SigV4 maps, fix SP-API attribute parsing, and keep scraping fallback inside `Pipeline.scrape()`.

### H3. HIGH — Sequential Gemini `send_prompt()` retries ambiguous submissions
- **Location**: [src/gemini_web.py](../src/gemini_web.py#L1245-L1290)
- **Issue**: `GeminiWeb.send_prompt(prompt, max_retries=2)` retries prompt submission up to two extra times when confirmation times out — directly contradicting documentation ("never silently resends"). Parallel mode uses `_submit_prompt_single_attempt()` and sends once.
- **Fix**: Default sequential submission to a single attempt or unify both paths on `_submit_prompt_single_attempt()` raising `GeminiSubmissionUncertain`.

### H4. HIGH — `_GeminiTab._ref_hashes` mutates shared parent state across parallel tabs
- **Location**: [src/gemini_web.py](../src/gemini_web.py#L2289-L2295)
- **Issue**: `_GeminiTab._ref_hashes` setter writes directly to `self._parent._ref_hashes`. In `sharedMaster` parallel runs where different tabs attach different shot examples, starting a later tab overwrites echo-rejection hashes for already-running tabs. The pipeline's final `_accept_slot_result()` still rejects echoes against the union of example hashes, so bad outputs fail late instead of triggering in-tab rejection.
- **Fix**: Keep `_ref_hashes` per tab instance rather than delegating its setter to `_parent`.

### H5. HIGH — `python -m src.api_server` omits reverse-proxy header configuration
- **Location**: [src/api_server.py](../src/api_server.py#L1729-L1733) vs [run.py](../run.py#L415-L416)
- **Issue**: `run.py api` calls `uvicorn.run(..., proxy_headers=True, forwarded_allow_ips="127.0.0.1")`. Running `python -m src.api_server` omits those kwargs, so HTTPS logins behind Caddy or another loopback TLS proxy fail `require_secure_transport()` with HTTP `403`.
- **Fix**: Pass `proxy_headers=True, forwarded_allow_ips="127.0.0.1"` in `src/api_server.py`'s `__main__` block (and recommend `python run.py api`).

---

## 2. Medium-Severity Issues

### M1. Legacy `SLOT_IDS` hardcoding & `wm_clean.py` failure on shared-master dirs
- **Locations**: `src/wm_clean.py` (`clean_bundle`, `sweep_generated`), `src/bot_commands.py` (`cmd_status`, `cmd_clean`), `src/api_server.py` (`_asin_records`, `_clean_batch`, `watermark_jobs`, `get_stats`)
- **Issue**: `clean_bundle()` passes `asin_dir.name` to `current_proof()` and checks legacy 8-slot `SLOT_IDS` (`count == 8`). Passing `<ASIN>/catalog-master` or `<ASIN>/marketplaces/<mp>` fails `validate_asin()`. Likewise, `_asin_records()`, `_clean_batch()`, `watermark_jobs()`, and `get_stats()` ignore `shot_*` slots.

### M2. Dead/wrong marketplace path scan in `src/api_server.py`
- **Locations**: `src/api_server.py` (`_asin_location`, `_asin_records` — commit `88a478d`)
- **Issue**: Scans `<out_root>/marketplaces/<mp>/<ASIN>`, a directory layout `Config.asin_dir()` never writes (actual layout is `<out_root>/<ASIN>/marketplaces/<mp>/` or `<out_root>/<ASIN>/catalog-master/`).

### M3. `.gitignore` UTF-16LE corruption caused unused SDK & ZIP to be committed
- **Location**: `.gitignore` (tail lines)
- **Issue**: Literal UTF-16LE null-byte sequences (`c\0r\0e\0a\0t\0o\0r\0s\0a\0p\0i\0...`) were appended into a UTF-8 `.gitignore`. Git failed to match those patterns, so `creatorsapi-nodejs-sdk.zip` (179 KB) and `creatorsapi-nodejs-sdk/` (112 files, doubly nested, zero references from main Python/frontend code) were committed to the repository.
- **Note**: Local `creatorsapi-nodejs-sdk/creatorsapi-nodejs-sdk/.env` exists on disk and is **not** tracked by Git.

### M4. Unused 3.57 MB Graphify export in `frontend/public/`
- **Locations**: `frontend/public/domain-graph.json` (3,574,794 B), `frontend/public/diff-overlay.json` (132 B)
- **Issue**: Zero files reference either JSON. Because they live under `frontend/public/`, Vite copies ~3.57 MB of internal repository metadata into `dist/` on every production build and exposes it publicly from the static web root.

### M5. `Settings.tsx` marks write-only `paapi`/`spapi` fields as HTML `required`
- **Location**: [frontend/src/pages/Settings.tsx](../frontend/src/pages/Settings.tsx#L452-L459)
- **Issue**: The `required` exclusion list contains only `["python", "model", "engineDir", "cdpUrl"]`. All `paapi` and `spapi` fields are required despite UI helper text stating `"Leave blank to retain..."`, preventing saving on those tabs when credentials are intentionally blank.

### M6. `prompts/aiie_studio.yaml` slot `08_detail_closeup` mismatch & leftover line
- **Location**: [prompts/aiie_studio.yaml](../prompts/aiie_studio.yaml#L102-L114)
- **Issue**: Sets `allowed_text: true` even though the slot forbids text overlays and measurements, and retains an orphaned fragment on line 114 (`layout with readable typography and no unsupported instructions.`) from the former `size_guide` slot.

### M7. `Generation.tsx` ignores `?marketplace=` & `Asins.tsx` omits `legacy` option
- **Locations**: `frontend/src/pages/Generation.tsx`, [frontend/src/pages/Asins.tsx](../frontend/src/pages/Asins.tsx#L318-L328)
- **Issues**:
  - `AsinDetail` links to `/generation?asins=...&marketplace=...`, but `Generation.tsx` only reads `?asins=`.
  - `AsinDetail` renders `<MarketplaceSelect>` without `legacy`, so state `""` visually displays `"Amazon India"` because no empty `<option>` is rendered.

### M8. `gallery.enabled` default mismatch (config example vs code)
- **Locations**: `config.example.yaml` (`gallery.enabled: false`) vs `src/pipeline.py`, `src/provenance.py`, `src/prompt_gallery.py` (default missing key to `True`).
- **Impact**: If someone runs a custom YAML omitting `gallery.enabled`, code silently enables the legacy gallery pose hints despite docs stating it is disabled by default.

### M9. `execute()` saves `exportTiers` even when generation fails
- **Location**: `src/api_server.py` (`execute`)
- **Issue**: Persists `manifest["exportTiers"][marketplace] = profile["qualityTier"]` even if `result["failed"] > 0`, and `ScrapeRequest.scrapeOnly` defaults to `False` (despite dashboard explicitly passing `true`).

---

## 3. Low-Severity Issues, Hygiene & Dead Code

- **Root `package.json`**: Declares `@lightpanda/browser` and `playwright-core` with zero references anywhere else in the tracked repo, plus nonexistent `"main": "index.js"` and stub test script.
- **Leftover `.ua` helper scripts at repo root**: `add_import_edges.py` (hardcodes `G:/Amazon Image Auto/amazon-image-automation/.ua/intermediate/assembled-graph.json`, unused `import re`) and `fix_batches.py` (patches `.ua/intermediate/batch-*.json`, unused `import glob`), plus `.claude/settings.json` enabling `understand-anything`.
- **`src/api_server.py` minor issues**:
  - `require_local_gemini_action()` includes literal `"testclient"` in loopback allowlist and checks `active_count() == 0` even in `dedicated` mode (blocks managing an idle user's browser while another user runs a job).
  - `get_asin()` invokes full `_asin_records()` (re-hashing every image in the folder).
  - `get_health()` calls `shutil.disk_usage(out_root)` without handling missing dir (500).
  - `start_generation()` calls `product_for()` twice per ASIN.
  - `cfg()` reloads `config.yaml` from disk on every request in `shared` mode.
  - No global `X-Content-Type-Options`, `X-Frame-Options`, `Referrer-Policy`, or `CSP` middleware on FastAPI itself (relies on Caddy when using `run.py serve`).
- **`src/jobs.py` minor issues**:
  - `records()` streams SQLite without holding `_lock`.
  - `os.chmod(0o600)` runs after SQLite creates the file and does not chmod `-wal`/`-shm`.
  - `stop(timeout=5)` returns while a worker thread may still be blocked in Playwright/subprocess.
  - Unreachable `if record["status"] == "queued":` in `_checkpoint()`.
- **`src/auth.py` minor issues**:
  - Successful login resets the per-account attempt counter, not the per-IP counter (NAT offices share a 60-login / 15 min bucket).
  - `auth.sqlite3` does not enable WAL mode, and writes `last_seen` on every authenticated request.
- **`src/api_settings.py` minor issues**:
  - `persist_settings()` hardcodes a 3:4 aspect check even though `config.py` allows square/portrait.
  - `yaml.safe_dump` strips comments from `config.yaml` on save.
- **`src/worker_profiles.py`**: `assert_worker_browser()` checks `--remote-debugging-port=` only (misses space-separated syntax).
- **`src/gemini_session.py`**: `open_automation_chrome()` rejects `::1` loopback (unlike `browser.py` and `api_settings.py`).
- **`src/tracker.py`**: Formula neutralization strips leading spaces but not leading `\t` / `\r`.
- **`src/downloader.py`**: Hardcodes `Referer: https://www.amazon.in/` regardless of marketplace domain.
- **`src/wm_clean.py`**: `_broken_venv_fallback()` injects external venv `site-packages` into `PYTHONPATH` across potentially mismatched Python versions.
- **`frontend/src/pages/Dashboard.tsx`**: `"Connect Gemini"` shortcut does not handle ChatGPT when it is the active provider.
- **`frontend/src/pages/Help.tsx`**: Still describes single-worker / 8-panel flow.
- **`frontend/src/lib/api.ts`**: `SLOT_LABELS` is unused.
- **Dead / unused Python functions & config keys**:
  - `src/browser.py`: `session_report()`, `ensure_gemini_profile()` (retired stub), scraper-only `copy_profile()`/`ensure_chrome_profile()`.
  - `src/wm_clean.py`: `sweep_generated()`, `clean_existing()`.
  - `src/downloader.py`: `clean_filename()`.
  - `src/utils.py`: `normalize_image_ext()`, `retry()`, `chunked()`, `slugify()`, `rel()`, `env()`.
  - `src/product_brief.py`: duplicate `"cleaner"` in `_PRODUCT_TYPES`, unreachable `return` after `08_detail_closeup`; slot 07 asks for `"3–5"` features while `_feature_facts(..., limit=4)` caps at 4.
  - Unused config keys in `config.yaml`/code: `gemini.model_hint`, `gemini.send_master_prompt`, `gemini.ai_planning`, `gemini.auto_generate_after_scrape`, `studio.gemini_planning`.
- **Environment note**: `README.md` specifies Python 3.12 (also used by CI); local `.venv` is running Python 3.14.11, and neither `pytest` nor `pyflakes` is installed in `.venv` (`requirements-dev.txt`).
- **Missing `config.example.yaml` keys**: `catalog.rules`, `api.jobs_db`, `chatgpt.aspect_ratio`, `gemini.selectors.{attach_buttons, upload_menu_items, ...}`, `gemini.{planning_timeout_sec, submission_timeout_sec, new_chat_timeout_sec}`.

---

## 4. Test Coverage Gaps

- **Backend**: No regression test verifies `current_proof()` matches `pipeline.compute_input_digest()` with non-default `gemini.url` (`/u/1/images`) or `gemini.max_reference_images != 6`; no unit tests for `src/api_fetcher.py` (which hid the config prefix & SP-API bugs).
- **Frontend**: No dedicated component tests for `CatalogRulesEditor`, `MarketplaceExport`, `WatermarkPage`, `Dashboard`, `AsinsPage`/`AsinDetail`, `ImagesPage`, `AccountPage`, or `Settings.tsx` `paapi`/`spapi` tab submission.

---

## 5. Recommended Remediation Order

1. Flatten `api.api.*` → `api.*` in local `config.yaml` (C1).
2. Fix `src/provenance.py` (`gemini.url`, `gemini.max_reference_images`) and add a regression test (H1).
3. Fix `src/api_server.py` `__main__` proxy headers (H5) and `_asin_location()` / `legacy SLOT_IDS` / `wm_clean.py` shared-master handling (M1, M2).
4. Make sequential `GeminiWeb.send_prompt()` single-attempt by default (H3) and make `_GeminiTab._ref_hashes` tab-local (H4).
5. Either fix `src/api_fetcher.py` + `Settings.tsx` `required` attributes (H2, M5) or remove broken API fetcher paths until tested.
6. Fix `.gitignore` UTF-16LE corruption, remove tracked `creatorsapi-nodejs-sdk`/`.zip`, `frontend/public/domain-graph.json`/`diff-overlay.json`, and stray root scripts `add_import_edges.py`/`fix_batches.py` (M3, M4).
7. Clean `prompts/aiie_studio.yaml` slot `08_detail_closeup` (M6), align `gallery.enabled` code defaults (M8), and fix `Generation.tsx`/`Asins.tsx` query/select bugs (M7).
