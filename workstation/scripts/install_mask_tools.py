"""Stage the native mask tools for the pinned Ubuntu darktable build, then activate explicitly."""

import argparse
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path
from urllib.request import Request, urlopen
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from dtlook.mask_runtime import (
    ACTIVE,
    HOME,
    MASK_TOOLS,
    MODEL,
    MODEL_DIGESTS,
    MODEL_DIR,
    OFFICIAL_TOOLS,
    release_id,
    verify_release,
)
from dtlook.runtime import BUILD, PREFIX, require_runtime, sha

CACHE = HOME / "cache"
SOURCE = (
    f"https://codeload.github.com/darktable-org/darktable/tar.gz/{BUILD}",
    "dda276e27d96e7cd6187c0504bd7b38feb741573a198231e22ccb8136e37683d",
)
SAM = (
    "https://api.github.com/repos/darktable-org/darktable-ai/releases/assets/452885672",
    "06a629ac1adf40daec47d2191cbdbdac609d93769584a05f65f4276bf784663f",
)
ORT_HEADERS = {
    "onnxruntime_c_api.h": "9ed0d7054a4e74249467365b25b415d36f51a44a6349e2a994a1812e4723d1e2",
    "onnxruntime_ep_c_api.h": "e94ac3490697bdb107844fa9d403952ee7136134132a057eae5c1207b57ce352",
}
# Only headers are extracted. Nothing is installed system-wide.
HEADERS = {
    "libjson-glib-dev": "261fb99fcce3898a04d35800a483d54dbe650440c3741ca89ebafdc10c10252c",
    "liblua5.4-dev": "0cfc2177281eb37d81d793e74e98707f4713be6f7448ea672b37ed0335db9307",
    "librsvg2-dev": "3c14b71926b6a4537a1de7b04444fc52d0032085bb918686a119eb34aa5cea0d",
    "liblcms2-dev": "6e244222b8618be6f7ba240a0ae2b308e3bad1418b52a7766fc21ae699d9a824",
    "opencl-c-headers": "80a2fa428a45ff9f3efbf64909655c4a89873ea279fa848f2b80b066fe917f10",
}


def artifact(name, spec, offline):
    url, digest = spec
    target = CACHE / name
    if not target.exists() and not offline:
        request = Request(url, headers={"Accept": "application/octet-stream"})
        with tempfile.TemporaryDirectory(dir=CACHE) as folder:
            staged = Path(folder) / name
            with urlopen(request, timeout=120) as reply, staged.open("xb") as output:
                while chunk := reply.read(1024**2):
                    if output.tell() + len(chunk) > 200 * 1024**2:
                        raise ValueError(f"Oversized artifact {name}")
                    output.write(chunk)
            if sha(staged) != digest:
                raise ValueError(f"Checksum mismatch for {name}")
            staged.replace(target)
    if not target.is_file() or sha(target) != digest:
        raise ValueError(f"Missing or invalid pinned file {target}")
    return target


def install_model(offline):
    if not MODEL_DIR.exists():
        MODEL_DIR.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=MODEL_DIR.parent) as folder:
            staged = Path(folder) / MODEL
            staged.mkdir()
            with ZipFile(artifact("mask.dtmodel", SAM, offline)) as archive:
                for name, digest in MODEL_DIGESTS.items():
                    with (
                        archive.open(f"{MODEL}/{name}") as source,
                        (staged / name).open("xb") as dest,
                    ):
                        shutil.copyfileobj(source, dest)
                    if sha(staged / name) != digest:
                        raise ValueError(
                            f"Model component verification failed for {name}"
                        )
            staged.rename(MODEL_DIR)


def headers(build, offline):
    for name, digest in ORT_HEADERS.items():
        url = (
            "https://raw.githubusercontent.com/microsoft/onnxruntime/"
            f"v1.24.4/include/onnxruntime/core/session/{name}"
        )
        shutil.copyfile(artifact(name, (url, digest), offline), build / name)
    for name, digest in HEADERS.items():

        def cached(package=name, expected=digest):
            return next(
                (p for p in CACHE.glob(package + "_*.deb") if sha(p) == expected), None
            )

        package = cached()
        if not package and not offline:
            subprocess.run(
                ["apt-get", "download", name], cwd=CACHE, check=True, timeout=120
            )
            package = cached()
        if not package:
            raise ValueError(
                f"Missing verified Ubuntu 22.04 development package {name}"
            )
        subprocess.run(["dpkg-deb", "-x", package, "dev"], cwd=build, check=True)


