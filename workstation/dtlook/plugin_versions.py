"""Private, immutable darktable versions registered by the workstation owner."""

import base64
import fcntl
import hashlib
import io
import json
import math
import os
import re
import shutil
import struct
import subprocess
import tempfile
import unicodedata
import xml.etree.ElementTree as ET
import zlib
from contextlib import contextmanager
from copy import deepcopy
from pathlib import Path

from .plugin_isolation import isolated_darktable
from .runtime import BUILD, require_runtime, sha

DT = "{http://darktable.sf.net/}"
RDF = "{http://www.w3.org/1999/02/22-rdf-syntax-ns#}"
MAX_XMP = 16 * 1024 * 1024
MAX_JPEG = 1024 * 1024


class RequestError(ValueError):
    """An actionable editing error safe to return to the private Site."""


def version_key(value):
    if not isinstance(value, str) or not re.fullmatch("[a-z0-9][a-z0-9-]{0,95}", value):
        raise RequestError("Invalid version key.")
    return value


def label(value, *, filename=False):
    if not isinstance(value, str):
        raise RequestError("Expected a display name.")
    clean = unicodedata.normalize("NFC", value.strip())
    max_bytes = 160 if filename else 100
    if (
        not clean
        or len(clean.encode("utf-8")) > max_bytes
        or any(ord(c) < 32 or ord(c) == 127 for c in clean)
    ):
        raise RequestError(
            "The display name is empty, too long or contains control characters."
        )
    if filename and ("/" in clean or chr(92) in clean):
        raise RequestError("Use a display filename without a path.")
    return clean


def edit_amount(value):
    if (
        type(value) not in (int, float)
        or not math.isfinite(value)
        or not 0 < value <= 2
    ):
        raise RequestError(
            "Choose a foreground lift greater than zero and at most two stops."
        )
    return float(value)


def lighter_foreground(xmp, stops):
    """Append one native history entry to the active branch of the saved sidecar."""
    stops = edit_amount(stops)
    if BUILD != "022da78a5ed243612b86b479eef170100408d9a1":
        raise RequestError(
            "This editing operation needs validation for the installed build."
        )
    if len(xmp) > MAX_XMP or b"<!DOCTYPE" in xmp or b"<!ENTITY" in xmp:
        raise RequestError("Unsupported native sidecar.")
    for _, (prefix, uri) in ET.iterparse(io.BytesIO(xmp), events=("start-ns",)):
        if not re.fullmatch(r"ns\d+", prefix):
            ET.register_namespace(prefix, uri)
    root = ET.fromstring(xmp)
    history = None
    for desc in root.iter(RDF + "Description"):
        history = desc.find(DT + "history/" + RDF + "Seq")
        if history is not None:
            break
    if history is None:
        raise RequestError("This sidecar has no native history.")
    end = int(desc.attrib[DT + "history_end"])
    entries = list(history)
    if not 0 <= end <= len(entries):
        raise RequestError("Invalid history position.")
    latest = {}
    for index, item in enumerate(entries[:end]):
        if int(item.attrib[DT + "num"]) != index:
            raise RequestError("Unsupported history numbering.")
        if item.get(DT + "operation") == "graduatednd":
            latest[item.get(DT + "multi_priority", "0")] = item
    matches = [
        item
        for item in latest.values()
        if item.get(DT + "multi_name", "").casefold() == "deep water"
        and item.get(DT + "enabled") == "1"
        and item.get(DT + "modversion") == "1"
    ]
    if len(matches) != 1:
        raise RequestError(
            "The version needs one enabled graduated filter named Deep water."
        )
    updated = deepcopy(matches[0])
    value = updated.attrib[DT + "params"]
    if value.startswith("gz"):
        decoder = zlib.decompressobj()
        blob = decoder.decompress(base64.b64decode(value[4:], validate=True), 25)
        if not decoder.eof or decoder.unused_data:
            raise RequestError("Unsupported graduated-filter settings.")
    else:
        blob = bytes.fromhex(value)
    if len(blob) != 24:
        raise RequestError("Unsupported graduated-filter settings.")
    density, _, rotation, _, _, _ = struct.unpack("<6f", blob)
    if not math.isclose(abs(rotation), 180, abs_tol=0.1):
        raise RequestError(
            "The selected graduated filter does not face the foreground."
        )
    if not math.isfinite(density) or density < stops:
        raise RequestError(
            "The requested lift exceeds the foreground filter's current density."
        )
    updated.set(DT + "params", (struct.pack("<f", density - stops) + blob[4:]).hex())
    updated.set(DT + "num", str(end))
    for item in entries[end:]:
        history.remove(item)
    history.append(updated)
    desc.set(DT + "history_end", str(end + 1))
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


