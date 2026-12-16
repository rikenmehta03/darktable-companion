# Trust boundaries

This design assumes one trusted owner, one private Site and one workstation per catalog. Each deployment needs its own storage and credentials. Keep a public source repository separate from the running photo service.

## Hosted service

- The browser and MCP routes rely on the hosting gateway to authenticate the owner and set `oai-authenticated-user-id`. The code checks that the header is present. A plain public HTTP server that accepts this header from clients would let visitors impersonate the owner. Keep the Site owner-only. A different host must authenticate callers, strip spoofable identity headers and set the trusted identity itself.
- The workstation connects outbound over HTTPS. It sends the hosting service token and an independent worker key. Limit the credentials to one deployment and rotate both if exposed.
- The private bucket stores uploaded parts, job inputs and results, gallery information, previews and completed exports. Uploaded source parts are cleared after successful import. Interrupted uploads can persist until cleanup runs. Treat storage, backups, signed links and tool results as private.
- A ChatGPT conversation may receive file references, metadata, renders, selection overlays and download links. Choose photos appropriate for that processing. Check location and other metadata before sharing exported files.

## Workstation

- Run as an unprivileged user. Keep the state directory, source copies, catalog database, XMP and mask sidecars together. Keep delivery files separate from inputs. Back up state before a migration.
- The native process runs in a restricted bubblewrap filesystem with approved read-only inputs, working and delivery directories, and no network. The polling worker has network access to the configured Site.
- The boot installer writes an owner-only credential file outside the checkout. Never commit that file, login tokens, deployment settings, database snapshots, image files or debug logs.
- The service accepts editing operations, including changes to catalog history. Give access only to people you trust with the entire catalog. The implementation does not provide tenant isolation.

For a potential security issue, report it privately to the repository owner. Use generated test images and remove credentials and identifying metadata from any reproduction.
