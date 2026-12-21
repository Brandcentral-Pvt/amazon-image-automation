# Amazon Image Automation

A local pipeline for turning Amazon product references into eight image panels using either the Gemini or ChatGPT website. It scrapes product facts and images, prepares provider-aware prompts, controls an authenticated local browser session, saves verified PNG files, and records a separate manual review decision. The dashboard uses the same Python pipeline through an authenticated local API.

Choose `generation.provider: gemini` or `chatgpt`. Both providers use signed-in website sessions through local Chrome; **ChatGPT website mode is not an OpenAI API integration and requires no API key**. The optional AI prompt planner asks the selected website model for a structured eight-panel plan, validates it, then wraps each panel in local product-fidelity and output constraints. If planning fails or is disabled, deterministic local product-derived prompts are used. No Redis server is required.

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
| `07_feature_highlight` | Editorial feature callout — 3–5 verified attributes, minimal graphics |
| `08_detail_closeup` | Tight macro detail — texture, stitching, hardware, finish |

With `studio.model_policy: fresh`, apparel prompts request a newly cast, age-appropriate model whose identity is invented locally and deterministically from the ASIN: the same listing always resumes with the same face, hair, skin tone and build, while different listings receive different models. The identity is never derived from a person in the source photographs. The first successful model-bearing panel (the hero, by default) anchors that identity, and every remaining model panel is generated with the anchor attached as a reference. `preserve_reference` requests the person already visible in the references instead. Product-only categories request no people. Seller corrections can be supplied under `casting.overrides.<ASIN>` for `audience`, `age_group`, `model_required`, and `background_family`. These are prompt instructions, not a face-recognition or product-fidelity guarantee.

The historic prompt gallery is optional and disabled by default (`gallery.enabled: false`). When enabled, it contributes only bounded pose suggestions for adult apparel slots 05 and 06. Its raw persona and product instructions are never inserted into prompts. The main image always retains the white-background requirement.

### Dynamic product-derived prompts

With `studio.dynamic_prompts: true` (the default), each panel body is composed from the scraped listing instead of a static slot template. `src/product_brief.py` deterministically extracts the visible product type, main colour, materials, pattern/finish, garment details (neckline, sleeves, length, fit, closure, pockets), verified feature bullets, measurements, care data, and a suitable use context. Other sellable colour variants are not treated as the product shown in the gallery.

The brief is recorded in `prompts/prompts.json` for audit and embedded into each prompt as data. Slot 07 labels only sourced feature facts; slot 08 is a single macro detail close-up without text, measurement graphics or callout lines. With `studio.ai_planning: true` (default), the selected signed-in website model also proposes a structured plan; its result is validated and cached per ASIN, references, provider, and notes. The planner receives at most `<provider>.max_reference_images` photographs (the first ones in gallery order); raise that setting if the plan should see a larger gallery. Invalid/unavailable plans fall back to local prompts, and `prompts/prompts.json` records `planned_by` so you can tell which planner produced a bundle. Set `studio.ai_planning: false` to use only the deterministic local planner; set `studio.dynamic_prompts: false` to fall back to static slot bodies. Neither approach replaces manual review for product fidelity, text accuracy, or marketplace compliance.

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

Copy `config.example.yaml` to `config.yaml` and adjust paths and marketplace settings. The example is portable and contains no personal Chrome paths or credentials. If `config.yaml` is absent, the loader uses `config.example.yaml` automatically, so a fresh clone can at least run the offline commands and tests. `--config other.yaml` selects another file. Relative configured paths resolve from the repository root.

On Windows, use `Copy-Item config.example.yaml config.yaml`. On macOS or Linux, use `cp config.example.yaml config.yaml`.

After installing, verify the clone without touching Amazon or Gemini:

```sh
python run.py health
python -m pytest -q
```

`requirements.txt` includes the API dependencies. Development tools are in `requirements-dev.txt`. An optional `.env` can supply Google Sheets credential environment variables. Generation uses your Google browser session.

## Secure Google Chrome sign-in and persistent Gemini profile

Google may block sign-in from a browser controlled by automation. The login
command now starts **normal installed Google Chrome** without Playwright,
Chromium, remote debugging, profile copying, or automation flags.
See Google's explanation: https://support.google.com/accounts/answer/7675428

Keep one dedicated data directory for Gemini in your local `config.yaml`:

```yaml
gemini:
  browser_mode: existing
  cdp_url: http://127.0.0.1:9222
  user_data_dir: .browser-profile-gemini
  chrome_channel: chrome
  chrome_executable_path: ""   # optional installed Chrome path
```

