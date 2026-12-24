import base64
import contextlib
import errno
import hashlib
import json
import socket
import time
import zipfile
from pathlib import Path
from urllib.parse import quote, quote_plus

import pytest

from harmonify.agent.hmfy.locks import lock
from harmonify.devices import account as typing
from harmonify.migration import installs, layout, records, relay
from harmonify.migration.relay import Relay
from harmonify.migration.secrets import Account
from harmonify.signing import Signer
from harmonify.system import files

SERIAL = "SERIAL1"
OK = "[Info]App install path:/data/x.hap msg:install bundle successfully."


class Hdc:
    """Records each call; answers from a script: command -> text, or a list of texts used in turn."""

    def __init__(self, **script):
        self.script, self.calls = script, []

    def __call__(self, *args):
        self.calls.append(args)
        out = self.script.get(args[0], "")
        return out.pop(0) if isinstance(out, list) else out

    def made(self, command):
        return [c for c in self.calls if c[0] == command]


def listing(*bundles):
    return "ID: 100:\n" + "".join(f"\t{b}\n" for b in bundles)


def make_hap(path, bundle, min_api=60001021):
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("module.json", json.dumps({"app": {"bundleName": bundle, "minAPIVersion": min_api}}))
    return path


@pytest.fixture
def work(tmp_path, monkeypatch):
    def fake_sign(s, unsigned, out):
        out.write_bytes(unsigned.read_bytes())
        return True, ""

    monkeypatch.setattr(relay.hap_install, "sign", fake_sign)
    m = layout.Migration(tmp_path / "App_20261024-153010")
    make_hap(m.work / "migrated/entry/build/default/outputs/default/entry-default-unsigned.hap", "com.x")
    return m


def make_relay(tmp_path, work, hdc, bundle="com.x", **kw):
    signer = Signer("a", tmp_path / "c", tmp_path / "k", tmp_path / "p", "Secret123!", "Store4567!")
    logs = []
    kw.setdefault("lock_path", tmp_path / "locks/phone.lock")
    r = Relay(work, signer, bundle, logs.append, serial=SERIAL, hdc=hdc, **kw)
    return r, logs


def test_parse_refuses():
    allowed = {"tok": frozenset({"install", "fresh"})}
    for line in (b'{"token": "bad", "request": "install"}', '{"token": "tökén", "request": "install"}'.encode(),
                 b'{"token": "tok", "request": "install", "x": 1}', b'{"token": "tok"}',
                 b'{"token": "tok", "request": "rm"}', b"GET / HTTP/1.1\r\n", b"\xff\xfe{", b"[]"):
        assert relay.parse(line, allowed) is None, line
    assert relay.parse(b'{"token": "tok", "request": "install"}\n', allowed) == ("install", {})
    allowed = {"tok": frozenset({"install", "fresh", "as-update", "check-devices"})}
    h = "ab" * 32
    for built in ("ab" * 31, "AB" * 32, h + "\n", 7, None):
        assert relay.parse(json.dumps({"token": "tok", "request": "install", "built": built}).encode(), allowed) is None
    assert relay.parse(json.dumps({"token": "tok", "request": "check-devices", "built": h}).encode(), allowed) is None
    for name in ("install", "fresh", "as-update"):
        assert relay.parse(json.dumps({"token": "tok", "request": name, "built": h}).encode(), allowed) == (name, {"built": h})


def test_success_records(tmp_path, work):
    hdc = Hdc(shell=listing("com.other"), install=OK)
    r, _ = make_relay(tmp_path, work, hdc)
    assert r.handle("install") == (True, "")
    assert installs.ours("harmonyos", SERIAL, "com.x", "")
    assert len(r.hap) == 64  # the build's sha256, for the install record


@pytest.mark.parametrize(("code", "said", "problem"), [
    ("9568322", "signature verification failed due to not trusted app source.", "install_refused"),
    ("9568257", "fail to verify pkcs7 file.", "install_refused"),
    ("9568423", "Failed to install the HAP because the device is unauthorized, make sure the UDID of your device is "
                "configured in the signing profile.", "phone_not_in_profile")], ids=["9568322", "9568257", "9568423"])
def test_fail_text_with_exit_0(tmp_path, work, monkeypatch, code, said, problem):
    """A refusal printed with exit 0 fails the install, each signing code pauses the run; 9568423 is an unlisted phone."""
    from harmonify.devices import matching

    monkeypatch.setattr(matching, "udid", lambda serial: "a" * 64)
    hdc = Hdc(shell=listing(), install=f"[Fail]Error while Deploy Hap msg:error: failed to install bundle. "
                                       f"code:{code} error: {said}")
    r = make_relay(tmp_path, work, hdc)[0]
    ok, text = r.handle("install")
    assert not ok and code in text
    assert r.signing_problem is not None and r.signing_problem.problem == problem
    assert not installs.ours("harmonyos", SERIAL, "com.x", "")


def test_present_unrecorded_refused(tmp_path, work):
    hdc = Hdc(shell=listing("com.x"), install=OK)
    r = make_relay(tmp_path, work, hdc)[0]
    ok, text = r.handle("fresh")
    assert not ok and text.startswith("the phone has an app com.x that harmonify can't confirm it installed; harmonify pauses")
    assert not hdc.made("install") and not hdc.made("uninstall")
    assert r.events.get_nowait() == ("replace", {"kind": "harmonyos", "serial": SERIAL, "app": "com.x"})


def test_downgrade_recorded_retries(tmp_path, work):
    installs.remember("harmonyos", SERIAL, "com.x", "App", "1792842339774")  # proven: the same time on the phone
    dump = '"updateTime": 1792842339774,'
    hdc = Hdc(shell=[listing("com.x"), dump, listing(), dump], install=[  # the app list again after the uninstall
        "[Fail] msg:error: failed to install bundle. code:9568263 error: install version downgrade", OK])
    r = make_relay(tmp_path, work, hdc)[0]
    assert r.handle("install") == (True, "")
    assert hdc.made("uninstall") == [("uninstall", "com.x")]
    assert r.new  # uninstalled first, its permissions reset: the run's phones are told
    assert len(hdc.made("install")) == 2


def test_sign_info_inconsistent_no_uninstall(tmp_path, work):
    installs.remember("harmonyos", SERIAL, "com.x", "App", "")
    hdc = Hdc(shell=listing("com.x"),
              install="[Fail] msg:error: failed to install bundle. code:9568332 error: install sign info inconsistent")
    ok, text = make_relay(tmp_path, work, hdc)[0].handle("install")
    assert not ok and text.startswith("signing failed (harmonify's signing setup")
    assert not hdc.made("uninstall")


def test_no_success_text_not_recorded(tmp_path, work):
    hdc = Hdc(shell=listing(), install="")
    ok, text = make_relay(tmp_path, work, hdc)[0].handle("install")
    assert not ok and text.startswith("the phone gave no clear install result")
    assert not installs.ours("harmonyos", SERIAL, "com.x", "")


def test_unreadable_hap(tmp_path, work):
    (work.work / "migrated/entry/build/default/outputs/default/entry-default-unsigned.hap").write_bytes(b"not a zip")
    hdc = Hdc(shell=listing(), install=OK)
    assert make_relay(tmp_path, work, hdc)[0].handle("install") == (False, relay.UNREADABLE)
    assert not hdc.calls


def test_a_full_signing_folder_is_said_as_such_never_build_again(tmp_path, work, monkeypatch):
    """A HAP the private signing folder has no room for says so; "build again" would fill it again."""
    from harmonify.migration import hap_install

    def full(*a, **k):
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(hap_install, "copy_regular", full)
    hdc = Hdc(shell=listing(), install=OK)
    ok, text = make_relay(tmp_path, work, hdc)[0].handle("install")
    assert not ok and text.startswith(hap_install.NO_ROOM) and "build again" not in text
    assert not hdc.calls


