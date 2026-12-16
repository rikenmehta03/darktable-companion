"""Run the personal darktable plugin's outbound workstation worker."""

import argparse
import http.client
import json
import logging
import os
import re
import sqlite3
import ssl
import struct
import subprocess
import sys
import tempfile
import time
import xml.etree.ElementTree as ET
import zlib
from contextlib import closing, contextmanager
from pathlib import Path
from urllib.parse import unquote, urlsplit
from uuid import UUID

from .native import render_preview
from .plugin_versions import RequestError, Versions, version_key
from .runtime import require_runtime


class ConnectionFailure(RuntimeError):
    pass


class QueueUnavailable(ConnectionFailure):
    pass


class Site:
    """Communicate with this exact HTTPS origin. Never follow redirects."""

    def __init__(self, origin):
        url = urlsplit(origin)
        if (
            url.scheme != "https"
            or url.username is not None
            or url.password is not None
            or not url.hostname
            or not re.fullmatch(r"[a-zA-Z0-9.-]+", url.hostname)
            or url.path not in ("", "/")
            or url.query
            or url.fragment
        ):
            raise ValueError("The workstation requires an exact HTTPS Site origin.")
        self.host = url.hostname
        self.port = url.port or 443
        from .plugin_secrets import credentials

        site_token, worker_key = credentials(origin.rstrip("/"))
        if not site_token or not worker_key:
            raise ConnectionFailure("Workstation credentials are unavailable.")
        self.headers = {
            "OAI-Sites-Authorization": "Bearer " + site_token,
            "Authorization": "Bearer " + worker_key,
            "Accept": "application/json",
        }

    @contextmanager
    def response(self, method, path, body=None, content_type=None):
        headers = self.headers.copy()
        if content_type is not None:
            headers["Content-Type"] = content_type
        connection = http.client.HTTPSConnection(
            self.host, self.port, timeout=45, context=ssl.create_default_context()
        )
        try:
            connection.request(method, path, body=body, headers=headers)
            reply = connection.getresponse()
            if not 200 <= reply.status < 300:
                if path == "/worker/v2/next" and reply.status == 404:
                    raise QueueUnavailable("The Site is using the earlier queue.")
                if path.startswith("/worker/v2/uploads/") and reply.status == 404:
                    raise RequestError(
                        "The selected upload is unavailable. Upload the file again."
                    )
                if path.startswith("/worker/v2/exports/") and reply.status in (
                    400,
                    409,
                    413,
                    415,
                ):
                    raise RequestError(
                        f"The Site declined the export (HTTP {reply.status})."
                    )
                raise ConnectionFailure(f"Site request failed (HTTP {reply.status}).")
            yield reply
        except (OSError, http.client.HTTPException) as exc:
            raise ConnectionFailure(
                "Could not complete the private Site request."
            ) from exc
        finally:
            connection.close()

    def request(self, method, path, data=None):
        payload = None
        content_type = None
        if isinstance(data, bytes):
            payload, content_type = data, "application/octet-stream"
        elif data is not None:
            payload = json.dumps(
                data, ensure_ascii=False, separators=(",", ":")
            ).encode()
            content_type = "application/json"
        limit = 8 * 1024 * 1024 if path.startswith("/worker/v2/") else 64 * 1024
        with self.response(method, path, payload, content_type) as reply:
            if reply.status == 204:
                return {}
            if (
                reply.getheader("Content-Type", "").split(";")[0].strip().lower()
                != "application/json"
            ):
                raise ConnectionFailure(
                    "The Site requires sign-in or returned an unexpected response."
                )
            content = reply.read(limit + 1)
        if len(content) > limit:
            raise ConnectionFailure("Site response exceeded the size limit.")
        try:
            message = json.loads(content)
        except (ValueError, UnicodeError) as exc:
            raise ConnectionFailure("The Site returned invalid JSON.") from exc
        if not isinstance(message, dict):
            raise ConnectionFailure("Site returned an invalid response.")
        return message

    def download_upload(self, upload_id, destination):
        from .plugin_versions import label

        limit = 128 * 1024 * 1024
        with self.response("GET", "/worker/v2/uploads/" + upload_id) as reply:
            length = reply.getheader("Content-Length", "")
            if not length.isdigit() or not 0 < int(length) <= limit:
                raise RequestError("The upload must be between one byte and 128 MiB.")
            filename = label(
                unquote(reply.getheader("X-Upload-Filename", ""), errors="strict"),
                filename=True,
            )
            remaining = int(length)
            with destination.open("xb") as file:
                while remaining:
                    chunk = reply.read(min(1024 * 1024, remaining))
                    if not chunk:
                        raise ConnectionFailure("The upload transfer was interrupted.")
                    file.write(chunk)
                    remaining -= len(chunk)
        return filename

    def publish(self, versions, key):
        return self.request(
            "PUT", "/worker/versions/" + version_key(key), versions.payload(key)
        )


