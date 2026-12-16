import hashlib
import io
import json
from unittest.mock import Mock
from uuid import uuid4

import pytest
from PIL import Image

from dtlook import plugin_jobs
from dtlook.plugin_mcp import NativeCatalog
from dtlook.plugin_versions import Versions
from dtlook.plugin_worker import ConnectionFailure, once
from dtlook.runtime import verified_runtime


class PrivateSite:
    host = "photos.example"
    port = 443

    def __init__(self):
        self.job = None
        self.result = None
        self.versions = {}
        self.parts = {}
        self.deliveries = {}
        self.upload = io.BytesIO()
        self.served_uploads = set()
        Image.new("RGB", (180, 120), (92, 112, 107)).save(self.upload, "JPEG")

    def publish(self, versions, key):
        self.versions[key] = versions.payload(key)

    def download_upload(self, upload_id, target):
        assert upload_id not in self.served_uploads
        self.served_uploads.add(upload_id)
        target.write_bytes(self.upload.getvalue())
        return "Synthetic.jpg"

    def request(self, method, path, body=None):
        if (method, path) == ("GET", "/worker/v2/next"):
            return {"job": self.job}
        if path == f"/worker/v2/jobs/{self.job['id']}/finish" and method == "POST":
            self.result = body
            return {"ok": True}
        _, _, _, kind, job_id, index, tail = path.split("/")
        assert kind == "exports" and job_id == self.job["id"]
        if method == "PUT":
            self.parts[job_id, index, int(tail)] = body
            return {"ok": True}
        assert tail == "complete" and method == "POST"
        data = b"".join(self.parts[job_id, index, i] for i in range(body["parts"]))
        assert len(data) == body["size"]
        self.deliveries[job_id] = data
        return {"url": f"/downloads/{job_id}/{index}"}

    def dispatch(self, versions, tool, args):
        self.result = None
        job_id = args["upload_id"] if tool == "import_photo" else str(uuid4())
        self.job = {"id": job_id, "tool": tool, "arguments": args}
        assert once(self, versions)
        assert self.result["ok"], self.result
        return self.result["content"]


@pytest.mark.skipif(not verified_runtime(), reason="pinned darktable not installed")
def test_import_native_edit_preview_and_download(tmp_path):
    versions = Versions(tmp_path / "state")
    site = PrivateSite()
    initial = site.dispatch(versions, "import_photo", {"upload_id": str(uuid4())})
    photo = json.loads(initial[0]["text"])
    site.dispatch(
        versions, "import_images", {"paths": ["upload:" + photo["version_key"]]}
    )
    assert len(site.served_uploads) == 1
    assert photo["filename"] == "Synthetic.jpg"
    assert site.versions[photo["version_key"]]["preview"] == initial[1]["data"]
    source = next(versions.sources.iterdir())
    original = hashlib.sha256(source.read_bytes()).digest()
    img = {"imgid": photo["imgid"]}
    before = site.dispatch(versions, "preview_photo", img)
    result = site.dispatch(
        versions,
        "render",
        {
            "input": img,
            "stack": [{"operation": "exposure", "params": {"exposure": 0.7}}],
        },
    )
    after = site.dispatch(versions, "preview_photo", img)
    image_block = lambda blocks: next(
        block["data"] for block in blocks if block["type"] == "image"
    )
    assert image_block(before) != image_block(after)
    assert image_block(result) == image_block(after)
    history = site.dispatch(versions, "get_history", img)
    assert "exposure" in history[0]["text"]
    # The published import still has its original factory preview.
    saved = site.dispatch(
        versions, "preview_photo", {"version_key": photo["version_key"]}
    )
    assert image_block(saved) == initial[1]["data"]
    export = site.dispatch(versions, "export_photo", {**img, "format": "jpeg"})
    job_id = site.job["id"]
    downloads = json.loads(export[-1]["text"])["downloads"]
    assert downloads[0]["url"] == f"https://photos.example/downloads/{job_id}/0"
    with Image.open(io.BytesIO(site.deliveries[job_id])) as frame:
        assert frame.size == (180, 120)
    assert hashlib.sha256(source.read_bytes()).digest() == original


