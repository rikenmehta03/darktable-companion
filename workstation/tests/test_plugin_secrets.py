import json

import pytest

from dtlook import plugin_secrets as secrets

ORIGIN = "https://test.example"
PAIR = ("test-site-token", "test-workstation-key")


def forbid_keyring(origin):
    pytest.fail(
        "A service with systemd credentials must not access the desktop keyring"
    )


def test_system_service_credentials_survive_desktop_logout(
    tmp_path, monkeypatch, capsys
):
    monkeypatch.setenv("CREDENTIALS_DIRECTORY", str(tmp_path))
    monkeypatch.setattr(secrets, "_keyring_credentials", lambda origin: PAIR)
    bundle = secrets.system_credential_bundle("https://TEST.example:443/")
    assert json.loads(bundle)["origin"] == ORIGIN
    assert capsys.readouterr() == ("", "")
    (tmp_path / secrets.SYSTEM_CREDENTIAL_NAME).write_bytes(bundle)

    monkeypatch.setattr(secrets, "_keyring_credentials", forbid_keyring)
    assert secrets.credentials(ORIGIN + "/") == PAIR
    with pytest.raises(RuntimeError, match="does not match this Site"):
        secrets.credentials("https://elsewhere.example")


@pytest.mark.parametrize(
    "contents",
    [
        None,
        b"",
        b"{",
        b"[]",
        b"x" * 131073,
        b'{"origin":"https://test.example","site_token":"test-site-token"}',
    ],
)
def test_unreadable_or_invalid_service_credentials_fail_closed(
    tmp_path, monkeypatch, contents
):
    monkeypatch.setenv("CREDENTIALS_DIRECTORY", str(tmp_path))
    monkeypatch.setattr(secrets, "_keyring_credentials", forbid_keyring)
    if contents is not None:
        (tmp_path / secrets.SYSTEM_CREDENTIAL_NAME).write_bytes(contents)
    with pytest.raises(RuntimeError) as result:
        secrets.credentials(ORIGIN)
    assert PAIR[0] not in str(result.value)


def test_keyring_still_works_for_desktop(monkeypatch):
    monkeypatch.delenv("CREDENTIALS_DIRECTORY", raising=False)
    monkeypatch.setattr(secrets, "_keyring_credentials", lambda origin: PAIR)
    assert secrets.credentials(ORIGIN) == PAIR
