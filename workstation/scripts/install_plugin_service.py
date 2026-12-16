"""Install or refresh the current user's Darkroom Companion worker."""

import argparse
import hashlib
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from dtlook.plugin_secrets import canonical_origin

MARKER = "# Managed by Darkroom Companion"


def _single_line(value: str) -> str:
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
        raise ValueError("Installation paths must fit on a single line.")
    return value.replace("%", "%%")


def _systemd_arg(value: str) -> str:
    literal = (
        _single_line(value).replace("$", "$$").replace("\\", "\\\\").replace('"', '\\"')
    )
    return '"' + literal + '"'


def _unit(origin: str, state: Path) -> str:
    command = [
        str(ROOT / ".venv/bin/python"),
        "-m",
        "dtlook.plugin_worker",
        "--state",
        str(state),
        "--origin",
        origin,
        "serve",
    ]
    return "\n".join(
        [
            MARKER,
            "[Unit]",
            "Description=Darkroom Companion workstation worker",
            "After=dbus.socket",
            "StartLimitIntervalSec=0",
            "",
            "[Service]",
            "Type=simple",
            f"WorkingDirectory={_single_line(str(ROOT))}",
            "ExecStart=" + " ".join(_systemd_arg(arg) for arg in command),
            "Environment=PYTHONDONTWRITEBYTECODE=1",
            "UMask=0077",
            "Nice=5",
            "Restart=on-failure",
            "RestartSec=15",
            "",
            "[Install]",
            "WantedBy=default.target",
            "",
        ]
    )


def _ctl(*args):
    subprocess.run(["systemctl", "--user", *args], check=True, timeout=45)


def install(origin: str, state: Path) -> str:
    unit_name = (
        f"dtlook-worker-{hashlib.sha256(origin.encode()).hexdigest()[:12]}.service"
    )
    folder = (
        Path(os.getenv("XDG_CONFIG_HOME") or Path.home() / ".config") / "systemd/user"
    )
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / unit_name
    content = _unit(origin, state)
    if target.is_symlink():
        raise ValueError("The service unit path already points to another file.")
    previous = target.read_text() if target.exists() else None
    if previous is not None and previous.splitlines()[:1] != [MARKER]:
        raise ValueError("The existing service unit belongs to another application.")
    if previous != content:
        with tempfile.NamedTemporaryFile(mode="w", dir=folder, delete=False) as unit:
            try:
                unit.write(content)
                unit.flush()
                os.replace(unit.name, target)
            finally:
                Path(unit.name).unlink(missing_ok=True)
    _ctl("daemon-reload")
    _ctl("enable", unit_name)
    # Refresh both the running process and any credentials rotated since the
    # previous installation. This also starts a unit installed for the first time.
    _ctl("restart", unit_name)
    _ctl("is-active", "--quiet", unit_name)
    return unit_name


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--origin", required=True)
    parser.add_argument("--state", type=Path)
    parser.add_argument(
        "--print-unit", action="store_true", help="Show the unit without installing it"
    )
    args = parser.parse_args()
    state_root = Path(os.getenv("XDG_STATE_HOME") or Path.home() / ".local/state")
    try:
        origin = canonical_origin(args.origin)
        state = (args.state or state_root / "dtlook-plugin").expanduser().resolve()
        if args.print_unit:
            print(_unit(origin, state), end="")
        else:
            print("Started", install(origin, state))
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        parser.exit(1, f"Could not configure the user service: {exc}\n")


if __name__ == "__main__":
    main()
