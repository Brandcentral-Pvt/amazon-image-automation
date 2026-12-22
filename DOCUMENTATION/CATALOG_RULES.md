# Dynamic Catalogue Configuration, Shared Masters & Multi-Marketplace Export

This document describes the current marketplace catalogue workflow introduced in PR #20 and PR #21 (`src/catalog_rules.py`, `src/marketplaces.py`, `src/shot_examples.py`), along with how it coexists with legacy outputs.

> [!NOTE]
> Bundled dimensions and shot lists are editable **production presets**, not verified or guaranteed marketplace compliance policies. Always confirm the target seller portal's current vertical template and visually inspect derived exports before uploading.

## Configuration (`catalog.rules`)

Administrators edit catalogue rules under **Settings > Catalogue rules** in the dashboard. Rules are validated by `CatalogRules` (Pydantic, `extra="forbid"`) and persisted to `config.yaml` under `catalog.rules`. If `catalog.rules` is absent, bundled defaults from `src/catalog_rules.py` apply automatically.

```yaml
catalog:
  rules:
    masterSize: [2250, 3000]   # square or portrait PNG, 1000–8192 px
    sizes:
      amazon:
        standard: [1600, 1920]
        highQuality: [1800, 2160]
        highRes: [2000, 2400]
        defaultTier: highRes
        whiteMain: true
        maxImages: 9
    categorySizes: {}          # optional exact scraped category or inferred family overrides
    shots: null                # optional custom shot library (1–100 unique shot_* IDs)
```

### Default marketplace presets (`DEFAULT_SIZES`)

| Marketplace | `standard` | `highQuality` | `highRes` (default) | Ratio | White main | Max images | Export byte range |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `amazon` | `1600×1920` | `1800×2160` | `2000×2400` | `5:6` | Yes (`shot_white`) | 9 | None |
| `myntra` | `1080×1440` | `1800×2400` | `2250×3000` | `3:4` | Yes (`shot_white`) | 8 | `500 KB – 1 MB` |
| `flipkart` | `1080×1440` | `1500×2000` | `1800×2400` | `3:4` | No (`shot_hero`) | 8 | None |
| `ajio` | `1080×1350` | `1200×1500` | `1600×2000` | `4:5` | No (`shot_hero`) | Unlimited | `200 KB – 1 MB` |

### Size resolution precedence

1. Exact scraped `product.category` match in `categorySizes` (case-insensitive, trimmed).
2. Inferred product family (`category_for(product)` — `apparel`, `kids_apparel`, `footwear`, `jewellery`, `bags`, `accessories`, `beauty`, `food`, `electronics`, `home`, or `general`) match in `categorySizes`.
3. Marketplace default in `sizes` (falling back to `DEFAULT_SIZES`).

All three tiers for a given rule must share the same aspect ratio, be square or portrait (`256 <= w <= h <= 8192`, `h >= 1000`), and be ordered ascending. Custom shot libraries must preserve both `shot_white` and `shot_hero` with unique `^shot_[a-z0-9_]{1,48}$` IDs.

### Default shot library (`DEFAULT_SHOTS`, 30 shots)

`shot_lifestyle`, `shot_mid`, `shot_back`, `shot_craft`, `shot_styling`, `shot_alternate`, `shot_full`, `shot_model_close`, `shot_white`, `shot_hero`, `shot_side`, `shot_alternate_hero`, `shot_movement`, `shot_close`, `shot_worn`, `shot_flat`, `shot_top`, `shot_sole`, `shot_left`, `shot_right`, `shot_inside`, `shot_in_use`, `shot_scale`, `shot_swatch`, `shot_ports`, `shot_screen`, `shot_controls`, `shot_contents`, `shot_label`, `shot_installed`.

Recommendations are filtered per inferred/scraped category, `modelRequired`, `whiteMain`, and `maxImages`. For `kids_apparel`, the shared master forces `shot_white` to be product-only (no person), while supporting model shots remain available for fashion marketplaces that allow them.

## Shared Master Generation & Shot Examples