def test_bundle_mismatch_refused(tmp_path, work):
    make_hap(work.work / "migrated/entry/build/default/outputs/default/entry-default-unsigned.hap", "com.example.notes")
    hdc = Hdc(shell=listing(), install=OK)
    ok, text = make_relay(tmp_path, work, hdc)[0].handle("install")
    assert not ok and "replace com.example.notes with com.x everywhere in migrated/" in text
    assert not hdc.calls


@pytest.mark.symlinks
def test_hap_outside_migrated_ignored(tmp_path, work):
    hap = work.work / "migrated/entry/build/default/outputs/default/entry-default-unsigned.hap"
    outside = make_hap(tmp_path / "elsewhere.hap", "com.x")
    hap.unlink()
    hap.symlink_to(outside)
    hdc = Hdc(shell=listing(), install=OK)
    ok, text = make_relay(tmp_path, work, hdc)[0].handle("install")
    assert not ok and text == "no unsigned .hap: run hmfy build first"
    assert not hdc.calls


def test_reply_masked(tmp_path, work, monkeypatch):
    monkeypatch.setattr(relay.hap_install, "sign", lambda s, unsigned, out: (False, "bad pwd Secret123!"))
    r, logs = make_relay(tmp_path, work, Hdc(shell=listing(), install=OK))
    reply = json.loads(r.reply(b'{"token": "%s", "request": "install"}\n' % r.token.encode()))
    assert reply["ok"] is False and "******" in reply["text"] and "Secret123!" not in reply["text"]
    assert logs and "Secret123!" not in logs[0]


def test_config_error_still_replies(tmp_path, work, monkeypatch):
    def no_java(s, unsigned, out):
        raise relay.config.ConfigError("Java not found: set java_home in config.json")

    monkeypatch.setattr(relay.hap_install, "sign", no_java)
    r, _ = make_relay(tmp_path, work, Hdc(shell=listing(), install=OK))
    reply = json.loads(r.reply(b'{"token": "%s", "request": "install"}\n' % r.token.encode()))
    assert reply["ok"] is False and "set java_home" in reply["text"]


def test_app_list_unreadable_refused(tmp_path, work):
    hdc = Hdc(shell="[Fail]connect failed", install=OK)
    ok, text = make_relay(tmp_path, work, hdc)[0].handle("install")
    assert not ok and text.startswith("couldn't read the phone's app list")
    assert not hdc.made("install") and not hdc.made("uninstall")


def test_busy_reply(tmp_path, work):
    (tmp_path / "locks").mkdir()
    hdc = Hdc(shell=listing(), install=OK)
    with lock(tmp_path / "locks/phone.lock", "someone else"):
        ok, text = make_relay(tmp_path, work, hdc, lock_wait=0.1)[0].handle("install")
    assert ok is False and text.startswith("BUSY")
    assert not hdc.calls


def test_socket_roundtrip(tmp_path, work):
    r, logs = make_relay(tmp_path, work, Hdc(shell=listing(), install=OK))
    port = r.start()
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=5) as c:
            c.sendall(json.dumps({"token": r.token, "request": "install"}).encode() + b"\n")
            assert json.loads(c.makefile("rb").readline()) == {"ok": True, "text": ""}
        with socket.create_connection(("127.0.0.1", port), timeout=5) as c:
            c.sendall(b"GET / HTTP/1.1\r\n\r\n")
            assert c.recv(100) == b""
    finally:
        r.stop()
    assert logs == ["request install: INSTALLED", "request refused"]


def test_no_second_socket_binds_the_relay_port(tmp_path, work):
    """On Windows no second socket can bind the relay's port, so another account can't take the agent's requests."""
    r, _ = make_relay(tmp_path, work, Hdc(shell=listing(), install=OK))
    port = r.start()
    try:
        with socket.socket() as other:
            other.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            with pytest.raises(OSError):
                other.bind(("127.0.0.1", port))
    finally:
        r.stop()


def ask(r, name):
    return r.reply(json.dumps({"token": r.token, "request": name}).encode() + b"\n")


def test_emulator_requests_only_when_given(tmp_path, work):
    calls = []
    r, logs = make_relay(tmp_path, work, Hdc(), emulator=lambda: calls.append("start") or (True, "ready"),
                         emulator_stop=lambda: calls.append("stop") or (False, "not this run's"))
    assert json.loads(ask(r, "emulator")) == {"ok": True, "text": "ready"}
    assert json.loads(ask(r, "emulator-stop")) == {"ok": False, "text": "not this run's"}
    assert calls == ["start", "stop"]
    assert not any("INSTALL" in line for line in logs)
    plain, _ = make_relay(tmp_path, work, Hdc())
    assert ask(plain, "emulator") == "" and ask(plain, "emulator-stop") == ""


def test_refuse_ends_a_request_waiting_for_the_phone(tmp_path, work):
    from test_locks import hold

    holder = hold(tmp_path / "locks/phone.lock")
    r, _ = make_relay(tmp_path, work, Hdc(shell=listing(), install=OK), lock_wait=30)
    port = r.start()
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=10) as c:
            c.sendall(json.dumps({"token": r.token, "request": "install"}).encode() + b"\n")
            time.sleep(0.5)  # the request is waiting for the phone lock
            start = time.monotonic()
            r.refuse()
            assert json.loads(c.makefile("rb").readline()) == {"ok": False, "text": "stopping"}
            assert time.monotonic() - start < 2
    finally:
        r.stop()
        holder.kill()
        holder.wait()


def test_raised_minimum_refused(tmp_path, work):
    # a build-file change that raises the lowest version would hide every unguarded newer call: never installed
    make_hap(work.work / "migrated/entry/build/default/outputs/default/entry-default-unsigned.hap", "com.x", 60101024)
    r, _ = make_relay(tmp_path, work, Hdc(shell=listing(), install=OK))
    ok, text = r.handle("install")
    assert not ok and "lowest version must stay API 21" in text


def test_install_request_recorded(tmp_path, work, monkeypatch):
    from harmonify.migration import records

    work.sessions.mkdir(parents=True)
    new = []  # each install that went in where the app wasn't is told to the run's phones (its permissions reset)
    r, _ = make_relay(tmp_path, work, Hdc(shell=listing(), install=OK), installed=new.append)
    ask(r, "install")
    r.handle = lambda name: (False, "boom")
    ask(r, "install")
    del r.handle
    r.hdc = Hdc(shell=listing("com.x"), install=OK)
    ask(r, "install")  # an update of harmonify's own install: the same app, never told
    assert [x["ok"] for x in records.read(work) if x["type"] == "install"] == [True, False, True]
    assert new == ["harmonyos"]
    monkeypatch.setattr(r, "handle", lambda name: (False, "boom"))
    n = len(records.read(work))
    em, _ = make_relay(tmp_path, work, Hdc(), emulator=lambda: (True, "ready"))
    ask(em, "emulator")
    assert len(records.read(work)) == n
    monkeypatch.setattr(records, "append", lambda *a, **k: 1 / 0)
    assert json.loads(ask(r, "install")) == {"ok": False, "text": "boom"}


class Phone:
    """A recording hdc or adb: each call's argv, and the bytes and folder of each file sent or pushed."""

    def __init__(self, front=""):
        self.calls, self.pushed, self.front = [], [], front

    def __call__(self, *args):
        self.calls.append(args)
        if args[:2] == ("file", "send") or args[0] == "push":
            local = Path(args[-2])
            self.pushed.append((local.read_bytes(), local.parent))
            return "FileTransfer finish, Size:12, File count = 1" if args[0] == "file" else "1 file pushed, 0 skipped."
        return self.front if "dump" in args or "dumpsys" in args else ""


