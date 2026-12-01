# Amazon Image Automation

A local pipeline for turning Amazon product references into eight image panels using the Gemini website. It scrapes product facts and images, builds prompts locally, controls an authenticated Gemini browser session, saves verified PNG files, and records a separate manual review decision. The dashboard uses the same Python pipeline through an authenticated local API.

**Gemini is the only image generation provider.** Product classification and model casting run locally. No generation API key, external planning model, or Redis server is required.

The code verifies file decoding, output geometry, reference echoes, exact pixel duplicates, recorded provenance, and resume state. Those checks do not establish product fidelity, text accuracy, model identity, or marketplace compliance. Inspect every panel before using it in a listing. This repository has offline regression tests; a successful live generation run in your Google account is a separate prerequisite for operational use.

## What it produces

Each ASIN has eight canonical slots. The defaults are **1536 × 2048 pixels, 3:4 portrait, actual PNG encoding**. The source must already have an acceptable portrait aspect and minimum resolution. Final normalization preserves the full image with proportional resizing and white padding; it does not crop away product details.

| Slot ID | Purpose |
|---|---|
| `01_hero_white` | Main product image with a pure white background |
| `02_back_view` | Back view |
| `03_side_view` | Side view |
| `04_craft_story` | Material, construction, or product detail |
| `05_lifestyle` | Appropriate use setting |
| `06_styling_lookbook` | Styling or a complementary product presentation |
| `07_usp_infographic` | Supported product benefits |
| `08_product_guide` | Product guidance grounded in supplied facts |

With `studio.model_policy: fresh`, apparel prompts request a newly cast, age-appropriate model and maintain that identity across the bundle. `preserve_reference` requests the person already visible in the references. Product-only categories request no people. Seller corrections can be supplied under `casting.overrides.<ASIN>` for `audience`, `age_group`, `model_required`, and `background_family`. These are prompt instructions, not a face-recognition or product-fidelity guarantee.

The historic prompt gallery contributes bounded pose suggestions for adult apparel slots 05 and 06. Its raw persona and product instructions are not inserted into prompts. The main image always retains the white-background requirement.

## Install

Use Python **3.12** and, for the dashboard, Node.js **22.12 or newer**. Run commands from the repository root unless stated otherwise.

```sh
python -m venv .venv
# Windows PowerShell:
.venv\Scripts\Activate.ps1
# macOS / Linux:
# source .venv/bin/activate

python -m pip install -r requirements.txt
python -m playwright install chromium
```

Copy `config.example.yaml` to `config.yaml` and adjust paths and marketplace settings. The example is portable and contains no personal Chrome paths or credentials. If `config.yaml` is absent, the loader uses the example. `--config other.yaml` selects another file. Relative configured paths resolve from the repository root.

On Windows, use `Copy-Item config.example.yaml config.yaml`. On macOS or Linux, use `cp config.example.yaml config.yaml`.

`requirements.txt` includes the API dependencies. Development tools are in `requirements-dev.txt`. An optional `.env` can supply `API_TOKEN` or Google Sheets credential environment variables. Generation uses your Google browser session.

## Prepare the Gemini browser

### Default: attach to an existing local Chrome session

The default is:

```yaml
gemini:
  browser_mode: existing
  cdp_url: http://127.0.0.1:9222
```

Chrome must already expose that loopback debugging endpoint. Running an ordinary Chrome window without remote debugging is insufficient. The application attaches to the configured endpoint and reports an error if it is unavailable. It never silently launches a replacement browser in this mode, and it leaves the attached Chrome running when a command finishes.

Start a dedicated Chrome debugging profile yourself, for example in Windows PowerShell:

```powershell
& "$env:ProgramFiles\Google\Chrome\Application\chrome.exe" `
  --remote-debugging-address=127.0.0.1 `
  --remote-debugging-port=9222 `
  --user-data-dir="$env:LOCALAPPDATA\AmazonImageAutomationChrome"
```

Use the path to your installed Chrome if it differs. Sign in to Google in that window and open `https://gemini.google.com/images`. The dedicated user data directory is deliberate: Chrome's default-profile debugging restrictions mean an ordinary signed-in profile cannot be assumed to expose CDP. Keep the debugging endpoint on loopback; it grants control of that browser session.

```sh
python run.py login
```

`login` opens a Gemini tab in the configured browser, waits for you to complete sign-in, and verifies that the prompt box is visible. It requires an interactive terminal and does not generate an image. CDP reachability or a visible prompt box does not prove that your account has image generation access or remaining quota.

### Explicit alternative: an isolated automation profile

Set `gemini.browser_mode: isolated` to permit the application to launch its own browser. With the default `use_own_chrome_profile: false`, this uses `gemini.user_data_dir` and the Gemini Chrome channel or executable setting. It is separate from the Amazon scraper profile. Run `login` in this mode to sign in once.