Do not change this directory after signing in. If you might move the
repository, set `gemini.user_data_dir` to a stable absolute path.

### Choosing one Google account in a multi-account profile

Chrome can keep several Google accounts in one profile. Gemini opens the
`/u/0/` account unless the URL pins another index, so generation can silently
use the wrong account. Pin it with `/u/<index>/images`, where the index is
0-based in the order the accounts were added to the profile:

```yaml
gemini:
  url: https://gemini.google.com/u/1/images   # second signed-in account
  account_email: you@example.com               # optional verification
```

To find the index, open Gemini in the dedicated profile and read the
`u/<index>/` part of the address bar (`/u/0/` is the first account, `/u/1/` the
second). `python run.py browser-start` opens the configured URL, so the visible
tab matches the pinned account. When `gemini.account_email` is set, generation
fails before submitting any prompt if the page is signed in as a different
account. The email is stored only in your local `config.yaml`, which is
gitignored.

### First sign-in and future recovery

1. Run `python run.py login`. This opens real Google Chrome using the
   dedicated persistent profile **without a debugging connection**.
   Sign in to your own Google account normally and open Gemini.
2. Close **all Chrome windows using that dedicated profile** after sign-in.
   Do not delete its directory or clear its site cookies.
3. Run `python run.py browser-start`. It launches installed Chrome with a
   local debugging connection using that **same profile**. If the local
   debugging endpoint is already active, it does not open another browser.
4. Run `python run.py browser-status` to check profile location and whether
   the local debugging endpoint is responding. Then start generation.

The generator attaches to the Chrome browser and does not close it on exit.
Neither login nor browser-start copies or exports cookies, accesses passwords,
or replaces the profile. A missing login or blocked sign-in produces an
actionable error, rather than silently launching a new disposable profile.

If Google logs you out, close the automation Chrome window, run
`python run.py login`, sign in normally, close that profile, then run
`python run.py browser-start` again. Google can expire or revoke an account
session. No application can guarantee permanent Google authentication or
make an unsupported automated login trusted.

Chrome 136+ requires a **nondefault user-data directory** for remote
debugging. The normal Chrome User Data folder, including its `Profile 2`
subfolder, is not a supported debugging profile. See
https://developer.chrome.com/blog/remote-debugging-port/

**Security:** The debugging endpoint allows local processes to control the
attached Chrome session. Keep it bound to 127.0.0.1, do not expose the port
to a network, and use the dedicated profile only for the provider websites you intend to automate. Chrome login
and browser-start do not confirm image-generation entitlement or quota.
An already-active debugging endpoint cannot itself prove which Chrome
profile owns it; use a single dedicated profile and avoid other debuggers
on the same port.

### Advanced isolated browser mode

`gemini.browser_mode: isolated` remains supported for advanced automation
with a separate persisted profile, but **do not sign in to Google inside
the automated Playwright browser**. Use the normal Chrome login flow and
existing-connection mode above. The legacy settings for copying or
refreshing your everyday Chrome profile are rejected, since copies can
lose encrypted cookies and break login persistence.

### Dedicated Gemini Images page

For `https://gemini.google.com/images`, the normal image-generation
workflow **does not** open a model picker, Tools menu, or select Create images.
The Images page is already in generation mode. The required order is:

1. Navigate to Images and verify a clean conversation.
2. Upload and verify the selected reference images.
3. Fill the Images page editor with the current panel prompt.
4. Click the Images page submit button and wait for the latest image response.
5. Validate the returned image, save it to the designated ASIN slot in
   `output/<ASIN>/generated/`, and record its content hash.

The code uses the operator-confirmed rich-textarea and submit button XPaths
in `gemini.selectors.images_prompt_box` and
`gemini.selectors.images_send_button`, with structural CSS fallbacks.
The rich-textarea XPath identifies the outer component; the driver fills its
editable child. The submit XPath identifies the inner span; the driver prefers
clicking its enclosing button. These selectors can change when Google updates
the interface. A failed submission will not be automatically repeated when
the outcome is uncertain.

Image-only mode bypasses the old `ensure_image_model` setting even if it
remains enabled in an existing local config. Other Gemini routes still use the
explicit mode-selection logic.

### ChatGPT website provider

