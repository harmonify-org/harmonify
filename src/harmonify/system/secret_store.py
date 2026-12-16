"""Secrets live in the OS password store, never in files or the environment. Every name harmonify writes is listed
in config.json's `secret_names` first (put) and taken out last (delete): uninstall deletes what the list names, since
no store can be searched for harmonify's entries the same way on every OS."""

import subprocess
import sys
from contextlib import closing

import keyring
import keyring.errors
from keyring.backend import KeyringBackend

from harmonify import config
from harmonify.system import bounded

SERVICE = "harmonify"
DBUS_TIMEOUT = 10  # secretstorage's D-Bus calls have none: a hung store must not hang doctor
MAX_CHARS = 1000  # Windows keeps at most 2560 bytes of UTF-16 per entry
LEDGER = "secret_names"  # in config.json
NOT_FOUND = 44  # `security`'s exit code for no such item (errSecItemNotFound)


class SecretStoreError(Exception):
    pass


def backend() -> KeyringBackend:
    # Pinned, so PYTHON_KEYRING_BACKEND and keyringrc can't swap in another store.
    if sys.platform.startswith("linux"):
        from keyring.backends.SecretService import Keyring
    elif sys.platform == "darwin":
        from keyring.backends.macOS import Keyring
    elif sys.platform == "win32":
        from keyring.backends.Windows import WinVaultKeyring as Keyring
    else:
        raise SecretStoreError(f"No supported password store on {sys.platform}.")
    try:
        chosen = Keyring()
        if sys.platform == "win32":  # for this computer only: the default (enterprise) roams with a company profile
            chosen.persist = "local machine"
    except Exception as e:
        raise SecretStoreError(f"The password store is not available: {type(e).__name__}.") from None
    keyring.set_keyring(chosen)
    return chosen


def get(name: str) -> str | None:
    store = backend()
    try:
        return store.get_password(SERVICE, name)
    except Exception as e:
        raise (_cancelled(e) or SecretStoreError(f"The password store could not be read: {type(e).__name__}.")) \
            from None


def _ledger(name: str, keep: bool) -> None:
    def change(data: dict[str, object]) -> None:
        names = data.get(LEDGER)
        names = [n for n in names if isinstance(n, str)] if isinstance(names, list) else []
        if keep and name not in names:
            data[LEDGER] = [*names, name]
        elif not keep and name in names:
            data[LEDGER] = [n for n in names if n != name]

    try:
        config.update(change)
    except (OSError, SystemExit) as e:  # a ConfigError (the lock, an unreadable config.json) is a SystemExit
        raise SecretStoreError(f"harmonify's list of password-store entries could not be written: {e}") from None


def _mac_api():  # noqa: ANN202 (keyring's macOS module, or None where macOS's Security framework isn't)
    try:
        from keyring.backends.macOS import api
    except Exception:  # it loads the framework at import
        return None
    return api


def _cancelled(e: BaseException) -> SecretStoreError | None:
    """macOS: the Keychain's dialog was cancelled (keyring's KeyringLocked, or its KeychainDenied under a delete):
    the text says to allow harmonify there."""
    if sys.platform != "darwin":
        return None
    api = _mac_api()
    if isinstance(e, keyring.errors.KeyringLocked) or api is not None and isinstance(e.__cause__, api.KeychainDenied):
        from harmonify.messages import t

        return SecretStoreError(t("secrets.cancelled.macos"))
    return None


def _write(name: str, value: str) -> None:
    store = backend()
    try:  # macOS's set deletes the old item first, so its dialog can be cancelled here too
        store.set_password(SERVICE, name, value)
    except Exception as e:
        raise (_cancelled(e) or SecretStoreError(f"The password store could not be written: {type(e).__name__}.")) \
            from None


def _remove(name: str) -> None:
    """Deletes `name`'s value; one that isn't there is fine. macOS's backend wraps every failed delete (a cancelled
    dialog, a locked keychain over SSH) as PasswordDeleteError: only one whose cause is "not found" counts as gone."""
    store = backend()
    try:
        store.delete_password(SERVICE, name)
    except keyring.errors.PasswordDeleteError as e:
        if sys.platform == "darwin" and (api := _mac_api()) is not None:
            if not isinstance(e.__cause__, api.NotFound):
                raise (_cancelled(e) or SecretStoreError(
                    f"The password store could not be written: {type(e.__cause__ or e).__name__}.")) from None
    except Exception as e:
        raise (_cancelled(e) or SecretStoreError(f"The password store could not be written: {type(e).__name__}.")) \
            from None


