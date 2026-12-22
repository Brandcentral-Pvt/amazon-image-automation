# Dynamic catalogue configuration and shared masters

Settings > Catalogue rules contains the marketplace sizes, shared master dimensions
and shot library. Admin settings persist in config.yaml under catalog.rules.
Generation users select a marketplace (recommendations and export defaults), quality
and shot IDs. Exact scraped category overrides take precedence over inferred product
family, then marketplace defaults. Bundled sizes are editable production presets,
not verified marketplace policy.

## Generation and examples

Dashboard ASIN collection is scrape-only so it cannot start the legacy eight-panel
generator before an employee chooses shots. Legacy API clients may still explicitly
use the old auto-generate-after-scrape configuration.

All marketplace generation now uses one seller-scoped ASIN/catalog-master directory.
The shared creative contract excludes marketplace export size and quality. The
default master is 2250 x 3000 PNG; administrators can change it. Creative planning
only requests selected shots missing current plans, preserves saved prompt and
identity continuity for additional selections and reuses verified existing masters.
A forced regeneration replaces that shared shot and invalidates its review.

Each shot has up to three JPEG/PNG/WebP examples, at most 5 MB each, stored under
the seller/ASIN/shot_examples directory. They are composition references only, not
product evidence. The server validates and normalizes images, scopes upload/view/
removal to assigned sellers, and binds examples to individual shot input proofs.
Changing/removing an example invalidates that shot only. The provider reference
limit is respected, preserving an original product image and model anchor first.
If the limit cannot fit an example, generation fails with an actionable error.
If fewer examples fit than uploaded, the first ones in stable ID order are attached.
The planner receives a labelled bounded subset of examples for the selected shots.

## Exports

In Images, choose the product and a marketplace to review shared masters. Approval
is shared across marketplaces because the same underlying master is reviewed.
The multi-marketplace exporter selects targets and quality tiers, and renders each
JPEG to its exact configured dimensions using a full-image fit with background
padding rather than stretching or cropping. White shots pad with white. A custom
export size larger than the master may upscale the image. The original master is
not changed and no AI provider is called. ZIP folders are separated by ASIN and
marketplace. Per-market image limits and existing JPEG file-size constraints
are enforced; impossible byte targets fail clearly rather than inventing quality.
Visually inspect the derived exports before uploading to seller portals.

Old marketplace-specific outputs remain available through the previous single-
marketplace review/export flow until a shared master manifest is created. They are
not automatically merged or reused because the older contracts may represent
distinct model identities or compositions. The separate non-marketplace route
retains its legacy eight-panel behavior.

A new master is required when creative contract, source references or product
facts change; changing only marketplace output sizes or quality does not trigger
generation. Changing the shared master dimensions does invalidate the current
master contract. For children, white-background shared shots use product-only
photography; supporting model shots can serve fashion marketplaces and must be
reviewed for each channel's requirements.

## Shot-specific creative planning and visual QA

Shared catalogue masters now use a versioned shot-direction contract. The AI
planner returns camera, framing, action, setting and visible feature focus for
each requested shot; saved directions from other shots are supplied as reserved
compositions. Duplicate or malformed plans fall back to product- and role-aware
local directions. An explicitly unsupported view is recorded as failed rather
than quietly substituted with another view. Gallery and shot examples remain
product evidence and composition-only attachments respectively. A forced
replacement replans the selected shot while retaining unaffected prompts.

The shared master quality gate compares normalized thumbnail colours and
foreground overlap against accepted siblings. This rejects exact and common
near-duplicate compositions, including subtle pose changes. It is a heuristic,
not a pose or product classifier. When AI shot validation is enabled, the
provider's text vision planner additionally inspects generated candidates after
image generation tabs finish. A clear rejection marks that shot failed and
prevents review/export; uncertain or unavailable vision checks are shown as
manual review. Human approval is still independent of automated checks.

Existing shared-master prompts from the previous contract become stale and
must be explicitly regenerated before approval/export; original files remain
on disk. The legacy eight-slot contract is unchanged. Marketplace resizing
continues to use the same verified masters. JPEG byte bounds are editable per
marketplace and category; 0 disables the corresponding bound. Exports can
require the marketplace main image (default in the UI) or explicitly permit
partial sets. The API's legacy partial-export default is retained.