Set `generation.provider: chatgpt` in `config.yaml`, or choose **ChatGPT** under **Settings > Generation provider**. This selects browser automation of `https://chatgpt.com/`; it does not call an OpenAI endpoint and does not use an API key. Sign in to ChatGPT in the same dedicated Chrome profile that exposes the configured loopback CDP endpoint (`gemini.cdp_url`; the profile directory and endpoint are still configured under `gemini.*` for both providers).

With this provider selected, `python run.py login`, `python run.py browser-start`, `python run.py auto` and the dashboard's connection panel open `chatgpt.url` instead of Gemini:

1. Close any Chrome window that is using the dedicated profile, then run `python run.py login` and sign in to ChatGPT in the normal Chrome window that opens.
2. Close that window and run `python run.py browser-start`.
3. Run `python run.py health --deep`. It reports `needs_login` while chatgpt.com still shows **Log in** / **Sign up**, because the signed-out site displays a prompt box too. Generation refuses to start in that state.

**Plan requirement.** Every request re-uploads the reference photos, so one ASIN needs up to `chatgpt.max_reference_images` uploads for planning plus the same again for each of the eight panels (about 54 uploads at the default of 6), and eight image generations. A Free ChatGPT account cannot do this: its daily upload allowance ran out after fewer than ten photos in testing, after which the attach menu shows "Get Plus for more uploads / Or wait 23 hours to upload again". Use an account whose plan covers that volume. When the allowance is used up the driver reports it within a few seconds, and the batch stops with that reason on every remaining slot instead of retrying each one.

The ChatGPT driver opens a separate ChatGPT tab, loads a new empty conversation for each prompt, checks that the session is signed in, attaches and verifies the reference set, submits once, and captures the image of the newest reply. With parallel generation enabled, it opens bounded independent conversations after the hero panel, using the ChatGPT-specific tab limit. chatgpt.com serves different page markup to different sessions; the driver recognises the signed-in layout, the signed-out layout, and the older markup, and it dismisses the occasional "Which option do you prefer?" comparison screen with **Skip** so the reply can be read. The optional prompt planner uses the same signed-in ChatGPT website to produce JSON for all eight panels; every planned body is wrapped with local source-of-truth, audience, slot, text, and output requirements. Planner failures fall back to deterministic local prompts. The final image is normalized to the configured PNG dimensions and still passes the standard duplicate, reference-echo, provenance, and manual-review workflow.

ChatGPT's web interface, login, image entitlement, image ratio choices, and generated-image DOM are controlled by OpenAI and can change. The current selectors are configurable under `chatgpt.selectors`. A visible composer is only a basic preflight, not proof of image-generation access. Run a small authenticated test batch, inspect the saved images and local logs, and update selectors as needed before production use. An ambiguous submission is not automatically resent. The browser's saved session remains local; the application does not read or store the ChatGPT password or cookies.

### Connect Gemini directly from the frontend

With the API and dashboard running on the same computer, open **Settings >
Gemini connection** or **Generation > Gemini connection**. The connection
workflow uses authenticated local API routes and does not require terminal
commands after the API is running:

1. If Gemini is not connected, select **Connect Gemini**. Normal installed
   Google Chrome opens with your one dedicated persistent profile. Sign in
   to Google normally in this window.
2. Close all windows using that Gemini Chrome profile, then select
   **Start saved Gemini session** in the dashboard. Chrome starts with a
   local debugging port and the **same profile**, keeping the session data
   managed by Chrome itself.
3. The dashboard checks the Gemini prompt editor in the existing Chrome
   tab and displays **Gemini ready** only if the editor is visible. You may
   manually select **Check Gemini login** again. Generation is disabled in
   the UI when the connection has been confirmed unavailable.

If Google expires the session, close the automated Chrome and select
**Sign in again**, sign in normally and restart the saved session. If you
already have a saved profile, you do not need to reconnect on every restart.
An existing debugging endpoint alone never proves Google login or Gemini
image-generation quota.

Browser launch and verification endpoints accept the local dashboard bearer
token and require the request to originate from the API machine's loopback
interface. They reject requests while a generation or other pipeline job is
active. This dashboard controls the Chrome installation on the **API computer**,
not on another computer opening a remote frontend. The API must be installed
and running there.

**Cookie handling:** The browser stores its own login cookies in the fixed
`gemini.user_data_dir` folder, which is not tracked in Git. The API does not
copy cookie values, put them in a database, send them to the frontend, or
store them in application-managed browser storage. Do not delete, move or
replace this profile directory. Google may still expire or revoke sessions.

## CLI workflow

