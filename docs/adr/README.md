# Architecture decisions

## Separate site and workstation

A private single-owner service handles MCP discovery, uploads, job receipts, delivery files and gallery browsing. The worker polls over outbound HTTPS, so the workstation can run without a desktop session or an inbound listening port. The worker and site share a job ID. Collect a pending result by ID to avoid repeating a history-changing operation.

## Keep processing in darktable

The workstation uses one verified darktable build and a separate Companion catalog. It stages a transaction, validates the result and preserves a receipt for retries. Original input copies are mounted read-only for processing. The optional extension adds native AI object masks and links them to ordinary darktable modules. Keep the pixel-mask sidecars with the catalog. Treat engine upgrades as changes to the pinned ABI and rerun the generated-image tests before deployment.

## Review saved artifacts

The gallery groups versions by an opaque original identifier. Source digests stay on the workstation. Earlier previews and exports refer to stored files. The viewer compares two existing images by clipping one in the browser or placing both side by side. Only explicit refresh requests queue another preview.

## Separate settings from code

Project-specific identifiers live in ignored local copies of the example files. Build tests use the example settings in a separate output folder. A deployment package requires configured identifiers. The hosting service and workstation store their own secrets outside the repository.
