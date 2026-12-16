"""Saved signing files: the defaults, choosing per migration and deleting retired ones. Facts files are written
directly (no Java); the password store is conftest's fake, ledger included."""

import contextlib
import json
import os
import time
from pathlib import Path

from harmonify import config, signing
from harmonify.migration import index, layout, records
from harmonify.signing import Choice, Given, Trouble
from harmonify.system import host, secret_store

from test_index import make

LEAF = "1" * 64
DAY = 86400
OLD = time.time() - 2 * signing.GRACE


def kid(n):
    return f"{n:016x}"


def put_key(k, *, leaf=LEAF, days=365, name="debug"):
    d = signing.key_dir(k)
    d.mkdir(parents=True)
    for f in ("keystore.p12", "cert.cer"):
        (d / f).write_text("x")
    (d / "key.json").write_text(json.dumps({
        "alias": "debugKey", "keystore_name": f"{name}.p12", "cert_name": f"{name}.cer", "leaf_sha256": leaf,
        "cert_not_after": int(time.time()) + days * DAY, "added": 0}))
    secret_store.put(f"{signing.KEY_PWD}/{k}", "key-pass-1")
    secret_store.put(f"{signing.KEYSTORE_PWD}/{k}", "store-pass-1")
    age(d)
    return signing.key_facts(k)


def put_profile(p, bundle, *, leaf=LEAF, days=365, issued=0, udids=(), name="debug.p7b"):
    signing.profile_file(p).parent.mkdir(parents=True, exist_ok=True)
    signing.profile_file(p).write_text("x")
    signing.profile_file(p, ".json").write_text(json.dumps({
        "bundle": bundle, "type": "debug", "device_ids": list(udids), "not_before": issued,
        "not_after": int(time.time()) + days * DAY, "dev_cert_sha256": leaf, "name": name, "added": 0}))
    age(signing.profile_file(p), signing.profile_file(p, ".json"))
    return signing.saved_profile(p)


def age(*paths):
    for path in paths:
        os.utime(path, (OLD, OLD))


def defaults(key, profile=None, previous=None, **more):
    signing.config_path().write_text(json.dumps({"format": 2, "key": key, "profile": profile, "previous": previous}
                                                | more))


def migration(name, run, done=False):
    """An indexed migration whose record names `run`; `done` gives it a finished run."""
    config.config_dir()
    m = make(name)
    record = json.loads(m.record_file.read_text()) | {"run": run}
    layout.write_record(m, record)
    if done:
        records.append(m, "run-start", sync=True)
        records.append(m, "run-end", sync=True, reason="done")
    index.add(m, record)
    return m


def ledger():
    return json.loads(config.config_file().read_text()).get("secret_names", [])


def kept():
    keys = sorted(p.name for p in (signing.signing_dir() / "keys").iterdir())
    profiles = sorted({p.name.partition(".")[0] for p in (signing.signing_dir() / "profiles").iterdir()})
    return keys, profiles


def test_old_setup_is_not_given_and_swept_once_new_files_exist():
    d = signing.signing_dir()
    d.mkdir(parents=True)
    for name in ("debug.cer", "debug.p12", "debug.p7b"):
        (d / name).write_text("x")
    signing.config_path().write_text(json.dumps({"alias": "a", "cert": "debug.cer", "keystore": "debug.p12",
                                                 "profile": "debug.p7b"}))
    for name in (signing.KEY_PWD, signing.KEYSTORE_PWD):  # the stopgap's put never listed them
        secret_store._write(name, "old-pass-1")
    assert signing.state() is None and signing.choose({}, ()) == Trouble("files_missing")
    signing.sweep_retired()
    assert (d / "debug.p12").is_file()  # nothing new yet: kept
    put_key(kid(1))
    put_profile(kid(2), "com.a")
    signing.set_defaults(kid(1), kid(2), Given(d / "new.cer", d / "new.p12", d / "new.p7b"))
    assert sorted(p.name for p in d.iterdir()) == ["keys", "profiles", "signing.json"]
    assert secret_store.get(signing.KEY_PWD) is None and secret_store.get(signing.KEYSTORE_PWD) is None