def test_the_test_account_never_reaches_a_command_line(tmp_path, work):
    """The test account is only in the file pushed to the phone, never in argv, the reply or the record."""
    work.records.mkdir(parents=True)
    password = 'p%sA b"\\$x%s'
    hdc, adb = Phone("  bundle name [com.example.login]\n    state #FOREGROUND"), Phone()
    r, logs = make_relay(tmp_path, work, hdc, accounts=[Account("tester@example.com", password)], source=lambda: "SER2", adb=adb)

    def ask(**args):
        line = json.dumps({"token": r.token, "request": "type-account", **args}) + "\n"
        return r.reply(line.encode())

    forms = {password, json.dumps(password)[1:-1], quote(password, safe=""), quote_plus(password),
             base64.b64encode(f"tester@example.com:{password}".encode()).decode()}
    assert json.loads(ask(phone="harmonyos", field="password", x=100, y=200)) == {
        "ok": True, "text": "typed the test account's password"}
    assert json.loads(ask(phone="android", field="password")) == {
        "ok": True, "text": "typed the test account's password"}
    assert [b for b, _ in hdc.pushed] == [password.encode()]
    assert [b for b, _ in adb.pushed] == [b'p%\nsA b"\\$x%\ns\n']
    argv = " ".join(" ".join(c) for c in hdc.calls + adb.calls)
    assert not any(f in argv for f in forms) and not any(d.exists() for _, d in hdc.pushed + adb.pushed)
    saved = (work.records / records.RECORDS).read_text() + "\n".join(logs)
    assert not any(f in saved for f in forms)
    assert [(a["phone"], a["serial"], a["app"], a["ok"]) for a in records.read(work) if a["type"] == "account"] == [
        ("harmonyos", SERIAL, "com.example.login", True), ("android", "SER2", "", True)]

    for bad in ({"phone": "harmonyos", "field": "password", "x": 1, "y": 2, "z": 3},
                {"phone": "harmonyos", "field": "pin", "x": 1, "y": 2}, {"phone": "harmonyos", "field": "user", "x": True,
                                                                         "y": 2},
                {"phone": "android", "field": "user", "x": 1, "y": 2}, {"phone": "harmonyos", "field": "user"}):
        assert ask(**bad) == "", bad

    r.accounts = []
    assert json.loads(ask(phone="android", field="user"))["text"].startswith("no test account was given")
    assert records.read(work)[-1] | {"t": ""} == {"t": "", "type": "account", "phone": "android", "serial": "SER2",
                                                  "field": "user", "app": "", "ok": False}
    r.accounts, pushes = [Account("tester@example.com", "pässword")], len(adb.pushed)
    assert json.loads(ask(phone="android", field="password"))["ok"] is False and len(adb.pushed) == pushes
    r.accounts, typed = [Account("demo", "")], len(records.read(work))  # a login with no password
    for phone in ({"phone": "harmonyos", "x": 1, "y": 2}, {"phone": "android"}):
        reply = json.loads(ask(field="password", **phone))
        assert reply["ok"] is True and "no password" in reply["text"]
    assert len(adb.pushed) == pushes and len(records.read(work)) == typed  # nothing typed, nothing recorded as typed
    assert json.loads(ask(phone="android", field="user")) == {"ok": True, "text": "typed the test account's user name"}
    r._source = lambda: ""  # a source-only run has no device to sign in on: never "sign in"
    assert json.loads(ask(phone="android", field="password")) == {"ok": False, "text": relay.NO_SOURCE}
    hdc.calls.clear()
    (work.work / ".harmonify").mkdir(parents=True)
    (work.work / ".harmonify/hm_ui.json").write_text('{"text": "tester@example.com"}')
    typing.remove_leftovers(hdc, adb, work.work)  # the finish: what a kill or the screen dumps left
    assert hdc.calls == [("shell", "rm -f /data/local/tmp/harmonify-account-*; rm -f /data/local/tmp/hm_ui.json")]
    assert adb.calls[-1] == ("shell", "rm -f /data/local/tmp/harmonify-account-*; rm -f /sdcard/hm_src_ui.xml")
    assert not (work.work / ".harmonify/hm_ui.json").exists()


def test_signing_checked_before_signing(tmp_path, work, monkeypatch):
    """A phone not in the profile is SIGN_FAILED before hap-sign-tool runs; a good install confirms the pair."""
    from harmonify import signing
    from harmonify.devices import matching

    from test_signing_store import defaults, put_key, put_profile

    put_key("0" * 16)
    put_profile("1" * 16, "com.x", udids=["b" * 64])
    defaults("0" * 16, "1" * 16, previous={"key": "2" * 16, "profile": "3" * 16})
    choice = signing.choose({"bundle": "com.x", "signing": {"key": "0" * 16, "profile": "1" * 16}}, ())
    signed = []
    monkeypatch.setattr(relay.hap_install, "sign", lambda s, unsigned, out: signed.append(out) or (True, ""))
    monkeypatch.setattr(matching, "udid", lambda serial: "a" * 64)
    r, _ = make_relay(tmp_path, work, Hdc(shell=listing(), install=OK), choice=choice)
    ok, text = r.handle("install")
    assert not ok and text.startswith(relay.SIGN_FAILED) and signed == []
    assert r.signing_problem == signing.Trouble("phone_not_in_profile", {"udid": "a" * 64, "serial": SERIAL})

    monkeypatch.setattr(matching, "udid", lambda serial: "b" * 64)
    r, _ = make_relay(tmp_path, work, Hdc(shell=listing(), install=OK), choice=choice)
    assert r.handle("install") == (True, "") and r.signing_problem is None
    assert signing.state()["previous"] is None


def _post(box, name, obj):
    tmp = box.requests / f".{name}"
    tmp.write_text(obj if isinstance(obj, str) else json.dumps(obj), encoding="utf-8")
    tmp.rename(box.requests / name)


def _reply(box, name, timeout=10):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        try:
            return json.loads((box.replies / name).read_text(encoding="utf-8"))
        except (FileNotFoundError, PermissionError):  # Windows: a reply just renamed in can't be opened for a moment
            pass
        time.sleep(0.05)
    raise AssertionError(f"no reply to {name}")


@pytest.mark.symlinks
def test_a_mailbox_starts_in_a_fresh_install_whose_relay_folder_isnt_made_yet(tmp_path, work):
    """A run pins harmonify-data first (agent_loop); its relay/ is made by the mailbox's own start."""
    r, _ = make_relay(tmp_path, work, Hdc())
    work.data.mkdir(parents=True, exist_ok=True)
    with files.pinning(work.data):
        box = relay.Mailbox(r, work.data / "relay", lambda argv: (0, ""))
        box.start()
        box.stop()
        assert box.requests.is_dir() and box.replies.is_dir()


def test_mailbox_refuses_links_big_files_wrong_tokens_and_undeclared_commands(tmp_path, work):
    r, _ = make_relay(tmp_path, work, Hdc())
    ran = []
    box = relay.Mailbox(r, work.folder / "harmonify-data/relay", lambda argv: (ran.append(argv), (0, ""))[1])
    box.start()
    try:
        good = {"token": r.token, "request": "run", "args": ["ui"]}
        outside = tmp_path / "outside.json"
        outside.write_text(json.dumps(good), encoding="utf-8")
        (box.requests / "link.json").symlink_to(outside)
        _post(box, "big.json", {**good, "pad": "x" * 70_000})
        _post(box, "token.json", {**good, "token": "not-the-token"})
        _post(box, "own.json", {**good, "args": ["src-install"]})  # harmonify's own, never the agent's
        _post(box, "build.json", {**good, "args": ["build"]})  # runs in the sandbox, never forwarded
        for name in ("link.json", "big.json", "token.json", "own.json", "build.json"):
            assert _reply(box, name) == {"ok": False, "text": "refused"}, name
        assert not ran and outside.exists()
        assert not list(box.requests.iterdir())  # answered requests are deleted
    finally:
        box.stop()


