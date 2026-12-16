"""Import, preview and export immutable versions with the workstation's darktable."""

import hashlib
import json
import os
import re
import stat
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path

from .plugin_versions import DT, MAX_XMP, RDF, RequestError, develop, label, version_key
from .runtime import BUILD, sha

MAX_SOURCE = 128 * 1024 * 1024
MAX_EXPORT = 512 * 1024 * 1024
PHOTO_TYPES = {".cr3", ".dng", ".jpg", ".jpeg", ".tif", ".tiff"}
_EXPORT_TYPES = {"jpeg": "jpg", "jpg": "jpg", "tiff": "tif", "tif": "tif"}


def _native_history(data):
    if not isinstance(data, bytes) or not 0 < len(data) <= MAX_XMP:
        raise RequestError("The darktable history is missing or oversized.")
    if b"<!DOCTYPE" in data or b"<!ENTITY" in data:
        raise RequestError("The darktable history could not be read.")
    try:
        if any(
            DT + "history_end" in el.attrib
            for el in ET.fromstring(data).iter(RDF + "Description")
        ):
            return data
    except ET.ParseError:
        pass
    raise RequestError("The darktable history could not be read.")


def revision_files(versions, key):
    """Return verified private paths and the manifest of an immutable revision."""
    directory, meta = versions.load(key)
    name = meta.get("source")
    if (
        meta.get("key") != key
        or meta.get("build") != BUILD
        or not isinstance(name, str)
        or not re.fullmatch(r"[0-9a-f]{64}\.[a-z0-9]{1,8}", name)
    ):
        raise RequestError(
            "This version has an invalid source or a different darktable build."
        )
    source = versions.sources / name
    sidecar = directory / "edit.xmp"
    if (
        directory.is_symlink()
        or source.is_symlink()
        or sidecar.is_symlink()
        or not source.is_file()
        or not sidecar.is_file()
        or sidecar.stat().st_size > MAX_XMP
        or sha(source) != source.stem
        or sha(sidecar) != meta.get("xmp_sha256")
    ):
        raise RequestError("The saved source or history failed its integrity check.")
    return source, sidecar, meta


def _accept_header(suffix, data):
    if suffix == ".cr3":
        # Canon CR3 uses an ISO Base Media ftyp box with the crx brand.
        box_size = int.from_bytes(data[:4], "big")
        brands = [
            data[8:12],
            *(data[i : i + 4] for i in range(16, min(len(data), box_size), 4)),
        ]
        valid = box_size >= 16 and data[4:8] == b"ftyp" and b"crx " in brands
    elif suffix in (".jpg", ".jpeg"):
        valid = data.startswith(b"\xff\xd8\xff")
    else:
        valid = data[:4] in (b"II*\x00", b"MM\x00*", b"II+\x00", b"MM\x00+")
    if not valid:
        raise RequestError("The uploaded bytes do not match the photo's file type.")


def _copy_upload(path, copy):
    # The transport supplies a finished private temporary file. Check the actual
    # bytes and never let darktable see a sibling sidecar from the upload folder.
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as src:
        info = os.fstat(src.fileno())
        if not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= MAX_SOURCE:
            raise RequestError("Choose a photo no larger than 128 MiB.")
        _accept_header(copy.suffix, src.read(256))
        src.seek(0)
        digest = hashlib.sha256()
        size = 0
        with copy.open("xb") as out:
            while chunk := src.read(1024 * 1024):
                size += len(chunk)
                if size > info.st_size:
                    raise RequestError(
                        "The upload changed while it was being imported."
                    )
                digest.update(chunk)
                out.write(chunk)
        if size != info.st_size:
            raise RequestError("The uploaded photo is incomplete.")
        return digest.hexdigest()


def import_photo(versions, key, title, filename, downloaded_path):
    """Record darktable's untouched factory development and return its version key."""
    key = version_key(key)
    filename = label(filename, filename=True)
    title = label(title)
    suffix = Path(filename).suffix.lower()
    if suffix not in PHOTO_TYPES:
        raise RequestError("Choose a CR3, DNG, JPEG or TIFF photo.")
    with versions.locked(), tempfile.TemporaryDirectory(dir=versions.root) as tmp:
        work = Path(tmp)
        selected = work / ("source" + suffix)
        digest = _copy_upload(downloaded_path, selected)
        source = versions.sources / (digest + suffix)
        request = {"operation": "import"}
        if (versions.versions / key).exists():
            existing_source, _, meta = revision_files(versions, key)
            if (
                existing_source == source
                and meta["photo"] == filename
                and meta["title"] == title
                and meta["request"] == request
            ):
                return key
            raise RequestError(
                "This version key already belongs to another photo or edit."
            )
        output = work / "preview.jpg"
        develop(selected, None, output, work, edge=820, factory_sidecar=True)
        sidecar = Path(str(selected) + ".xmp")
        if not sidecar.is_file() or sidecar.stat().st_size > MAX_XMP:
            raise RequestError(
                "Darktable did not create a factory history for this photo."
            )
        history = _native_history(sidecar.read_bytes())
        added_source = not source.exists()
        if added_source:
            selected.rename(source)
        try:
            versions._save(
                key, title, filename, source, history, request, native_preview=output
            )
        except BaseException:
            if added_source and not (versions.versions / key).exists():
                source.unlink(missing_ok=True)
            raise
    return key


def save_edit(versions, key, parent_key, title, xmp_bytes):
    """Save the history written by native MCP as a new, replayable revision."""
    key = version_key(key)
    title = label(title)
    history = _native_history(xmp_bytes)
    with versions.locked():
        source, _, meta = revision_files(versions, parent_key)
        versions._save(
            key,
            title,
            meta["photo"],
            source,
            history,
            {"operation": "native", "source_key": parent_key},
        )
    return key


def export_photo(versions, key, format, *, include_location=False):
    """Return a full-size native export of a selected revision, retaining its profile."""
    key = version_key(key)
    if type(include_location) is not bool:
        raise RequestError("Specify whether to include GPS coordinates.")
    ext = _EXPORT_TYPES.get(format.lower()) if isinstance(format, str) else None
    if ext is None:
        raise RequestError("Choose JPEG or 16-bit TIFF for export.")
    with versions.locked():
        source, xmp, meta = revision_files(versions, key)
        folder = versions.root / "exports" / key
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        dest = folder / (ext + ("-exif-gps" if include_location else "-exif"))
        filename = "image." + ext
        receipt = {
            "build": BUILD,
            "source": source.name,
            "xmp_sha256": meta["xmp_sha256"],
            "format": ext,
            "include_location": include_location,
        }
        if dest.exists():
            saved = json.loads((dest / "receipt.json").read_bytes())
            output = dest / filename
            if (
                not all(saved.get(field) == value for field, value in receipt.items())
                or not output.is_file()
                or output.is_symlink()
                or output.stat().st_size != saved.get("size")
                or sha(output) != saved.get("sha256")
            ):
                raise RequestError("The saved export failed its integrity check.")
            return output
        with tempfile.TemporaryDirectory(dir=folder) as tmp:
            work = Path(tmp)
            staged = work / "delivery"
            staged.mkdir(mode=0o700)
            output = staged / filename
            develop(source, xmp, output, work, include_location=include_location)
            if not output.is_file() or not 0 < output.stat().st_size <= MAX_EXPORT:
                raise RequestError(
                    "The darktable export is missing or exceeds 512 MiB."
                )
            receipt.update(size=output.stat().st_size, sha256=sha(output))
            (staged / "receipt.json").write_text(json.dumps(receipt), encoding="utf-8")
            staged.rename(dest)
        return dest / filename
