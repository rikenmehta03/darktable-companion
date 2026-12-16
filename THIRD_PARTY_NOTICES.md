# Third-party notices

Darkroom Companion is distributed as source under [GPL-3.0-or-later](LICENSE). Third-party software and model weights retain their own terms.

## darktable

The workstation targets [darktable commit 022da78a5e](https://github.com/darktable-org/darktable/tree/022da78a5ed243612b86b479eef170100408d9a1), copyright the darktable developers. The extension patch contains context from the upstream MCP and ONNX backend sources. The bundled [tool descriptions](website/worker/native-tools.json) include the upstream tool schemas and the seven additional selection tools. The affected upstream sources use the GNU General Public License version 3 or later. See the [upstream license](https://github.com/darktable-org/darktable/blob/022da78a5ed243612b86b479eef170100408d9a1/LICENSE).

The [extension](extensions/darktable-mcp/) adds AI object management and masked adjustments. Its patch registers the handlers and bounds ONNX inference threads. The installer builds against verified source and installs the result separately from the stock runtime. The AppImage, upstream source archive, model files and compiled server are acquired or built locally.

## Native dependencies and models

- The official [darktable AI package](https://github.com/darktable-org/darktable-ai/releases/tag/release-5.6.0) supplies the SAM 2.1 Hiera Small encoder and decoder. The model card identifies the weights as Apache-2.0. Training datasets have separate terms.
- The extension uses [ONNX Runtime 1.24.4 headers](https://github.com/microsoft/onnxruntime/tree/v1.24.4/include/onnxruntime/core/session) under the MIT license and the runtime supplied with the pinned darktable build. Ubuntu development headers retain their upstream notices.

## Website and tests

The [npm lockfile](website/package-lock.json) records dependency versions and package integrity. React, React DOM, Mantine, TanStack Query and esbuild use the MIT license. Lucide React uses ISC and includes icons derived from Feather under MIT. Preserve both notices from `lucide-react/LICENSE` when distributing bundled icons. The browser test can use a separately installed Playwright and Chromium.

The [test lockfile](workstation/requirements-test.lock) pins pytest, NumPy, Pillow, tifffile and supporting packages. Consult the relevant package notices before distributing a binary build, wheel set or browser bundle. This repository contains no installed dependency trees.