def test_mailbox_forwards_a_device_command_masked(tmp_path, work, monkeypatch):
    from harmonify.agent.hmfy import harmonyos

    r, _ = make_relay(tmp_path, work, Hdc())
    ran = []
    box = relay.Mailbox(r, work.folder / "harmonify-data/relay",
                        lambda argv: (ran.append(argv), (3, "key Secret123! shown"))[1])
    box.start()
    try:
        monkeypatch.setattr(harmonyos, "MAILBOX", f"{box.folder} {r.token}")
        reply = harmonyos.mailbox({"request": "run", "args": ["screenshot", "x.png"]}, timeout=10)
    finally:
        box.stop()
    assert ran == [["screenshot", "x.png"]]
    assert reply == {"code": 3, "out": "key ****** shown"}


def test_mailbox_waits_out_a_file_windows_holds_a_moment(tmp_path, work, monkeypatch):
    """A request Windows holds a moment after its rename is read on a later pass, never refused."""
    import builtins

    from harmonify.agent.hmfy import harmonyos

    r, _ = make_relay(tmp_path, work, Hdc())
    box = relay.Mailbox(r, work.folder / "harmonify-data/relay", lambda argv: (0, "ok"))
    real_read, refused = box._read, {"request": 2, "reply": 2}

    def read(name):
        if refused["request"]:
            refused["request"] -= 1
            raise PermissionError(13, "held a moment", name)
        return real_read(name)

    def held_open(path, *args, **kwargs):
        f = builtins.open(path, *args, **kwargs)  # refused only once it is there: no race with the rename
        if "replies" in str(path) and refused["reply"]:
            f.close()
            refused["reply"] -= 1
            raise PermissionError(13, "held a moment", str(path))
        return f

    monkeypatch.setattr(box, "_read", read)
    monkeypatch.setattr(harmonyos, "open", held_open, raising=False)
    box.start()
    try:
        monkeypatch.setattr(harmonyos, "MAILBOX", f"{box.folder} {r.token}")
        reply = harmonyos.mailbox({"request": "run", "args": ["screenshot", "x.png"]}, timeout=10)
    finally:
        box.stop()
    assert reply == {"code": 0, "out": "ok"} and refused == {"request": 0, "reply": 0}


def test_mailbox_refuses_a_request_it_still_cant_read(tmp_path, work, monkeypatch):
    """A request still unreadable past a rename's moment, or dated ahead, is answered "refused" and deleted."""
    import os

    r, _ = make_relay(tmp_path, work, Hdc())
    box = relay.Mailbox(r, work.folder / "harmonify-data/relay", lambda argv: (0, "ok"))

    def read(name):
        raise PermissionError(13, "refused for good", name)

    monkeypatch.setattr(box, "_read", read)
    box.start()
    try:
        for name, shift in (("old.json", -60), ("ahead.json", 3600)):
            _post(box, name, {"token": r.token, "request": "run", "args": ["ui"]})
            t = time.time() + shift
            os.utime(box.requests / name, (t, t))
            assert _reply(box, name) == {"ok": False, "text": "refused"}
            assert not (box.requests / name).exists()
    finally:
        box.stop()


def test_mailbox_answers_even_when_harmonify_fails(tmp_path, work):
    """A forward that raises still gets a reply (code 1), so the agent's command never waits out its timeout."""
    r, _ = make_relay(tmp_path, work, Hdc())

    def broken(argv):
        raise OSError("no such program")

    box = relay.Mailbox(r, work.folder / "harmonify-data/relay", broken)
    box.start()
    try:
        _post(box, "x.json", {"token": r.token, "request": "run", "args": ["ui"]})
        got = _reply(box, "x.json")
    finally:
        box.stop()
    assert got["code"] == 1 and "no such program" in got["out"] and got["ok"] is False


def _line(token, request, **more):
    return (json.dumps({"token": token, "request": request, **more}) + "\n").encode()


@pytest.mark.symlinks
def test_build_fix_token_asks_only_its_build_and_is_revoked(tmp_path, work):
    """The build-fix token may ask only its two build requests, the main token never those; after revoke, nothing."""
    r, _ = make_relay(tmp_path, work, Hdc(), emulator=lambda: (True, "up"))
    asked = []
    token = r.open_build(lambda name: (asked.append(name), (True, "BUILD OK"))[1])
    assert json.loads(r.reply(_line(token, "android-build"))) == {"ok": True, "text": "BUILD OK"}
    assert json.loads(r.reply(_line(token, "android-build-wait")))["ok"] is True
    for refused in (_line(token, "install"), _line(token, "fresh"), _line(token, "emulator"),
                    _line(token, "type-account", phone="android", field="user"), _line(r.token, "android-build"),
                    _line(token, "android-build", extra=1)):
        assert r.reply(refused) == "", refused
    box = relay.Mailbox(r, work.folder / "harmonify-data/relay-build")
    box.start()
    try:
        _post(box, "a.json", {"token": token, "request": "android-build"})
        assert _reply(box, "a.json")["ok"] is True
        outside = tmp_path / "outside.json"
        outside.write_text(json.dumps({"token": token, "request": "android-build"}), encoding="utf-8")
        (box.requests / "link.json").symlink_to(outside)
        _post(box, "run.json", {"token": token, "request": "run", "args": ["ui"]})
        for name in ("link.json", "run.json"):
            assert _reply(box, name) == {"ok": False, "text": "refused"}, name
        r.revoke(token)
        _post(box, "late.json", {"token": token, "request": "android-build"})
        assert _reply(box, "late.json") == {"ok": False, "text": "refused"}
    finally:
        box.stop()
    assert r.reply(_line(token, "android-build")) == ""
    assert asked == ["android-build", "android-build-wait", "android-build"]


def test_hmfy_build_from_a_sandbox_asks_harmonify_and_names_nothing(tmp_path, work):
    """Under a sandbox `hmfy build` asks harmonify, which alone knows what to build; a request naming anything fails."""
    r, _ = make_relay(tmp_path, work, Hdc(), emulator=lambda: (True, "up"))
    assert r.reply(_line(r.token, "harmonyos-build")) == ""
    asked = []
    r.open_hm_build(lambda name: (asked.append(name), (True, "BUILD OK"))[1])
    build_fix = r.open_build(lambda name: (True, "BUILD OK"))
    assert json.loads(r.reply(_line(r.token, "harmonyos-build"))) == {"ok": True, "text": "BUILD OK"}
    assert json.loads(r.reply(_line(r.token, "harmonyos-build-wait")))["ok"] is True
    for refused in (_line(r.token, "harmonyos-build", folder="/"), _line(r.token, "harmonyos-build", args=["x"]),
                    _line(build_fix, "harmonyos-build")):
        assert r.reply(refused) == "", refused
    assert asked == ["harmonyos-build", "harmonyos-build-wait"]