def test_sweep_keeps_what_is_used_and_deletes_the_rest(tmp_path):
    for n in range(1, 8):
        put_key(kid(n))
    put_profile(kid(11), "com.a", issued=1)  # the default
    put_profile(kid(12), "com.a", issued=2)  # the newest for com.a: install of a finished migration
    put_profile(kid(13), "com.a", issued=0)  # older, unused: deleted
    put_profile(kid(14), "com.b", issued=0)  # named by an unavailable migration
    put_profile(kid(15), "com.b", issued=5)  # the newest for com.b
    put_profile(kid(16), "com.c", issued=0)  # named by a finished migration only, and older: deleted
    put_profile(kid(17), "com.c", issued=9)
    defaults(kid(1), kid(11), previous={"key": kid(2), "profile": kid(11)})
    migration("Run_20261025-100000", {"signing": {"key": kid(3), "profile": kid(14)}})
    gone = migration("Gone_20261025-100000", {"signing": {"key": kid(4), "profile": kid(14)}})
    gone.folder.rename(tmp_path / "elsewhere")  # unavailable/missing: still counts as using its files
    migration("Done_20261025-100000", {"signing": {"key": kid(5), "profile": kid(16)}}, done=True)
    put_key(kid(9))  # a finished project that points to its signing files keeps them
    put_profile(kid(18), "com.d", issued=0)
    put_profile(kid(19), "com.d", issued=9)
    ready = migration("Ready_20261025-100000", {"signing": {"key": kid(9), "profile": kid(18)}}, done=True)
    record = layout.open(ready.folder)[1] | {"project_signing": "1"}
    layout.write_record(ready, record)
    index.add(ready, record)
    killed = signing.key_dir(kid(6)).parent / f".{kid(6)}.tmp-x"  # a save killed before its rename
    killed.mkdir()
    age(killed)
    fresh = put_key(kid(8))  # a save in progress (a flow between its steps)
    os.utime(signing.key_dir(fresh.kid))
    before = set(ledger())
    signing.sweep_retired()
    assert kept() == ([kid(n) for n in (1, 2, 3, 4, 8, 9)], [kid(n) for n in (11, 12, 14, 15, 17, 18, 19)])
    for n in (5, 6, 7):  # retired with their passwords and ledger names
        assert secret_store.get(f"{signing.KEY_PWD}/{kid(n)}") is None
        assert f"{signing.KEYSTORE_PWD}/{kid(n)}" not in ledger()
    assert before - set(ledger()) == {f"{w}/{kid(n)}" for w in (signing.KEY_PWD, signing.KEYSTORE_PWD)
                                      for n in (5, 6, 7)}

    signing.confirmed(kid(9), kid(11))  # not the current default: nothing
    signing.sweep_retired()
    assert kid(2) in kept()[0]
    signing.confirmed(kid(1), kid(11))
    signing.sweep_retired()
    assert kid(2) not in kept()[0]

    index._path().write_text("{broken")  # unreadable: never taken for "nothing unfinished"
    defaults(kid(1), kid(11))
    signing.sweep_retired()
    assert kid(3) in kept()[0]


