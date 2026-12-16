"""Run the pinned native MCP in a private, durable Companion photo catalog."""

import fcntl
import hashlib
import json
import os
import re
import shutil
import sqlite3
import stat
import subprocess
import tempfile
import xml.etree.ElementTree as ET
from contextlib import contextmanager
from functools import cache
from pathlib import Path, PurePosixPath
from uuid import UUID, uuid4

from .mask_runtime import mask_mounts
from .plugin_isolation import isolated_darktable
from .plugin_versions import MAX_XMP, RequestError, develop, label, version_key
from .runtime import require_runtime, sha

MAX_RESPONSE = 8 * 1024 * 1024 - 128 * 1024
PHOTO_ROOT = "/work/photos/"
OUTPUT_ROOT = "/output/"
CREDENTIAL_FREE_ENV = {
    "PATH": "/usr/bin:/bin",
    "HOME": "/tmp",
    "LANG": "C.UTF-8",
    "OMP_NUM_THREADS": "2",
    "OPENBLAS_NUM_THREADS": "2",
}


def _delivery_name(value):
    if not isinstance(value, str) or not value or len(value.encode()) > 512:
        raise RequestError("Choose a relative export name within the delivery folder.")
    path = PurePosixPath(value.removeprefix(OUTPUT_ROOT))
    if (
        path.is_absolute()
        or not path.parts
        or ".." in path.parts
        or any(ord(c) < 32 or c in "\\$" for c in value)
    ):
        raise RequestError("Choose a relative export name within the delivery folder.")
    return path.as_posix()


def _photo(db, key):
    if not isinstance(key, str):
        raise RequestError("Choose a registered photo or version key.")
    key, separator, filename = key.removeprefix(PHOTO_ROOT).partition("/")
    row = db.execute("SELECT * FROM photos WHERE key=?", (version_key(key),)).fetchone()
    if row is None or (separator and filename != row["filename"]):
        raise RequestError("Unknown photo. Import or attach the version first.")
    return row


def _image(db, imgid):
    if type(imgid) is not int:
        raise RequestError(
            "Choose an image ID returned by import_images or list_images."
        )
    row = db.execute("SELECT * FROM photos WHERE imgid=?", (imgid,)).fetchone()
    if row is None:
        raise RequestError("Unknown image ID in the Companion library.")
    return row


def _virtual(row):
    return PHOTO_ROOT + row["key"] + "/" + row["filename"]


def _text_result(result):
    return json.loads(result["content"][0]["text"])


