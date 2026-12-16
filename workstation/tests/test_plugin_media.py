import json
import struct
import xml.etree.ElementTree as ET

import numpy as np
import pytest
import tifffile
from PIL import Image
from PIL.TiffImagePlugin import IFDRational

from dtlook.mask_runtime import selected_release
from dtlook.plugin_mcp import NativeCatalog
from dtlook.plugin_media import export_photo, import_photo, revision_files, save_edit
from dtlook.plugin_versions import DT, RequestError, Versions, render
from dtlook.runtime import sha, verified_runtime


def _synthetic_dng(path, raw=None):
    # One known, generated Bayer plane. The test makes no claims about real CR3s.
    if raw is None:
        raw = np.arange(960 * 640, dtype=np.uint16).reshape(640, 960) % 4095
    identity = (1, 1, 0, 1, 0, 1, 0, 1, 1, 1, 0, 1, 0, 1, 0, 1, 1, 1)
    tags = [
        (271, "s", 0, "Synthetic", False),  # Make, model, unique camera model
        (272, "s", 0, "RGGB fixture", False),
        (50708, "s", 0, "Synthetic RGGB", False),
        (33421, "H", 2, (2, 2), False),  # CFA repeat and RGGB pattern
        (33422, "B", 4, (0, 1, 1, 2), False),
        (50706, "B", 4, (1, 4, 0, 0), False),  # DNG version, backward version
        (50707, "B", 4, (1, 1, 0, 0), False),
        (50714, "H", 1, 0, False),  # black level, white level
        (50717, "I", 1, 4095, False),
        (50721, "2i", 9, identity, False),  # ColorMatrix1, as-shot-neutral, D65
        (50728, "2I", 3, (1, 1, 1, 1, 1, 1), False),
        (50778, "H", 1, 21, False),
    ]
    tifffile.imwrite(path, raw, photometric=32803, metadata=None, extratags=tags)


@pytest.mark.skipif(not selected_release(), reason="Stage the native mask tools first")
def test_synthetic_rggb_mask_to_full_resolution_tiff(tmp_path):
    upload = tmp_path / "Synthetic.DNG"
    plane = np.full((1600, 2400), 1500, dtype=np.uint16)
    y, x = np.ogrid[:1600, :2400]
    plane[(x - 660) ** 2 + (y - 800) ** 2 <= 350**2] = 150
    plane[370:1220, 1450:2020] = 500
    _synthetic_dng(upload, plane)
    original = sha(upload)
    state = tmp_path / "state"
    versions = Versions(state)
    key = import_photo(versions, "synthetic", "Synthetic", upload.name, upload)
    source, xmp, _ = revision_files(versions, key)
    catalog = NativeCatalog(state)
    imgid = catalog.attach(key, source, xmp, filename=upload.name)

    def export():
        result = catalog.call(
            "export_images",
            {"input": {"imgid": imgid}, "format": "tiff"},
            include_location=False,
        )
        assert not result.get("isError")
        image = tifffile.imread(result["_artifacts"][0]["path"])
        assert image.shape == (1600, 2400, 3) and image.dtype == np.uint16
        return image

    before = export()
    selection = catalog.call(
        "ai_segment",
        {"imgid": imgid, "points": [{"x": 0.275, "y": 0.5}], "name": "Disc"},
        native=True,
    )
    assert not selection.get("isError")
    mask = json.loads(selection["content"][0]["text"])
    assert 0.08 < mask["selected_fraction"] < 0.12
    applied = catalog.call(
        "apply_mask",
        {
            "imgid": imgid,
            "mask_id": mask["mask_id"],
            "operation": "exposure",
            "params": {"exposure": 1.0},
        },
        native=True,
    )
    assert not applied.get("isError")
    catalog = NativeCatalog(state)
    after = export()
    assert int(after[800, 660, 1]) > int(before[800, 660, 1]) + 3000
    for column in (1200, 1650):
        np.testing.assert_allclose(after[800, column], before[800, column], atol=50)
    assert sha(upload) == sha(source) == original


