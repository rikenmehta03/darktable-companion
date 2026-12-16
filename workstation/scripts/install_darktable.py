"""Restore the pinned official Linux x86-64 nightly beside the project, without FUSE."""

import platform
import shutil
import subprocess
import tempfile
from pathlib import Path
from urllib.request import Request, urlopen

from dtlook.runtime import (
    BUILD,
    PREFIX,
    VERSION,
    sha,
    verified_runtime,
)

ASSET = 867958158
EXPECTED = "dff7db1304bf0d52837c1f75eabd33ab2264f797dde3be32074ebaacb106a673"


def main():
    if (platform.system(), platform.machine()) != ("Linux", "x86_64"):
        raise SystemExit(
            "The Companion workstation requires Linux x86-64."
        )
    target = PREFIX.parent
    if target.exists():
        if not verified_runtime(PREFIX):
            raise ValueError("The installed darktable build differs from the verified pin.")
        print("Official darktable nightly verified:", BUILD)
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=target.parent) as temp:
        staged = Path(temp)
        binary = staged / "nightly.AppImage"
        url = f"https://api.github.com/repos/darktable-org/darktable/releases/assets/{ASSET}"
        req = Request(url, headers={"Accept": "application/octet-stream"})
        cached = (
            target.parent / f"Darktable-{VERSION.replace('~', '.')}-x86_64.AppImage"
        )
        if cached.is_file():
            shutil.copyfile(cached, binary)
        else:
            with urlopen(req, timeout=120) as response, binary.open("xb") as dest:
                while block := response.read(1024 * 1024):
                    dest.write(block)
                    if dest.tell() > 187898360:
                        raise ValueError("Unexpected upstream size")
        if sha(binary) != EXPECTED:
            raise ValueError("Pinned upstream asset is unavailable or differs")
        binary.chmod(0o700)
        subprocess.run(
            [binary, "--appimage-extract"],
            cwd=staged,
            stdout=subprocess.DEVNULL,
            timeout=120,
            check=True,
        )
        if not verified_runtime(staged / "squashfs-root/usr"):
            raise ValueError("The extracted darktable runtime failed verification.")
        (staged / "squashfs-root").rename(target)
        print("Installed pinned commit", BUILD)


if __name__ == "__main__":
    main()
