# Darkroom Companion

Edit RAW photos conversationally with darktable. A private website connects ChatGPT to a headless Ubuntu workstation, keeps the previews together and delivers finished files. The desktop app can stay closed.

> Select the bridge and lift its exposure by half a stop. Keep the water and sky as they are. Show me the preview.

ChatGPT can inspect the current edit, select the subject, adjust a darktable module and return a preview. Follow up to refine the same edit. Open the gallery to compare two versions with a slider or side by side. Export a full-resolution JPEG or 16-bit TIFF when ready.

## How it fits together

```text
ChatGPT + workflow plugin  ── MCP ──┐
                                   ├── Private Companion site + object storage
Browser gallery           ─ HTTPS ─┘                   ▲
                                                       │ outbound HTTPS polling
                                         Ubuntu workstation worker
                                                       │
                                       darktable MCP, catalog and masks
```

The workstation keeps a separate Companion catalog. It runs darktable on read-only input copies and writes exports separately. Saved previews and finished downloads remain available while the workstation is offline. New edits, imports and renders need the worker online.

| Directory | Purpose |
| --- | --- |
| [workstation](workstation/) | Python worker, darktable installation, catalog, transfer helpers, boot setup and tests |
| [extensions/darktable-mcp](extensions/darktable-mcp/) | Source and patch for seven native mask tools using SAM 2.1 Small |
| [website](website/) | React gallery, server-side MCP relay, file transfer, job queue and private downloads |
| [chatgpt-plugin](chatgpt-plugin/) | Workflow instructions and a connection template for the downloadable plugin |

## Try the code

The reference environment is Ubuntu 22.04 on x86-64, Python 3.12 and Node.js 24. For a website-only check with simulated storage, use Node.js 24, npm, Python 3, Bash and Make.

```sh
make setup-website
make test-website
```

For native rendering, install the [workstation prerequisites](docs/INSTALL.md) and run the following from the repository root.

```sh
make setup-workstation
make test-workstation
```

The [installation guide](docs/INSTALL.md) covers the optional mask build, private hosting, plugin packaging and startup. The [usage guide](docs/USAGE.md) covers importing, editing, comparing and exporting photos.

## Privacy and deployment

This is a single-owner design. A deployment needs its own private host, authentication, storage and connection IDs. Uploaded originals pass through private storage on the way to the workstation. The hosted service retains job records, previews and deliveries. ChatGPT receives tool results, including requested previews. Review [the trust boundaries](docs/SECURITY.md) before connecting a library.

## License

The project is licensed under the GNU General Public License, version 3 or any later version (`GPL-3.0-or-later`). See [LICENSE](LICENSE) and [third-party notices](THIRD_PARTY_NOTICES.md). Darkroom Companion is an independent project. The upstream darktable engine, model weights, compiled packages, user catalogs and live service settings are excluded from this repository.
