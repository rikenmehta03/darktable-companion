"""Read the workstation's Site credentials from systemd or the desktop keyring."""

import argparse
import ctypes as C
import json
import os
import sys
import termios
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import urlsplit

SYSTEM_CREDENTIAL_NAME = "darkroom-companion.json"
_MAX_SYSTEM_CREDENTIAL_BYTES = 128 * 1024


def canonical_origin(value: str) -> str:
    """Key credentials by their exact HTTPS origin, including nondefault ports."""
    parsed = urlsplit(value)
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.path not in ("", "/")
        or parsed.query
        or parsed.fragment
        or "\\" in value
        or any(not 33 <= ord(ch) <= 126 for ch in value)
    ):
        raise ValueError("Specify an HTTPS Site origin without a path.")
    host = parsed.hostname.lower()
    if ":" in host:
        host = f"[{host}]"
    port = parsed.port
    return f"https://{host}" + (f":{port}" if port not in (None, 443) else "")


def _pair(payload: object) -> tuple[str, str]:
    if not isinstance(payload, dict) or set(payload) != {
        "site_token",
        "workstation_key",
    }:
        raise ValueError("Provide both Site and workstation credentials.")
    values = payload["site_token"], payload["workstation_key"]
    for value in values:
        if (
            not isinstance(value, str)
            or not 1 <= len(value) <= 16384
            or not all(33 <= ord(c) < 127 for c in value)
        ):
            raise ValueError("A credential is missing or is not a valid bearer token.")
    return values


@contextmanager
def _keyring():
    try:
        lib = C.CDLL("libsecret-1.so.0")
    except OSError as exc:
        raise RuntimeError("The Ubuntu libsecret-1 library is required.") from exc
    # The final NULL in each variadic argument list terminates its attributes.
    ptr, string = C.c_void_p, C.c_char_p
    lib.secret_schema_new.argtypes = [string, C.c_int]
    lib.secret_schema_new.restype = ptr
    lib.secret_schema_unref.argtypes = [ptr]
    lib.secret_schema_unref.restype = None
    lib.secret_password_store_sync.argtypes = [ptr, string, string, string, ptr, ptr]
    lib.secret_password_store_sync.restype = C.c_int
    lib.secret_password_lookup_sync.argtypes = [ptr, ptr, ptr]
    lib.secret_password_lookup_sync.restype = ptr
    lib.secret_password_free.argtypes = [ptr]
    lib.secret_password_free.restype = None
    schema = lib.secret_schema_new(
        b"org.dtlook.Workstation", 0, string(b"origin"), C.c_int(0), ptr()
    )
    if not schema:
        raise RuntimeError("Could not initialize the desktop keyring schema.")
    try:
        yield lib, schema
    finally:
        lib.secret_schema_unref(schema)


def configure(origin: str, payload: object) -> None:
    origin_key = canonical_origin(origin).encode("ascii")
    token, key = _pair(payload)
    secret = json.dumps({"site_token": token, "workstation_key": key}).encode()
    with _keyring() as (lib, schema):
        stored = lib.secret_password_store_sync(
            schema,
            b"default",
            b"Darkroom Companion workstation",
            secret,
            None,
            None,
            C.c_char_p(b"origin"),
            C.c_char_p(origin_key),
            C.c_void_p(),
        )
    if not stored:
        raise RuntimeError(
            "Could not store credentials. Check that the login keyring is unlocked."
        )


def _keyring_credentials(origin: str) -> tuple[str, str]:
    origin_key = origin.encode("ascii")
    with _keyring() as (lib, schema):
        secret = lib.secret_password_lookup_sync(
            schema,
            None,
            None,
            C.c_char_p(b"origin"),
            C.c_char_p(origin_key),
            C.c_void_p(),
        )
        if not secret:
            raise RuntimeError(
                "The Site credentials are missing or the login keyring is locked."
            )
        try:
            return _pair(json.loads(C.string_at(secret)))
        finally:
            lib.secret_password_free(secret)


def system_credential_bundle(origin: str) -> bytes:
    """Read the desktop keyring for provisioning through a private pipe."""
    origin = canonical_origin(origin)
    token, key = _keyring_credentials(origin)
    return json.dumps(
        {"origin": origin, "site_token": token, "workstation_key": key}
    ).encode("ascii")


def credentials(origin: str) -> tuple[str, str]:
    origin = canonical_origin(origin)
    directory = os.environ.get("CREDENTIALS_DIRECTORY")
    if directory is None:
        return _keyring_credentials(origin)
    if not Path(directory).is_absolute():
        raise RuntimeError("The system credential directory is invalid.")

    try:
        with (Path(directory) / SYSTEM_CREDENTIAL_NAME).open("rb") as source:
            data = source.read(_MAX_SYSTEM_CREDENTIAL_BYTES + 1)
    except OSError:
        raise RuntimeError(
            "Cannot read the Darkroom Companion system credential."
        ) from None
    if len(data) > _MAX_SYSTEM_CREDENTIAL_BYTES:
        raise RuntimeError("The Darkroom Companion system credential is too large.")
    try:
        payload = json.loads(data)
        if not isinstance(payload, dict) or payload.pop("origin", None) != origin:
            raise RuntimeError("The system credential does not match this Site.")
        return _pair(payload)
    except (ValueError, RecursionError):
        raise RuntimeError(
            "The Darkroom Companion system credential is invalid."
        ) from None


def _read_hidden():
    fd = sys.stdin.fileno()
    previous = None
    if sys.stdin.isatty():
        previous = termios.tcgetattr(fd)
        hidden = previous.copy()
        hidden[3] &= ~(termios.ECHO | termios.ICANON)
        termios.tcsetattr(fd, termios.TCSANOW, hidden)
    try:
        print("Ready for one line of hidden credential JSON.", flush=True)
        line = sys.stdin.buffer.readline(65537)
        if len(line) > 65536:
            raise ValueError("Credential payload exceeds the supported size.")
        return json.loads(line)
    finally:
        if previous is not None:
            termios.tcsetattr(fd, termios.TCSANOW, previous)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=["configure", "check"])
    parser.add_argument("--origin", required=True)
    options = parser.parse_args()
    try:
        if options.operation == "configure":
            configure(options.origin, _read_hidden())
        else:
            credentials(options.origin)
    except (OSError, ValueError, RuntimeError) as exc:
        if isinstance(exc, json.JSONDecodeError):
            parser.exit(1, "Invalid credential JSON.\n")
        parser.exit(1, f"{exc}\n")
    print("Site credentials are available.")


if __name__ == "__main__":
    main()
