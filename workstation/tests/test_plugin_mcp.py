import json
import xml.etree.ElementTree as ET
from pathlib import Path
from uuid import uuid4

import pytest
from PIL import Image

from dtlook.mask_runtime import OFFICIAL_TOOLS
from dtlook.plugin_mcp import NativeCatalog
from dtlook.plugin_versions import DT, RequestError
from dtlook.runtime import verified_runtime


def unpack(result):
    assert not result.get("isError"), str(result)[:320]
    return json.loads(result["content"][0]["text"])


def new_photo(path):
    source = path / "selected.jpg"
    Image.new("RGB", (60, 40), (82, 105, 154)).save(source)
    sidecar = path / "start.xmp"
    sidecar.write_bytes(b"""<?xml version='1.0' encoding='utf-8'?>
<x:xmpmeta xmlns:x="adobe:ns:meta/" xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#" xmlns:darktable="http://darktable.sf.net/">
<rdf:RDF><rdf:Description rdf:about="" darktable:xmp_version="5" darktable:history_end="0" darktable:iop_order_version="5"/></rdf:RDF></x:xmpmeta>""")
    return source, sidecar


def test_discovery_is_cached_and_new_tools_need_no_translation(tmp_path, monkeypatch):
    descriptor = {
        "name": "future_operation",
        "description": "An operation added upstream.",
        "inputSchema": {"type": "object", "properties": {"value": {"type": "number"}}},
        "annotations": {"readOnlyHint": True},
    }
    arguments = {"value": 0.8}
    response = {
        "content": [{"type": "text", "text": "unchanged"}],
        "structuredContent": {"value": 0.8},
        "_meta": {"upstream": True},
        "isError": False,
    }
    catalog = NativeCatalog(tmp_path / "library")
    calls = []

    def rpc(self, work, rows, method, params, delivery):
        calls.append(method)
        if method == "tools/list":
            assert self.root != catalog.root
            assert not list(rows) and not list((work / "photos").iterdir())
            return {"tools": [descriptor]}
        assert params["name"] == descriptor["name"]
        assert params["arguments"] is arguments
        return response

    monkeypatch.setattr(NativeCatalog, "_rpc", rpc)
    NativeCatalog.tools.cache_clear()
    try:
        assert NativeCatalog.tools() == [descriptor]
        assert catalog.call(descriptor["name"], arguments, native=True) == response
        assert calls == ["tools/list", "tools/call"]
    finally:
        NativeCatalog.tools.cache_clear()


@pytest.mark.skipif(not verified_runtime(), reason="Pinned native darktable missing")
def test_native_catalog_commits_history_and_retries_once(tmp_path):
    catalog = NativeCatalog(tmp_path / "state")
    raw, xmp = new_photo(tmp_path)
    original = (raw.read_bytes(), xmp.read_bytes())
    key = "river"
    imgid = catalog.attach(key, raw, xmp, filename=raw.name)
    assert (
        imgid
        == catalog.attach(key, raw, xmp, filename=raw.name)
        == catalog.imgid_for(key)
    )
    assert catalog.key_for(imgid) == key
    assert (
        unpack(catalog.call("list_images", {}))[0]["path"]
        == "/work/photos/river/selected.jpg"
    )
    # Older Companion clients can still send a version key or a shortened path.
    unpack(catalog.call("import_images", {"paths": [key, "river/selected.jpg"]}))
    unpack(catalog.call("import_images", {"folder": "."}))
    for shortcut in (key, "river/selected.jpg"):
        with pytest.raises(RequestError):
            catalog.call("render", {"input": {"path": shortcut}}, native=True)
    with pytest.raises(RequestError):
        catalog.call("import_images", {"folder": "."}, native=True)
    args = {
        "input": {"path": key},
        "width": 62,
        "height": 42,
        "stack": [{"operation": "exposure", "params": {"exposure": 0.75}}],
    }
    job = str(uuid4())
    result = catalog.call("render", args, job_id=job)
    assert result["content"][0]["type"] == "image"
    reloaded = NativeCatalog(tmp_path / "state")
    before = unpack(reloaded.call("get_history", {"imgid": imgid}))
    exposure = [e for e in before if e["operation"] == "exposure"]
    assert exposure[-1]["fields"]["exposure"] == pytest.approx(0.75)
    snapshot = reloaded.snapshot(imgid)
    assert any(
        e.get(DT + "operation") == "exposure" for e in ET.fromstring(snapshot).iter()
    )
    assert reloaded.call("render", args, job_id=job) == result
    with pytest.raises(RequestError, match="different request"):
        reloaded.call("render", args, job_id=job, native=True)
    after = unpack(reloaded.call("get_history", {"imgid": imgid}))
    assert after == before
    with pytest.raises(RequestError, match="different request"):
        reloaded.call("set_rating", {"imgids": [imgid], "rating": 4}, job_id=job)
    second = reloaded.call(
        "render",
        {
            "input": {"imgid": imgid},
            "width": 62,
            "height": 42,
            "stack": [{"operation": "exposure", "params": {"exposure": 1.25}}],
        },
    )
    assert second["content"][0]["data"] != result["content"][0]["data"]
    export = reloaded.call(
        "export_images",
        {"input": {"imgid": imgid}, "out_path": "album/river.jpg", "format": "jpeg"},
        job_id=str(uuid4()),
    )
    assert len(export["_artifacts"]) == 1
    assert export["_artifacts"][0]["native_path"] == "album/river.jpg"
    out = Path(export["_artifacts"][0]["path"])
    assert out.is_file() and out.read_bytes()[:2] == b"\xff\xd8"
    assert unpack(export)["paths"] == ["album/river.jpg"]
    assert (raw.read_bytes(), xmp.read_bytes()) == original