Supply an ASIN with `--asin`, a comma-separated list with `--asins`, or a file with one ASIN or Amazon product URL per line. Blank lines and `#` comments are allowed. ASINs must contain exactly ten letters or digits. Invalid tokens and missing files fail instead of silently shrinking the requested batch.

```sh
python run.py scrape --asin B0DEMO1234
python run.py generate --asin B0DEMO1234
python run.py status --asin B0DEMO1234

python run.py all --asins data/asin.txt
python run.py one --asin B0DEMO1234
python run.py generate --asins "B0DEMO1234,B0DEMO5678" --limit 2
```

The ASINs shown here are examples. Replace them with real product ASINs.

### Batch or seller folders (`--out`)

Add `--out <folder>` to keep a batch or seller separate. Everything for that run is read from and written to `output/<folder>/<ASIN>/` instead of `output/<ASIN>/`:

```sh
python run.py all --asins data/seller-a.txt --out seller-a
python run.py generate --asin B0DEMO1234 --out seller-a
python run.py status --asin B0DEMO1234 --out seller-a
```

Use the same `--out` value for `scrape`, `generate`, `clean` and `status`, because each folder has its own product data, references and manifest. The name must be a single folder (letters, digits, dot, underscore or hyphen, at most 64 characters); paths such as `../x` or `a/b` are rejected. In the dashboard, the **Output** box in the top bar selects the same folder for every page and every job it queues.

`scrape` collects product facts and the currently selected gallery, validates downloaded image contents, and atomically refreshes the base image set. It stops a CAPTCHA attempt with an explicit failure. Scraping uses the `browser` profile settings, while generation uses the provider selected in `generation.provider` and its matching settings. Marketplace localization follows the page and browser session; postal-code selection is not automated.

`generate` requires a successful `product.json` and valid product references. `all` and `one` scrape first, then generate. Failures remain in batch totals. Exit status is `0` for the requested operation succeeding, `1` for operational or partial failure, `2` for invalid input or setup, and `130` for interruption. A generated bundle still requires manual review.

### Resume, selected slots, and prompt preparation

```sh
# Prepare prompts from already-scraped inputs without contacting the selected website:
python run.py generate --asin B0DEMO1234 --dry-run

# Regenerate a selected panel:
python run.py generate --asin B0DEMO1234 --slots 01_hero_white --force

# Select multiple canonical slot IDs:
python run.py generate --asin B0DEMO1234 --slots 02_back_view,03_side_view

# Add product-specific creative notes:
python run.py generate --asin B0DEMO1234 --notes "Keep the supplied trim pattern visible"
```

Resume requires current, decodable files with the recorded hashes, exact configured output format and dimensions, and matching input/prompt provenance. A manifest entry alone is insufficient. `--force` replaces selected completed slots and invalidates their prior review. `--dry-run` suppresses website generation and AI planning; `all --dry-run` can still scrape Amazon because prompt preparation needs product inputs.

With the Gemini provider, generation starts a verified empty chat for each ASIN batch. With `gemini.parallel_tabs` (default `8`, range `1`-`8`), pending slots open up to eight independent Gemini tabs concurrently on the Playwright thread, stagger reference uploads and prompt submissions via `gemini.parallel_stagger_sec`, and capture/validate results as each tab completes. ChatGPT uses one fresh conversation per request with its independent `chatgpt.parallel_tabs` limit (default 7, range 1–8). For both providers, the default `<provider>.parallel_anchor_first: true` generates the hero alone before the remaining tabs, establishing model identity when applicable; set it to `false` to allow a single concurrent group. Setting the provider tab limit to 1 runs sequentially. An uncertain ChatGPT submission or upload limit blocks further submissions in that ASIN batch; already submitted tabs can finish. ChatGPT parallel attempts are not automatically resent. References are validated before upload, and the exact completed attachment count must match. Per-slot reference, model, and new-chat settings are honored. Prompts are sent once; an ambiguous submission outcome fails that attempt without an automatic resend (halting unsubmitted tabs while allowing already-submitted parallel tabs to finish). Resume reuses every completed slot that still matches its recorded provenance and generates only the missing or invalid slots; `--force` regenerates all selected slots. Subsequent retry or resume seeds the identity context from the accepted model anchor.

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
scrape.bat --asins data\asin.txt
```

For a local script integration:

```sh
python bot.py status B0DEMO1234
python bot.py generate B0DEMO1234 --force
python bot.py clean B0DEMO1234
```

`bot.py` emits a single JSON result on stdout and logs on stderr. It does not connect to a messaging platform or send messages. Status always reports eight expected slots and shares the API's read-only source, prompt, template, and settings provenance checks. It validates the recorded files and distinguishes generated panels from approved panels.

## Dashboard and authenticated API

### First-time administrator setup (also required when upgrading)

On the backend Windows computer, open the repository with its Python environment active:

```sh
python -m pip install -r requirements.txt
python -m src.auth create-admin
python -m src.api_server
```

The administrator command prompts for a username, display name and password (at least 15 characters). It works only while the user database is empty. If you forget the administrator password, run `python -m src.auth reset-admin` locally. There are no default accounts, public registration routes, or legacy bearer-token fallback. Old `API_TOKEN`, `api.auth_token`, and `.api-token` credentials are no longer accepted: remove them when the upgrade is verified. Existing output folders, config, and job history are retained.

Start the local frontend in another terminal:

```sh
cd frontend
npm ci
npm run dev
```

Open `http://127.0.0.1:5173`, use the local API URL and sign in with your new administrator account. Administrators can create named employees or additional administrators in **User management**, change roles, deactivate accounts, reset temporary passwords and review recent account activity. New users must change their temporary password before entering the workspace. A disabled account, changed role or changed password revokes its existing sessions. Passwords use salted scrypt hashes, and only token hashes are stored in the authentication database. Sessions expire after 12 hours or 30 minutes without a request; login attempts are throttled. The dashboard retains its session token in tab-scoped session storage, not URLs or persistent local storage. Each new job records the authenticated creator's user ID; historical jobs may not have an owner.

