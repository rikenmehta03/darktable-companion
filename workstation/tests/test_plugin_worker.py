import hashlib
import io
import struct
import xml.etree.ElementTree as ET
from uuid import uuid4

import pytest
from PIL import Image, ImageStat

from dtlook.plugin_versions import DT, RDF, RequestError, Versions, lighter_foreground
from dtlook.plugin_worker import ConnectionFailure, once
from dtlook.runtime import verified_runtime


def example_sidecar():
    ET.register_namespace("darktable", DT[1:-1])
    ET.register_namespace("rdf", RDF[1:-1])
    ET.register_namespace("x", "adobe:ns:meta/")
    root = ET.Element("{adobe:ns:meta/}xmpmeta")
    rdf = ET.SubElement(root, RDF + "RDF")
    desc = ET.SubElement(
        rdf,
        RDF + "Description",
        {
            DT + "xmp_version": "5",
            DT + "history_end": "2",
            DT + "iop_order_version": "5",
            RDF + "about": "",
        },
    )
    seq = ET.SubElement(ET.SubElement(desc, DT + "history"), RDF + "Seq")
    for i, (name, rotation) in enumerate((("Foreground", 180), ("Deep water", 180))):
        params = struct.pack("<6f", 2, 24, rotation, 35, 0, 0).hex()
        fields = {
            "operation": "graduatednd",
            "enabled": "1",
            "modversion": "1",
            "params": params,
            "num": str(i),
            "multi_priority": "0",
            "multi_name": name,
            "multi_name_hand_edited": "1",
            "blendop_version": "1",
            "blendop_params": "",
        }
        ET.SubElement(seq, RDF + "li", {DT + k: v for k, v in fields.items()})
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


def test_absolute_adjustment_extends_history_and_obeys_cursor():
    source = example_sidecar()
    edited = lighter_foreground(source, 0.75)
    root = ET.fromstring(edited)
    desc = root.find(".//" + RDF + "Description")
    entries = list(desc.find(DT + "history/" + RDF + "Seq"))
    assert desc.get(DT + "history_end") == "3" and len(entries) == 3
    for i, density in enumerate((2, 2, 1.25)):
        assert (
            struct.unpack("<6f", bytes.fromhex(entries[i].get(DT + "params")))[0]
            == density
        )
    desc.set(DT + "history_end", "2")
    rewound = lighter_foreground(ET.tostring(root), 0.25)
    current = ET.fromstring(rewound).find(".//" + DT + "history/" + RDF + "Seq")[-1]
    assert struct.unpack("<6f", bytes.fromhex(current.get(DT + "params")))[0] == 1.75
    with pytest.raises(RequestError):
        lighter_foreground(source.replace(b"Deep water", b"Not this filter"), 1)
    with pytest.raises(RequestError):
        lighter_foreground(
            source.replace(b'darktable:enabled="1"', b'darktable:enabled="0"'), 1
        )
    assert source == example_sidecar()


@pytest.mark.skipif(not verified_runtime(), reason="pinned darktable not present")
def test_two_real_renders_and_idempotent_network_retry(tmp_path):
    source = tmp_path / "synthetic.jpg"
    image = Image.new("RGB", (420, 300), (128, 140, 155))
    # This comment must not occur in the shared native preview.
    image.save(source, comment=b"owner-only metadata marker")
    source_digest = hashlib.sha256(source.read_bytes()).hexdigest()
    sidecar = tmp_path / "synthetic.xmp"
    sidecar.write_bytes(example_sidecar())
    versions = Versions(tmp_path / "private-state")
    versions.register("study", "Study", "Synthetic", source, sidecar)
    parent, meta = versions.load("study")
    assert (
        meta["build"]
        and meta["xmp_sha256"] == hashlib.sha256(sidecar.read_bytes()).hexdigest()
    )
    parent_image = (parent / "preview.jpg").read_bytes()
    assert b"Exif\0" not in parent_image and b"owner-only" not in parent_image
    assert b"ICC_PROFILE\0" in parent_image
    job = {
        "id": str(uuid4()),
        "source_key": "study",
        "stops": 1.0,
        "new_title": "Lighter",
    }

    class SimulatedSite:
        uploads = 0
        done = None

        def request(self, method, path, data=None):
            if method == "GET":
                return {"job": job if not self.done else None}
            assert method == "POST" and path.endswith(job["id"] + "/finish")
            self.done = data
            return {"ok": True}

        def publish(self, library, key):
            self.uploads += 1
            if self.uploads == 1:
                raise ConnectionFailure("temporary upload failure")
            assert library.payload(key)["title"] == "Lighter"

    site = SimulatedSite()
    with pytest.raises(ConnectionFailure):
        once(site, versions)
    child, first = versions.load(job["id"])
    assert once(site, versions)
    assert site.done == {"ok": True, "version_key": job["id"]}
    assert not once(site, versions)
    assert first == versions.load(job["id"])[1]
    assert (
        first["request"]["source_key"] == "study" and first["source"] == meta["source"]
    )
    assert source_digest == hashlib.sha256(source.read_bytes()).hexdigest()
    assert (parent / "preview.jpg").read_bytes() == parent_image
    assert sidecar.read_bytes() == (parent / "edit.xmp").read_bytes()
    with (
        Image.open(io.BytesIO(parent_image)) as original,
        Image.open(child / "preview.jpg") as adjusted,
    ):
        box = (10, 230, 405, 295)
        assert (
            ImageStat.Stat(adjusted.crop(box)).mean[0]
            > ImageStat.Stat(original.crop(box)).mean[0] + 4
        )
