import sys

import pytest

from harmonify.system import secret_store
from harmonify.system.secret_store import SecretStoreError, backend


def test_backend_pinned(monkeypatch):
    monkeypatch.setenv("PYTHON_KEYRING_BACKEND", "keyring.backends.null.Keyring")
    monkeypatch.setattr("sys.platform", "linux")
    assert type(backend()).__module__ == "keyring.backends.SecretService"
    monkeypatch.setattr("sys.platform", "sunos5")
    with pytest.raises(SecretStoreError):
        backend()


def test_a_hung_store_leaves_one_stuck_thread_not_one_per_call():
    """While one store call hangs, the next fails at once instead of starting another thread; once it ends, calls work."""
    import threading

    from harmonify import system
    from harmonify.system import bounded

    release, calls = threading.Event(), []

    def hang():
        calls.append(1)
        release.wait(10)
        return "late"

    with pytest.raises(TimeoutError):
        bounded(hang, 0.05, "test-store")
    with pytest.raises(TimeoutError):
        bounded(hang, 5, "test-store")  # at once: not after another 5 s
    assert len(calls) == 1
    release.set()
    system._stuck["test-store"].join(5)
    assert bounded(lambda: "ok", 1, "test-store") == "ok"


REAL_HAS, REAL_GET = secret_store.has, secret_store.get  # before conftest's isolate replaces them


def test_macos_keychain_presence_and_a_cancelled_dialog(monkeypatch):
    """has() reads only the item's attributes, so no dialog; a cancelled Keychain read says what to do."""
    import subprocess
    import types

    import keyring.errors

    from harmonify.messages import t

    monkeypatch.setattr("sys.platform", "darwin")
    calls = []
    answer = {"code": 0}
    fake = types.SimpleNamespace(**vars(subprocess))  # only secret_store's `security` call is faked
    fake.run = lambda argv, **k: calls.append(argv) or subprocess.CompletedProcess(argv, answer["code"], b"", b"")
    monkeypatch.setattr(secret_store, "subprocess", fake)
    assert REAL_HAS("account/m1") is True
    assert calls == [["/usr/bin/security", "find-generic-password", "-s", "harmonify", "-a", "account/m1"]]
    answer["code"] = secret_store.NOT_FOUND
    assert REAL_HAS("account/m1") is False
    answer["code"] = 51
    with pytest.raises(SecretStoreError):
        REAL_HAS("account/m1")

    class Cancelled:
        def get_password(self, service, name):
            raise keyring.errors.KeyringLocked("Can't get password from keychain: (-128, 'Keychain Access Denied')")
    monkeypatch.setattr(secret_store, "backend", Cancelled)
    with pytest.raises(SecretStoreError, match=t("secrets.cancelled.macos")):
        REAL_GET("account/m1")
    monkeypatch.setattr("sys.platform", "linux")  # a dismissed GNOME Keyring unlock: never the Keychain's text
    with pytest.raises(SecretStoreError) as e:
        REAL_GET("account/m1")
    assert "Keychain" not in str(e.value)


REAL_REMOVE, REAL_WRITE, REAL_AVAILABLE = secret_store._remove, secret_store._write, secret_store.available


@pytest.mark.skipif(sys.platform != "darwin", reason="keyring's macOS module loads macOS's Security framework")
def test_macos_keychain_failures_are_never_taken_as_done(monkeypatch):
    """Only "not found" counts as a deleted Keychain item; other failures are errors, and no keychain means no store."""
    import subprocess
    import types

    import keyring.errors
    from keyring.backends.macOS import api

    from harmonify.messages import t

    monkeypatch.setattr("sys.platform", "darwin")

    def failing(cause):
        class Store:
            def delete_password(self, service, name):
                raise keyring.errors.PasswordDeleteError("Can't delete password in keychain") from cause

            def set_password(self, service, name, value):
                raise keyring.errors.KeyringLocked("Can't store password on keychain")
        return Store
    monkeypatch.setattr(secret_store, "backend", failing(api.NotFound(-25300, "Item not found")))
    REAL_REMOVE("account/m1")  # not there: already deleted
    monkeypatch.setattr(secret_store, "backend", failing(api.KeychainDenied(-128, "Keychain Access Denied")))
    with pytest.raises(SecretStoreError, match=t("secrets.cancelled.macos")):
        REAL_REMOVE("account/m1")
    with pytest.raises(SecretStoreError, match=t("secrets.cancelled.macos")):
        REAL_WRITE("account/m1", "x")
    monkeypatch.setattr(secret_store, "backend", failing(api.Error(-25308, "Unknown Error")))
    with pytest.raises(SecretStoreError):
        REAL_REMOVE("account/m1")

    fake = types.SimpleNamespace(**vars(subprocess))
    fake.run = lambda argv, **k: subprocess.CompletedProcess(argv, 0, "", "")  # no default keychain
    monkeypatch.setattr(secret_store, "subprocess", fake)
    assert REAL_AVAILABLE() == "no default keychain"