### Seller management and employee access (Phase 2)

The administrator can open **Seller management**, create a seller with a permanent storage folder and assign one or more active employees. Employees complete their temporary password change and then see only their assigned active sellers in the workspace selector. A user with no assigned seller can manage their account but cannot access product data. Global settings, provider browser controls, user management, unregistered output folders and the default folder remain administrator-only.

- Seller folders are stored directly under the configured output root as `<output.root>/<seller-folder>/<ASIN>`. A seller's display name may be changed; the folder identity cannot. Register an existing batch folder explicitly using **Register an existing output folder**. This makes its existing products visible to the assigned employees, so inspect the contents before adoption. No existing files are moved or deleted. Products at the default root are not adopted automatically; back them up, then move the intended ASIN directories into the appropriate seller folder with the backend stopped before registering/assigning them. Do not move the same product folder into several sellers without deliberately making independent copies.
- The server checks the authenticated account, current assignment and registered folder on every operational request, including exact image URLs, ZIP downloads, plans, review updates, statistics, cleanup, and job mutations. Employees can work on all products in their assigned seller; coworkers assigned the same seller may view its jobs but only the owner or an administrator can control them. The same ASIN can exist independently in different sellers.
- Job records created after registration carry an immutable seller ID and a server-derived owner. Scrape-to-generation follow-ups and retries retain the seller scope; the retry records the operator who requested it. Old unbound job history stays administrator-only. An administrator requeuing an old job in a registered folder creates a new seller-bound job.
- Assignments can be changed at any time. An employee loses API access immediately when removed; the dashboard refreshes the assigned seller list periodically. Already accepted jobs belong to the seller and may finish even if their submitter loses access; the administrator can cancel them. A seller must have no unfinished jobs before archiving; archives preserve files and are read-only for admins. Disabling a user or changing their role removes assignments and revokes sessions. Re-enabling them requires explicit reassignment.
- Tracking for every non-default output folder uses its own `tracking.csv` when tracking is enabled. The previous global CSV/Google Sheet is not read or updated for scoped folders, preventing same-ASIN collisions. Existing global tracking history remains unchanged; manifests and product files continue to be the source of truth. A separate per-seller Google Sheets integration is not included.
- The registry, memberships and assignment audit are created additively in the existing authentication SQLite database. Once a seller is registered, changing the configured output root is rejected, even at startup, to prevent accidental rebinding of seller folders. Do not manually rename registered folders, change the root, or link folders to other locations. Back up `auth.sqlite3`, job SQLite data, the configuration and seller output folders together with the backend stopped before upgrading. Restore them as a consistent set if recovery is needed.

Job execution still uses one worker and the central shared provider session. Separate browser instances/profiles and per-user concurrent generation are a later phase; creating multiple accounts does not multiply the provider account's quota.

The user database defaults to `data/auth.sqlite3` (override with `api.auth_db`). Keep the database and the server's configuration private, back them up safely and set restrictive Windows filesystem ACLs for the backend service account. Do not put this data in a shared employee-accessible network folder or repository. Amazon API credentials are write-only in settings; blank updates preserve existing credentials. Remove a credential deliberately in local config while the API is stopped.