def test_from_records_the_given_paths(tmp_path, monkeypatch):
    put_key(kid(1))
    put_profile(kid(11), "com.a")
    given = Given(Path("a.cer"), tmp_path / "a.p12", tmp_path / "a.p7b")
    monkeypatch.chdir(tmp_path)  # a relative answer is recorded absolute
    signing.set_defaults(kid(1), kid(11), given)
    assert signing.state()["from"] == {"cert": str(tmp_path / "a.cer"), "keystore": str(tmp_path / "a.p12"),
                                       "profile": str(tmp_path / "a.p7b")}
    put_profile(kid(12), "com.a")
    signing.set_defaults(pid=kid(12), given=Given(profile=tmp_path / "b.p7b"))
    assert signing.state()["from"] == {"cert": str(tmp_path / "a.cer"), "keystore": str(tmp_path / "a.p12"),
                                       "profile": str(tmp_path / "b.p7b")}
    assert signing.state()["previous"] == {"key": kid(1), "profile": kid(11)}
    config.update(lambda data: data.update(profile_mode="per_app"))
    signing.set_defaults(kid(1), given=Given(tmp_path / "a.cer", tmp_path / "a.p12"))  # the same key again
    assert signing.state()["profile"] is None and signing.state()["from"]["profile"] is None  # no stale default
    put_key(kid(2), leaf="2" * 64)
    signing.set_defaults(kid(2), given=Given(tmp_path / "c.cer", tmp_path / "c.p12"))
    assert signing.state()["profile"] is None and signing.state()["from"]["profile"] is None


def test_an_unproven_previous_survives_more_new_pairs():
    """Two new pairs given before either installed: the last pair known to be there before stays `previous`."""
    def give(n):
        put_key(kid(n), leaf=str(n) * 64)
        put_profile(kid(10 + n), f"com.{n}", leaf=str(n) * 64)

    give(1)
    defaults(kid(1), kid(11))
    give(2)
    signing.set_defaults(kid(2), kid(12))
    give(3)  # given after the sweep above (aged files nobody names are swept)
    signing.set_defaults(kid(3), kid(13))
    assert signing.state()["previous"] == {"key": kid(1), "profile": kid(11)}
    assert kid(1) in kept()[0] and kid(2) not in kept()[0]


def test_per_app_previous_cleared_by_a_working_install():
    """A key alone confirms when the default has no profile; the replaced key goes, the one that installed stays."""
    config.set_value("profile_mode", "per_app")
    for n in (0, 1, 2):
        put_key(kid(n), leaf=str(n) * 64)
    put_profile(kid(11), "com.app", leaf="1" * 64)
    defaults(kid(0))
    signing.set_defaults(kid(1))
    signing.confirmed(kid(1), kid(11))  # an install with K1 and this app's profile worked
    signing.set_defaults(kid(2))
    assert signing.state()["previous"] == {"key": kid(1), "profile": None}
    assert kid(0) not in kept()[0] and kid(1) in kept()[0]
    assert secret_store.get(f"{signing.KEY_PWD}/{kid(0)}") is None
    assert secret_store.get(f"{signing.KEYSTORE_PWD}/{kid(0)}") is None


def test_a_profile_for_another_key_never_becomes_the_default():
    put_key(kid(1), leaf="1" * 64)
    put_profile(kid(12), "com.x", leaf="2" * 64)
    defaults(kid(1))
    try:
        signing.set_defaults(pid=kid(12))
    except signing.SigningSetupError as e:
        assert e.trouble == Trouble("profile_not_cert", {"profile": "debug.p7b"})
    else:
        raise AssertionError("refused")
    assert signing.state()["profile"] is None