@pytest.mark.skipif(not verified_runtime(), reason="Pinned native darktable missing")
@pytest.mark.parametrize("native", (True, False))
def test_reject_unsafe_destinations_and_unregistered_sources(tmp_path, native):
    catalog = NativeCatalog(tmp_path / "state")
    for arguments in (
        {"out_path": "../../no.jpg"},
        {"out_dir": "/etc"},
        {"out_path": "$(HOME)/no.jpg"},
        {"out_path": "/output/../work/config/unsafe.jpg"},
    ):
        with pytest.raises(RequestError, match="relative"):
            catalog.call("export_images", arguments, native=native)
    with pytest.raises(RequestError):
        catalog.call("import_images", {"paths": ["/etc/hosts"]}, native=native)
    with pytest.raises(RequestError):
        catalog.call(
            "import_images", {"folder": "/work/photos/../config"}, native=native
        )
    with pytest.raises(RequestError):
        catalog.call("render", {"input": {"path": "/etc/passwd"}}, native=native)
    with pytest.raises(RequestError):
        catalog.call("import_style", {"path": "../../../bad"}, native=native)
    with pytest.raises(RequestError):
        catalog.stage_style("style", b"<!DOCTYPE X><darktable_style/>")
    with pytest.raises(RequestError):
        catalog.call("exec", {}, native=native)


@pytest.mark.skipif(not verified_runtime(), reason="Pinned native darktable missing")
def test_all_native_tools_in_private_catalog(tmp_path):
    from dtlook.native import artifacts

    catalog = NativeCatalog(tmp_path / "library")
    raw, xmp = new_photo(tmp_path)
    imgid = catalog.attach("photo", raw, xmp)
    tested = set()

    def call(name, arguments):
        result = catalog.call(name, arguments, native=True)
        assert not result.get("isError"), str(result)[:350]
        tested.add(name)
        return result

    # Compare full tool descriptions and schemas with the installed release.
    with catalog._locked() as db, catalog._generation(db) as work:
        native = catalog._rpc(
            work, db.execute("SELECT * FROM photos"), "tools/list", {}, tmp_path
        )
        assert catalog.tools() == native["tools"]

    call("list_modules", {})
    call("module_schema", {"operation": "exposure"})
    encoded = unpack(
        call("encode_params", {"operation": "exposure", "fields": {"exposure": 1.0}})
    )
    blob = encoded if isinstance(encoded, str) else encoded["blob_hex"]
    call("decode_params", {"operation": "exposure", "blob_hex": blob})
    call("import_images", {"paths": ["/work/photos/photo/photo.jpg"]})
    roll = unpack(call("list_film_rolls", {}))[0]
    assert roll["folder"] == "/work/photos/photo"
    assert unpack(call("import_images", {"folder": roll["folder"]}))["already"] == 1
    image = unpack(call("list_images", {"folder": "photos/pho"}))[0]
    assert image["path"] == "/work/photos/photo/photo.jpg"
    assert unpack(call("import_images", {"paths": [image["path"]]}))["already"] == 1
    call("get_metadata", {"imgid": imgid})
    call("list_conf", {"prefix": "plugins/lighttable/export/metadata_flags"})
    call("get_conf", {"key": "write_sidecar_files"})
    call("set_rating", {"imgids": [imgid], "rating": 4})
    call("set_color_label", {"imgids": [imgid], "color": "red"})
    call("get_history", {"imgid": imgid})
    call(
        "render",
        {
            "input": {"imgid": imgid},
            "stack": [{"operation": "exposure", "blob_hex": blob}],
        },
    )
    call("image_stats", {"input": {"imgid": imgid}})
    call(
        "save_style",
        {"name": "Study", "description": "An exposure study.", "imgid": imgid},
    )
    call("list_styles", {"filter": "Study"})
    style = artifacts(
        {"exposure_ev": 0.25, "contrast": 0, "saturation": 0, "warmth": 0}, "Imported"
    )
    catalog.stage_style("test-style", style["Imported.dtstyle"])
    call("import_style", {"path": "/styles/test-style.dtstyle"})
    call("reset_history", {"imgid": imgid})
    call("apply_style", {"name": "Imported", "imgid": imgid})
    export = call("export_images", {"input": {"imgid": imgid}, "format": "jpeg"})
    assert unpack(export)["paths"] == ["/output/photo.jpg"]
    assert export["_artifacts"][0]["native_path"] == "/output/photo.jpg"
    # The independently tested AI tools extend this exact upstream catalog.
    upstream = json.loads(OFFICIAL_TOOLS.read_text())
    assert catalog.tools()[: len(upstream)] == upstream
    assert tested == {tool["name"] for tool in upstream}


