"""Use only disposable catalog metadata. No source files are needed."""

import sqlite3
from unittest.mock import Mock

import pytest

from dtlook.plugin_worker import ConnectionFailure, reindex_gallery, sync_gallery


def test_same_bytes_share_an_original_but_matching_names_do_not(tmp_path):
    site = Mock()
    assert sync_gallery(site, tmp_path) == []
    site.request.assert_not_called()
    state = tmp_path / "native-mcp"
    state.mkdir()
    db = sqlite3.connect(state / "companion.sqlite")
    db.execute(
        "CREATE TABLE photos(key TEXT, imgid INTEGER, raw_sha TEXT, filename TEXT)"
    )
    db.executemany(
        "INSERT INTO photos VALUES (?, ?, ?, ?)",
        [
            ("second", 8, "digest-a", "other.cr3"),
            ("first", 1, "digest-a", "test.cr3"),
            ("different", 2, "digest-b", "test.cr3"),
        ],
    )
    db.commit()
    db.close()
    site.request.return_value = {"ok": True, "count": 3}
    rows = sync_gallery(site, tmp_path)
    assert rows == [
        {"key": "first", "imgid": 1, "group": 1},
        {"key": "different", "imgid": 2, "group": 2},
        {"key": "second", "imgid": 8, "group": 1},
    ]
    assert sync_gallery(site, tmp_path, rows) == rows
    site.request.assert_called_once_with("PUT", "/worker/v2/gallery", {"photos": rows})
    site.request.return_value = {"ok": True, "count": 2}
    with pytest.raises(ConnectionFailure):
        sync_gallery(site, tmp_path)


def test_migration_uses_bounded_pages_and_stops_on_repeated_cursor():
    site = Mock()
    site.request.side_effect = [
        {"count": 6, "cursor": "page2"},
        {"count": 4, "cursor": None},
    ]
    assert reindex_gallery(site) == 10
    site.request.assert_called_with(
        "POST", "/worker/v2/gallery/reindex", {"cursor": "page2"}
    )
    site.request.side_effect = [{"count": 1, "cursor": "same"}] * 2
    with pytest.raises(ConnectionFailure):
        reindex_gallery(site)
