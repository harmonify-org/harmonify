"""A migration's own secrets in the OS password store, under its id (stable across moves; a copied folder shares
them): `migration-<id>-test-account`, then `-test-account-2` and on for each further test account. Records only ever
say whether accounts were given, never a value, but for each one's label and server, which are not secrets."""

from __future__ import annotations

import json
from dataclasses import dataclass, field

from harmonify import messages
from harmonify.migration import records
from harmonify.migration.layout import Migration
from harmonify.system import secret_store

ACCOUNT = "test-account"
REPOSITORIES = "repositories"  # the private repositories' logins given at the start: one JSON object, name -> value
PER_MIGRATION = (ACCOUNT, REPOSITORIES)  # everything forget() deletes
MAX_CHARS = 200  # each of the user name and the password


@dataclass(frozen=True)
class Account:
    user: str = field(repr=False)
    password: str = field(repr=False)
    server: str = ""  # not a secret: saved with the account, and copied to the record for GOAL.md and the report
    label: str = ""  # what the account is for, as the user said it (a service, a role); not a secret, like `server`


def name(mid: str, what: str) -> str:
    return f"migration-{mid}-{what}"


def _entry(n: int) -> str:
    """The n-th test account's entry (from 1): one entry per account, as the store keeps at most 1000 characters."""
    return ACCOUNT if n == 1 else f"{ACCOUNT}-{n}"


def put_accounts(mid: str, accounts: list[Account]) -> None:
    """Each account in one entry written at once (a kill can't split a user name from its password), then the entries
    of accounts given before beyond these deleted."""
    for n, a in enumerate(accounts, 1):  # unescaped: a Chinese label's character is 1 of the 1000, not 6
        value = {"user": a.user, "password": a.password, "server": a.server, "label": a.label}
        secret_store.put(name(mid, _entry(n)), json.dumps(value, ensure_ascii=False))
    _drop_from(mid, len(accounts) + 1)


def _drop_from(mid: str, n: int) -> None:
    """Deletes the n-th account's entry and those after it, as far as harmonify's list names them (never the store
    for one it never wrote: a locked store would ask to be unlocked)."""
    while secret_store.listed(name(mid, _entry(n))):
        secret_store.delete(name(mid, _entry(n)))
        n += 1


def _read(raw: str | None) -> Account | None:
    try:
        data = json.loads(raw) if raw else None
    except ValueError:
        return None
    if not (isinstance(data, dict) and isinstance(data.get("user"), str) and isinstance(data.get("password"), str)):
        return None
    server, label = data.get("server"), data.get("label")
    return Account(data["user"], data["password"], server if isinstance(server, str) else "",
                   label if isinstance(label, str) else "")


def get_accounts(mid: str) -> list[Account]:
    """The test accounts in order, up to the first missing entry; [] when the first is missing or not what
    put_accounts wrote (a damaged later one ends the list there). SecretStoreError when the store can't be read."""
    accounts: list[Account] = []
    while (len(accounts) == 0 or secret_store.listed(name(mid, _entry(len(accounts) + 1)))) and \
            (a := _read(secret_store.get(name(mid, _entry(len(accounts) + 1))))) is not None:
        accounts.append(a)
    return accounts


def put_repositories(mid: str, values: dict[str, str]) -> None:
    """All of this migration's repository logins in one entry (a kill can't split them)."""
    secret_store.put(name(mid, REPOSITORIES), json.dumps(values))


def get_repositories(mid: str) -> dict[str, str]:
    """{} when missing or not what put_repositories wrote. SecretStoreError when the store can't be read."""
    raw = secret_store.get(name(mid, REPOSITORIES))
    try:
        data = json.loads(raw) if raw else {}
    except ValueError:
        return {}
    return {k: v for k, v in data.items() if isinstance(k, str) and isinstance(v, str)} if isinstance(data, dict) \
        else {}


def has_account(mid: str) -> bool:
    return secret_store.has(name(mid, ACCOUNT))


def account_given(record: dict[str, object]) -> bool:
    """Whether the user gave a test account, as the migration's `record` holds it."""
    answers = record.get("answers")
    return isinstance(answers, dict) and answers.get("test_account") == "given"