def test_choose():
    now = {"bundle": "com.a", "signing": {"key": kid(1), "profile": kid(11)}}
    put_key(kid(1))
    put_profile(kid(11), "com.a")
    put_profile(kid(12), "com.a", days=-1)  # expired
    put_profile(kid(13), "com.a", issued=5)
    put_profile(kid(14), "com.b")
    # no files given to harmonify yet, the pair saved from the customer's own project signs its migration
    assert signing.state() is None and signing.choose(now, ()) == Choice(kid(1), kid(11), "com.a")
    assert signing.choose({"bundle": "com.a"}, ()) == Trouble("files_missing")
    defaults(kid(1), kid(13))
    assert signing.choose(now, ()) == Choice(kid(1), kid(11), "com.a")  # the recorded pair
    expired = now | {"signing": {"key": kid(1), "profile": kid(12)}}
    assert signing.choose(expired, ()) == Choice(kid(1), kid(13), "com.a")  # the default with the same bundle
    defaults(kid(1), kid(14))
    assert signing.choose(expired, ()).problem == "profile_expired"  # another bundle: the recorded pair's problem
    assert signing.choose({"bundle": "com.a"}, ()) == Trouble("other_bundle", {"other": "com.b", "bundle": "com.a"})
    assert signing.choose({}, ()) == Choice(kid(1), kid(14), "com.b")  # nothing recorded: any bundle
    assert signing.choose({"bundle": "com.b"}, ["other"]).problem == "phone_not_in_profile"

    config.update(lambda data: data.update(profile_mode="per_app"))
    assert signing.choose({}, ()).problem == "profile_missing"  # a new migration without its profile
    assert signing.choose({"bundle": "com.a"}, ()) == Choice(kid(1), kid(13), "com.a")  # the newer of two


def test_saved_files_names_never_collide():
    put_key(kid(1), name="debug")
    put_key(kid(2), name="debug", leaf="2" * 64)
    put_profile(kid(11), "com.a", name="debug.cer")
    names = [name for _, name in signing.saved_files()]
    assert names == ["debug.p12", "debug.cer", "debug-2.p12", "debug-2.cer", "debug-3.cer"]



def test_step_11_needs_the_passwords_and_the_fix_line_follows_it(monkeypatch):
    """Step 11 holds only with both passwords stored, and the fix line sends the user to setup until it does."""
    from harmonify.setup import signing_files

    config.config_dir()
    put_key("0" * 16)
    put_profile("1" * 16, "com.x")
    defaults("0" * 16, "1" * 16)
    assert signing_files.holds() and signing.command() == "harmonify config signing_files"
    secret_store.delete(f"{signing.KEYSTORE_PWD}/{'0' * 16}")
    assert not signing_files.holds() and signing.command() == "harmonify setup"

    def locked(name):
        raise secret_store.SecretStoreError("locked")

    monkeypatch.setattr(secret_store, "has", locked)
    assert signing_files.holds()


def made_key(n, name):
    put_key(kid(n), name=name.removesuffix(".p12"))  # keystore_name == name
    f = signing.key_dir(kid(n)) / "key.json"
    f.write_text(json.dumps(json.loads(f.read_text()) | {"made": {"name": name, "on": 0}}))


def test_a_retired_made_key_is_exported_once_and_only_as_the_last_copy(tmp_path, monkeypatch):
    from harmonify import uninstall

    monkeypatch.setattr(host, "downloads_dir", lambda: tmp_path / "dl")
    out = tmp_path / "dl"
    made_key(1, "harmonify-key-20261027-120001.p12")  # retired, the last copy
    made_key(2, "harmonify-key-20261027-120002.p12")  # the default
    made_key(3, "harmonify-key-20261027-120002.p12")  # retired renewal copy of key 2
    defaults(kid(2))

    def keys():
        return sorted(p.name for p in (signing.signing_dir() / "keys").iterdir())

    real = uninstall.save_signing
    monkeypatch.setattr(uninstall, "save_signing", lambda *a: (_ for _ in ()).throw(OSError("full")))
    signing.sweep_retired()
    assert kid(1) in keys() and kid(3) not in keys() and not out.exists()  # copy 3 gone, no export
    monkeypatch.setattr(uninstall, "save_signing", real)
    monkeypatch.setattr(secret_store, "delete",
                        lambda n: (_ for _ in ()).throw(secret_store.SecretStoreError("locked")))
    signing.sweep_retired()
    assert kid(1) in keys() and [p.name for p in out.iterdir()] == ["harmonify-signing"]
    assert (out / "harmonify-signing" / "harmonify-key-20261027-120001.p12").is_file()
    age(signing.key_dir(kid(1)))  # the "exported" write made it look new (GRACE)
    signing.sweep_retired()  # the delete still failing: no second export folder
    assert [p.name for p in out.iterdir()] == ["harmonify-signing"]


