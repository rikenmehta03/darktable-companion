import logging
import os
import sys
from unittest.mock import Mock
from uuid import uuid4

import pytest

from dtlook import plugin_worker as worker
from dtlook.plugin_mcp import NativeCatalog
from dtlook.runtime import verified_runtime


@pytest.mark.skipif(not verified_runtime(), reason="pinned darktable not present")
def test_probe_renders_without_catalog_or_job_changes(tmp_path, monkeypatch, capsys):
    site = Mock()
    site.request.return_value = {"job": {"id": str(uuid4())}}
    state = tmp_path / "absent-catalog"
    monkeypatch.setattr(worker, "Site", lambda origin: site)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "worker",
            "--origin",
            "https://example.test",
            "--state",
            str(state),
            "check",
            "--render",
        ],
    )
    for variable in ("DISPLAY", "WAYLAND_DISPLAY", "DBUS_SESSION_BUS_ADDRESS"):
        monkeypatch.delenv(variable, raising=False)
    mask = os.umask(0o077)
    try:
        worker.main()
    finally:
        os.umask(mask)
    assert "Rendered a synthetic preview." in capsys.readouterr().out
    site.request.assert_called_once_with("GET", "/worker/v2/next")
    assert not state.exists()


def test_probe_rejects_invalid_queue_response():
    site = Mock()
    site.request.return_value = {"job": {"id": "bad"}}
    with pytest.raises(worker.ConnectionFailure, match="invalid job key"):
        worker.check(site, render=False)
    site.request.assert_called_once_with("GET", "/worker/v2/next")


def test_worker_logs_once_per_connection(tmp_path, monkeypatch, caplog):
    class EndPolls(Exception):
        pass

    monkeypatch.setattr(worker, "Site", lambda origin: None)
    sync_tools = Mock()
    monkeypatch.setattr(worker, "sync_tools", sync_tools)
    monkeypatch.setattr(worker, "Versions", lambda state: None)
    monkeypatch.setattr(worker.time, "sleep", lambda delay: None)
    monkeypatch.setattr(
        sys, "argv", ["worker", "--origin", "https://example.test", "serve"]
    )
    monkeypatch.setattr(
        worker,
        "once",
        Mock(
            side_effect=[
                False,
                False,
                worker.ConnectionFailure("Offline."),
                False,
                False,
                EndPolls(),
            ]
        ),
    )
    mask = os.umask(0o077)
    try:
        with caplog.at_level(logging.INFO), pytest.raises(EndPolls):
            worker.main()
    finally:
        os.umask(mask)
    assert caplog.messages.count("Connected to the Site.") == 2
    sync_tools.assert_called_once()


def test_explicit_sync_publishes_exact_descriptors_without_catalog(
    monkeypatch, tmp_path, capsys
):
    site = Mock()
    site.request.return_value = {"ok": True}
    descriptors = [
        {
            "name": "future_tool",
            "inputSchema": {"type": "object", "properties": {}},
            "annotations": {"readOnlyHint": True},
        }
    ]
    monkeypatch.setattr(NativeCatalog, "tools", Mock(return_value=descriptors))
    monkeypatch.setattr(worker, "Site", lambda origin: site)
    state = tmp_path / "absent-catalog"
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "worker",
            "--origin",
            "https://example.test",
            "--state",
            str(state),
            "sync-tools",
        ],
    )
    mask = os.umask(0o077)
    try:
        worker.main()
    finally:
        os.umask(mask)
    site.request.assert_called_once_with(
        "PUT", "/worker/v2/tools", {"tools": descriptors}
    )
    assert "Published 1 native" in capsys.readouterr().out
    assert not state.exists()


def test_serve_processes_jobs_while_tool_sync_unavailable(monkeypatch):
    class EndPolls(Exception):
        pass

    now = 1.0
    polls = []
    site = Mock()
    versions = Mock()
    job = {"id": str(uuid4()), "source_key": "synthetic", "stops": 0.2}

    def request(method, path, data=None):
        if path == "/worker/v2/tools":
            if not polls:
                raise worker.ConnectionFailure("Site request failed (HTTP 404).")
            assert now == 61.0
            return {"ok": True}
        if path == f"/worker/jobs/{job['id']}/finish":
            assert now == 1.0
            assert data == {"ok": True, "version_key": job["id"]}
            return {"ok": True}
        assert (method, path) == ("GET", "/worker/v2/next")
        polls.append(now)
        if now >= 81.0:
            raise EndPolls
        return {"job": job if len(polls) == 1 else None}

    def advance(delay):
        nonlocal now
        now += delay

    site.request.side_effect = request
    monkeypatch.setattr(worker, "Site", lambda origin: site)
    monkeypatch.setattr(worker, "Versions", lambda state: versions)
    monkeypatch.setattr(worker.time, "sleep", advance)
    monkeypatch.setattr(worker.time, "monotonic", lambda: now)
    monkeypatch.setattr(NativeCatalog, "tools", Mock(return_value=[]))
    monkeypatch.setattr(
        sys, "argv", ["worker", "--origin", "https://example.test", "serve"]
    )
    mask = os.umask(0o077)
    try:
        with pytest.raises(EndPolls):
            worker.main()
    finally:
        os.umask(mask)
    versions.lighten.assert_called_once_with(job["id"], "synthetic", 0.2, None)
    site.publish.assert_called_once_with(versions, job["id"])
    assert site.request.call_count == len(polls) + 3  # Two syncs and one finish.
