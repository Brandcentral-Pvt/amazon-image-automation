# Repository architecture and maintenance context

This document summarizes the repository's local website-based product-image workflow (Gemini or ChatGPT). It does not automatically publish images to Amazon. ChatGPT mode automates the signed-in ChatGPT website and is not an OpenAI API integration.

## Runtime components

| Component | Responsibility |
|---|---|
| `run.py` and `bot.py` | Validated CLI and JSON command entry points |
| `src/api_server.py` | Authenticated local API, real file-backed status, reviews and binary image delivery |
| `src/jobs.py` | Durable SQLite queue, one worker, checkpoint pause/cancel and explicit interrupted-job retry |
| `src/api_settings.py` | Curated settings validation and atomic YAML updates |
| `src/pipeline.py` | Source acquisition, per-slot execution, verified cache, callbacks and manifests |
| `src/provenance.py` | Shared read-only source and input verification for API, CLI and cleanup |
| `src/scraper.py`, `src/downloader.py` | Amazon listing extraction and validated source images |
| `src/casting.py` | Deterministic local product/audience classification and seller overrides |
| `src/prompts.py`, `prompts/aiie_studio.yaml` | Eight self-contained prompts with product, audience and output constraints |
| `src/prompt_gallery.py` | Optional constrained pose hints, with no raw external prompt injection |
| `src/gemini_web.py`, `src/chatgpt_web.py`, `src/browser.py` | Provider-selected website automation, reference upload verification, safe submission and image capture |
| `src/wm_clean.py`, `src/wm_worker.py` | Optional separately installed cleaning engine and provenance |
| `src/tracker.py` | Atomic CSV or optional Google Sheets tracking |
| `frontend/` | Vite, React and React Router dashboard using the real API |

## Generation contract

Gemini and ChatGPT website automation are selectable image providers. With `studio.ai_planning` enabled, the selected website model proposes a structured eight-panel prompt plan; the plan is validated and wrapped with local fidelity constraints. Planning failures fall back to deterministic local rules. ChatGPT mode uses the signed-in `chatgpt.com` website, not an OpenAI API key.

The standard bundle consists of eight canonical PNG files at 1536 by 2048 pixels, which is a true 3:4 aspect ratio. The first panel is a pure-white hero. The other panels cover supported rear/side views, visible finish, lifestyle, styling, verified features and a supported guide. Unsupported hidden construction, size measurements and care instructions must not be invented.

Every prompt includes the relevant rules; there is no separately required master prompt. Human product-fidelity and marketplace review is an explicit step after technical generation. A prompt is a request to a model, not proof of compliance.

## State and recovery

Per-ASIN data lives under the configured output root. Product data, references, prompts, generated images, review records and manifests are separate. A generated file becomes technically current only after exact format/dimension checks, duplicate/reference-echo checks and any enabled cleaning step succeed. Review decisions are tied to actual file bytes.

Resume checks compare the prompt, product references, output/cleaning contract and final file digest. Changed or corrupted inputs invalidate prior success and approval. Missing product inputs and failed source refreshes count as failures. Selective regeneration uses canonical slot IDs. An uncertain prompt submission stops the ASIN batch; the system never silently resends it.

The API queue uses SQLite and a single process lock. The pipeline also serializes mutating CLI/API operations. JSON and CSV writes are atomic. Pause and cancel apply at checkpoints; they cannot retract a prompt already submitted to the selected website provider. Interrupted jobs are retained for explicit retry.

## Operational boundaries

The default Gemini mode attaches only to a loopback CDP endpoint already exposed by Chrome. It never launches a fallback browser. Isolated mode is explicit. Attached user-owned browser contexts remain open when this tool disconnects.

The API requires a bearer token for every `/api` route, defaults to loopback, and serves image bytes only through authenticated endpoints. It does not expose the entire output tree. Browser endpoint reachability is reported separately from signed-in account and generation verification.

The optional cleaner and its model are external prerequisites. An enabled cleaner failing or returning an uncertain result fails the slot. No automatic detector certifies semantic product fidelity.

## Validation

The repository CI runs the full offline Python regression suite on Linux and Windows plus frontend interaction tests, typechecking and a production build. It does not claim a live authenticated Gemini or ChatGPT run, nor a Windows Chrome smoke test. Browser selectors and account access remain runtime-dependent.

The historic prompt collection remains as source reference material. Utility instructions and embedded access-code metadata were removed from the current files. Removing a value from the current tree does not remove it from Git history; any still-active external access code requires rotation by its owner.
