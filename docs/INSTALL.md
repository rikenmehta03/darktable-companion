# Installation

## 1. Choose the components to test

Use Ubuntu 22.04 on x86-64 for the workstation. The native extension checks the exact ABI of the pinned darktable nightly. The build expects Python 3.12 with venv, GNU Make, bubblewrap, util-linux, CA certificates and fonts. The browser build uses Node.js 24, npm, Bash and Python 3. The test suite uses generated images. You can build and run it without a hosting account or a camera file.

From the repository root, run these commands.

```sh
make setup
make test
```

To select a particular interpreter use `make setup PYTHON=/path/to/python3.12`. The worker uses the Python standard library. Its test environment and extension activation checks use the packages pinned in `workstation/requirements-test.lock`. The engine installer verifies the AppImage and extracted components. It runs without FUSE. The website tests build a separate `website/dist-fixture/` with example identifiers.

For the browser check, install Playwright and Chromium, then run `make e2e`. The test can use an external Playwright installation via `PLAYWRIGHT_MODULE` (a file URL to its entry module) and a browser executable via `CHROME_PATH`. It blocks external requests and exercises comparison with synthetic pictures.

### Pinned assets

The installer targets darktable commit `022da78a5ed243612b86b479eef170100408d9a1`. Nightly downloads can expire. If you have the matching verified Linux AppImage, place it at `workstation/.local/darktable/Darktable-5.7.0+2627.g022da78a5e-x86_64.AppImage` before setup. The installer checks its SHA-256. A different build needs a reviewed update to the runtime hashes, source pins, module layouts and native tests.

## 2. Enable native selections (optional)

The stock engine provides 21 native tools. The mask extension adds seven. Install GCC, patch, pkg-config, GTK 3 and SQLite development headers. The build extracts additional pinned Ubuntu development headers locally using apt and dpkg-deb. It downloads the matching darktable source, ONNX Runtime headers and the SAM 2.1 Small model package. Check available disk space before building.

```sh
make masks
cd workstation
.venv/bin/python -m scripts.install_mask_tools --activate RELEASE_ID
cd ..
make test-workstation
```

Replace `RELEASE_ID` with the hash printed by `make masks`. Activation runs integration tests before changing the selection for this checkout. A running worker picks it up on restart. Use `make masks MASK_FLAGS=--offline` to rebuild from a verified cache. Run `.venv/bin/python -m scripts.install_mask_tools --disable` from `workstation/` to select the stock server again.

## 3. Configure private hosting

The server targets a private ChatGPT Site with MCP, a private R2 object storage binding called `BUCKET`, and owner sign-in. You need access to that hosting environment and your own Site, Companion app and Google Drive connector identifiers. The source alone does not provision those services. Read [Security](SECURITY.md) before routing traffic.

```sh
cp website/.openai/hosting.example.json website/.openai/hosting.json
cp chatgpt-plugin/.app.example.json chatgpt-plugin/.app.json
```

Set the project ID in the first copy and both app IDs in the second. Both copies are ignored by Git. Keep passwords and access tokens out of these files. Configure a random `WORKSTATION_KEY` of at least 24 characters in the host's secret settings. Store it securely for the workstation. The worker also needs a service token for the same private Site.

Run `make package` from the repository root. It builds `website/dist/server/index.js` and `website/dist/.openai/hosting.json` and checks the packaged tools, signed-in download and gallery assets. Deploy the contents of `website/dist/` through your private hosting environment. Keep the audience restricted to the owner. Connect the Site's MCP endpoint at `/mcp`. The signed-in home page serves the workflow ZIP at `/darkroom-companion.zip`.

## 4. Connect the workstation

Use a fresh, owner-only state directory outside the checkout and separate from your desktop darktable catalog. On Ubuntu with an unlocked login keyring and libsecret, run the following from the repository root, replacing the example origin.

```sh
cd workstation
export SITE_ORIGIN=https://your-private-site.example
export STATE_DIR="$HOME/.local/state/darkroom-companion"
.venv/bin/python -m dtlook.plugin_secrets configure --origin "$SITE_ORIGIN"
```

At the hidden prompt enter one line of JSON with two string fields, `site_token` and `workstation_key`. The second value must match the hosting secret. Keep both values out of shell arguments and command history.

```sh
.venv/bin/python -m dtlook.plugin_worker --state "$STATE_DIR" --origin "$SITE_ORIGIN" check --render
.venv/bin/python -m dtlook.plugin_worker --state "$STATE_DIR" --origin "$SITE_ORIGIN" serve
```

The check verifies connectivity and renders a synthetic preview. The worker advertises its installed tools and syncs the gallery on startup. Refresh the connected tool list after switching the native build. Use the [usage guide](USAGE.md) to try an import and review the result.

## 5. Optional unattended startup

Stop the foreground worker before enabling the boot schedule. From `workstation/`, with the same environment, run these commands as the library owner. The installer uses cron, flock, logger and the desktop keyring. It provisions an owner-only credential file under the user's configuration directory.

```sh
.venv/bin/python -m scripts.install_plugin_boot --origin "$SITE_ORIGIN" --state "$STATE_DIR"
.venv/bin/python -m scripts.install_plugin_boot --origin "$SITE_ORIGIN" --state "$STATE_DIR" --check
```

Keep the checkout at a stable path after installation. Use `--prepare-only` after rotating credentials, or `--remove` to remove the schedule. A running worker finishes separately. Use one worker per Site. The older login-based service installer is included for existing deployments.

For an existing private bucket, run `.venv/bin/python -m dtlook.plugin_worker --state "$STATE_DIR" --origin "$SITE_ORIGIN" sync-gallery --reindex` to index past jobs. The operation reads stored receipts and publishes gallery references without requesting new renders.
