"""Identity and local installation of the single supported darktable build."""

import hashlib
import stat
import time
from functools import lru_cache
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
PREFIX = ROOT / ".local/darktable/squashfs-root/usr"
BUILD = "022da78a5ed243612b86b479eef170100408d9a1"
MCP_SHA = "1bbc3929b50df4778eb1246bcb3672d61db21737f427268ab2f9631ab533305e"
CLI_SHA = "74c9bdd8ade1483848589e28fcbac5720b4968298004ee888f455c9313ab8dd7"
VERSION = "5.7.0+2627~g022da78a5e"


def sha(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


DEFAULT_CONFIG_SHA = "e70dcfe06da3a1a035f1e50d111ccf7d0e65b96416bfa5fda368806808ea6301"
LIB_SHA = "3727e39704cf1f235fcb5961f95312fcad0a7f3e3a56bc07842aac118406ecc0"


PLUGIN_SHA = "ded89699a5bbdb87b06340972c324bf391dcecfff5b4ff75b382070ffdde06b4"
_PLUGIN_PATH = Path("lib/x86_64-linux-gnu/darktable/plugins")


@lru_cache(maxsize=256)
def _component_digest(path, device, inode, size, changed, modified):
    return sha(path)


def _digest(path):
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode):
        return None
    # Multiple same-size writes can share a timestamp in one filesystem clock tick.
    # Do not memoize recently changed files until that tick has certainly elapsed.
    if time.time_ns() - info.st_ctime_ns < 2_000_000_000:
        return sha(path)
    return _component_digest(
        path, info.st_dev, info.st_ino, info.st_size, info.st_ctime_ns, info.st_mtime_ns
    )


def verified_runtime(prefix=PREFIX):
    """Verify native entry points, factory config and the release’s complete plugin tree."""
    components = {
        "bin/darktable-cli": CLI_SHA,
        "bin/darktable-mcp": MCP_SHA,
        "lib/libdarktable.so": LIB_SHA,
        "share/darktable/darktablerc": DEFAULT_CONFIG_SHA,
    }
    root = prefix / _PLUGIN_PATH
    try:
        if not all(_digest(prefix / name) == expected for name, expected in components.items()):
            return False
        manifest = hashlib.sha256()
        for path in sorted(root.rglob("*.so")):
            digest = _digest(path)
            if digest is None:
                return False
            manifest.update(
                path.relative_to(root).as_posix().encode() + b"\0" + bytes.fromhex(digest)
            )
        return manifest.hexdigest() == PLUGIN_SHA
    except OSError:
        return False


def require_runtime():
    if not verified_runtime():
        raise RuntimeError("Install the pinned darktable build with make setup-workstation.")