def test_server(record: dict[str, object]) -> str:
    """The server the first given test account signs in to, as the migration's `record` holds it; "" without one."""
    return next(iter(test_accounts(record)), {}).get("server", "")


def test_accounts(record: dict[str, object]) -> list[dict[str, str]]:
    """Each given test account's label and server (not secrets), in order, as the migration's `record` holds them; a
    record from before several accounts holds only `test_server`: one account. [] without one."""
    answers = record.get("answers")
    if not account_given(record):
        return []
    assert isinstance(answers, dict)
    given = answers.get("test_accounts")
    if not (isinstance(given, list) and given and all(isinstance(a, dict) for a in given)):
        given = [{"server": answers.get("test_server")}]
    return [{k: messages.printable(str(a.get(k) or "")) for k in ("label", "server")} for a in given]


def forget(mid: str) -> None:
    """Deletes every per-migration entry, each test account's; SecretStoreError when the store can't be reached."""
    for what in PER_MIGRATION:
        secret_store.delete(name(mid, what))
    _drop_from(mid, 2)


def check_value(value: str) -> str | None:
    """The refusal key for one of the two values, or None. Printable ASCII only: Android's text input can't type
    anything else."""
    if not value:
        return "start.account_empty"
    if not all(0x20 <= ord(c) <= 0x7E for c in value):
        return "start.account_bad_chars"
    if len(value) > MAX_CHARS:
        return "start.account_long"
    return None


def check_account(user: str, password: str) -> str | None:
    """The first refusal key, or None. An empty user name never gets here: the question takes it as no account. An
    empty password is a login without one (a public demo server's)."""
    return check_value(user) or (check_value(password) if password else None)


def device_text(phone: str, serial: str, lang: str) -> str:
    """The device an `account` record names, as the end screen, remove and the report say it."""
    if phone == "harmonyos":
        return messages.render(lang, "device.name.harmonyos", serial=serial)
    if phone == "ios":  # the run's own, deleted at its end: no UDID the user could look for
        return messages.render(lang, "device.name.ios_simulator")
    if phone == "iphone":
        return messages.render(lang, "device.name.iphone")
    if serial == "emulator":
        return messages.render(lang, "device.name.the_emulator")
    return messages.render(lang, "device.name.android_phone", serial=serial)


def _typed(m: Migration) -> list[tuple[dict, bool]]:
    """Each `account` record typed, with whether harmonify deleted where it went since: the iOS Simulator always (the
    run's own), an entry typed into the iPhone's original once a later `original-removed` of it says its keychain was
    cleared and it deleted (one typed into another app there stays)."""
    typed: list[tuple[dict, bool]] = []
    for r in records.read(m):
        if r.get("type") == "account" and r.get("ok") is True:
            typed.append((r, r.get("phone") == "ios"))
        elif r.get("type") == "original-removed" and r.get("wiped") is True and r.get("removed") is True:
            typed = [(a, gone or (a.get("phone") == "iphone" and (a.get("serial"), a.get("app")) == (
                r.get("device"), r.get("bundle")))) for a, gone in typed]
    return typed


def where_typed(m: Migration, lang: str | None = None, deleted: bool = False) -> list[tuple[str, str]]:
    """(device text, app in front) of every place the test account was typed, first seen first, each once; "" for an
    app harmonify couldn't read. `lang`: the texts' language (the user's when None; the report's is English). A place
    harmonify deleted since (logged in nowhere: _typed) only with `deleted`."""
    seen: list[tuple[str, str]] = []
    for r, gone in _typed(m):
        if deleted or not gone:
            place = (device_text(str(r.get("phone")), str(r.get("serial")), lang or messages.language()),
                     str(r.get("app") or ""))
            if place not in seen:
                seen.append(place)
    return seen


def typed_on_iphone(m: Migration) -> bool:
    """Whether the test account was typed into the original on the customer's iPhone."""
    return any(r.get("phone") == "iphone" for r, _ in _typed(m))


def where_text(places: list[tuple[str, str]], lang: str | None = None) -> str:
    """The places joined for a sentence: "the HarmonyOS phone X (com.app), the Android emulator (com.app.debug)"."""
    lang = lang or messages.language()
    return ", ".join(messages.render(lang, "device.where", device=d, app=a) if a else d for d, a in places)