def test_a_harmonyos_build_past_the_wait_is_waited_for_never_built_twice():
    """A build past its wait is waited for and never started twice."""
    import threading

    from harmonify.migration import build_fix

    starts, release = [], threading.Event()

    def slow():
        starts.append(1)
        release.wait(10)
        return True, "BUILD OK"

    svc = build_fix.BuildService(slow, wait=0.05, tool="hmfy")
    ok, text = svc.request("harmonyos-build")
    assert not ok and text.endswith("Run hmfy build wait.")
    release.set()
    assert svc.request("harmonyos-build-wait") == (True, "BUILD OK") and starts == [1]


def test_a_long_build_outlives_the_wait_and_the_killed_launcher(tmp_path, work, monkeypatch):
    """A long build outlives the wait and the killed launcher; a second build joins it and `wait` gives its result."""
    import os
    import subprocess
    import sys

    from harmonify.migration import build_fix

    starts = []

    def slow():
        starts.append(1)
        time.sleep(3)
        return True, "BUILD OK\nFull output: .harmonify/build-output.txt"

    svc = build_fix.BuildService(slow, wait=1)
    r, _ = make_relay(tmp_path, work, Hdc())
    token = r.open_build(svc.request)
    port = r.start()
    try:
        # SYSTEMROOT: Windows' Python can't open a socket without it
        env = {k: v for k, v in os.environ.items() if k in ("PATH", "HOME", "LANG", "SYSTEMROOT")} | {
            "HARMONIFY_RELAY": f"{port} {token}", "HARMONIFY_BUILD_COPY": str(tmp_path)}

        def tool(*args):
            return subprocess.run([sys.executable, "-m", "harmonify.agent.buildfix", *args], env=env, cwd=tmp_path,
                                  capture_output=True, text=True, timeout=60)

        first = tool("build")
        assert first.returncode == 1 and first.stdout.startswith("BUILD RUNNING: still building (0 min)")
        killed = subprocess.Popen([sys.executable, "-m", "harmonify.agent.buildfix", "build"], env=env, cwd=tmp_path,
                                  stdout=subprocess.DEVNULL)
        time.sleep(0.5)
        killed.kill()
        killed.wait()
        for _ in range(10):
            if (done := tool("wait")).returncode == 0:
                break
        assert done.stdout.startswith("BUILD OK") and starts == [1]
    finally:
        r.stop()


def test_check_devices(tmp_path, work, monkeypatch):
    """check-devices looks at harmonify's own phones and replies at once; a request with another key is refused."""
    import os
    import queue
    import subprocess
    import sys

    from harmonify.agent.hmfy.settings import hm_lock
    from harmonify.devices import phone_state
    from harmonify.devices.matching import Device

    real_check = phone_state.check
    events = queue.SimpleQueue()
    phones = [(Device("harmonyos", SERIAL, "Connected"), tmp_path / "hm.lock"), (Device("android", "A1", "device"),
                                                                              tmp_path / "a1.lock")]
    r, logs = make_relay(tmp_path, work, Hdc(), events=events, devices=lambda: phones)
    seen = []
    monkeypatch.setattr(phone_state, "check", lambda d, **kw: seen.append(d.serial) or (
        "pin" if d.kind == "harmonyos" else "locked"))
    ask = {"token": r.token, "request": "check-devices"}
    never = 'Never tap a lock screen or a PIN pad; leave the rows open: a later session checks them after the unlock.'
    assert json.loads(r.reply((json.dumps(ask) + "\n").encode())) == {"ok": True, "text": (
        "harmonify: the HarmonyOS phone is locked with a PIN; harmonify pauses the migration until the user unlocks "
        f"it. {never} This session ends.\n"
        "harmonify: the Android phone may be locked (harmonify can't read its lock on this phone); harmonify pauses "
        f"the migration until the user unlocks it. {never} This session ends.")}
    assert events.get_nowait() == ("pin", {"kind": "harmonyos", "serial": SERIAL})
    assert events.get_nowait() == ("locked", {"kind": "android", "serial": "A1"}) and events.empty()
    assert seen == [SERIAL, "A1"]
    assert r.reply((json.dumps(ask | {"serial": "X"}) + "\n").encode()) == "" and seen == [SERIAL, "A1"]

    if os.name == "nt":  # the stand-in hdc is a shell script
        return
    tools = tmp_path / "tools"
    hdc = tools / "sdk/default/openharmony/toolchains/hdc"
    hdc.parent.mkdir(parents=True)
    hdc.write_text("#!/bin/sh\nexit 0\n")  # no picture, ever
    hdc.chmod(0o700)
    # a port no hdc server listens on: the stand-in is used, never a real server. Held bound (never listening) to the
    # end: closed, the relay's own server below could be given the same port and look like another program's hdc
    held = socket.socket()
    held.bind(("127.0.0.1", 0))
    port = held.getsockname()[1]
    monkeypatch.setattr(phone_state, "check", real_check)
    monkeypatch.setattr(phone_state, "look", lambda d: phone_state.State(False, True))  # dark and locked
    monkeypatch.setattr(phone_state, "wake_unlock", lambda d: phone_state.State(True, False))
    # a short lock wait: a tool that asked while holding the lock gets "fine" (BUSY), not "woke", so the stderr check
    # below fails at once; a time limit would also count the subprocess's start, which on a slow runner passed 5 s
    r, _ = make_relay(tmp_path, work, Hdc(), lock_wait=2, devices=lambda: [(Device("harmonyos", SERIAL, "Connected"),
                                                                           hm_lock(SERIAL))])
    r.start()
    try:
        env = os.environ | {"HARMONIFY_SDK_HOME": str(tools), "HARMONIFY_SERIAL": SERIAL, "OHOS_HDC_SERVER_PORT":
                            str(port), "HARMONIFY_RELAY": f"{r._server.server_address[1]} {r.token}"}
        (work.work / "screenshots").mkdir()
        out = subprocess.run([sys.executable, "-I", "-m", "harmonify.agent.hmfy", "screenshot", "screenshots/a.jpeg"],
                             cwd=work.work, env=env, capture_output=True, text=True, timeout=20)
    finally:
        r.stop()
        held.close()
    assert out.returncode == 1 and out.stderr.splitlines()[-2:] == [
        "screenshot failed: the phone returned no picture (is the screen on?)",
        "harmonify: the HarmonyOS phone's screen was off or locked; harmonify woke and unlocked it. Run the command "
        "again."], out.stderr


def test_the_tool_learns_the_source_device_from_the_run(tmp_path, work, monkeypatch):
    """Codex's commands have no session bus, so hmfy can't see harmonify's emulator unit: the run names the device."""
    import os
    import subprocess
    import sys

    monkeypatch.setattr(relay.source_emulator, "booted", lambda: "emulator-5580")
    r, logs = make_relay(tmp_path, work, Hdc())
    r.start()
    try:
        env = {k: v for k, v in os.environ.items() if not k.startswith("HARMONIFY_") or k == "HARMONIFY_CONFIG_DIR"}
        env = {k: v for k, v in env.items() if k not in ("DBUS_SESSION_BUS_ADDRESS", "XDG_RUNTIME_DIR")}
        out = subprocess.run([sys.executable, "-I", "-m", "harmonify.agent.hmfy", "src-device"], cwd=tmp_path,
                             env=env | {"HARMONIFY_RELAY": f"{r.port()} {r.token}"}, capture_output=True, text=True,
                             timeout=60)
    finally:
        r.stop()
    assert (out.returncode, out.stdout) == (0, "emulator (emulator-5580)\n"), out.stdout + out.stderr
    assert logs == []  # asked by every command on the Android device: never logged


def test_a_run_without_an_android_device_says_so(tmp_path, work):
    """A source-only run tells the tool to compare with the source code, never handing it an empty serial."""
    r, _ = make_relay(tmp_path, work, Hdc(), source=lambda: "", accounts=[Account("tester@example.com", "pw")])
    said = "this migration has no Android device: compare with the source code"
    assert r.source_device() == (False, said)
    assert r.type_account("android", "user", 0, 0) == (False, said)  # not a handler thread ended by the empty serial