def next_job(site):
    try:
        incoming = site.request("GET", "/worker/v2/next")
    except QueueUnavailable:
        incoming = site.request("GET", "/worker/next")
    if "job" not in incoming:
        raise ConnectionFailure("The Site returned an invalid job response.")
    job = incoming["job"]
    if job is None:
        return None
    if not isinstance(job, dict) or not isinstance(job.get("id"), str):
        raise ConnectionFailure("The Site returned an invalid editing request.")
    try:
        job_id = str(UUID(job["id"]))
    except ValueError as exc:
        raise ConnectionFailure("The Site returned an invalid job key.") from exc
    if job_id != job["id"]:
        raise ConnectionFailure("The Site returned an invalid job key.")
    return job


def check(site, render):
    next_job(site)
    if not render:
        require_runtime()
        return
    with tempfile.TemporaryDirectory(prefix="dtlook-check-") as temporary:
        work = Path(temporary)
        image = work / "synthetic.pfm"
        # Small linear RGB test image in little-endian Portable FloatMap format.
        pixel = struct.pack("<fff", 0.125, 0.25, 0.5)
        image.write_bytes(b"PF\n64 64\n-1.0\n" + pixel * (64 * 64))
        preview = work / "preview.jpg"
        render_preview(image, preview, edge=64)
        jpeg = preview.read_bytes()
        if not jpeg.startswith(b"\xff\xd8") or not jpeg.endswith(b"\xff\xd9"):
            raise RuntimeError("The darktable render check did not produce a JPEG.")


def sync_tools(site):
    from .plugin_mcp import NativeCatalog

    tools = NativeCatalog.tools()
    reply = site.request("PUT", "/worker/v2/tools", {"tools": tools})
    if reply and reply.get("ok") is not True:
        raise ConnectionFailure("The Site did not confirm the native tool list.")
    return len(tools)


def gallery_rows(state):
    """Group already registered edits locally. Never publish the source hashes."""
    db_path = Path(state).resolve() / "native-mcp" / "companion.sqlite"
    if not db_path.is_file():
        return []
    with closing(sqlite3.connect(db_path.as_uri() + "?mode=ro", uri=True)) as db:
        return [
            {"key": key, "imgid": imgid, "group": group}
            for key, imgid, group in db.execute(
                "SELECT key, imgid, min(imgid) OVER (PARTITION BY raw_sha) "
                "FROM photos ORDER BY imgid"
            )
        ]


def sync_gallery(site, state, previous=None):
    photos = gallery_rows(state)
    if photos and photos != previous:
        reply = site.request("PUT", "/worker/v2/gallery", {"photos": photos})
        if reply.get("ok") is not True or reply.get("count") != len(photos):
            raise ConnectionFailure("The Site did not confirm the gallery index.")
    return photos


def reindex_gallery(site):
    """Index earlier receipts on the Site without downloading or re-rendering."""
    cursor = None
    count = 0
    while True:
        page = site.request("POST", "/worker/v2/gallery/reindex", {"cursor": cursor})
        count += page["count"]
        if not page.get("cursor"):
            return count
        if page["cursor"] == cursor:
            raise ConnectionFailure("The gallery index stopped advancing.")
        cursor = page["cursor"]


def once(site, versions):
    job = next_job(site)
    if job is None:
        return False
    job_id = job["id"]
    if "tool" in job:
        from .plugin_jobs import process_job

        process_job(site, versions, job)
        return True
    try:
        versions.lighten(
            job_id, job.get("source_key"), job.get("stops"), job.get("new_title")
        )
    except RequestError as exc:
        completion = {"ok": False, "error": str(exc)}
    except (
        RuntimeError,
        OSError,
        subprocess.SubprocessError,
        ValueError,
        KeyError,
        ET.ParseError,
        zlib.error,
    ):
        completion = {
            "ok": False,
            "error": "The workstation could not render this saved history.",
        }
    else:
        # A transport error here leaves the request pending. The local revision is
        # immutable and keyed by the job, so another poll can finish the upload.
        site.publish(versions, job_id)
        completion = {"ok": True, "version_key": job_id}
    site.request("POST", "/worker/jobs/" + job_id + "/finish", completion)
    return True