def put(name: str, value: str) -> None:
    """Lists `name` first, then stores the value: a kill between them leaves a name without a value (harmless), never
    a value uninstall can't find."""
    if len(value) > MAX_CHARS:
        raise SecretStoreError(f"The value is longer than {MAX_CHARS} characters.")
    _ledger(name, keep=True)
    _write(name, value)


def listed(name: str) -> bool:
    """Whether config.json's list names `name`: a file read, never the store. `put` lists a name before it writes, so
    an unlisted name was never written."""
    try:
        names = config._load(config.config_file()).get(LEDGER)
    except SystemExit as e:  # a ConfigError: config.json can't be read
        raise SecretStoreError(f"harmonify's list of password-store entries could not be read: {e}") from None
    return isinstance(names, list) and name in names


def delete(name: str) -> None:
    """Deletes the value, then the name from the list; a missing value is fine. A failure keeps the name. An unlisted
    name never reaches the store, which could ask to be unlocked or be out of reach (SSH, no session bus)."""
    if not listed(name):
        return
    _remove(name)
    _ledger(name, keep=False)


def available() -> str | None:
    """None when the password store can be used, else the reason. Reads nothing from it."""
    if sys.platform.startswith("linux"):
        import secretstorage  # keyring's Secret Service backend uses it

        def ask() -> bool:
            with closing(secretstorage.dbus_init()) as connection:
                return secretstorage.check_service_availability(connection)

        try:
            if not bounded(ask, DBUS_TIMEOUT, "secret-store"):
                return "no Secret Service on the session bus"
        except Exception as e:
            return f"{type(e).__name__}: {e}"
        return None
    if sys.platform == "darwin":  # a default keychain this session can reach (over SSH a locked one can't be)
        try:
            found = subprocess.run(["/usr/bin/security", "default-keychain"], stdin=subprocess.DEVNULL,
                                   capture_output=True, encoding="utf-8", errors="replace", timeout=DBUS_TIMEOUT)
            keychain = found.stdout.strip().strip('"')
            info = subprocess.run(["/usr/bin/security", "show-keychain-info", keychain], stdin=subprocess.DEVNULL,
                                  capture_output=True, encoding="utf-8", errors="replace",
                                  timeout=DBUS_TIMEOUT) if keychain else None
        except (OSError, subprocess.SubprocessError) as e:
            return f"security: {type(e).__name__}"
        if not keychain:
            return "no default keychain"
        if info is None or info.returncode:
            return (info.stderr.strip().splitlines() or ["the keychain can't be used"])[-1] if info else ""
    try:  # shortcut: the backend's own check on Windows
        backend()
    except SecretStoreError as e:
        return str(e)
    return None


def has(name: str) -> bool:
    """Whether the store holds `name`, without reading or unlocking it: a search by attributes returns no value. On
    Windows a read: Credential Manager never prompts. macOS: `security` without -w reads the attributes only, so no
    secret is read and the Keychain never asks."""
    if sys.platform == "win32":
        return get(name) is not None
    if sys.platform == "darwin":
        try:
            r = subprocess.run(["/usr/bin/security", "find-generic-password", "-s", SERVICE, "-a", name],
                               stdin=subprocess.DEVNULL, capture_output=True, timeout=DBUS_TIMEOUT)
        except (OSError, subprocess.SubprocessError) as e:
            raise SecretStoreError(f"The password store could not be searched: {type(e).__name__}.") from None
        if r.returncode not in (0, NOT_FOUND):
            raise SecretStoreError(f"The password store could not be searched: security exited {r.returncode}.")
        return r.returncode == 0
    if not sys.platform.startswith("linux"):
        raise SecretStoreError(f"No presence check for the password store on {sys.platform}.")
    import secretstorage

    def search() -> bool:
        with closing(secretstorage.dbus_init()) as connection:
            # the attributes keyring's Secret Service backend stores (its default scheme)
            return any(True for _ in secretstorage.search_items(connection, {"service": SERVICE, "username": name}))

    try:
        return bounded(search, DBUS_TIMEOUT, "secret-store")
    except Exception as e:
        raise SecretStoreError(f"The password store could not be searched: {type(e).__name__}.") from None
