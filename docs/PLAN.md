# Project plan

Keep a single-owner workflow for importing photos, editing through darktable, comparing stored previews and delivering exports. The [architecture decisions](adr/README.md) describe the split between the site and workstation.

For the next deployment, verify a fresh private host with its own connection IDs. Check an explicitly selected RAW import, a masked adjustment, history replay, comparison and a downloaded delivery. Confirm the gallery still opens with the workstation offline. Keep personal files and deployment credentials out of test fixtures and reports.

Before changing the pinned engine, verify the published tool schemas and hashes, rebuild the mask extension and repeat the generated-image tests. Record limitations with each run in the [verification log](SESSION.md).
