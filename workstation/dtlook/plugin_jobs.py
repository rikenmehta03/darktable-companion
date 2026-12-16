"""Dispatch photo jobs from the private Site to the workstation's native catalog."""

import json
import logging
import sqlite3
import subprocess
import tempfile
import xml.etree.ElementTree as ET
import zlib
from pathlib import Path
from urllib.parse import urlsplit
from uuid import UUID

from .plugin_media import MAX_EXPORT, export_photo, import_photo, revision_files
from .plugin_versions import RequestError, label, version_key
from .plugin_worker import ConnectionFailure

CHUNK_SIZE = 8 * 1024 * 1024
RESULT_LIMIT = 8 * 1024 * 1024
MIME_TYPES = {
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".tif": "image/tiff",
    ".tiff": "image/tiff",
    ".png": "image/png",
    ".webp": "image/webp",
    ".avif": "image/avif",
    ".jxl": "image/jxl",
    ".jp2": "image/jp2",
    ".j2k": "image/jp2",
    ".exr": "image/x-exr",
    ".ppm": "image/x-portable-pixmap",
    ".pfm": "application/octet-stream",
}


def _uuid(value):
    if not isinstance(value, str):
        raise RequestError("Choose a file from Companion's uploads.")
    try:
        parsed = UUID(value)
    except ValueError:
        raise RequestError("Invalid upload ID.") from None
    if str(parsed) != value:
        raise RequestError("Invalid upload ID.")
    return value


def _text(value):
    return {"type": "text", "text": json.dumps(value, ensure_ascii=False)}


def _attach(catalog, versions, key):
    try:
        return catalog.imgid_for(key)
    except RequestError:
        source, sidecar, metadata = revision_files(versions, key)
        return catalog.attach(key, source, sidecar, filename=metadata["photo"])


def _attach_registered(catalog, versions):
    for directory in sorted(versions.versions.iterdir()):
        if directory.is_dir() and not directory.is_symlink():
            _attach(catalog, versions, directory.name)


def _import(site, versions, catalog, upload_id, key, title):
    upload_id = _uuid(upload_id)
    # The Site releases the uploaded RAW after a confirmed import. Its immutable
    # initial version can still be referenced by another import_images call.
    if (versions.versions / key).exists():
        _, _, metadata = revision_files(versions, key)
        if metadata["request"] != {"operation": "import"} or (
            title is not None and title != metadata["title"]
        ):
            raise RequestError("This upload ID already belongs to another version.")
        filename, title = metadata["photo"], metadata["title"]
    else:
        with tempfile.TemporaryDirectory(dir=versions.root) as tmp:
            target = Path(tmp) / "selected"
            filename = site.download_upload(upload_id, target)
            title = title or Path(filename).stem
            import_photo(versions, key, title, filename, target)
    imgid = _attach(catalog, versions, key)
    site.publish(versions, key)
    return {"version_key": key, "imgid": imgid, "filename": filename, "title": title}


def _deliver(site, job_id, index, artifact):
    path = Path(artifact["path"])
    filename = label(artifact["name"], filename=True)
    if (
        not path.is_file()
        or path.is_symlink()
        or not 0 < path.stat().st_size <= MAX_EXPORT
    ):
        raise RequestError(
            "This export is unavailable or exceeds the 512 MiB transfer limit."
        )
    size = path.stat().st_size
    route = f"/worker/v2/exports/{job_id}/{index}"
    parts = 0
    with path.open("rb") as src:
        while chunk := src.read(CHUNK_SIZE):
            site.request("PUT", f"{route}/{parts}", chunk)
            parts += 1
    details = {
        "filename": filename,
        "mime_type": MIME_TYPES.get(path.suffix.lower(), "application/octet-stream"),
        "size": size,
        "parts": parts,
    }
    response = site.request("POST", route + "/complete", details)
    url = response.get("url")
    if not isinstance(url, str):
        raise ConnectionFailure("The Site did not confirm the private download.")
    expected_path = f"/downloads/{job_id}/{index}"
    parsed = urlsplit(url)
    if parsed.path != expected_path or parsed.query or parsed.fragment:
        raise ConnectionFailure("The Site returned an unexpected download location.")
    # Construct the shareable link on the authenticated Site's known origin.
    authority = site.host if site.port == 443 else f"{site.host}:{site.port}"
    return {
        "filename": filename,
        "size": size,
        "url": f"https://{authority}{expected_path}",
    }


def _deliver_artifacts(site, job_id, artifacts, *, native=False):
    if len(artifacts) > 16:
        raise RequestError("Choose at most 16 photos per export request.")
    downloads = []
    for index, artifact in enumerate(artifacts):
        download = _deliver(site, job_id, index, artifact)
        if native:
            download["native_path"] = artifact["native_path"]
        downloads.append(download)
    return downloads


