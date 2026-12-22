# Historical Gemini-only remediation baseline

> [!NOTE]
> For the current architecture and full audit of active bugs, security checks, and repo hygiene across PRs #1–#21, see [ARCHITECTURE.md](ARCHITECTURE.md) and [ANALYSIS.md](ANALYSIS.md).

This document records the earlier Gemini-only remediation. The current repository additionally supports selecting the signed-in ChatGPT website for image generation and structured prompt planning through `studio.ai_planning`, multi-user RBAC, seller isolation, dedicated worker browsers, and shared catalogue masters; ChatGPT web mode is not an OpenAI API integration. Product classification, casting, safety rules, and the planner fallback remain local.

## Issue coverage

| Audited issue | Implemented change | Regression coverage |
|---|---|---|
| Competing provider selectors and unused backends | Removed alternative generation modules, remote text planning, provider-specific commands, obsolete config and cached plans; reject unsupported provider values | Config, offline prompt and CLI tests |
| Uploaded references and duplicate panels accepted as new output | Decoded pixel fingerprints are checked in the actual capture path and final pipeline gate; completed outputs seed retry/resume baselines | Gemini capture and pipeline tests |
| PNG filenames containing other formats and conflicting geometry | Explicit PNG encoding and exact dimensions; one 1536 by 2048, 3:4 default contract; source ratio validation and no product cropping | Real Pillow-image tests |
| Stale downloads and inactive pacing | Unsolicited downloads quarantined; output routing cleared in finally; pacing follows submitted requests | Gemini download and submission tests |
| Partial uploads, selector-string iteration, ignored per-slot settings | Exact completed attachment count; empty composer verification; normalized selector handling; explicit per-slot references/mode/new-chat handling | Upload/isolation/settings tests |
| Ambiguous prompt sends causing duplicate requests | A send that may have succeeded cannot be automatically resent; the remaining ASIN batch stops with recorded errors | Uncertain-submission and pipeline batch tests |
| Existing Chrome/profile ownership failures and recursive helper | Fixed profile helper; explicit existing/isolated modes; preserve attached user browser; staged verified profile copy | Profile, context ownership and isolated-mode tests |
| Corrupt downloads and stale source files | Full decode/minimum-size validation, bounded HTTPS Amazon CDN downloads, deduplicated staged gallery replacement | Actual downloader-path tests |
| Source refresh failure silently reusing old references | Failed current refresh marks the scrape failed and blocks generation, while preserving prior files for recovery | Pipeline source-refresh test |
| Missing products silently omitted from success/failure totals | Every requested ASIN contributes to result totals; reference-free generation is forbidden | Mixed-input, dry-run and missing-reference tests |
| Requested slot selection ignored | Canonical slot IDs validated and honored across CLI, API and UI | Pipeline, CLI and HTTP integration tests |
| Existing-file-only resume | Compare current source facts, source pixels, saved prompts, template/config/version contracts, file hashes, encoding and dimensions | Cache corruption and input-change tests |
| Prompt gallery replacing product requirements and creating audience conflicts | Local bounded pose hints only for appropriate adult apparel lifestyle slots; product-only hard-goods prompts; child-first casting and explicit seller overrides | Prompt and casting regressions |
| Separate master instructions built but never sent | Every slot prompt now contains all applicable constraints; no separate master submission | Self-contained prompt tests |
| New chats losing the newly established model | Seed each later fresh chat and resume/retry with a validated previous output plus original product references | Fresh-chat identity-anchor tests |
| Watermark failures still counted as success | Optional cleaner fails closed when enabled; atomic output/rollback; final image validation; hash-bound provenance | Worker, cleaner, pipeline and API cleanup tests |
| Cleanup restoring stale images to current state | Preserve stale/failed/pending state; separate generation proof from cleanup contract; only verified cleanup may refresh its own contract | Cleanup provenance and stale-state tests |
| Non-atomic JSON/CSV writes and mismatched CSV header order | Atomic file replacement, process-safe CSV locking and header-based mapping; disabled tracker really disables tracking | Tracker concurrency and header tests |
| Missing API dependencies and fresh-install startup errors | Declared runtime dependencies, startup-created storage and token, configuration-derived paths | Fresh API lifecycle tests |
| Unauthenticated broad API, wildcard CORS and public output tree | Bearer authentication on all API routes, default loopback listener, exact allowed origins, authenticated image endpoints, confined validated paths | Auth, traversal, image and configuration tests |
| Fake job controls, in-memory history and invented progress | SQLite job history, one locked worker, real slot events, checkpoint pause/resume/cancel, explicit interrupted-job retry | Durable lifecycle and worker tests |
| Settings endpoint only echoing changes | Strict public settings schema, atomic YAML persistence preserving private fields, lock/active-job guard | Settings round-trip and rejection tests |
| API/frontend contract mismatches | One JSON envelope; consistent job IDs and payloads; binary image endpoints use authenticated Blob downloads | Actual TypeScript client against live local HTTP API |
| Broken Next/Vite build and mock UI | One Vite/React/React Router application with real server flows; removed unused mock pages and incompatible setup | Typechecking, UI interaction tests and production build |
| Broken tabs/mobile navigation and leaking image URLs | Accessible controlled navigation, responsive layout rules, Blob URL cleanup and versioned refresh | Rendered interaction and URL lifecycle tests |
| Generated images described as ready without semantic review | Distinct manual approval/rejection tied to current file and input provenance; review cleared after changes | Review, corruption and source/config-change tests |
| Narrow provider-specific CI and misleading docs | Full Linux/Windows Python suite, frontend checks and real HTTP integration; current setup and operational documentation | Repository validation workflow |
| Embedded access-code metadata | Removed metadata and utility prompt category from the current source collection | Current-tree inspection; historical exposure still requires owner action |

## Boundaries of the verification

Offline tests use real decodable image fixtures and actual pipeline/API execution, with external browser and cleaner calls controlled where needed. The frontend HTTP tests run the production TypeScript client against a temporary Python API and SQLite database. They do not generate images or scrape Amazon.

This work does not establish live Google authentication, Gemini generation entitlement, current account quota, exact live UI selector compatibility, the behavior of a separately installed watermark engine, or semantic product fidelity. Those require an authenticated end-to-end run and visual review on the operator's machine. Browser binaries were unavailable in the implementation environment, so no actual dashboard screenshot verification is claimed.

Deleting exposed access-code metadata from the current tree does not erase Git history. If that external code remains active, its owner must rotate it. Repository branch protection also remains an administrator-controlled setting; adding CI alone does not enforce a merge gate.

## Configuration migration

Start from the new `config.example.yaml` and transfer the local Amazon, Gemini browser, output, tracking and optional cleaner settings you need. The configuration loader rejects obsolete alternate providers and conflicting output geometry instead of silently switching generators. Existing generated files without full current provenance are stale until validated regeneration. Reference retention is required. Cleanup remains optional and disabled by default.

The normal workflow is scrape, generate, inspect technical results, manually review each image, and download the approved files for listing use. The repository does not automatically publish to Amazon or upload to Google Drive.