@pytest.mark.skipif(not verified_runtime(), reason="pinned darktable not present")
def test_factory_raw_history_replay_and_full_size_exports(tmp_path):
    upload = tmp_path / "uploaded-bytes"
    _synthetic_dng(upload)
    original = sha(upload)
    versions = Versions(tmp_path / "state")
    key = import_photo(versions, "factory", "Factory", "Synthetic.DNG", upload)
    assert key == import_photo(versions, key, "Factory", "Synthetic.DNG", upload)
    source, history, meta = revision_files(versions, key)
    assert (
        meta["source"] == original + ".dng" and sha(source) == sha(upload) == original
    )
    assert len(list(tmp_path.glob("*.xmp"))) == 0
    edit = ET.parse(history)
    mods = {
        e.get(DT + "operation"): e for e in edit.iter() if DT + "operation" in e.attrib
    }
    assert {"demosaic", "rawprepare", "exposure"} <= mods.keys()
    preview = history.parent / "preview.jpg"
    replay = tmp_path / "replay.jpg"
    render(source, history, replay)
    with Image.open(replay) as rendered, Image.open(preview) as first:
        assert max(first.size) == 820
        assert first.tobytes() == rendered.tobytes()
    with pytest.raises(RequestError, match="already belongs"):
        import_photo(versions, key, "Other title", "Synthetic.DNG", upload)

    # Native binary layout of the pinned build's exposure module.
    ev = mods["exposure"]
    params = bytearray.fromhex(ev.attrib[DT + "params"])
    struct.pack_into("<f", params, 8, 2.0)
    native_xmp = history.read_bytes()
    original_blob = ev.attrib[DT + "params"].encode("ascii")
    assert native_xmp.count(original_blob) == 1 and ev.get(DT + "enabled") == "1"
    edited = save_edit(
        versions,
        "plus-two",
        key,
        "Brighter",
        native_xmp.replace(original_blob, params.hex().encode("ascii")),
    )
    second, second_xmp, second_meta = revision_files(versions, edited)
    assert second == source and second_meta["request"]["source_key"] == key
    assert second_meta["xmp_sha256"] != meta["xmp_sha256"]
    assert sha(second_xmp.parent / "preview.jpg") != sha(preview)
    for encoding in ("jpeg", "tiff"):
        output = export_photo(versions, edited, encoding)
        assert output == export_photo(versions, edited, encoding)
        receipt = json.loads((output.parent / "receipt.json").read_bytes())
        assert receipt["sha256"] == sha(output) and receipt["xmp_sha256"] == sha(
            second_xmp
        )
        if encoding == "jpeg":
            with Image.open(output) as exported:
                assert exported.size == (960, 640)
        else:
            with tifffile.TiffFile(output) as tif:
                page = tif.pages[0]
                assert page.imagewidth == 960 and page.imagelength == 640
                assert page.bitspersample == 16 and page.samplesperpixel == 3
    assert sha(upload) == sha(source) == original
    output.write_bytes(b"changed")
    with pytest.raises(RequestError, match="integrity"):
        export_photo(versions, edited, "tiff")


def test_reject_invalid_uploads_and_preserve_empty_library(tmp_path):
    versions = Versions(tmp_path / "state")
    upload = tmp_path / "attachment"
    upload.write_bytes(b"invalid")
    for name in ("../other.CR3", "x.cr3", "x.txt", "x.jpg", "x.tiff"):
        with pytest.raises(RequestError):
            import_photo(versions, "new", "New", name, upload)
    assert not list(versions.versions.iterdir())
    assert not list(versions.sources.iterdir())


@pytest.mark.skipif(not verified_runtime(), reason="pinned darktable not present")
def test_final_exports_keep_camera_data_and_explicit_geotags(tmp_path):
    upload = tmp_path / "input.jpg"
    exif = Image.Exif()
    exif[271], exif[272] = "Synthetic", "Fixture"
    capture_time = "2000:01:01 00:00:00"
    exif[34665] = {34855: 200, 36867: capture_time}
    exif[34853] = {
        1: "N",
        2: tuple(IFDRational(n) for n in (1, 0, 0)),
        3: "E",
        4: tuple(IFDRational(n) for n in (2, 0, 0)),
    }
    Image.new("RGB", (120, 90)).save(upload, exif=exif)
    versions = Versions(tmp_path / "state")
    key = import_photo(versions, "synthetic", "Fixture", "Synthetic.JPG", upload)
    with Image.open(versions.versions / key / "preview.jpg") as preview:
        assert not preview.getexif()
    for fmt in ("jpeg", "tiff"):
        private_location = export_photo(versions, key, fmt)
        with_location = export_photo(versions, key, fmt, include_location=True)
        assert private_location != with_location
        for path in (private_location, with_location):
            with Image.open(path) as rendered:
                output = rendered.getexif()
                assert output[272] == "Fixture"
                assert output.get_ifd(34665)[34855] == 200
                assert output.get_ifd(34665)[36867] == capture_time
                gps = output.get_ifd(34853)
                if path == with_location:
                    assert gps[1] == "N" and gps[2] == (1, 0, 0)
                    assert gps[3] == "E" and gps[4] == (2, 0, 0)
                else:
                    assert 2 not in gps and 4 not in gps