def test_upload_delivery_retry_reuses_identical_parts(monkeypatch, tmp_path):
    site = PrivateSite()
    site.job = {"id": str(uuid4())}
    p = tmp_path / "Delivered.jpg"
    p.write_bytes(b"twelve bytes")
    monkeypatch.setattr(plugin_jobs, "CHUNK_SIZE", 5)
    request = site.request

    def interrupted(method, path, data=None):
        if path.endswith("/1"):
            raise ConnectionFailure("transfer interrupted")
        return request(method, path, data)

    monkeypatch.setattr(site, "request", interrupted)
    artifact = {"path": p, "name": "Delivered.jpg"}
    with pytest.raises(ConnectionFailure):
        plugin_jobs._deliver(site, site.job["id"], 0, artifact)
    monkeypatch.setattr(site, "request", request)
    result = plugin_jobs._deliver(site, site.job["id"], 0, artifact)
    assert result["size"] == p.stat().st_size
    assert site.deliveries[site.job["id"]] == p.read_bytes()


@pytest.mark.parametrize("is_error", [True, False])
def test_native_job_passes_arguments_and_complete_result_through(
    is_error, monkeypatch, tmp_path
):
    site = PrivateSite()
    versions = Versions(tmp_path / "state")
    args = {
        "input": {"path": "/work/photos/sample/photo.jpg"},
        "stack": [{"operation": "exposure", "params": {"exposure": -0.5}}],
        "history_end": -1,
        "future_option": {"value": None},
    }
    job_id = str(uuid4())
    site.job = {"id": job_id, "tool": "render", "arguments": args, "native": True}
    expected = {
        "content": [{"type": "text", "text": "/work/photos/sample/photo.jpg"}],
        "isError": is_error,
        "structuredContent": {"example": [1, False]},
        "_meta": {"version": 1},
    }
    native_call = Mock(return_value=expected)
    monkeypatch.setattr(NativeCatalog, "call", native_call)
    assert once(site, versions)
    native_call.assert_called_once_with("render", args, job_id=job_id, native=True)
    assert site.result == {"ok": True, "result": expected}


@pytest.mark.skipif(not verified_runtime(), reason="pinned darktable not installed")
def test_native_tool_error_is_a_successful_transport_response(tmp_path):
    site = PrivateSite()
    versions = Versions(tmp_path / "state")
    site.job = {
        "native": True,
        "id": str(uuid4()),
        "tool": "module_schema",
        "arguments": {},  # Let darktable report the missing operation itself.
    }
    assert once(site, versions)
    assert site.result["ok"], site.result
    assert site.result["result"]["isError"] is True
    assert site.result["result"]["content"][0]["type"] == "text"


@pytest.mark.skipif(not verified_runtime(), reason="pinned darktable not installed")
def test_native_export_sends_downloads_separate_from_raw_result(tmp_path):
    site = PrivateSite()
    versions = Versions(tmp_path / "state")
    initial = site.dispatch(versions, "import_photo", {"upload_id": str(uuid4())})
    imgid = json.loads(initial[0]["text"])["imgid"]
    job_id = str(uuid4())
    site.job = {
        "native": True,
        "id": job_id,
        "tool": "export_images",
        "arguments": {
            "input": {"imgid": imgid},
            "format": "jpeg",
            "out_path": "/output/native.jpg",
        },
    }
    assert once(site, versions)
    assert site.result["ok"], site.result
    result = site.result["result"]
    assert "_artifacts" not in result
    assert len(result["content"]) == 1
    paths = json.loads(result["content"][0]["text"])["paths"]
    assert paths == ["/output/native.jpg"]
    assert site.result["downloads"] == [
        {
            "native_path": paths[0],
            "filename": "native.jpg",
            "size": len(site.deliveries[job_id]),
            "url": f"https://photos.example/downloads/{job_id}/0",
        }
    ]
    first = site.result
    assert once(site, versions)
    assert site.result == first