def test_a_source_command_uses_the_device_the_run_names(tmp_path, work, monkeypatch):
    """src-launch never looks for harmonify's emulator itself: it asks, has the run start it, and drives that one."""
    import subprocess

    from harmonify.agent.hmfy import android, harmonyos
    from harmonify.devices import emulator
    from harmonify.system import processes

    def no_lookup(*a, **kw):
        raise AssertionError("the tool looked for harmonify's emulator itself")

    monkeypatch.setattr(processes, "emulator_ports", no_lookup)
    monkeypatch.setattr(emulator, "emulator_ports", no_lookup)
    monkeypatch.delenv("XDG_RUNTIME_DIR")
    started = []
    monkeypatch.setattr(relay.source_emulator, "booted", lambda: "emulator-5580" if started else None)
    r, _ = make_relay(tmp_path, work, Hdc(), emulator=lambda: started.append(1) or (True, "Android emulator ready"))
    r.start()
    calls = []

    def fake_sh(argv, timeout=120, **kw):
        calls.append(argv)
        out = ("com.x/.Main\n" if "query-activities" in argv else "123" if "pidof" in argv
               else "Status: ok\n" if any(a.startswith("am start -W") for a in argv) else "")
        return subprocess.CompletedProcess(argv, 0, out, "")

    monkeypatch.setattr(harmonyos, "RELAY", f"{r.port()} {r.token}")
    monkeypatch.setattr(android, "sh", fake_sh)
    monkeypatch.setattr(android, "adb_path", lambda: Path("adb"))
    monkeypatch.setattr(android, "_device", "")
    monkeypatch.setattr(android.time, "sleep", lambda s: None)
    try:
        android.src_launch("com.x")
    finally:
        r.stop()
    assert started == [1]
    assert calls and all(argv[1:3] == ["-s", "emulator-5580"] for argv in calls), calls


def test_a_switch_to_the_emulator_counts_before_the_next_round(tmp_path, work, monkeypatch):
    """After a switch to the emulator, the original's install goes there and never uninstalls anything on the phone."""
    import subprocess

    from harmonify.agent.hmfy import android, harmonyos
    from harmonify.migration.phones import Phones

    phones = Phones("HM1", "PHONE1", android=True)
    monkeypatch.setattr(relay.source_emulator, "booted", lambda: "emulator-5580")
    r, _ = make_relay(tmp_path, work, Hdc(), source=lambda: phones.source)
    r.start()
    phones.kind, phones.android, phones.source = "emulator", False, "emulator"  # as Phones._go_emulator does
    calls = []

    def fake_sh(argv, timeout=120, **kw):
        calls.append(argv)
        first = sum("install" in a for a in calls) == 1
        out = "Failure [INSTALL_FAILED_UPDATE_INCOMPATIBLE]" if "install" in argv and first else "Success"
        return subprocess.CompletedProcess(argv, 0, out + "\n", "")

    monkeypatch.setenv("HARMONIFY_SETUP", "1")
    monkeypatch.setattr(harmonyos, "RELAY", f"{r.port()} {r.token}")
    monkeypatch.setattr(android, "sh", fake_sh)
    monkeypatch.setattr(android, "adb_path", lambda: Path("adb"))
    monkeypatch.setattr(android, "_device", "")
    try:
        android.src_install(str(tmp_path / "a.apk"), "com.x")
    finally:
        r.stop()
    assert [argv[3] for argv in calls] == ["install", "uninstall", "install"]
    assert all(argv[1:3] == ["-s", "emulator-5580"] for argv in calls), calls


def test_the_tool_refuses_a_device_that_is_no_serial(monkeypatch):
    from harmonify.agent.hmfy import android

    monkeypatch.setattr(android, "_ask", lambda request: (True, ""))
    with pytest.raises(SystemExit):
        android.ensure_emulator()


def test_src_fresh_needs_proof_on_a_phone(tmp_path, work, monkeypatch):
    """The original app's data is cleared only where harmonify can prove the copy is its own."""
    from harmonify.migration import agent_loop

    monkeypatch.setattr(agent_loop, "_package", lambda m: "com.orig")
    new = []
    r, _ = make_relay(tmp_path, work, hdc=lambda *a: "", source=lambda: "PHONE1", adb=lambda *a: "",
                      installed=new.append)
    work.records.mkdir(parents=True, exist_ok=True)  # records.append never raises: without it nothing is recorded
    cleared = []
    monkeypatch.setattr(relay.phone_state, "clear", lambda d, app: cleared.append(d.serial) or (True, "Success"))
    monkeypatch.setattr(relay.phone_state, "app_updated", lambda d, app: "T1")
    records.append(work, "original-app", installed=True, device="PHONE1", why="", clean=False)
    assert r.src_fresh()[0] is False and cleared == []  # over the customer's own copy: their data
    installs.remember("android", "PHONE1", "com.orig", work.name, "T1")
    # a clean record of an earlier install: the copy now there (T1, in the index) isn't the one it describes
    records.append(work, "original-app", installed=True, device="PHONE1", why="", clean=True, updated="T0")
    assert r.src_fresh()[0] is False and cleared == []
    records.append(work, "original-app", installed=True, device="PHONE1", why="", clean=True, updated="T1")
    assert new == []
    assert r.src_fresh()[0] is True and cleared == ["PHONE1"]
    assert new == ["android"]  # pm clear reset the original app's permissions too


def test_as_update_installs_a_lower_copy_starts_it_then_the_build(tmp_path, work, monkeypatch):
    """The lower version fresh, one start, then the build over it; migrated/ untouched, both installs recorded."""
    hap = work.work / "migrated/entry/build/default/outputs/default/entry-default-unsigned.hap"
    with zipfile.ZipFile(hap, "w") as zf:
        zf.writestr("module.json", json.dumps({"app": {"bundleName": "com.x", "minAPIVersion": 60001021,
                                                       "versionCode": 7}}))
        zf.writestr("pack.info", json.dumps({"summary": {"app": {"version": {"code": 7}}}}))
    before = hap.read_bytes()
    later = tmp_path / "later.hap"  # a build made between the two installs: never the one that goes in
    with zipfile.ZipFile(later, "w") as zf:
        zf.writestr("module.json", json.dumps({"app": {"bundleName": "com.x", "minAPIVersion": 60001021,
                                                       "versionCode": 8}}))
    monkeypatch.setattr(relay.time, "sleep", lambda s: hap.write_bytes(later.read_bytes()))
    work.records.mkdir(parents=True, exist_ok=True)
    dump = '"updateTime": 1792842339774,'
    hdc = Hdc(shell=[listing(), dump, "start ability successfully.", listing("com.x"), dump, dump], install=OK)
    r, _ = make_relay(tmp_path, work, hdc)
    reply = json.loads(ask(r, "as-update"))
    assert reply["ok"] and "version code 6" in reply["text"]
    kinds = [c[0] if c[0] != "shell" else c[1] for c in hdc.calls]
    assert kinds == ["bm", "install", "bm", "aa", "bm", "bm", "install", "bm"]
    got = [x for x in records.read(work) if x["type"] == "install"]
    assert [(x["ok"], x.get("as_update")) for x in got] == [(True, True), (True, None)]
    assert got[0]["hap"] != got[1]["hap"] == r.hap == hashlib.sha256(before).hexdigest()
    assert hap.read_bytes() == later.read_bytes()


