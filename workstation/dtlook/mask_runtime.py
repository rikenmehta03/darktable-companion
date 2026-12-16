"""Select one verified MCP executable over the pinned darktable installation."""

import hashlib
import json
import os
import re
from functools import cache
from pathlib import Path

from .runtime import BUILD, PREFIX, ROOT, _digest

HOME = ROOT / ".local/darktable-ai/companion"
ACTIVE = HOME / "active"
MODEL = "mask-object-sam21-small"
MODEL_DIGESTS = {
    "config.json": "9d247741bee2c4ac4e8bc1b6303d7dcb3ef37ded64f6a165595de5980832c6e7",
    "encoder.onnx": "82ee8774d6c362de06b35481ff6e6e68bb33ed5973aee8c45c606dfae7300d06",
    "decoder.onnx": "606d43f1f16e2c61dafb93d7781f7461c9604baf10aaf372ddf77e3bdddb1e8d",
}
OFFICIAL_TOOLS = PREFIX / "share/darktable/mcp_tools.json"
MODEL_DIR = HOME / "models" / MODEL
MASK_TOOLS = ROOT.parent / "extensions/darktable-mcp/tools.json"


def release_id(path: Path) -> str:
    """Pin the executable and its tool definitions together with the darktable ABI."""
    if _digest(PREFIX / "lib/libonnxruntime.so") != (
        "d132535d051344ff5c64c9c200004150559049a81ed330eb4422c1962fb6b7e4"
    ):
        raise RuntimeError("The darktable ONNX runtime differs from the pinned build.")
    if _digest(OFFICIAL_TOOLS) != (
        "3d6b2c984447677af790c4bb54c3b4fe55b2d01c743e01123538cdb24c4c5519"
    ):
        raise RuntimeError("The official MCP tool catalog has changed.")
    for name, digest in MODEL_DIGESTS.items():
        if _digest(MODEL_DIR / name) != digest:
            raise RuntimeError("The installed SAM 2.1 model failed verification.")
    hashes = [BUILD, _digest(path / "darktable-mcp"), _digest(path / "mcp_tools.json")]
    if not all(hashes):
        raise RuntimeError("Invalid mask tool installation.")
    return hashlib.sha256(json.dumps(hashes).encode()).hexdigest()


def verify_release(key: str) -> Path:
    if not re.fullmatch("[0-9a-f]{64}", key):
        raise RuntimeError("Invalid mask tool release ID.")
    release = HOME / "releases" / key
    if release.is_symlink() or release_id(release) != key:
        raise RuntimeError("The installed mask tool release failed verification.")
    return release


@cache
def selected_release() -> str:
    """Fixed for a worker's lifetime, like the tools/list response it publishes."""
    override = os.environ.get("DTLOOK_MCP_RELEASE")
    if override is not None:
        return override
    return ACTIVE.read_text().strip() if ACTIVE.exists() else ""


def mask_mounts(command: list[str], inference: bool) -> list[str]:
    """Only the native MCP receives the extension. The stock CLI is unchanged."""
    key = selected_release()
    if not key:
        return []
    release = verify_release(key)
    for source, target in (
        (release / "darktable-mcp", "/opt/darktable/bin/darktable-mcp"),
        (release / "mcp_tools.json", "/opt/darktable/share/darktable/mcp_tools.json"),
    ):
        command.extend(["--ro-bind", str(source), target])
    for name in MODEL_DIGESTS:
        command.extend(["--ro-bind", str(MODEL_DIR / name), f"/models/{MODEL}/{name}"])
    if inference:
        cpus = ",".join(str(n) for n in sorted(os.sched_getaffinity(0))[:2])
        command.extend(["/usr/bin/taskset", "-c", cpus])
    return [
        "--conf",
        "plugins/ai/enabled=true",
        "--conf",
        "plugins/ai/provider=cpu",
        "--conf",
        "plugins/ai/models_path=/models",
        "--conf",
        "plugins/ai/auto_check_updates=false",
    ]