### Remote LAN access

Remote clients require HTTPS. The API rejects password and session traffic over non-loopback HTTP, even on a trusted LAN. Do not expose the Vite development server, Python listener or Chrome CDP endpoint to employees or to the public internet.

#### Recommended: one-command secure LAN launcher

Install Node.js 22.12+ and [Caddy 2](https://caddyserver.com/download) on the central Windows computer. Download the standard Windows build for your architecture from Caddy's official site and extract the executable as, for example, `C:\Tools\Caddy\caddy.exe`. Check its version with `& "C:\Tools\Caddy\caddy.exe" version`. Create an administrator only if one does not already exist.

Stop the standalone API and Vite dashboard first. From the repository root with the Python environment active, run the following (replace the example address with the actual private IPv4 address of the host, confirmed with `ipconfig`):

```powershell
python -m pip install -r requirements.txt
python run.py serve --lan-ip 192.168.0.226 --caddy "C:\Tools\Caddy\caddy.exe"
```

If Caddy is on PATH, omit `--caddy`. The launcher installs locked frontend dependencies when necessary, builds the dashboard for same-origin API access, and starts one API process on `127.0.0.1:8000` and one HTTPS gateway bound only to the supplied LAN IP and loopback. It checks certificate-validated dashboard and API availability before reporting readiness. No Vite development server or publicly listening API is required. Press Ctrl+C to stop both processes. The existing configuration, accounts and output are preserved. Optional flags: `--https-port` (default 8443), `--api-port` (default configured API port), and `--config`.

The example employee URL is `https://192.168.0.226:8443`. The host-only administrator URL is `https://127.0.0.1:8443`; keep provider-browser controls restricted to that local address. Employees can work only in sellers assigned by the administrator.

**One-time certificate trust on every participating Windows PC (including the host):**

1. The launcher prints the exact public CA certificate path and its SHA-256 fingerprint. Securely distribute **only** the printed `amazon-image-workspace-root.cer` file. Do not distribute the CA signing keys or entire Caddy storage folder.
2. In the receiving user's PowerShell, compare the file's SHA-256 against the fingerprint obtained directly from the host administrator via a trusted channel. Only if they are identical, import it into that user's Windows root store:

   ```powershell
   (Get-FileHash -Algorithm SHA256 -LiteralPath "C:\path\amazon-image-workspace-root.cer").Hash
   Import-Certificate -FilePath "C:\path\amazon-image-workspace-root.cer" -CertStoreLocation Cert:\CurrentUser\Root
   ```

3. Restart the browser if necessary. Open the HTTPS URL and confirm there is no certificate warning before providing credentials. Never bypass a certificate warning. On managed computers, ask IT to distribute and trust the verified CA instead. Remove the trust root when this deployment is retired.

The dedicated CA is stored outside the repository under the host operator's local application data (on Windows, `%LOCALAPPDATA%\AmazonImageAutomation\lan\...`). Keep this directory private using restrictive OS permissions; anyone who obtains its signing key could issue certificates trusted by participating PCs. Run the same installation from the same OS account to retain the existing CA. A corporate-managed CA is preferable where available.

If a client cannot connect, verify the Windows network/firewall configuration. An administrator may allow only the HTTPS port for the trusted local subnet, for example on an authorized Private-profile network:

```powershell
New-NetFirewallRule -DisplayName "Amazon Image Workspace HTTPS" -Direction Inbound -Action Allow -Protocol TCP -LocalAddress 192.168.0.226 -LocalPort 8443 -RemoteAddress LocalSubnet -Profile Private
```

Use the actual address and port. Do not change an untrusted network to Private just to make this work; ask IT if the network is managed. From a client, check `Test-NetConnection 192.168.0.226 -Port 8443`. Never open port 8000, 5173, Chrome CDP ports, or router port forwarding for this deployment. Reserve the host's LAN address in DHCP if possible. If it changes, restart with the new address and update the firewall rule; the same host installation retains its CA.

#### Alternative: organization-managed HTTPS proxy

A trusted existing TLS reverse proxy can serve the built frontend and forward `/api/*` to the loopback API. Set `VITE_API_URL=same-origin` in the build environment (or set the HTTPS dashboard origin), replace untrusted forwarded headers, forward the real client address and HTTPS scheme, and serve `index.html` for SPA routes. Keep Uvicorn's trusted forwarded-proxy list restricted to the local proxy; never trust arbitrary client IPs. If frontend and API origins differ, add the exact HTTPS frontend origin to `api.allowed_origins`. Browser connection controls remain host-local unless `api.allow_remote_browser_controls: true` is explicitly configured; only authenticated administrators can use those controls.

The dashboard provides scraping, slot selection, generation jobs, image review, optional cleanup, settings, and real job controls. When `studio.auto_generate_after_scrape` is enabled, a completed scrape queues a linked generation job for successfully scraped ASINs only. Scraping and generation have independent progress and results. SQLite stores jobs in `data/jobs.sqlite3` by default, configurable with `api.jobs_db`. Use one API worker process; a process lock prevents conflicting workers from sharing its job database. CLI/API file mutations also share an output-directory operation lock.

Pause and cancel take effect at safe checkpoints. They do not interrupt an external browser call already in progress. After a process shutdown, interrupted jobs remain visible; the operator chooses Retry, which resumes from validated outputs. Settings persist atomically, preserve private values, and cannot be changed while jobs are queued or active.

A slot becomes technically complete after its file checks pass. Approval or rejection is a separate explicit decision bound to the current file hash. Regeneration or cleanup that changes the file invalidates that decision. Health reports browser endpoint observations; it does not claim verified Google authentication or live generation success.

The shipped configuration is for local or trusted-LAN operation. Public internet hosting requires a separate deployment design covering TLS, authentication, browser access, and filesystem isolation. Do not run multiple Uvicorn workers against this local worker design.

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

Each `output/<ASIN>/` directory (or `output/<folder>/<ASIN>/` with `--out <folder>`) contains:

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

The live end-to-end checks in `tests/test_e2e_workflow.py` launch Chrome, scrape a real ASIN, and can generate real Gemini images, so they are skipped by default. Enable them deliberately with `AMZ_LIVE_E2E=1` and an authenticated Gemini profile:

```sh
# Windows PowerShell
$env:AMZ_LIVE_E2E = "1"; python -m pytest -q tests/test_e2e_workflow.py
# macOS / Linux
AMZ_LIVE_E2E=1 python -m pytest -q tests/test_e2e_workflow.py
```

Before using the pipeline for a production batch, complete one real ASIN end to end in your configured browser and inspect all eight panels, retry behavior, product details, source/model consistency, text, and review decisions. Account availability and a changing web interface remain external dependencies.

### Phase 3: dedicated user generation browsers

The default is still one shared Chrome session and one worker. To run separate
seller jobs concurrently, the host administrator can opt into dedicated mode:

1. In User management, create accounts and copy each internal user ID from
   Generation browsers. Assign their sellers as usual.
2. Stop the API and any standalone pipeline commands. Edit the existing
   `api:` mapping in the host's private `config.yaml` (do not add a duplicate
   mapping). For three users, for example:

   ```yaml
   worker_mode: dedicated
   max_workers: 3
   max_parallel_tabs: 8
   worker_profile_root: ".browser-profile-workers"
   worker_profiles:
     "0123456789abcdef0123456789abcdef": 9301
     "fedcba9876543210fedcba9876543210": 9302
     "abcdef0123456789abcdef0123456789": 9303
   ```

   Use actual IDs. Each port must be different from the shared/scraper CDP
   ports and all other user ports. Keep `gemini.browser_mode: existing` for
   either provider. Use CSV tracking. Profile directories must be outside seller
   output folders; never copy or share Chrome cookie stores.