def test_as_update_names_install_when_the_data_was_not_cleared(tmp_path, work, monkeypatch):
    """When the data wasn't cleared, the blocked text names install, the command in the agent's log."""
    from harmonify.migration import hap_install

    hap = work.work / "migrated/entry/build/default/outputs/default/entry-default-unsigned.hap"
    with zipfile.ZipFile(hap, "w") as zf:
        zf.writestr("module.json", json.dumps({"app": {"bundleName": "com.x", "versionCode": 7}}))
        zf.writestr("pack.info", json.dumps({"summary": {"app": {"version": {"code": 7}}}}))
    monkeypatch.setattr(relay.time, "sleep", lambda s: None)
    r, _ = make_relay(tmp_path, work, Hdc(shell="start ability successfully."))
    monkeypatch.setattr(r, "handle", lambda request, hap=None, root=None: (
        True, hap_install.NOT_CLEARED.format(command="fresh") if request == "fresh" else ""))
    ok, text = r.as_update()
    assert ok and "tool: install:" in text and "tool: fresh:" not in text


def as_update_hap(work):
    hap = work.work / "migrated/entry/build/default/outputs/default/entry-default-unsigned.hap"
    with zipfile.ZipFile(hap, "w") as zf:
        zf.writestr("module.json", json.dumps({"app": {"bundleName": "com.x", "versionCode": 7}}))
        zf.writestr("pack.info", json.dumps({"summary": {"app": {"version": {"code": 7}}}}))


def enospc(*a, **k):
    raise OSError(errno.ENOSPC, "No space left on device")


@pytest.mark.parametrize("where", ["hap_dir", "copy_regular", "lower_version"])
def test_as_update_out_of_room_says_so_never_a_raw_error(tmp_path, work, monkeypatch, where):
    """Its folder, or either of as-update's own copies, running out of room gives the full-folder text."""
    from harmonify.migration import hap_install, hap_patch

    as_update_hap(work)
    monkeypatch.setattr(hap_patch if where == "lower_version" else hap_install, where, enospc)
    hdc = Hdc(shell=listing(), install=OK)
    reply = json.loads(ask(make_relay(tmp_path, work, hdc)[0], "as-update"))
    assert not reply["ok"] and reply["text"].startswith(hap_install.NO_ROOM) and not hdc.calls


def test_an_install_whose_folder_cant_be_made_for_room_says_so(tmp_path, work, monkeypatch):
    from harmonify.migration import hap_install

    monkeypatch.setattr(hap_install, "hap_dir", enospc)
    hdc = Hdc(shell=listing(), install=OK)
    ok, text = make_relay(tmp_path, work, hdc)[0].handle("install")
    assert not ok and text.startswith(hap_install.NO_ROOM) and not hdc.calls


def test_the_signing_tool_running_out_of_room_says_so(tmp_path, work, monkeypatch):
    """The signing tool filling the folder gives the full-folder text with the tool's own words beside it."""
    from collections import namedtuple

    from harmonify.migration import hap_install

    free, usage = [1 << 40], namedtuple("usage", "free")

    def fills_it(s, unsigned, out):
        free[0] = 0
        out.write_bytes(b"half")
        return False, "java.io.IOException"

    monkeypatch.setattr(hap_install.shutil, "disk_usage", lambda p: usage(free[0]))
    monkeypatch.setattr(hap_install, "sign", fills_it)
    ok, text = make_relay(tmp_path, work, Hdc(shell=listing(), install=OK))[0].handle("install")
    assert not ok and text.startswith(hap_install.NO_ROOM) and text.endswith("java.io.IOException")


def test_a_signing_failure_with_room_to_spare_stays_a_signing_failure(tmp_path, work, monkeypatch):
    from harmonify.migration import hap_install

    monkeypatch.setattr(hap_install, "sign", lambda s, unsigned, out: (False, "bad password"))
    ok, text = make_relay(tmp_path, work, Hdc(shell=listing(), install=OK))[0].handle("install")
    assert not ok and text.startswith(hap_install.SIGN_FAILED)


def test_a_copy_with_too_little_free_space_writes_nothing(tmp_path, monkeypatch):
    """Free space is checked first, for every copy the caller will hold."""
    from collections import namedtuple

    from harmonify.migration import hap_install

    (tmp_path / "a.hap").write_bytes(bytes(100))
    monkeypatch.setattr(hap_install.shutil, "disk_usage", lambda p: namedtuple("usage", "free")(199))
    with pytest.raises(OSError) as e:
        hap_install.copy_regular(tmp_path / "a.hap", tmp_path / "b.hap", copies=2)
    assert e.value.errno == errno.ENOSPC and not (tmp_path / "b.hap").exists()
    hap_install.copy_regular(tmp_path / "a.hap", tmp_path / "c.hap", copies=1)
    assert (tmp_path / "c.hap").stat().st_size == 100


def test_the_haps_are_on_disk_and_the_passwords_are_not_beside_them(tmp_path, work, monkeypatch):
    """An install's HAPs go in the signing folder on disk; the password file stays in its private folder."""
    from harmonify import signing

    tool, installed = [], []
    monkeypatch.setattr(relay.hap_install, "sign", signing.sign)

    def run_tool(args, folder, secrets, timeout=120):
        tool.append(folder)
        Path(args[args.index("-outFile") + 1]).write_bytes(b"signed")
        return 0, ""

    class Spy(Hdc):
        def __call__(self, *a):
            if a[0] == "install":
                installed.append(Path(a[-1]))
            return super().__call__(*a)

    monkeypatch.setattr(signing, "run_tool", run_tool)
    ok, _ = make_relay(tmp_path, work, Spy(shell=listing(), install=OK))[0].handle("install")
    assert ok
    assert installed[0].is_relative_to(signing.signing_dir() / signing.HAPS)
    assert tool[0].parent == Path(signing._temp_parents()[0]) and tool[0] != installed[0].parent


def test_an_install_record_names_the_code_it_was_built_from(tmp_path, work):
    from harmonify.migration import records

    work.sessions.mkdir(parents=True)
    r, _ = make_relay(tmp_path, work, Hdc(shell=listing(), install=OK))
    r.reply(_line(r.token, "install", built="cd" * 32))
    rec = [x for x in records.read(work) if x["type"] == "install"][-1]
    assert rec["ok"] and rec["built"] == "cd" * 32 and len(rec["snapshot"]) == 64


def test_the_agent_picks_which_of_several_test_accounts_is_typed(tmp_path, work):
    """With several accounts, `n` picks one (from 1); a number past those given or not a whole number is refused."""
    work.records.mkdir(parents=True)
    hdc = Phone("  bundle name [com.example.login]\n    state #FOREGROUND")
    r, logs = make_relay(tmp_path, work, hdc, accounts=[Account("reader@example.com", "first-pass"),
                                                         Account("admin@example.com", "second-pass")])

    def ask(**args):
        return r.reply((json.dumps({"token": r.token, "request": "type-account", **args}) + "\n").encode())

    assert json.loads(ask(phone="harmonyos", field="user", x=1, y=2, n=2)) == {
        "ok": True, "text": "typed test account 2's user name"}
    assert json.loads(ask(phone="harmonyos", field="password", x=1, y=2))["ok"] is True
    assert [b for b, _ in hdc.pushed] == [b"admin@example.com", b"first-pass"]
    assert [a.get("n") for a in records.read(work) if a["type"] == "account"] == [2, 1]
    assert json.loads(ask(phone="harmonyos", field="user", x=1, y=2, n=3)) == {
        "ok": False, "text": "there is no test account 3: the user gave 2"}
    for bad in (0, True, "2", -1):
        assert ask(phone="harmonyos", field="user", x=1, y=2, n=bad) == "", bad
    assert not any(v in "\n".join(logs) for v in ("admin@example.com", "first-pass", "second-pass"))