def compile_server(build, output, offline):
    with tarfile.open(artifact("source.tgz", SOURCE, offline)) as source:
        source.extractall(
            build,
            members=(
                m
                for m in source
                if m.isfile() and m.name.startswith(f"darktable-{BUILD}/src/")
            ),
            filter="data",
        )
    src = build / f"darktable-{BUILD}" / "src"
    src.rename(build / "src")
    src = build / "src"
    patch = MASK_TOOLS.with_name("darktable-mcp-masks.patch")
    subprocess.run(["patch", "--fuzz=0", "-p1", "-i", patch], cwd=build, check=True)
    headers(build, offline)

    # The exact layout is needed to map stored input-space prompt coordinates
    # through the same crop/rotation pipe darktable uses to store mask pixels.
    pixel = (src / "develop/masks/pixel_mask.c").read_text()
    layout = re.search(r"(?ms)^struct dt_masks_pixel_render_t\n\{.*?^};", pixel)
    if not layout:
        raise ValueError("Review the upstream mask geometry before updating")
    (build / "render_layout.h").write_text(layout[0] + "\n")
    config = (
        (src / "config.cmake.h")
        .read_text()
        .replace("@CMAKE_PROJECT_NAME@", "darktable")
    )
    (build / "config.h").write_text(re.sub(r"(?m)^#cmakedefine.*$", "", config))

    flags = shlex.split(
        subprocess.check_output(["pkg-config", "--cflags", "gtk+-3.0"], text=True)
    )
    lib = PREFIX / "lib"
    subprocess.run(
        [
            "gcc",
            "-std=c11",
            "-O2",
            "-DNDEBUG",
            "-D_GNU_SOURCE",
            "-DHAVE_CONFIG_H",
            "-DHAVE_AI",
            "-DORT_LAZY_LOAD=1",
            '-DORT_LIBRARY_PATH="/opt/darktable/lib/libonnxruntime.so"',
            # Keep the bounded ONNX sessions private to this executable.
            "-fvisibility=hidden",
            "-DUSE_LUA",
            "-DHAVE_OPENCL",
            "-Werror=implicit-function-declaration",
            "-fstack-protector-strong",
            "-D_FORTIFY_SOURCE=2",
            "-Wl,-z,relro,-z,now",
            "-include",
            "config.h",
            "-Isrc",
            "-I.",
            "-Isrc/external/LuaAutoC",
            "-Idev/usr/include/json-glib-1.0",
            "-Idev/usr/include/lua5.4",
            "-Idev/usr/include/librsvg-2.0",
            "-Idev/usr/include/x86_64-linux-gnu",
            "-Idev/usr/include",
            "-I" + str(MASK_TOOLS.parent),
            *flags,
            "src/ai/backend_onnx.c",
            "src/ai/backend_common.c",
            "src/common/ai/segmentation.c",
            *(str(p.relative_to(build)) for p in sorted((src / "mcp").glob("*.c"))),
            "-Wl,--disable-new-dtags,-rpath,$ORIGIN/../lib",
            f"-L{lib}",
            f"-Wl,-rpath-link,{lib}",
            "-ldarktable",
            "-lgmodule-2.0",
            "-l:libjson-glib-1.0.so.0",
            "-lsqlite3",
            "-lglib-2.0",
            "-lgobject-2.0",
            "-lcairo",
            "-lm",
            "-o",
            output / "darktable-mcp",
        ],
        cwd=build,
        check=True,
        timeout=120,
    )
    tools = json.loads(OFFICIAL_TOOLS.read_text()) + json.loads(MASK_TOOLS.read_text())
    if len({t["name"] for t in tools}) != len(tools):
        raise ValueError("An upstream tool conflicts with the local extension")
    (output / "mcp_tools.json").write_text(json.dumps(tools, separators=(",", ":")))


def stage(offline):
    require_runtime()
    CACHE.mkdir(parents=True, exist_ok=True)
    install_model(offline)
    releases = HOME / "releases"
    releases.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=HOME) as folder:
        build = Path(folder)
        output = build / "release"
        output.mkdir()
        compile_server(build, output, offline)
        key = release_id(output)
        if not (releases / key).exists():
            output.rename(releases / key)
        verify_release(key)
    return key


def activate(key):
    if key:
        require_runtime()
        verify_release(key)
        subprocess.run(
            [
                sys.executable,
                "-m",
                "pytest",
                "-q",
                "tests/test_mask_tools.py",
                "tests/test_plugin_mcp.py",
                "tests/test_plugin_media.py::test_synthetic_rggb_mask_to_full_resolution_tiff",
            ],
            cwd=ROOT,
            env={**os.environ, "DTLOOK_MCP_RELEASE": key},
            check=True,
        )
    HOME.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=HOME) as folder:
        record = Path(folder) / "active"
        record.write_text(key + "\n")
        record.replace(ACTIVE)
    print("Selected", key or "stock darktable-mcp", "for the next worker start.")


if __name__ == "__main__":
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    choice = parser.add_mutually_exclusive_group()
    choice.add_argument(
        "--activate", metavar="RELEASE", help="Test and select a staged release"
    )
    choice.add_argument(
        "--disable", action="store_true", help="Select the original MCP server"
    )
    choice.add_argument(
        "--offline", action="store_true", help="Build entirely from verified cache"
    )
    args = parser.parse_args()
    if args.activate or args.disable:
        activate(args.activate or "")
    else:
        print("Staged release", stage(args.offline))