3. Install updated requirements, rebuild the frontend, and restart the API
   and trusted HTTPS dashboard. In User management on the API computer, select
   Connect for each assigned user. Complete provider sign-in normally, close
   all windows for that profile, select Start saved session, and Check editor.
   Keep those separate automation Chrome windows open. Only administrators
   can control these profiles; employees submit jobs via the dashboard.
4. Test different employees on different assigned sellers, then confirm jobs for
   the same employee or seller wait. A paused running job retains its worker
   and profile; cancel or resume it to release that worker. The Amazon scraper
   uses its separate common session, so scrape jobs are serialized with each
   other. All output operations are still locked per seller.

The selected generation provider applies to each worker. The tab budget is
divided conservatively across configured workers (8 total with 3 workers
allows 2 concurrent generation tabs per worker). The provider's own lower
parallel-tab setting still applies. A maximum of 24 total tabs is configurable,
but independent Chrome profiles do not create additional account allowance.
Only share an account if the provider and your organization authorize it.
Do not attempt to bypass limits or account restrictions. Start with a small
budget and confirm actual host resources and provider behavior. Browser ports
are loopback-only. Do not expose them through Caddy, a firewall rule, or a
remote tunnel. Keep the Windows account and profile storage private.

Existing ASIN requests reuse the exact saved creative plan and verified model
anchor when source and generation settings match. Notes apply to a newly
created plan, not a continuation. A selective replacement resets review and
applies any correction notes only to selected images while retaining the other
current images and their identity.
Replacing the full eight-image set explicitly creates a fresh plan and
clears prior approvals. Changed product facts, reference pixels, or generation
settings still invalidate old provenance; old approvals are never transferred
to changed inputs. A retry resumes valid outputs rather than replacing them.