Copying an existing Chrome profile is optional and requires `use_own_chrome_profile: true`, a valid source `chrome_user_data_dir`, and a matching profile folder or display name. Close the source Chrome before a copy or refresh. Locked essential files cause an explicit failure. Cookie encryption and Google account policies can require a new sign-in even after a successful copy. Do not point the destination at the source Chrome User Data directory.

## CLI workflow

Supply an ASIN with `--asin`, a comma-separated list with `--asins`, or a file with one ASIN or Amazon product URL per line. Blank lines and `#` comments are allowed. ASINs must contain exactly ten letters or digits. Invalid tokens and missing files fail instead of silently shrinking the requested batch.

```sh
python run.py scrape --asin B0DEMO1234
python run.py generate --asin B0DEMO1234
python run.py status --asin B0DEMO1234

python run.py all --asins data/asins.txt
python run.py one --asin B0DEMO1234
python run.py generate --asins "B0DEMO1234,B0DEMO5678" --limit 2
```

The ASINs shown here are examples. Replace them with real product ASINs.

`scrape` collects product facts and the currently selected gallery, validates downloaded image contents, and atomically refreshes the base image set. It stops a CAPTCHA attempt with an explicit failure. Scraping uses the `browser` profile settings, while generation uses the `gemini` settings. Marketplace localization follows the page and browser session; postal-code selection is not automated.

`generate` requires a successful `product.json` and valid product references. `all` and `one` scrape first, then generate. Failures remain in batch totals. Exit status is `0` for the requested operation succeeding, `1` for operational or partial failure, `2` for invalid input or setup, and `130` for interruption. A generated bundle still requires manual review.

### Resume, selected slots, and prompt preparation

```sh
# Prepare prompts from already-scraped local inputs without contacting Gemini:
python run.py generate --asin B0DEMO1234 --dry-run

# Regenerate a selected panel:
python run.py generate --asin B0DEMO1234 --slots 01_hero_white --force

# Select multiple canonical slot IDs:
python run.py generate --asin B0DEMO1234 --slots 02_back_view,03_side_view

# Add product-specific creative notes:
python run.py generate --asin B0DEMO1234 --notes "Keep the supplied trim pattern visible"
```

Resume requires current, decodable files with the recorded hashes, exact configured output format and dimensions, and matching input/prompt provenance. A manifest entry alone is insufficient. `--force` replaces selected completed slots and invalidates their prior review. `--dry-run` suppresses Gemini generation; `all --dry-run` can still scrape Amazon because prompt planning needs product inputs.

Generation starts a verified empty chat for each ASIN batch. References are validated before upload, and the exact completed attachment count must match. Per-slot reference, model, and new-chat settings are honored. Prompts are sent once; an ambiguous submission outcome fails that attempt without an automatic resend. Subsequent retry or resume seeds the identity context from an accepted panel when available. The configured spacing between requests is applied even after a submitted request fails.

### Browser diagnostics

```sh
python run.py probe
python run.py probe --interactive --steps
```

The probe writes local DOM inventories, HTML, screenshots, and suggested selectors under `logs/gemini/`. These files can contain account and conversation information. Review them locally before sharing. Suggested selectors are candidates for `gemini.selectors`; they are not automatically trusted or installed. Gemini's changing interface may require updated selectors. Probe steps inspect controls; they do not submit an image prompt automatically.

### Windows wrappers and JSON commands

`run.bat` forwards its arguments directly to `run.py`. `login.bat`, `scrape.bat`, `generate.bat`, and `clean.bat` select their corresponding command. All require `.venv\Scripts\python.exe` and preserve Python's exit code.

```bat
run.bat generate --asin B0DEMO1234
scrape.bat --asins data\asins.txt
```

For a local script integration:

```sh
python bot.py status B0DEMO1234
python bot.py generate B0DEMO1234 --force
python bot.py clean B0DEMO1234
```

`bot.py` emits a single JSON result on stdout and logs on stderr. It does not connect to a messaging platform or send messages. Status always reports eight expected slots and shares the API's read-only source, prompt, template, and settings provenance checks. It validates the recorded files and distinguishes generated panels from approved panels.

## Dashboard and authenticated API

Start the backend in the Python environment:

```sh
python -m src.api_server
```

It listens on `http://127.0.0.1:8000` by default. All `/api` routes, including images, require a bearer token. Token precedence is `API_TOKEN`, then `api.auth_token`, then a locally generated `.api-token` file. A configured token must be at least 24 characters with no whitespace. Read your local token file and paste the value into the dashboard connection form. Do not commit or share the token.

Start the frontend in another terminal:

```sh
cd frontend
npm ci
npm run dev
```

Open `http://127.0.0.1:5173` and connect to the local API URL. The token stays in that tab's `sessionStorage` and is sent as an Authorization header. Image previews and downloads use authenticated fetches. `VITE_API_URL` can set the initial API address. Configure exact dashboard origins in `api.allowed_origins` if you change the frontend URL.