def arguments():
    parser = argparse.ArgumentParser(description=__doc__)
    state_path = Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local/state"))
    parser.add_argument("--state", type=Path, default=state_path / "dtlook-plugin")
    parser.add_argument(
        "--origin", help="Exact HTTPS origin of your owner-private Site"
    )
    sub = parser.add_subparsers(dest="command", required=True)
    register = sub.add_parser(
        "register", help="Snapshot one explicitly selected file and history"
    )
    for flag in ("key", "title", "photo", "raw", "xmp"):
        register.add_argument("--" + flag, required=True)
    publish = sub.add_parser(
        "publish", help="Send one saved version's preview to the Site"
    )
    publish.add_argument("--key", required=True)
    probe = sub.add_parser(
        "check", help="Check Site access and the pinned darktable installation"
    )
    probe.add_argument(
        "--render", action="store_true", help="Render a temporary synthetic photo"
    )
    sub.add_parser("sync-tools", help="Publish the installed darktable MCP tool list")
    gallery = sub.add_parser("sync-gallery", help="Sync the private gallery catalog")
    gallery.add_argument(
        "--reindex", action="store_true", help="Index previously completed Site jobs"
    )
    sub.add_parser("once", help="Process one pending edit if present")
    serve = sub.add_parser("serve", help="Poll while the workstation is online")
    serve.add_argument(
        "--interval", type=int, choices=range(2, 301), default=10, metavar="SECONDS"
    )
    args = parser.parse_args()
    if args.command != "register" and not args.origin:
        parser.error("This command requires --origin.")
    return args


def main():
    os.umask(0o077)
    args = arguments()
    logging.basicConfig(format="%(message)s", level=logging.INFO)
    if args.command == "check":
        check(Site(args.origin), args.render)
        print("Connected to the Site. Verified the darktable installation.")
        if args.render:
            print("Rendered a synthetic preview.")
        return
    if args.command == "sync-tools":
        count = sync_tools(Site(args.origin))
        print(f"Published {count} native darktable tools.")
        return
    if args.command == "sync-gallery":
        site = Site(args.origin)
        rows = sync_gallery(site, args.state)
        print(f"Synced {len(rows)} catalog entries.")
        if args.reindex:
            print(f"Checked {reindex_gallery(site)} stored requests.")
        return
    versions = Versions(args.state)
    if args.command == "register":
        versions.register(args.key, args.title, args.photo, args.raw, args.xmp)
        print("Registered and rendered the selected version.")
        return
    site = Site(args.origin)
    if args.command == "publish":
        site.publish(versions, args.key)
        print("Published the selected version's preview.")
    elif args.command == "once":
        print("Processed a request." if once(site, versions) else "No pending edit.")
    else:
        failures = 0
        first_poll = True
        active_until = 0.0
        next_sync = 0.0
        gallery_snapshot = None
        gallery_due = 0.0
        while True:
            if next_sync is not None and time.monotonic() >= next_sync:
                try:
                    sync_tools(site)
                except (
                    RuntimeError,
                    ValueError,
                    OSError,
                    sqlite3.Error,
                    subprocess.SubprocessError,
                ):
                    # Older Sites can keep serving pending jobs during an upgrade.
                    if next_sync == 0.0:
                        logging.getLogger(__name__).warning(
                            "Could not publish the native tool list. Retrying."
                        )
                    next_sync = time.monotonic() + 60
                else:
                    next_sync = None
            if time.monotonic() >= gallery_due:
                try:
                    gallery_snapshot = sync_gallery(site, args.state, gallery_snapshot)
                except (RuntimeError, OSError, ValueError, sqlite3.Error):
                    # A gallery outage must not block the editing queue.
                    gallery_due = time.monotonic() + 60
                else:
                    gallery_due = time.monotonic() + 300
            try:
                processed = once(site, versions)
            except ConnectionFailure as exc:
                failures += 1
                if failures == 1:
                    logging.getLogger(__name__).warning("%s Retrying.", exc)
                time.sleep(min(120, args.interval * 2 ** min(failures - 1, 5)))
            else:
                if first_poll or failures:
                    logging.getLogger(__name__).info("Connected to the Site.")
                    first_poll = False
                failures = 0
                if processed:
                    gallery_due = 0.0
                    # Chat typically reads a preview and then sends another adjustment.
                    active_until = time.monotonic() + 60
                else:
                    interval = (
                        min(2, args.interval)
                        if time.monotonic() < active_until
                        else args.interval
                    )
                    time.sleep(interval)


if __name__ == "__main__":
    try:
        main()
    except (ValueError, RuntimeError) as error:
        sys.exit(str(error))
    except (OSError, subprocess.SubprocessError, ET.ParseError):
        sys.exit("The workstation could not read or render the selected version.")