## Marketplace generation workspace

The Generation page now uses the selected target marketplace and **saved Amazon product facts**, not manual Creative Notes or a user-selected category. Enter already-scraped ASINs, select a marketplace, load image requirements, and select the desired slots for each product. Mixed-category batches can have different slot counts and dimensions. The server recomputes and validates each profile before queueing and again at execution. Missing/failed scrapes must be corrected first.

| Target | Apparel production preset | Other categories |
| --- | --- | --- |
| Amazon India | 1536 × 2048 (3:4) | 2000 × 2000 (1:1) |
| Myntra | 1200 × 1600 (3:4) | 1200 × 1600 (3:4) |
| Flipkart | 1500 × 2000 (3:4) | 1600 × 1600 (1:1) |
| AJIO | 1600 × 2000 (4:5) | 1600 × 2000 (4:5) |

These are versioned production presets, not a guarantee of listing approval. Amazon's
[India image requirements](https://sellercentral.amazon.in/help/hub/reference/external/G9D4LHG7VDLCMHTY)
and [clothing guide](https://sellercentral.amazon.in/gp/help/external/G200498950?locale=en-IN)
inform its defaults. The [Myntra](https://documentation.fynd.com/commerce/docs/openapi/listings-management/myntra/image-guidelines-myntra),
[Flipkart](https://documentation.fynd.com/commerce/docs/openapi/listings-management/flipkart/image-guidelines-flipkart)
and [AJIO](https://documentation.fynd.com/commerce/docs/openapi/listings-management/ajio/image-guidelines-ajio)
presets use the Fynd integration guidelines; confirm the marketplace's current
seller vertical template before upload. Unknown categories use conservative
generic slots with a warning. Category eligibility, missing source angles,
actual product fidelity, image content, and account-specific restrictions require human review.
Do not publish generated images that misrepresent the real product.

The server resolves categories from the scraped breadcrumb, title and type
attributes, including apparel (sarees, ethnic sets, topwear, bottomwear and kids),
footwear, jewellery, accessories, bags, beauty, grocery, electronics and home.
The preset supplies the slot instructions, dimensions and background; client requests
cannot override these values. Existing plans and valid completed images are reused
within each marketplace set, unless explicit replacement is selected.

Storage is additive:
`<seller>/<ASIN>/marketplaces/<marketplace>/{generated,prompts,manifest.json}`.
Original `product.json` and `base_images` are read from the original ASIN directory.
Legacy eight-panel outputs remain untouched and accessible as **Legacy image set**
in Image Library. Select the new marketplace in Image Library to review its plan,
approve/reject individual slots, regenerate and download the selected set.
ZIP exports contain JPEG files with exact preset dimensions and 72 DPI/sRGB
metadata (Amazon variant codes and AJIO sequence names where applicable).
Myntra and AJIO enforce the documented JPEG file-size ranges at export;
if the image cannot meet the range at the target dimensions, export fails rather
than resizing, fabricating bytes or silently returning a nonconforming file.
Individual preview downloads remain PNG masters.

Existing CLI, auto-generation after scrape, and legacy API contracts are preserved.
The latter continue to use the legacy pack; disable `studio.auto_generate_after_scrape`
if you want only manually selected marketplace jobs. Marketplace jobs are visible in
the job queue; the existing dashboard aggregate totals and legacy tracking CSV
continue to describe legacy image sets. Dedicated browser profiles and seller
authorization are unchanged. No database migration is needed.

Before deploying, run one authenticated generation and JPEG export per marketplace,
including a square hard-goods image and AJIO 4:5 image. Provider web interfaces
may not honor all requested ratios; mismatched images are rejected, not silently
stretched to the requested size. An offline pass cannot certify that Gemini or
ChatGPT currently supplies every requested aspect ratio.
