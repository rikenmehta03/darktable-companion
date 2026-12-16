"""Build the shared, offline Linux filesystem view used by darktable children."""

from .runtime import PREFIX


def isolated_darktable(work, delivery, *, cwd="/work"):
    # No host home, session bus, credentials, or network are visible here.
    # Callers add individual read-only inputs and operation-specific limits.
    return [
        "/usr/bin/bwrap",
        "--die-with-parent",
        "--new-session",
        "--unshare-all",
        "--ro-bind",
        "/usr",
        "/usr",
        "--symlink",
        "usr/lib",
        "/lib",
        "--symlink",
        "usr/lib64",
        "/lib64",
        "--symlink",
        "usr/bin",
        "/bin",
        "--proc",
        "/proc",
        "--dev",
        "/dev",
        "--tmpfs",
        "/tmp",
        "--ro-bind",
        "/etc/fonts",
        "/etc/fonts",
        "--ro-bind",
        str(PREFIX),
        "/opt/darktable",
        "--bind",
        str(work),
        "/work",
        "--bind",
        str(delivery),
        "/output",
        "--chdir",
        cwd,
    ]
