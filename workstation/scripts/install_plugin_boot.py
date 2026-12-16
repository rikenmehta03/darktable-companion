"""Start the Companion worker at boot using the system cron daemon on Ubuntu."""

import argparse
import fcntl
import hashlib
import os
import pwd
import shlex
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from dtlook.plugin_secrets import (
    SYSTEM_CREDENTIAL_NAME,
    canonical_origin,
    system_credential_bundle,
)


def private_folder(path):
    path.mkdir(mode=0o700, exist_ok=True)
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
        raise ValueError("Companion needs a private configuration directory it owns.")
    path.chmod(0o700)


def credential_file(folder):
    target = folder / SYSTEM_CREDENTIAL_NAME
    try:
        info = target.lstat()
    except FileNotFoundError:
        return target
    if (
        not stat.S_ISREG(info.st_mode)
        or info.st_uid != os.getuid()
        or stat.S_IMODE(info.st_mode) != 0o600
    ):
        raise ValueError("The Companion credential file must be owner-only (0600).")
    return target


def prepare(origin, folder):
    target = credential_file(folder)
    bundle = system_credential_bundle(origin)
    with tempfile.NamedTemporaryFile(dir=folder, delete=False) as staged:
        try:
            staged.write(bundle)
            staged.flush()
            os.fsync(staged.fileno())
            os.replace(staged.name, target)
        finally:
            Path(staged.name).unlink(missing_ok=True)


def cron_argument(value):
    value = str(value)
    if any(ord(char) < 32 or ord(char) == 127 for char in value):
        raise ValueError("Cron arguments must fit on a single line.")
    # Cron consumes backslash-percent before passing the command to the shell.
    # Quote that character separately, even if a literal backslash precedes it.
    return "'\\%'".join(shlex.quote(part) for part in value.split("%"))


def managed_block(origin, state, folder):
    digest = folder.name
    argv = [
        "/usr/bin/flock",
        "--nonblock",
        "--no-fork",
        folder / "worker.lock",
        "/usr/bin/env",
        "--chdir",
        ROOT,
        f"CREDENTIALS_DIRECTORY={folder}",
        "PYTHONDONTWRITEBYTECODE=1",
        ROOT / ".venv/bin/python",
        "-m",
        "dtlook.plugin_worker",
        "--state",
        state,
        "--origin",
        origin,
        "serve",
    ]
    command = " ".join(cron_argument(arg) for arg in argv)
    command += " 2>&1 | /usr/bin/logger -t darkroom-companion-" + digest
    return (
        f"# BEGIN Darkroom Companion {digest}\n"
        f"@reboot {command}\n"
        f"* * * * * {command}\n"
        f"# END Darkroom Companion {digest}\n"
    ).encode()


def update_schedule(original, block, *, remove=False):
    begin, *_, end = block.splitlines()
    lines = original.splitlines(keepends=True)
    starts = [i for i, line in enumerate(lines) if line.rstrip(b"\r\n") == begin]
    stops = [i for i, line in enumerate(lines) if line.rstrip(b"\r\n") == end]
    if starts or stops:
        if len(starts) != 1 or len(stops) != 1 or starts[0] >= stops[0]:
            raise ValueError("The existing Companion cron markers are incomplete.")
        old_lines = lines[starts[0] + 1 : stops[0]]
        if len(old_lines) != 2:
            raise ValueError("Unexpected entries inside the Companion cron block.")
        first = old_lines[0].rstrip(b"\r\n")
        if not (
            first.startswith(b"@reboot /usr/bin/flock --nonblock --no-fork ")
            and b" -m dtlook.plugin_worker " in first
            and old_lines[1].rstrip(b"\r\n")
            == b"* * * * * " + first[len(b"@reboot ") :]
        ):
            raise ValueError("Unexpected entries inside the Companion cron block.")
        lines[starts[0] : stops[0] + 1] = [] if remove else [block]
        return b"".join(lines)
    # New jobs precede other jobs' environment assignments. The block contains
    # no assignments that affect jobs further down the file.
    return original if remove else block + original


def read_schedule():
    result = subprocess.run(
        ["/usr/bin/crontab", "-l"],
        check=False,
        capture_output=True,
        env={**os.environ, "LC_ALL": "C"},
    )
    if result.returncode == 0:
        return result.stdout
    user = pwd.getpwuid(os.getuid()).pw_name
    if (
        result.returncode == 1
        and result.stderr.strip() == f"no crontab for {user}".encode()
    ):
        return b""
    raise RuntimeError("Unable to read the existing crontab. It was left untouched.")


def install(origin, folder, block, *, remove=False):
    lock = folder.parent / "schedule.lock"
    with lock.open("a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        original = read_schedule()
        updated = update_schedule(original, block, remove=remove)
        if not remove:
            if not credential_file(folder).exists():
                prepare(origin, folder)
            # Verify the same credential lookup used at boot, without desktop D-Bus.
            subprocess.run(
                [
                    str(ROOT / ".venv/bin/python"),
                    "-m",
                    "dtlook.plugin_secrets",
                    "check",
                    "--origin",
                    origin,
                ],
                cwd=ROOT,
                env={**os.environ, "CREDENTIALS_DIRECTORY": str(folder)},
                stdout=subprocess.DEVNULL,
                check=True,
            )
        if updated == original:
            return
        if read_schedule() != original:
            raise RuntimeError("The crontab changed during installation. Please retry.")
        subprocess.run(["/usr/bin/crontab", "-"], input=updated, check=True)
        if updated != read_schedule():
            raise RuntimeError("Unable to verify the installed Companion schedule.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--origin", required=True)
    parser.add_argument("--state", type=Path, required=True)
    group = parser.add_mutually_exclusive_group()
    group.add_argument(
        "--prepare-only",
        action="store_true",
        help="Provision keys without editing cron",
    )
    group.add_argument(
        "--print-cron",
        action="store_true",
        help="Show only the proposed Companion jobs",
    )
    group.add_argument(
        "--check", action="store_true", help="Verify Companion's jobs are installed"
    )
    group.add_argument(
        "--remove", action="store_true", help="Remove only this Site's cron entries"
    )
    args = parser.parse_args()
    try:
        origin = canonical_origin(args.origin)
        app = Path.home() / ".config/darkroom-companion"
        digest = hashlib.sha256(origin.encode()).hexdigest()[:12]
        folder = app / digest
        block = managed_block(origin, args.state.expanduser().resolve(), folder)
        if args.print_cron:
            sys.stdout.buffer.write(block)
            return
        if args.check:
            current = read_schedule()
            if update_schedule(current, block) != current:
                raise RuntimeError("The expected Companion boot schedule is absent.")
            print("Companion boot schedule is installed.")
            return
        if os.getuid() == 0:
            raise ValueError("Run this installer as the workstation owner.")
        os.umask(0o077)
        app.parent.mkdir(parents=True, exist_ok=True)
        private_folder(app)
        private_folder(folder)
        if args.prepare_only:
            prepare(origin, folder)
            print("Companion boot credentials are ready.")
        elif args.remove:
            install(origin, folder, block, remove=True)
            print(
                "Companion boot schedule removed. Any running worker finishes separately."
            )
        else:
            install(origin, folder, block)
            print(
                "Companion will start at Ubuntu boot and recover within a minute if it exits."
            )
    except (ValueError, RuntimeError, OSError, subprocess.SubprocessError) as exc:
        parser.exit(1, f"Companion setup failed: {exc}\n")


if __name__ == "__main__":
    main()
