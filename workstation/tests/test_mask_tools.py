"""Only generated images, never the user's Companion catalog or credentials."""

import base64
import io
import json
from pathlib import Path
from uuid import uuid4

import pytest
from PIL import Image, ImageDraw

from dtlook.mask_runtime import MASK_TOOLS, OFFICIAL_TOOLS, selected_release
from dtlook.plugin_mcp import NativeCatalog
from dtlook.runtime import sha

pytestmark = pytest.mark.skipif(
    not selected_release(), reason="Stage the native mask tools first"
)


def _fixture(tmp_path, key="scene"):
    source = tmp_path / (key + ".jpg")
    image = Image.new("RGB", (720, 480), (79, 154, 195))
    draw = ImageDraw.Draw(image)
    draw.ellipse((90, 120, 305, 335), fill=(144, 66, 32))
    draw.rectangle((420, 130, 610, 330), fill=(46, 100, 58))
    image.save(source, quality=95)
    xmp = tmp_path / (key + ".xmp")
    xmp.write_bytes(b"""<?xml version="1.0" encoding="utf-8"?>
<x:xmpmeta xmlns:x="adobe:ns:meta/" xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#" xmlns:darktable="http://darktable.sf.net/">
<rdf:RDF><rdf:Description rdf:about="" darktable:xmp_version="5" darktable:history_end="0" darktable:iop_order_version="5"/></rdf:RDF></x:xmpmeta>""")
    catalog = NativeCatalog(tmp_path / "state")
    imgid = catalog.attach(key, source, xmp, filename=source.name)
    return catalog, imgid, source


def _facts(reply):
    assert not reply.get("isError"), str(reply)[:200]
    return json.loads(reply["content"][0]["text"])


def _photo(reply):
    assert not reply.get("isError"), str(reply)[:200]
    return Image.open(
        io.BytesIO(base64.b64decode(reply["content"][-1]["data"]))
    ).convert("RGB")


def _pixel(image, x=0.27, y=0.49):
    return image.getpixel((int(x * image.width), int(y * image.height)))


def _red(image):
    return _pixel(image)[0]


def _export(catalog, imgid, *, helper=False):
    result = catalog.call(
        "export_images",
        {"input": {"imgid": imgid}, "format": "jpeg"},
        **({"include_location": False} if helper else {"native": True}),
    )
    assert _facts(result)["exported"] == 1
    with Image.open(Path(result["_artifacts"][0]["path"])) as photo:
        assert photo.size == (720, 480)
        return photo.convert("RGB")


def test_native_ai_round_trip(tmp_path):
    expected = json.loads(OFFICIAL_TOOLS.read_text()) + json.loads(
        MASK_TOOLS.read_text()
    )
    assert NativeCatalog.tools() == expected
    cat, imgid, source = _fixture(tmp_path)
    source_sha = sha(source)

    def call(tool, **kwargs):
        return cat.call(tool, {"imgid": imgid, **kwargs}, native=True)

    def current():
        return _photo(cat.call("render", {"input": {"imgid": imgid}}, native=True))

    before = current()
    assert _facts(call("list_masks"))["masks"] == []
    job_id = str(uuid4())
    request = {"imgid": imgid, "points": [{"x": 0.27, "y": 0.49}], "name": "Circle"}
    selected = cat.call("ai_segment", request, job_id=job_id, native=True)
    f = _facts(selected)
    assert 0.075 < f["selected_fraction"] < 0.14
    assert _red(_photo(selected)) > _red(before) + 30
    mid = f["mask_id"]
    cat = NativeCatalog(tmp_path / "state")
    assert cat.call("ai_segment", request, job_id=job_id, native=True) == selected
    assert _facts(call("preview_mask", mask_id=mid))[
        "selected_fraction"
    ] == pytest.approx(f["selected_fraction"], abs=0.001)
    assert current().tobytes() == before.tobytes()
    edit = {"operation": "exposure", "mask_id": mid}
    added = call("apply_mask", **edit, params={"exposure": 1.0})
    priority = _facts(added)["multi_priority"]
    assert priority > 0
    brighter = current()
    assert _photo(added).tobytes() == brighter.tobytes()
    assert _red(brighter) > _red(before) + 25
    assert _pixel(brighter, 0.75) == _pixel(before, 0.75)
    for helper in (False, True):
        export = _export(cat, imgid, helper=helper)
        assert _red(export) > _red(before) + 25, (helper, _red(export), _red(before))
        assert abs(_pixel(export, 0.75)[1] - _pixel(before, 0.75)[1]) < 5

    edit["multi_priority"] = priority
    _facts(call("apply_mask", **edit, params={"exposure": -1.0}))
    assert _red(current()) < _red(before) - 20
    _facts(
        call(
            "ai_refine_mask",
            mask_id=mid,
            points=[{"x": 0.7, "y": 0.5, "exclude": True}],
        )
    )
    _facts(call("rename_mask", mask_id=mid, name="Red ball"))
    cat = NativeCatalog(tmp_path / "state")
    [item] = _facts(call("list_masks"))["masks"]
    assert item["name"] == "Red ball" and item["point_count"] == 2 and item["readable"]
    assert len(item["modules"]) == 1
    assert item["modules"][0]["multi_priority"] == priority
    assert _red(current()) < _red(before) - 20
    assert call("delete_mask", mask_id=mid)["isError"]
    assert call("apply_mask", **edit, params={"exposure": 999})["isError"]
    assert _red(current()) < _red(before) - 20
    _facts(call("apply_mask", **edit, params={}, invert=True, opacity=80))
    inverted = current()
    assert abs(_red(inverted) - _red(before)) < 3
    assert _pixel(inverted, 0.75)[1] < _pixel(before, 0.75)[1] - 10
    _facts(call("apply_mask", **edit, params={}, enabled=False))
    assert _red(current()) == _red(before)
    assert _pixel(current(), 0.75) == _pixel(before, 0.75)
    assert sha(source) == source_sha


