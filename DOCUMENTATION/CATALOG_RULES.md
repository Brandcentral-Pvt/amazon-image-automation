# Dynamic catalogue configuration

Settings > Catalogue rules contains the marketplace size presets and shot library.
The settings endpoint is administrator-only and persists these values in config.yaml
under catalog.rules. Generation users select marketplace, quality tier and shot IDs.
Each ASIN uses the current successfully scraped product.json; exact scraped category
overrides take precedence over inferred product family, then marketplace-wide defaults.
The bundled rules are offline fallback production presets from the supplied reference,
not guaranteed marketplace policy. Review seller-category requirements before upload.

The shot catalogue is editable, including descriptions, IDs assigned on creation,
model applicability and recommendation categories. Existing IDs should be retained
when editing descriptions. Provider planning uses the dynamic registry and product
facts; invalid/unavailable AI planning falls back to the configured shot instructions.

One current image set is stored per seller/ASIN/marketplace. Switching quality tiers
changes the image contract and requires regeneration, without creating a separate
set. The chosen quality tier is persisted in the generation manifest for review.
The previous legacy eight-panel non-marketplace route remains available. Previous
marketplace outputs with old slot IDs remain on disk but are not migrated to the new
slot registry; generate the required shots again. Export and review enforce current
technical proof and dimensions. The marketplace upload limit applies to each job
selection and export; partial shot generation is allowed.