The dashboard provides product scraping, slot selection, generation jobs, image review, optional cleanup, settings, and real job controls. SQLite stores jobs in `data/jobs.sqlite3` by default, configurable with `api.jobs_db`. Use one API worker process; a process lock prevents conflicting workers from sharing its job database. CLI/API file mutations also share an output-directory operation lock.

Pause and cancel take effect at safe checkpoints. They do not interrupt an external browser call already in progress. After a process shutdown, interrupted jobs remain visible; the operator chooses Retry, which resumes from validated outputs. Settings persist atomically, preserve private values, and cannot be changed while jobs are queued or active.

A slot becomes technically complete after its file checks pass. Approval or rejection is a separate explicit decision bound to the current file hash. Regeneration or cleanup that changes the file invalidates that decision. Health reports browser endpoint observations; it does not claim verified Google authentication or live generation success.

The shipped configuration is for local operation. Public hosting requires a separate deployment design covering authentication, TLS, browser access, and filesystem isolation. Do not run multiple Uvicorn workers against this local worker design.

## Optional watermark cleanup

Cleanup is **disabled by default**. The remover engine, ONNX model, and its Python dependencies are external and are not bundled with this repository. To enable it, configure:

```yaml
watermark:
  enabled: true
  engine_dir: /absolute/path/to/remover
  python: /absolute/path/to/remover/.venv/bin/python
  model: /absolute/path/to/remover/models/lama_fp32.onnx
  device: cpu
  threads: 0
  timeout_sec: 180
```

On Windows, use the remover's `.venv\Scripts\python.exe` path. If `python` is omitted, the wrapper looks for the remover's local virtual environment and then the current Python interpreter. `wm_core.py`, its dependencies, and the model must be available.

When enabled, each generated panel must return `removed` or `no-mark`, without a residual-mark failure, before it can count as complete. A missing engine, timeout, nonzero worker exit, encoder failure, invalid output, or unconfirmed cleanup fails the slot. Replacement is atomic. Pre-clean originals under `generated/_with_watermark/` are bound to the accepted output by original and output SHA-256 hashes; stale backups are not treated as current references.

To clean an existing bundle explicitly:

```sh
python run.py clean --asin B0DEMO1234
```

Standalone cleanup operates on manifest-recorded images, updates their technical state and fingerprints, invalidates approvals of changed bytes, and refreshes the bundle index. If cleanup settings change, a recorded generation digest can establish that the product, references, prompt, and generation settings are unchanged. Only successful cleanup of the accepted original bytes can then update the full settings provenance. A stale source, changed image, missing proof, or previously unaccepted slot cannot become current through cleanup. Legacy outputs without sufficient proof require regeneration. Disabled cleanup or missing generated inputs produces a nonzero command result. Inspect cleaned product edges and text manually; a detector result does not certify visual quality.

## Output and tracking

Each `output/<ASIN>/` directory contains:

| Path | Content |
|---|---|
| `product.json` | Scraped product facts and scrape status |
| `base_images/` | Validated product references from the current successful scrape |
| `prompts/` | Generated prompt files and local planning artifacts |
| `generated/<slot_id>.png` | Canonical panel outputs |
| `generated/_with_watermark/` | Optional originals and hash-bound cleanup provenance |
| `generated/clean_report.json` | Explicit standalone cleanup results |
| `manifest.json` | Stage state, slot attempts, input/output hashes, and review decisions |
| `README.md` | Technical and human-review checklist for the bundle |

The default tracker is a locked CSV at `data/tracking.csv`. Optional Google Sheets tracking uses `sheet.backend: gspread`, a spreadsheet ID, worksheet name, and service-account credentials. Share the target spreadsheet with that service account. The sheet is a tracker; the bundle files and manifest remain the output record. Keep browser profiles, credentials, tokens, diagnostics, and generated product data private.

## Verification

```sh
python -m pip install -r requirements-dev.txt
python -m pytest -q
python -m pyflakes src run.py bot.py

cd frontend
npm ci
npm run typecheck
npm test
# Run with the repository Python environment active:
npm run test:api
npm run build
```

The Python suite exercises orchestration, reference and duplicate rejection, atomic writes, browser ownership, upload confirmation, uncertain submissions, resume invalidation, provenance, tracking, API authentication, persistent jobs, review, and CLI failure reporting. Frontend tests exercise real request shapes and UI behavior; the separate HTTP integration suite starts a temporary Python API with fixture files and its external worker disabled. These tests do not scrape Amazon, authenticate to Google, or generate a live image.

Before using the pipeline for a production batch, complete one real ASIN end to end in your configured browser and inspect all eight panels, retry behavior, product details, source/model consistency, text, and review decisions. Account availability and a changing web interface remain external dependencies.