def _native_args(site, versions, catalog, tool, args):
    if tool == "import_images" and isinstance(args.get("paths"), list):
        paths = []
        for item in args["paths"]:
            if isinstance(item, str) and item.startswith("upload:"):
                identifier = _uuid(item[7:])
                item = identifier
                _import(site, versions, catalog, identifier, item, None)
            paths.append(item)
        return {**args, "paths": paths}
    if tool == "import_style" and isinstance(args.get("path"), str):
        reference = args["path"]
        if reference.startswith("upload:"):
            identifier = _uuid(reference[7:])
            if catalog.style_staged(identifier):
                return {**args, "path": identifier}
            with tempfile.TemporaryDirectory(dir=versions.root) as tmp:
                target = Path(tmp) / "selected"
                filename = site.download_upload(identifier, target)
                if (
                    not filename.lower().endswith(".dtstyle")
                    or target.stat().st_size > 16 * 1024 * 1024
                ):
                    raise RequestError(
                        "Choose an uploaded .dtstyle file of at most 16 MiB."
                    )
                catalog.stage_style(identifier, target.read_bytes())
            return {**args, "path": identifier}
    return args


def run_tool(site, versions, catalog, job):
    tool, args, job_id = job["tool"], job["arguments"], job["id"]
    if not isinstance(tool, str) or not isinstance(args, dict):
        raise RequestError("Invalid darktable tool request.")
    native_options = {}
    if tool == "export_photo":
        include_location = args.get("include_location", False)
        if type(include_location) is not bool:
            raise RequestError("Choose whether to include the source location.")
        native_options["include_location"] = include_location
    if tool == "import_photo":
        imported = _import(
            site, versions, catalog, args["upload_id"], job_id, args.get("title")
        )
        return [
            _text(imported),
            {
                "type": "image",
                "mimeType": "image/jpeg",
                "data": versions.payload(job_id)["preview"],
            },
        ]
    if tool in ("preview_photo", "export_photo"):
        if ("version_key" in args) == ("imgid" in args):
            raise RequestError(
                "Choose either a saved version key or a current darktable image ID."
            )
        if "version_key" in args:
            key = version_key(args["version_key"])
            if tool == "preview_photo":
                data = versions.payload(key)
                return [
                    _text({"version_key": key, "title": data["title"]}),
                    {
                        "type": "image",
                        "mimeType": "image/jpeg",
                        "data": data["preview"],
                    },
                ]
            path = export_photo(
                versions, key, args.get("format", "jpeg"), **native_options
            )
            _, meta = versions.load(key)
            filename = Path(meta["photo"]).stem + path.suffix
            return [
                _text(
                    {
                        "downloads": [
                            _deliver(site, job_id, 0, {"path": path, "name": filename})
                        ]
                    }
                )
            ]
        imgid = args["imgid"]
        if tool == "preview_photo":
            tool, args = (
                "render",
                {
                    "input": {"imgid": imgid},
                    **{k: args[k] for k in ("width", "height") if k in args},
                },
            )
        else:
            tool, args = (
                "export_images",
                {"input": {"imgid": imgid}, "format": args.get("format", "jpeg")},
            )
    _attach_registered(catalog, versions)
    args = _native_args(site, versions, catalog, tool, args)
    result = catalog.call(tool, args, job_id=job_id, **native_options)
    if result.get("isError"):
        message = next(
            (
                c.get("text")
                for c in result.get("content", [])
                if c.get("type") == "text"
            ),
            None,
        )
        raise RequestError(message or "darktable declined this request.")
    content = list(result["content"])
    downloads = _deliver_artifacts(site, job_id, result.get("_artifacts", []))
    if downloads:
        content.append(_text({"downloads": downloads}))
    return content


def _native_completion(site, versions, catalog, job):
    _attach_registered(catalog, versions)
    result = catalog.call(
        job["tool"], job["arguments"], job_id=job["id"], native=True
    ).copy()
    # The catalog stores private delivery paths next to the native response.
    # Keep downloadable files separate so the entire MCP result, including
    # isError, reaches the client exactly as darktable produced it.
    downloads = _deliver_artifacts(
        site, job["id"], result.pop("_artifacts", []), native=True
    )
    completion = {"ok": True, "result": result}
    if downloads:
        completion["downloads"] = downloads
    return completion


def process_job(site, versions, job):
    from .plugin_mcp import NativeCatalog

    try:
        catalog = NativeCatalog(versions.root)
        if job.get("native") is True:
            completion = _native_completion(site, versions, catalog, job)
        else:
            completion = {"ok": True, "content": run_tool(site, versions, catalog, job)}
        if (
            len(
                json.dumps(
                    completion, ensure_ascii=False, separators=(",", ":")
                ).encode()
            )
            > RESULT_LIMIT
        ):
            raise RequestError(
                "The result exceeds the chat response limit. Request a smaller preview, fewer items or an export."
            )
    except ConnectionFailure:
        # A retry uses the same job and its native result, including exported files.
        raise
    except RequestError as error:
        message = "".join(c if c.isprintable() else " " for c in str(error)).strip()
        completion = {
            "ok": False,
            "error": message[:240] or "Darktable declined this request.",
        }
    except (
        OSError,
        RuntimeError,
        ValueError,
        TypeError,
        LookupError,
        sqlite3.Error,
        subprocess.SubprocessError,
        ET.ParseError,
        zlib.error,
    ) as error:
        # Native stderr and Python exception messages can contain private paths.
        logging.getLogger(__name__).error(
            "Darktable job failed (%s).", type(error).__name__
        )
        completion = {
            "ok": False,
            "error": "The workstation could not complete this darktable operation.",
        }
    site.request("POST", "/worker/v2/jobs/" + job["id"] + "/finish", completion)
