"""Embed the downloadable ChatGPT plugin in the single-file Sites Worker."""
import base64
import io
import json
import sys
from pathlib import Path
from zipfile import ZipFile, ZipInfo

root = Path(__file__).resolve().parents[1]
plugin = root.parent / "chatgpt-plugin"
fixture = sys.argv[3:] == ["--fixture"]
output_path = Path(sys.argv[1])
hosting = root / ".openai" / ("hosting.example.json" if fixture else "hosting.json")
app = plugin / (".app.example.json" if fixture else ".app.json")
if not hosting.is_file() or not app.is_file():
    raise SystemExit("Configure hosting.json and .app.json first. See docs/INSTALL.md or use make test-website.")
manifest = json.loads(hosting.read_text())
apps = json.loads(app.read_text())["apps"]
ids = [manifest["project_id"], apps["darkroom-companion"]["id"], apps["google-drive"]["id"]]
if not fixture and any(not isinstance(v, str) or not v.strip() or v.startswith("REPLACE_WITH_") for v in ids):
    raise SystemExit("Replace all example project and connection IDs before packaging.")
if manifest.get("r2") != "BUCKET" or "mcp" not in manifest.get("capabilities", []):
    raise SystemExit("The hosted service requires the BUCKET binding and MCP capability.")
files = ("plugin.json", ".app.json", "skills/darkroom-companion/SKILL.md")
buffer = io.BytesIO()
with ZipFile(buffer, "w") as archive:
    for name in files:
        # Give every build identical entry times, permissions and ordering.
        entry = ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
        entry.create_system = 3
        entry.external_attr = 0o100644 << 16
        archive.writestr(entry, (app if name == ".app.json" else plugin / name).read_bytes())

source = (root / "worker/index.js").read_text(encoding="utf-8")
gallery = (root / "worker/gallery.js").read_text(encoding="utf-8")
source = source.replace('import {createGallery} from "./gallery.js";',
    gallery.replace("export function createGallery", "function createGallery"))
assets = {"/" + name: (Path(sys.argv[2]) / name).read_text(encoding="utf-8")
          for name in ("gallery.js", "gallery.css")}
source = source.replace("const galleryAssets = {};", f"const galleryAssets = {json.dumps(assets)};")
catalog = json.loads((root / "worker/native-tools.json").read_text(encoding="utf-8"))
module = 'import bootstrap from "./native-tools.json" with {type:"json"};'
if source.count(module) != 1:
    raise SystemExit("Worker must import the bundled darktable tool catalog once")
source = source.replace(module, f"const bootstrap = {json.dumps(catalog)};")
marker = 'const pluginZipBase64 = "";'
if source.count(marker) != 1:
    raise SystemExit("Worker download placeholder must occur once")
encoded = base64.b64encode(buffer.getvalue()).decode("ascii")
output = source.replace(marker, f"const pluginZipBase64 = {json.dumps(encoded)};")
output_path.write_text(output, encoding="utf-8")
(output_path.parents[1] / ".openai/hosting.json").write_bytes(hosting.read_bytes())