def test_invalid_input_and_unused_mask_deletion(tmp_path):
    cat, imgid, _ = _fixture(tmp_path)
    for points in ([], [{"x": 2, "y": 1}], [{"x": 0, "y": 0, "exclude": True}]):
        result = cat.call("ai_segment", {"imgid": imgid, "points": points}, native=True)
        assert result.get("isError")
    assert _facts(cat.call("list_masks", {"imgid": imgid}, native=True))["masks"] == []
    mask = _facts(
        cat.call(
            "ai_segment",
            {"imgid": imgid, "points": [{"x": 0.27, "y": 0.5}]},
            native=True,
        )
    )
    mid = mask["mask_id"]
    _, other, _ = _fixture(tmp_path, "other")
    assert cat.call("preview_mask", {"imgid": other, "mask_id": mid}, native=True)[
        "isError"
    ]
    assert _facts(
        cat.call("delete_mask", {"imgid": imgid, "mask_id": mid}, native=True)
    )["deleted"]
    assert _facts(cat.call("list_masks", {"imgid": imgid}, native=True))["masks"] == []


def test_cropped_selection_shared_across_native_modules(tmp_path):
    cat, imgid, _ = _fixture(tmp_path)

    def call(tool, **kwargs):
        return cat.call(tool, {"imgid": imgid, **kwargs}, native=True)

    def render(stack):
        return _photo(
            cat.call("render", {"input": {"imgid": imgid}, "stack": stack}, native=True)
        )

    cropped = render(
        [{"operation": "crop", "params": {"cx": 0.1, "cy": 0.1, "cw": 0.7, "ch": 0.9}}]
    )
    mid = _facts(call("ai_segment", name="Circle", points=[{"x": 0.29, "y": 0.47}]))[
        "mask_id"
    ]
    change = call(
        "apply_mask", mask_id=mid, operation="exposure", params={"exposure": 0.8}
    )
    assert _red(_photo(change)) > _red(cropped) + 20
    color = call(
        "apply_mask",
        mask_id=mid,
        operation="colorbalancergb",
        params={"saturation_global": -0.7},
    )
    assert _photo(color).tobytes() != _photo(change).tobytes()
    [mask] = _facts(call("list_masks"))["masks"]
    assert {m["operation"] for m in mask["modules"]} == {"colorbalancergb", "exposure"}
    assert _pixel(_photo(color), 0.9) == _pixel(cropped, 0.9)
    full = render([{"operation": "crop", "enabled": False}])
    assert _red(full) > _red(cropped)
    assert _pixel(full, 0.75)[1] == pytest.approx(100, abs=3)
    _facts(call("ai_refine_mask", mask_id=mid, points=[{"x": 0.3, "y": 0.52}]))
    [mask] = _facts(call("list_masks"))["masks"]
    assert mask["point_count"] == 2 and len(mask["modules"]) == 2