def strip_photo_metadata(jpeg):
    """Keep native JPEG scan bytes, sRGB profile and color transform; drop metadata."""
    if not jpeg.startswith(b"\xff\xd8"):
        raise ValueError("Invalid native preview.")
    clean = bytearray(jpeg[:2])
    offset = 2
    while offset + 4 < len(jpeg):
        if jpeg[offset] != 0xFF:
            raise ValueError("Invalid JPEG marker.")
        marker = jpeg[offset + 1]
        if marker == 0xDA:
            if not jpeg.endswith(b"\xff\xd9"):
                raise ValueError("Incomplete JPEG preview.")
            return bytes(clean) + jpeg[offset:]
        length = int.from_bytes(jpeg[offset + 2 : offset + 4], "big")
        end = offset + 2 + length
        if length < 2 or end > len(jpeg):
            raise ValueError("Invalid JPEG segment.")
        payload = jpeg[offset + 4 : end]
        application_data = 0xE0 <= marker <= 0xEF or marker == 0xFE
        profile = marker == 0xE2 and payload.startswith(b"ICC_PROFILE\0")
        adobe = marker == 0xEE and len(payload) == 12 and payload.startswith(b"Adobe")
        if not application_data or profile or adobe:
            clean.extend(jpeg[offset:end])
        offset = end
    raise ValueError("Missing JPEG scan.")


def develop(
    source,
    xmp,
    output,
    work,
    *,
    edge=0,
    factory_sidecar=False,
    include_location=False,
    source_suffix=None,
    mask_data=None,
):
    """Develop a single authorized input, offline in a private filesystem."""
    require_runtime()
    with tempfile.TemporaryDirectory(dir=work) as temporary:
        scratch = Path(temporary)
        delivery = scratch / "delivery"
        delivery.mkdir()
        suffix = (source.suffix if source_suffix is None else source_suffix).lower()
        if not re.fullmatch(r"\.[a-z0-9]{1,8}", suffix):
            raise RequestError("Use a supported photographic source extension.")
        source_name = "input" + suffix
        name = "image" + output.suffix.lower()
        cmd = isolated_darktable(scratch, delivery)
        cmd += ["--ro-bind", str(source), "/work/" + source_name]
        photo_args = ["/work/" + source_name]
        if xmp is not None:
            cmd += ["--ro-bind", str(xmp), "/work/edit.xmp"]
            photo_args += ["/work/edit.xmp"]
        if mask_data is not None:
            if mask_data.is_symlink() or not mask_data.is_file():
                raise RequestError("Missing native mask sidecar.")
            cmd += ["--ro-bind", str(mask_data), "/work/" + source_name + ".dtdata"]
        cmd += [
            "/usr/bin/prlimit",
            "--as=8589934592",
            "--fsize=536870912",
            "--cpu=600",
            "--",
            "/opt/darktable/bin/darktable-cli",
            *photo_args,
            "/output/" + name,
        ]
        if edge:
            cmd += [
                "--width",
                str(edge),
                "--height",
                str(edge),
                "--upscale",
                "false",
                "--icc-type",
                "SRGB",
            ]
        cmd += [
            "--core",
            "--library",
            ":memory:",
            "--disable-opencl",
            "-t",
            "2",
            "--configdir",
            "/work/config",
            "--cachedir",
            "/tmp/cache",
            "--conf",
            "write_sidecar_files=" + ("on import" if factory_sidecar else "never"),
        ]
        if not edge:
            # Native dt_metadata_id bits: DT_META_EXIF=1, DT_META_GEOTAG=4.
            flags = 5 if include_location else 1
            cmd += ["--conf", f"plugins/lighttable/export/metadata_flags={flags}"]
        if output.suffix.lower() in (".tif", ".tiff"):
            cmd += ["--conf", "plugins/imageio/format/tiff/bpp=16"]
        subprocess.run(
            cmd,
            env={
                "HOME": "/work",
                "PATH": "/usr/bin:/bin",
                "LANG": "C.UTF-8",
                "OMP_NUM_THREADS": "2",
                "OPENBLAS_NUM_THREADS": "2",
            },
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=True,
            timeout=180 if edge else 600,
        )
        if factory_sidecar:
            sidecar = scratch / (source_name + ".xmp")
            if (
                sidecar.is_symlink()
                or not sidecar.is_file()
                or sidecar.stat().st_size > MAX_XMP
            ):
                raise RequestError("Darktable did not create a usable factory history.")
            os.link(sidecar, str(source) + ".xmp")
        native_file = delivery / name
        if (
            delivery.is_symlink()
            or native_file.is_symlink()
            or not native_file.is_file()
            or native_file.stat().st_size < 1
        ):
            raise RequestError("Darktable did not produce an image.")
        os.link(native_file, output)


def preview_bytes(output):
    if not output.is_file() or output.stat().st_size > 4 * MAX_JPEG:
        raise RequestError("The native preview is missing or exceeds the upload limit.")
    image = strip_photo_metadata(output.read_bytes())
    if len(image) > MAX_JPEG:
        raise RequestError("The generated preview exceeds the upload limit.")
    return image


