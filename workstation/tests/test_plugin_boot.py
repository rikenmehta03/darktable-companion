import fcntl
import json
import os
import subprocess
import sys

import pytest

from scripts import install_plugin_boot as boot

ORIGIN = "https://example.test"
DIGEST = "a0011bb22cc3"


def test_managed_cron_preserves_unrelated_bytes_and_refuses_ambiguous_markers(tmp_path):
    original = b"# legacy encoding \xe9\r\nSHELL=/bin/sh\n25 18 * * * /bin/date\n"
    block = boot.managed_block(ORIGIN, tmp_path / "photos", tmp_path / DIGEST)
    first = boot.update_schedule(original, block)
    assert first == block + original
    assert boot.update_schedule(first, block) == first
    changed = boot.managed_block(ORIGIN, tmp_path / "new state", tmp_path / DIGEST)
    assert boot.update_schedule(first, changed) == changed + original
    assert boot.update_schedule(first, changed, remove=True) == original
    prefix = b"# unrelated job added later\n"
    assert boot.update_schedule(prefix + first, changed) == prefix + changed + original
    for bad in (
        first + block,
        block.splitlines(keepends=True)[0],
        block.replace(b"@reboot ", b"@hourly "),
    ):
        with pytest.raises(ValueError):
            boot.update_schedule(bad, changed)


def test_cron_starts_worker_with_exact_arguments_and_skips_when_already_locked(
    tmp_path, monkeypatch
):
    root = tmp_path / "working dir's \\% & $(uname)"
    state = tmp_path / "state with ' and % and spaces"
    site = tmp_path / DIGEST
    site.mkdir()
    root.mkdir()
    monkeypatch.setattr(boot, "ROOT", root)
    harness = root / ".venv/bin/python"
    harness.parent.mkdir(parents=True)
    harness.write_text(
        f"#!{sys.executable}\n"
        "import fcntl, json, os, sys\n"
        "from pathlib import Path\n"
        "lock = (Path(os.environ['CREDENTIALS_DIRECTORY']) / 'worker.lock').open('a')\n"
        "try: fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)\n"
        "except BlockingIOError: pass\n"
        "else: sys.exit('worker did not inherit its exclusive lock')\n"
        "print(json.dumps([os.getcwd(), os.environ['CREDENTIALS_DIRECTORY'], *sys.argv[1:]]))\n"
    )
    harness.chmod(0o755)
    lines = boot.managed_block(ORIGIN, state, site).decode().splitlines()
    startup = lines[1].removeprefix("@reboot ")
    assert startup == lines[2].removeprefix("* * * * * ")
    assert "%" not in startup.replace(r"\%", "")
    # Ubuntu cron unescapes percent before it runs the command with /bin/sh.
    cmd = startup.replace(r"\%", "%").split(" 2>&1 | /usr/bin/logger")[0]
    result = subprocess.run(["/bin/sh", "-c", cmd], capture_output=True, check=True)
    assert json.loads(result.stdout) == [
        str(root),
        str(site),
        "-m",
        "dtlook.plugin_worker",
        "--state",
        str(state),
        "--origin",
        ORIGIN,
        "serve",
    ]
    with (site / "worker.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        skipped = subprocess.run(
            ["/bin/sh", "-c", cmd], check=False, capture_output=True
        )
        assert skipped.returncode == 1 and not skipped.stdout
    with pytest.raises(ValueError):
        boot.cron_argument("invalid\njob")


def test_preparation_writes_owner_only_bundle_and_rejects_symlinks(
    tmp_path, monkeypatch
):
    folder = tmp_path / DIGEST
    boot.private_folder(folder)
    assert folder.stat().st_mode & 0o777 == 0o700
    payload = b"first sample"
    monkeypatch.setattr(boot, "system_credential_bundle", lambda origin: payload)
    boot.prepare(ORIGIN, folder)
    credential = folder / boot.SYSTEM_CREDENTIAL_NAME
    first_inode = credential.stat().st_ino
    assert credential.read_bytes() == payload
    assert credential.stat().st_mode & 0o777 == 0o600
    payload = b"second sample"
    boot.prepare(ORIGIN, folder)
    assert (
        credential.read_bytes() == payload and credential.stat().st_ino != first_inode
    )
    credential.unlink()
    credential.symlink_to(tmp_path / "outside")
    with pytest.raises(ValueError):
        boot.prepare(ORIGIN, folder)
    assert not (tmp_path / "outside").exists()


def test_unreadable_or_stale_crontab_never_overwritten(tmp_path, monkeypatch):
    folder = tmp_path / DIGEST
    folder.mkdir()
    block = boot.managed_block(ORIGIN, tmp_path, folder)
    failed = subprocess.CompletedProcess([], 1, stdout=b"", stderr=b"permission denied")
    monkeypatch.setattr(boot.subprocess, "run", lambda *args, **kw: failed)
    with pytest.raises(RuntimeError, match="Unable to read"):
        boot.read_schedule()
    failed.stderr = (
        f"no crontab for {boot.pwd.getpwuid(os.getuid()).pw_name}\n".encode()
    )
    assert boot.read_schedule() == b""
    responses = iter([block, block + b"# concurrent change\n"])
    monkeypatch.setattr(boot, "read_schedule", lambda: next(responses))
    writes = []
    monkeypatch.setattr(boot.subprocess, "run", lambda *args, **kw: writes.append(args))
    with pytest.raises(RuntimeError, match="changed during"):
        boot.install(ORIGIN, folder, block, remove=True)
    assert not writes