- **Dashboard scrape-only behavior**: `AsinsPage` sends `scrapeOnly: true` to `POST /api/asins` so employees can choose marketplace shots after scraping instead of automatically triggering the legacy 8-panel job. Note: the API schema default `ScrapeRequest.scrapeOnly` is still `false` for legacy API clients.
- **Storage path**: All new marketplace generation uses `<out_root>/<ASIN>/catalog-master/{prompts/, generated/shot_*.png, manifest.json, README.md}`. Source files (`product.json`, `base_images/`) remain in `<out_root>/<ASIN>/`.
- **Stable master contract**: `master_profile()` (`version: 3`, `sharedMaster: true`, `marketplace: "catalog"`, `mainSlot: "shot_hero"`) intentionally excludes marketplace export sizes and quality tiers. Changing only marketplace output dimensions or quality tiers **does not** invalidate existing masters or trigger regeneration. Changing `masterSize`, product facts, source reference pixels, creative rules, or a shot's examples does invalidate affected proofs.
- **Selective planning & reuse**: Creative planning runs only for selected shots that lack a current valid plan, preserving the saved prompt history and established model identity for additional selections. Verified existing masters are reused unless `force: true` is requested (which replaces the selected shared shot and invalidates its review).
- **Composition examples (`src/shot_examples.py`)**:
  - Up to **3** JPEG, PNG, or WebP images per shot, at most **5 MB** each (`128–8192 px`, max 24 MP).
  - Normalized with EXIF transpose, converted to RGB, thumbnailed to `1600×1600`, saved as JPEG (`quality=90`) under `<out_root>/<ASIN>/shot_examples/<shot_id>/<sha256>.jpg`.
  - Composition references only — never treated as product evidence.
  - Upload/view/removal are seller-scoped and blocked while an active job touches the ASIN.
  - Changing or removing an example updates `exampleDigest` and invalidates **only that shot**.
  - At generation time, `<provider>.max_reference_images` is respected by reserving slots for at least one original product photo and the identity anchor first; if the limit cannot fit an example, generation fails loudly. When fewer examples fit than uploaded, the first ones in stable ID order are attached.

## Review & Multi-Marketplace Export

- **Shared review**: In **Image library**, select an ASIN and marketplace to view/review the shared masters. Approval or rejection is bound to the master PNG digest and shared across marketplaces.
- **Multi-marketplace export**: `GET /api/asins/{asin}/export-options` reports compatibility across Amazon, Myntra, Flipkart, and AJIO. `POST /api/download` with `exportTargets` renders new JPEGs without mutating the PNG master or calling an AI provider:
  - Uses full-image `ImageOps.pad` (Lanczos) to hit exact target dimensions with no cropping or stretching — pure white padding for `shot_white`, sampled border RGB mean otherwise. Custom targets larger than `masterSize` will upscale.
  - Encodes sRGB ICC profile, `72 DPI`, `subsampling=0`, searching JPEG quality from `100` down to `50` (step `2`) to satisfy `minBytes` / `maxBytes`. Impossible byte targets fail explicitly.
  - Enforces `maxImages` and blocks `model: true` shots for marketplaces requiring product-only imagery (e.g., Amazon `kids_apparel`).
  - Organizes ZIP entries by `<ASIN>/<marketplace>/` using Amazon variant naming (`MAIN`, `PT01`...), AJIO naming (`MODEL`, `MODEL2`...), or `<shot>.jpg`.
- **Legacy compatibility**:
  - Earlier PR #19 per-marketplace directories (`<out_root>/<ASIN>/marketplaces/<marketplace>/`) remain readable, reviewable, and individually exportable until a `catalog-master/manifest.json` exists. They are not automatically merged or reused because their creative contracts can differ.
  - Legacy 8-panel bundles (`<out_root>/<ASIN>/generated/01_hero_white.png` .. `08_detail_closeup.png`) remain accessible as **Legacy image set**.
  - Note: Watermark cleanup (`src/wm_clean.py`), aggregate dashboard stats (`GET /api/stats`), and `bot.py status` currently operate on legacy `SLOT_IDS` only; see [ANALYSIS.md](ANALYSIS.md) for details.
