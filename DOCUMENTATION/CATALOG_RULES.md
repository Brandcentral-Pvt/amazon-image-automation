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