class NativeCatalog:
    def __init__(self, state):
        state = Path(state).resolve()
        state.mkdir(parents=True, exist_ok=True, mode=0o700)
        if state.stat().st_uid != os.getuid() or state.stat().st_mode & 0o077:
            raise RequestError("Use the workstation owner's private state directory.")
        self.root = state / "native-mcp"
        self.root.mkdir(exist_ok=True, mode=0o700)
        for name in ("generations", "inputs", "styles", "deliveries"):
            (self.root / name).mkdir(exist_ok=True, mode=0o700)

    @staticmethod
    @cache
    def tools():
        """Discover the verified binary's interface without opening user data."""
        with tempfile.TemporaryDirectory() as root:
            catalog = NativeCatalog(root)
            with (
                catalog._locked() as db,
                catalog._generation(db) as work,
                tempfile.TemporaryDirectory(dir=root) as delivery,
            ):
                listing = catalog._rpc(work, (), "tools/list", {}, delivery)
        tools = listing.get("tools")
        if not isinstance(tools, list) or not tools:
            raise RuntimeError("The installed darktable MCP returned no tools.")
        return tools

    @contextmanager
    def _locked(self):
        with (self.root / "catalog.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            db = sqlite3.connect(self.root / "companion.sqlite")
            db.row_factory = sqlite3.Row
            try:
                db.executescript("""
                    CREATE TABLE IF NOT EXISTS head(singleton INTEGER PRIMARY KEY, generation TEXT NOT NULL);
                    CREATE TABLE IF NOT EXISTS photos(key TEXT PRIMARY KEY, imgid INTEGER UNIQUE,
                      filename TEXT NOT NULL, raw_sha TEXT NOT NULL, initial_xmp_sha TEXT NOT NULL);
                    CREATE TABLE IF NOT EXISTS jobs(id TEXT PRIMARY KEY, signature TEXT NOT NULL, result TEXT NOT NULL);
                """)
                yield db
            finally:
                db.close()

    @contextmanager
    def _generation(self, db):
        # Native tools may write more than one SQLite database plus XMP files.
        # Switch the whole catalog and its retry receipt in one SQLite commit.
        head = db.execute("SELECT generation FROM head WHERE singleton=1").fetchone()
        base = self.root / "generations"
        for path in base.iterdir():
            if head is None or path.name != head[0]:
                shutil.rmtree(path)
        work = base / uuid4().hex
        try:
            if head:
                shutil.copytree(base / head[0], work, symlinks=True)
            else:
                (work / "config").mkdir(parents=True)
                (work / "photos").mkdir()
            yield work
        finally:
            current = db.execute(
                "SELECT generation FROM head WHERE singleton=1"
            ).fetchone()
            if work.exists() and (current is None or current[0] != work.name):
                shutil.rmtree(work)

    def _commit(self, db, work):
        # Files from the native namespace are read later on the host. Do not
        # allow links, devices or pipes to become part of a committed catalog.
        for entry in work.rglob("*"):
            mode = entry.lstat().st_mode
            if not (stat.S_ISDIR(mode) or stat.S_ISREG(mode)):
                raise RequestError("Darktable produced an unexpected catalog entry.")
        db.execute("INSERT OR REPLACE INTO head VALUES (1,?)", (work.name,))
        db.commit()

    def _rpc(self, work, rows, method, params, delivery):
        require_runtime()
        # Keep literal relative paths and the native default in the same
        # per-request delivery mount as explicit /output destinations.
        command = isolated_darktable(work, delivery, cwd="/output")
        command.extend(["--ro-bind", str(self.root / "styles"), "/styles"])
        # Bind individual approved image files read-only. A symlink would be
        # canonicalized by darktable and would move sidecars and merge versions.
        for row in rows:
            command.extend(
                ["--ro-bind", str(self.root / "inputs" / row["raw_sha"]), _virtual(row)]
            )
        ai_flags = mask_mounts(
            command, params.get("name") in ("ai_segment", "ai_refine_mask")
        )
        command.extend(
            [
                "/usr/bin/prlimit",
                "--as=8589934592",
                "--fsize=536870912",
                "--cpu=240",
                "--",
                "/opt/darktable/bin/darktable-mcp",
                "--core",
                "--library",
                "/work/config/library.db",
                "--configdir",
                "/work/config",
                "--cachedir",
                "/tmp/cache",
                "--disable-opencl",
                "-t",
                "2",
                "--conf",
                "write_sidecar_files=on import",
                "--conf",
                "plugins/imageio/storage/disk/file_directory=/output/$(FILE_NAME)",
                *ai_flags,
            ]
        )
        messages = [
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2025-06-18",
                    "capabilities": {},
                    "clientInfo": {"name": "Darkroom Companion", "version": "1"},
                },
            },
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": method, "params": params},
        ]
        data = b"".join(
            json.dumps(m, allow_nan=False).encode() + b"\n" for m in messages
        )
        try:
            with tempfile.TemporaryFile() as out:
                result = subprocess.run(
                    command,
                    input=data,
                    check=False,
                    stdout=out,
                    stderr=subprocess.DEVNULL,
                    env=CREDENTIAL_FREE_ENV,
                    timeout=180,
                )
                if result.returncode:
                    raise RuntimeError(
                        "The isolated darktable MCP could not complete the request."
                    )
                if out.tell() > MAX_RESPONSE:
                    raise RequestError(
                        "The native result exceeds the transfer limit. Request a smaller preview or narrower query."
                    )
                out.seek(0)
                replies = [json.loads(line) for line in out if line.strip()]
        except (OSError, subprocess.TimeoutExpired, json.JSONDecodeError) as exc:
            raise RuntimeError(
                "The isolated darktable MCP did not return a complete response."
            ) from exc
        reply = next((r for r in replies if r.get("id") == 2), {})
        if not isinstance(reply.get("result"), dict):
            raise RequestError("The native MCP rejected the tool request.")
        return reply["result"]

    def attach(self, key, source, sidecar, filename=None):
        key = version_key(key)
        source = Path(source)
        suffix = source.suffix.lower()
        if not re.fullmatch(r"\.[a-z0-9]{1,8}", suffix):
            raise RequestError("Choose a supported photo file with its extension.")
        filename = label(filename or ("photo" + suffix), filename=True)
        if Path(filename).suffix.lower() != suffix:
            filename = label(filename + suffix, filename=True)
        xmp = Path(sidecar).read_bytes()
        if len(xmp) > MAX_XMP or b"<!DOCTYPE" in xmp or b"<!ENTITY" in xmp:
            raise RequestError("Invalid or oversized photo history.")
        raw_sha = sha(source)
        initial_xmp_sha = hashlib.sha256(xmp).hexdigest()
        with self._locked() as db:
            existing = db.execute("SELECT * FROM photos WHERE key=?", (key,)).fetchone()
            if existing:
                if (raw_sha, initial_xmp_sha) != (
                    existing["raw_sha"],
                    existing["initial_xmp_sha"],
                ):
                    raise RequestError(
                        "This version key already represents a different photo history."
                    )
                return existing["imgid"]
            blob = self.root / "inputs" / raw_sha
            if not blob.exists():
                with tempfile.NamedTemporaryFile(
                    dir=blob.parent, delete=False
                ) as staged:
                    try:
                        with source.open("rb") as photo:
                            shutil.copyfileobj(photo, staged)
                        staged.flush()
                        if sha(Path(staged.name)) != raw_sha:
                            raise RequestError(
                                "The selected source changed during import."
                            )
                        os.replace(staged.name, blob)
                    finally:
                        Path(staged.name).unlink(missing_ok=True)
            with (
                self._generation(db) as work,
                tempfile.TemporaryDirectory(dir=self.root) as out,
            ):
                row = {"key": key, "filename": filename, "raw_sha": raw_sha}
                picture = work / "photos" / key / filename
                picture.parent.mkdir()
                picture.touch()
                Path(str(picture) + ".xmp").write_bytes(xmp)
                rows = [*db.execute("SELECT * FROM photos"), row]
                reply = self._rpc(
                    work,
                    rows,
                    "tools/call",
                    {"name": "import_images", "arguments": {"paths": [_virtual(row)]}},
                    out,
                )
                if reply.get("isError"):
                    raise RequestError("Darktable could not import the selected photo.")
                images = _text_result(reply).get("images", [])
                if (
                    len(images) != 1
                    or images[0].get("status") != "imported"
                    or type(images[0].get("imgid")) is not int
                ):
                    raise RequestError("Darktable could not import the selected photo.")
                imgid = images[0]["imgid"]
                db.execute(
                    "INSERT INTO photos VALUES (?,?,?,?,?)",
                    (key, imgid, filename, raw_sha, initial_xmp_sha),
                )
                self._commit(db, work)
                return imgid

    def key_for(self, imgid):
        with self._locked() as db:
            return _image(db, imgid)["key"]

    def imgid_for(self, key):
        with self._locked() as db:
            return _photo(db, key)["imgid"]

    def snapshot(self, imgid):
        with self._locked() as db:
            row = _image(db, imgid)
            head = db.execute(
                "SELECT generation FROM head WHERE singleton=1"
            ).fetchone()[0]
            sidecar = (
                self.root
                / "generations"
                / head
                / "photos"
                / row["key"]
                / (row["filename"] + ".xmp")
            )
            data = sidecar.read_bytes()
            if not data or len(data) > MAX_XMP:
                raise RequestError(
                    "Darktable did not produce a usable history sidecar."
                )
            return data

    def style_staged(self, key):
        target = self.root / "styles" / (version_key(key) + ".dtstyle")
        return target.is_file() and not target.is_symlink()

    def stage_style(self, key, contents):
        key = version_key(key)
        if (
            not isinstance(contents, bytes)
            or len(contents) > MAX_XMP
            or b"<!DOCTYPE" in contents
            or b"<!ENTITY" in contents
        ):
            raise RequestError("Choose a darktable style file.")
        try:
            valid = ET.fromstring(contents).tag == "darktable_style"
        except ET.ParseError:
            valid = False
        if not valid:
            raise RequestError("Choose a darktable style file.")
        with self._locked():
            target = self.root / "styles" / (key + ".dtstyle")
            if target.exists() and target.read_bytes() != contents:
                raise RequestError("This style key already represents another file.")
            with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as f:
                try:
                    f.write(contents)
                    f.flush()
                    os.replace(f.name, target)
                finally:
                    Path(f.name).unlink(missing_ok=True)
        return key

    @staticmethod
    def _legacy_arguments(db, name, args):
        """Resolve Companion-only shortcuts for pre-passthrough clients."""
        a = args.copy()
        source = a.get("input")
        path = source.get("path") if isinstance(source, dict) else None
        if isinstance(path, str) and not path.startswith("/"):
            a["input"] = {"imgid": _photo(db, path)["imgid"]}
        if name == "import_images":
            paths = a.get("paths")
            if isinstance(paths, list) and len(paths) <= 500:
                a["paths"] = [
                    _virtual(_photo(db, path))
                    if isinstance(path, str) and not path.startswith("/")
                    else path
                    for path in paths
                ]
            folder = a.get("folder")
            if folder == ".":
                a.update(folder=PHOTO_ROOT, recursive=True)
            elif isinstance(folder, str) and not folder.startswith("/"):
                a["folder"] = PHOTO_ROOT + _photo(db, folder.rstrip("/"))["key"]
        if name == "import_style":
            path = a.get("path")
            if isinstance(path, str) and not path.startswith("/"):
                a["path"] = "/styles/" + version_key(path) + ".dtstyle"
        return a

    def _validate_arguments(self, db, name, a):
        """Check filesystem and resource boundaries without changing native arguments."""

        def check_photo(path):
            if path != _virtual(_photo(db, path)):
                raise RequestError("Choose a photo path returned by list_images.")

        source = a.get("input")
        if isinstance(source, dict) and "path" in source:
            check_photo(source["path"])
        if isinstance(a.get("imgids"), list) and len(a["imgids"]) > 500:
            raise RequestError("Choose at most 500 images.")
        if name == "import_images":
            paths = a.get("paths")
            if paths is not None:
                if not isinstance(paths, list) or len(paths) > 500:
                    raise RequestError("Choose at most 500 registered photos.")
                for path in paths:
                    check_photo(path)
            if "folder" in a:
                folder = a["folder"]
                if not isinstance(folder, str):
                    raise RequestError("Choose a folder from list_film_rolls.")
                folder = folder.rstrip("/")
                if (
                    folder != PHOTO_ROOT.rstrip("/")
                    and folder != PHOTO_ROOT + _photo(db, folder)["key"]
                ):
                    raise RequestError("Choose a folder from list_film_rolls.")
        if name == "import_style" and "path" in a:
            path = a["path"]
            if not (
                isinstance(path, str)
                and path.startswith("/styles/")
                and path.endswith(".dtstyle")
                and self.style_staged(
                    path.removeprefix("/styles/").removesuffix(".dtstyle")
                )
            ):
                raise RequestError("Upload the darktable style first.")
        if name in ("render", "image_stats", "export_images"):
            for k in ("width", "height"):
                if k in a and (type(a[k]) is not int or not 0 <= a[k] <= 16384):
                    raise RequestError(
                        "Choose dimensions between zero and 16384 pixels."
                    )
        if name == "export_images":
            if isinstance(a.get("imgids"), list) and len(a["imgids"]) > 16:
                raise RequestError("Export up to 16 images in one delivery.")
            if "out_path" in a:
                _delivery_name(a["out_path"])
            if "out_dir" in a and a["out_dir"] not in (".", "/output", "/output/"):
                _delivery_name(a["out_dir"])
            # Do not pass arbitrary strings to upstream's format plugin loader.
            if "format" in a and not re.fullmatch(r"[a-z0-9]{1,16}", str(a["format"])):
                raise RequestError("Choose a supported darktable export format.")

    def _export_photo(self, db, work, args, delivery, include_location):
        # The native MCP exporter does not honor the desktop geo-tag flag.
        # The pinned CLI does. Feed it the current native image's XMP inside
        # the same filesystem jail as desktop-equivalent immutable exports.
        if (
            set(args) - {"input", "format", "out_path", "out_dir"}
            or "input" not in args
        ):
            raise RequestError(
                "Use a single catalog image for a location-aware export."
            )
        row = _image(db, args["input"]["imgid"])
        suffix = {"jpeg": ".jpg", "jpg": ".jpg", "tif": ".tif", "tiff": ".tif"}.get(
            args.get("format", "jpeg")
        )
        if suffix is None:
            raise RequestError("Choose JPEG or 16-bit TIFF for the photo export.")
        default = (
            args.get("out_dir", OUTPUT_ROOT).rstrip("/")
            + "/"
            + Path(row["filename"]).stem
            + suffix
        )
        requested = args.get("out_path", default)
        output = delivery / _delivery_name(requested)
        if output.suffix.lower() not in (
            (".jpg", ".jpeg") if suffix == ".jpg" else (".tif", ".tiff")
        ):
            raise RequestError(
                "Choose an export filename matching the selected format."
            )
        output.parent.mkdir(parents=True, exist_ok=True)
        sidecar = work / "photos" / row["key"] / (row["filename"] + ".xmp")
        pixels = sidecar.with_suffix(".dtdata")
        develop(
            self.root / "inputs" / row["raw_sha"],
            sidecar,
            output,
            self.root,
            include_location=include_location,
            source_suffix=Path(row["filename"]).suffix,
            mask_data=pixels if pixels.is_file() else None,
        )
        return {
            "content": [
                {
                    "type": "text",
                    "text": json.dumps(
                        {"ok": True, "exported": 1, "paths": [requested], "skipped": 0}
                    ),
                }
            ],
            "isError": False,
        }

    def call(
        self, name, arguments, *, job_id=None, include_location=None, native=False
    ):
        if not isinstance(arguments, dict):
            raise RequestError("Provide a JSON object with native tool arguments.")
        if include_location is not None and (
            native or type(include_location) is not bool or name != "export_images"
        ):
            raise RequestError(
                "Use the Companion export_photo tool to choose location metadata."
            )
        if not any(tool["name"] == name for tool in self.tools()):
            raise RequestError("Unknown tool for this darktable build.")
        if job_id is not None:
            try:
                if str(UUID(job_id)) != job_id:
                    raise ValueError()
            except (ValueError, TypeError, AttributeError):
                raise RequestError("Invalid native request ID.") from None
        request = [name, arguments, include_location]
        if native:
            # A retry may only replay a receipt with the same argument semantics.
            request.append("native")
        encoded = json.dumps(
            request,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        ).encode()
        if len(encoded) > 256 * 1024:
            raise RequestError("The native tool request is too large.")
        signature = hashlib.sha256(encoded).hexdigest()
        with self._locked() as db:
            if job_id:
                receipt = db.execute(
                    "SELECT * FROM jobs WHERE id=?", (job_id,)
                ).fetchone()
                if receipt:
                    if receipt["signature"] != signature:
                        raise RequestError(
                            "This job ID already belongs to a different request."
                        )
                    return json.loads(receipt["result"])
            args = arguments if native else self._legacy_arguments(db, name, arguments)
            self._validate_arguments(db, name, args)
            with self._generation(db) as work:
                delivery = Path(tempfile.mkdtemp(dir=self.root / "deliveries"))
                committed = False
                try:
                    if include_location is not None:
                        result = self._export_photo(
                            db, work, args, delivery, include_location
                        )
                    else:
                        result = self._rpc(
                            work,
                            db.execute("SELECT * FROM photos"),
                            "tools/call",
                            {"name": name, "arguments": args},
                            delivery,
                        )
                    if result.get("isError"):
                        return result
                    if name == "export_images":
                        paths = _text_result(result).get("paths", [])
                        artifacts = []
                        for path in paths:
                            target = (delivery / _delivery_name(path)).resolve()
                            if (
                                not target.is_relative_to(delivery)
                                or not target.is_file()
                            ):
                                raise RequestError(
                                    "Darktable did not produce the expected export."
                                )
                            artifacts.append(
                                {
                                    "path": str(target),
                                    "name": target.name,
                                    "native_path": path,
                                }
                            )
                        result = {**result, "_artifacts": artifacts}
                    if (
                        len(json.dumps(result["content"], ensure_ascii=True).encode())
                        > MAX_RESPONSE
                    ):
                        raise RequestError(
                            "The result is too large. Request a smaller preview or narrower query."
                        )
                    if job_id:
                        db.execute(
                            "INSERT INTO jobs VALUES (?,?,?)",
                            (job_id, signature, json.dumps(result)),
                        )
                    self._commit(db, work)
                    committed = True
                    return result
                finally:
                    if not committed or not result.get("_artifacts"):
                        shutil.rmtree(delivery, ignore_errors=True)