@pytest.mark.skipif(not verified_runtime(), reason="Pinned native darktable missing")
def test_native_arguments_results_and_errors_pass_through(tmp_path, monkeypatch):
    catalog = NativeCatalog(tmp_path / "library")
    raw, xmp = new_photo(tmp_path)
    imgid = catalog.attach("bridge", raw, xmp, filename=raw.name)
    rpc = catalog._rpc
    observed = []

    def capture(work, rows, method, params, delivery):
        result = rpc(work, rows, method, params, delivery)
        observed.append((params, json.loads(json.dumps(result))))
        return result

    monkeypatch.setattr(catalog, "_rpc", capture)
    with pytest.raises(RequestError):
        catalog.call(
            "export_images",
            {"input": {"imgid": imgid}},
            native=True,
            include_location=True,
        )
    for name, args, error in [
        ("module_schema", {}, True),
        ("render", {}, True),
        ("import_images", {}, True),
        ("export_images", {}, True),
        ("list_images", {"folder": "photos/bri"}, False),
        ("render", {"input": {"path": "/work/photos/bridge/selected.jpg"}}, True),
        ("render", {"input": {"imgid": imgid}, "width": 2400}, False),
        (
            "export_images",
            {"input": {"imgid": imgid}, "out_path": "/output/album/photo.jpg"},
            False,
        ),
        ("export_images", {"input": {"imgid": imgid}, "out_dir": "album"}, False),
    ]:
        expected = json.loads(json.dumps(args))
        returned = catalog.call(name, args, native=True)
        params, raw_result = observed.pop()
        assert params["arguments"] is args
        assert params == {"name": name, "arguments": expected}
        assert args == expected
        assert returned.get("isError", False) is error
        if name == "export_images" and not error:
            artifacts = returned.pop("_artifacts")
            assert artifacts[0]["native_path"] == unpack(raw_result)["paths"][0]
            assert Path(artifacts[0]["path"]).is_file()
        assert returned == raw_result


@pytest.mark.skipif(not verified_runtime(), reason="Pinned native darktable missing")
def test_native_export_gps_and_render_limit_rollback(tmp_path, monkeypatch):
    from dtlook import plugin_mcp

    catalog = NativeCatalog(tmp_path / "library")
    raw, xmp = new_photo(tmp_path)
    tags = Image.Exif()
    tags[0x010F] = "Synthetic"
    tags[0x8825] = {1: "N", 2: (1.0, 2.0, 3.0), 3: "E", 4: (4.0, 5.0, 6.0)}
    Image.new("RGB", (40, 40), (90, 123, 88)).save(raw, exif=tags)
    imgid = catalog.attach("metadata", raw, xmp)
    for include in (True, False):
        args = {"input": {"imgid": imgid}, "format": "jpeg", "out_path": "output.jpg"}
        result = catalog.call("export_images", args, include_location=include)
        with Image.open(result["_artifacts"][0]["path"]) as img:
            exif = img.getexif()
            assert exif.get(0x010F) == "Synthetic"
            location = exif.get_ifd(0x8825)
            assert (2 in location and 4 in location) is include
    history = catalog.snapshot(imgid)
    with monkeypatch.context() as m:
        m.setattr(plugin_mcp, "MAX_RESPONSE", 30)
        with pytest.raises(RequestError, match="limit"):
            catalog.call(
                "render",
                {
                    "input": {"imgid": imgid},
                    "stack": [{"operation": "exposure", "params": {"exposure": 1.0}}],
                },
            )
    assert catalog.snapshot(imgid) == history