def render(source, xmp, destination):
    with tempfile.TemporaryDirectory(dir=destination.parent) as temporary:
        work = Path(temporary)
        output = work / "render.jpg"
        develop(source, xmp, output, work, edge=820)
        destination.write_bytes(preview_bytes(output))


class Versions:
    def __init__(self, state):
        self.root = Path(state).expanduser().absolute()
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        stat = self.root.lstat()
        if self.root.is_symlink() or stat.st_uid != os.getuid() or stat.st_mode & 0o077:
            raise ValueError(
                "Use a private workstation state directory owned by this user (0700)."
            )
        self.sources = self.root / "sources"
        self.versions = self.root / "versions"
        for directory in (self.sources, self.versions):
            directory.mkdir(mode=0o700, exist_ok=True)

    @contextmanager
    def locked(self):
        with (self.root / "render.lock").open("a") as lock:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
            yield

    def load(self, key):
        directory = self.versions / version_key(key)
        if not directory.is_dir():
            raise RequestError("This version is not registered on the workstation.")
        return directory, json.loads((directory / "version.json").read_bytes())

    def _save(self, key, title, photo, source, xmp, request, *, native_preview=None):
        dest = self.versions / version_key(key)
        manifest = {
            "build": BUILD,
            "key": key,
            "title": label(title),
            "photo": label(photo, filename=True),
            "source": source.name,
            "xmp_sha256": hashlib.sha256(xmp).hexdigest(),
            "request": request,
        }
        if dest.exists():
            _, existing = self.load(key)
            if not all(existing.get(k) == v for k, v in manifest.items()):
                raise RequestError(
                    "This version key already belongs to a different edit."
                )
            return
        if sha(source) != source.stem:
            raise RuntimeError("Registered source failed its integrity check.")
        with tempfile.TemporaryDirectory(dir=self.root) as temporary:
            staged = Path(temporary) / "version"
            staged.mkdir(mode=0o700)
            sidecar = staged / "edit.xmp"
            sidecar.write_bytes(xmp)
            preview = staged / "preview.jpg"
            if native_preview is None:
                render(source, sidecar, preview)
            else:
                preview.write_bytes(preview_bytes(native_preview))
            manifest["preview_sha256"] = sha(preview)
            (staged / "version.json").write_text(json.dumps(manifest), encoding="utf-8")
            staged.rename(dest)

    def register(self, key, title, photo, raw, sidecar):
        version_key(key)
        label(title)
        label(photo, filename=True)
        raw, sidecar = Path(raw), Path(sidecar)
        extension = raw.suffix.lower()
        if not re.fullmatch(r"\.[a-z0-9]{1,8}", extension):
            raise ValueError("Choose a photographic file with its original extension.")
        with sidecar.open("rb") as src:
            xmp = src.read(MAX_XMP + 1)
        if not xmp or len(xmp) > MAX_XMP or b"<!DOCTYPE" in xmp or b"<!ENTITY" in xmp:
            raise ValueError("Invalid or oversized sidecar.")
        # An arbitrary XML file may be silently ignored by darktable.
        if not any(
            DT + "history_end" in el.attrib
            for el in ET.fromstring(xmp).iter(RDF + "Description")
        ):
            raise ValueError("Choose a saved darktable history sidecar.")
        with self.locked(), tempfile.TemporaryDirectory(dir=self.root) as tmp:
            staged = Path(tmp) / "input"
            shutil.copyfile(raw, staged)
            source = self.sources / (sha(staged) + extension)
            if not source.exists():
                staged.rename(source)
            self._save(key, title, photo, source, xmp, {"operation": "register"})

    def lighten(self, key, parent_key, stops, title):
        version_key(key)
        version_key(parent_key)
        stops = edit_amount(stops)
        with self.locked():
            parent, meta = self.load(parent_key)
            xmp = (parent / "edit.xmp").read_bytes()
            if (
                meta["build"] != BUILD
                or hashlib.sha256(xmp).hexdigest() != meta["xmp_sha256"]
            ):
                raise RuntimeError("Registered history failed its integrity check.")
            source = self.sources / meta["source"]
            self._save(
                key,
                title,
                meta["photo"],
                source,
                lighter_foreground(xmp, stops),
                {
                    "operation": "lighten_foreground",
                    "source_key": parent_key,
                    "stops": stops,
                },
            )

    def payload(self, key):
        directory, meta = self.load(key)
        jpeg = (directory / "preview.jpg").read_bytes()
        if hashlib.sha256(jpeg).hexdigest() != meta["preview_sha256"]:
            raise RuntimeError("Registered preview failed its integrity check.")
        return {
            "title": meta["title"],
            "photo": meta["photo"],
            "preview": base64.b64encode(jpeg).decode("ascii"),
        }