@pytest.mark.parametrize(("kind", "phone"), [("simulator", "ios"), ("iphone", "iphone")])
def test_the_test_account_is_typed_into_the_ios_simulator(tmp_path, work, monkeypatch, kind, phone):
    """The test account is typed into the iOS original through WebDriverAgent under the device's lock, and recorded."""
    from types import SimpleNamespace

    from harmonify.devices import wda

    typed = []
    monkeypatch.setattr(wda.Client, "keys", lambda self, text: typed.append((self.port, text)))
    monkeypatch.setattr(wda.Client, "active_bundle", lambda self: "com.example.Weather")
    udid = "CCCCCCCC-0000-0000-0000-000000000001"
    work.records.mkdir(parents=True, exist_ok=True)
    r, logs = make_relay(tmp_path, work, Hdc(), accounts=[Account("tester@example.com", "pw")], source=lambda: udid,
                         adb=lambda *a: pytest.fail("adb on iOS"),
                         ios=lambda: SimpleNamespace(udid=udid, port=8123, kind=kind))
    assert r.type_account("android", "password", 0, 0) == (True, "typed the test account's password")
    assert typed == [(8123, "pw")]
    assert "app in front com.example.Weather: TYPED" in logs[-1] and f"on {phone} {udid}" in logs[-1]
    account = [x for x in records.read(work) if x["type"] == "account"]
    assert [(x["phone"], x["serial"]) for x in account] == [(phone, udid)]  # the iOS device, never "android"


@pytest.mark.posix
def test_forwarded_commands_fork_from_the_rounds_server_and_say_what_their_own_process_says(tmp_path, monkeypatch):
    """Forwarded commands fork from the round's command server with the same output and exit code, or run alone."""
    import os
    import subprocess
    import sys
    import threading

    env = {"PATH": os.environ["PATH"], "HOME": str(tmp_path), "LANG": "C.UTF-8",
           "HARMONIFY_CONFIG_DIR": os.environ["HARMONIFY_CONFIG_DIR"]}
    own = subprocess.run([sys.executable, "-I", "-X", "utf8", "-m", "harmonify.agent.hmfy", "no-such-command"],
                         env=env | {"HARMONIFY_FORWARDED": "1"}, cwd=tmp_path, stdin=subprocess.DEVNULL,
                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    started: list[list[str]] = []

    def start(argv, **kw):
        started.append(argv)
        return subprocess.Popen(argv, **kw)

    run = relay.forwarder(start, lambda: env, tmp_path, threading.Event())
    assert [run(["no-such-command"]) for _ in range(3)] == [(own.returncode, own.stdout)] * 3
    assert own.returncode and own.stdout and [a[-2] for a in started] == ["harmonify.agent.hmfy.serve"]

    # a server that never takes a command: the command runs as its own process
    monkeypatch.setattr(relay._Forks, "WAIT", 0.5)
    started.clear()
    broken = relay.forwarder(lambda argv, **kw: start(["sleep", "5"] if "serve" in argv[-2] else argv, **kw),
                             lambda: env, tmp_path, threading.Event())
    assert broken(["no-such-command"]) == (own.returncode, own.stdout)
    assert started[0] == ["sleep", "5"] and started[1][-1] == "no-such-command"


@pytest.mark.posix
def test_a_forwarded_command_returns_while_the_rounds_server_lives_on(tmp_path):
    """The round's command server holds none of its starter's standard streams, so a caller reading them isn't held."""
    import json
    import os
    import signal
    import subprocess
    import sys

    env = {"PATH": os.environ["PATH"], "HOME": str(tmp_path), "LANG": "C.UTF-8",
           "HARMONIFY_CONFIG_DIR": os.environ["HARMONIFY_CONFIG_DIR"], "HARMONIFY_FORWARDED": "1"}
    script = """import json, os, subprocess, sys, time
from pathlib import Path
from harmonify.migration import relay
forks = relay._Forks(subprocess.Popen, Path(sys.argv[1]))
code, _ = forks.run(["no-such-command"], json.loads(sys.argv[2]), 30)
pid = os.fork()
if pid == 0:  # the round goes on: the server's socket stays open, in a process without this one's output
    null = os.open(os.devnull, os.O_RDWR)
    for fd in (0, 1, 2):
        os.dup2(null, fd)
    time.sleep(60)
    os._exit(0)
print(code, forks.proc.pid, pid, flush=True)
"""
    r = subprocess.run([sys.executable, "-I", "-c", script, str(tmp_path), json.dumps(env)], stdin=subprocess.PIPE,
                       capture_output=True, text=True, timeout=30)
    code, server, holder = map(int, r.stdout.split())
    try:
        assert code != 0 and r.returncode == 0, r.stderr
        os.kill(server, 0)  # still serving: its socket is open
    finally:
        for pid in (holder, server):
            with contextlib.suppress(OSError):
                os.kill(pid, signal.SIGKILL)


def test_wda_restart_starts_a_lost_webdriveragent_again_and_only_when_the_run_gave_the_handler(tmp_path, work):
    """`wda-restart` asks the run's handler, says a failure, and is refused when the run gave no handler."""
    from types import SimpleNamespace

    asked, restarted = [], [True]
    udid = "CCCCCCCC-0000-0000-0000-000000000001"
    r, logs = make_relay(tmp_path, work, Hdc(), ios=lambda: SimpleNamespace(udid=udid, port=8123),
                         wda_restart=lambda: asked.append(1) or restarted[0])
    ok, text = r.wda_restart_request()
    assert ok and asked == [1]
    restarted[0] = False  # it answered again: left alone
    ok, again = r.wda_restart_request()
    assert ok and asked == [1, 1] and again != text
    reply = json.loads(r.reply(json.dumps({"token": r.token, "request": "wda-restart"}).encode() + b"\n"))
    assert reply["ok"] and "request wda-restart: OK" in logs[-1]

    def fails():
        raise OSError("WebDriverAgent didn't start in the iOS Simulator (it ended)")
    r.restart_wda = fails
    reply = json.loads(r.reply(json.dumps({"token": r.token, "request": "wda-restart"}).encode() + b"\n"))
    assert not reply["ok"] and "FAILED" in logs[-1]
    plain, _ = make_relay(tmp_path, work, Hdc())
    assert ask(plain, "wda-restart") == ""


@pytest.mark.parametrize("said, why", [
    ("code:9568289 error: install failed due to grant request permissions failed.\nPermissionName: "
     "ohos.permission.READ_CONTACTS", "project"),
    ("code:9568304 error: device type is not supported.", "project"),
    ("code:9568260 error: install internal error.", "other"),  # the phone's own trouble: never the AI's to fix
    ("code:9568288 error: install failed due to insufficient disk memory.", "storage")])
def test_a_refusal_for_what_the_project_says_is_told_apart_from_the_phones_trouble(tmp_path, work, said, why):
    hdc = Hdc(shell=listing(), install=f"[Info]App install path:/data/x.hap msg:error: failed to install bundle. {said}")
    out = make_relay(tmp_path, work, hdc)[0].install_now()
    assert (out.ok, out.why) == (False, why) and said.partition(" ")[0] in out.text


def test_harmonifys_own_checks_of_the_project_are_the_projects_too(tmp_path, work):
    """The wrong bundle name and a raised lowest API level, found before the phone is asked."""
    assert make_relay(tmp_path, work, Hdc(), bundle="com.other")[0].install_now().why == "project"
    make_hap(work.work / "migrated/entry/build/default/outputs/default/entry-default-unsigned.hap", "com.x", 60101024)
    assert make_relay(tmp_path, work, Hdc())[0].install_now().why == "project"