def test_an_old_save_whose_profile_cant_be_read_again_matches_either_case_as_before(monkeypatch):
    """An old save with an unreadable .p7b matches device IDs in either case as before, and isn't read again this run."""
    tried = []

    def unreadable(path):
        tried.append(path)
        raise signing.SigningSetupError("not_profile")

    monkeypatch.setattr(signing, "profile_facts", unreadable)
    monkeypatch.setattr(signing, "_read_again", {})
    put_profile("1" * 16, "com.x")
    path = signing.profile_file("1" * 16, ".json")
    old = {k: v for k, v in json.loads(path.read_text()).items() if k != "device_ids"}
    path.write_text(json.dumps({**old, "udids": ["4f1a" + "0" * 60]}))
    for _ in range(2):
        assert signing.saved_profile("1" * 16).udids == {"4f1a" + "0" * 60, "4F1A" + "0" * 60}
    assert len(tried) == 1 and "device_ids" not in json.loads(path.read_text())


def test_a_new_profile_save_keeps_the_lower_case_ids_an_older_harmonify_reads(tmp_path, monkeypatch):
    put_key(kid(1))
    given = tmp_path / "debug.p7b"
    given.write_bytes(b"p7b")
    upper = "4F1A" + "0" * 60
    profile = signing.Profile("3" * 16, "com.x", "debug", frozenset({upper}), signing._utc(0),
                              signing._utc(int(time.time()) + DAY), LEAF, "debug.p7b")
    monkeypatch.setattr(signing, "profile_facts", lambda path: profile)
    signing.save_profile(given, signing.key_facts(kid(1)))
    saved = json.loads(signing.profile_file("3" * 16, ".json").read_text())
    assert (saved["device_ids"], saved["udids"]) == ([upper], [upper.lower()])
    assert signing.saved_profile("3" * 16).udids == {upper}


def test_an_old_save_the_sweep_deleted_doesnt_get_its_facts_back(monkeypatch):
    """Its .p7b gone, an old save read again gains no facts: a later save of the same file would skip the copy."""
    monkeypatch.setattr(signing, "_read_again", {"1" * 16: frozenset({"4F1A" + "0" * 60})})
    put_profile("1" * 16, "com.x")
    path = signing.profile_file("1" * 16, ".json")
    path.write_text(json.dumps({k: v for k, v in json.loads(path.read_text()).items() if k != "device_ids"}))
    signing.profile_file("1" * 16).unlink()
    signing._add_device_ids("1" * 16)
    assert "device_ids" not in json.loads(path.read_text())


def test_giving_a_key_reads_an_old_default_profile_before_the_lock(monkeypatch):
    """Other harmonify commands wait 30 s for the signing lock: an old save's JVM read never runs inside it."""
    held, during = [False], []

    @contextlib.contextmanager
    def lock():
        held[0] = True
        try:
            yield 0
        finally:
            held[0] = False

    def unreadable(path):
        during.append(held[0])
        raise signing.SigningSetupError("not_profile")

    monkeypatch.setattr(signing, "_lock", lock)
    monkeypatch.setattr(signing, "profile_facts", unreadable)
    monkeypatch.setattr(signing, "_read_again", {})
    put_key(kid(1))
    put_key(kid(2))
    put_profile("1" * 16, "com.x")
    path = signing.profile_file("1" * 16, ".json")
    path.write_text(json.dumps({k: v for k, v in json.loads(path.read_text()).items() if k != "device_ids"}
                               | {"udids": ["4f1a" + "0" * 60]}))
    defaults(kid(1), "1" * 16)
    signing.set_defaults(kid=kid(2))
    assert during == [False]
