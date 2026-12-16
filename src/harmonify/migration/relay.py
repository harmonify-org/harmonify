"""The local server the agent's tool asks to install the app (and to start or stop the Android emulator): it signs
with the user's signing files and installs with hdc, so the agent never holds the passwords or the signing files.

Wire format: one JSON line in (`{"token": ..., "request": "install" | "fresh" | "as-update" | "check-devices" |
"source-device" | "src-fresh" | "wda-restart" | "emulator" | "emulator-stop"}`; the emulator requests and
`wda-restart` only when the run gave their handlers; `install`, `fresh` and `as-update` may carry "built" (64
lowercase hex: the hash the tool's last passed build stamped); `type-account` also carries "phone", "field" and, for
the HarmonyOS phone, "x" and "y"), one JSON line out (`{"ok": bool, "text": str}`, secrets masked).
Anything else is closed without a reply (not HTTP, so a web reader can't use it). Step 3's build-fix agent has its own
token, allowed only `android-build` and `android-build-wait`, revoked when step 3 ends.

`check-devices`: the tool saw a phone problem in its own output; harmonify looks at the phones itself, wakes
and unlocks what it can, and puts a PIN or blocked taps on the run's queue (the loop ends the session and pauses).
An install only the user can get past (an app harmonify didn't install, a full phone) goes on the same queue.
"""

from __future__ import annotations

import contextlib
import hmac
import json
import os
import queue
import re
import secrets
import socket
import socketserver
import stat
import subprocess
import tempfile
import threading
import time
from collections.abc import Callable
from pathlib import Path

from harmonify import config, masking, signing
from harmonify.agent.hmfy.locks import lock
from harmonify.agent.hmfy.settings import DEVICE, EMULATOR_DOWN, MAX_ARGS, NO_SOURCE, RECORDS, adb_path, sh, src_lock
from harmonify.devices import account as typing
from harmonify.devices import emulator as source_emulator
from harmonify.devices import phone_state
from harmonify.devices import servers
from harmonify.devices.matching import Device
from harmonify.migration import endings, finish, hap_install, hap_patch, installs, records
from harmonify.migration.activity import State
from harmonify.migration.hap_install import SIGN_FAILED, UNREADABLE, copy_regular  # noqa: F401
from harmonify.migration.layout import Migration
from harmonify.system import files, watch
from harmonify.toolchain import baseline
from harmonify.migration.secrets import Account, check_account
from harmonify.signing import Choice, Signer, Trouble, mask

MAX_LINE = 65536
LINE_SECONDS = 10  # the whole request line must arrive within this
MAX_CONNECTIONS = 8
NO_PASSWORD = "this test account has no password: leave the password field empty and sign in"
NO_ACCOUNT = ("no test account was given for this migration: don't create one; build the features behind the login "
              'from the source, mark them built, then close their rows with '
              'hmfy verdict <id> "blocked: account: login (no test account)"')
BASE = frozenset({"token", "request"})
INSTALLS = frozenset({"install", "fresh", "as-update"})
HASH = re.compile(r"[0-9a-f]{64}")
BUILD = frozenset({"android-build", "android-build-wait"})  # the build-fix token's whole set
# `hmfy build` from harmonify's box: harmonify builds this migration's work/migrated in its build box. The request
# names nothing (no folder, program or environment): the main token's, while a run's mailbox is open
HM_BUILD = frozenset({"harmonyos-build", "harmonyos-build-wait"})
COORDINATE = range(100001)
# src-fresh's refusal; {why}: which proof is missing
UNPROVEN = ("refused: harmonify can't prove it installed this copy of the original app on an empty place, so its data "
            "may be the phone owner's: close rows that need a first start of the original blocked: tool: src-fresh: {why}")
# as-update's refusal when the build's version code can't be lowered; {e}: why
NO_LOWER = ("refused: harmonify can't make a lower-version copy of this build ({e}); close rows that need an app update "
            'hmfy verdict <id> "blocked: tool: install: no lower version to update from"')
# check-devices' reply lines (the agent reads them; English); {phone}: "the HarmonyOS phone" / "the Android phone"
NEVER = 'Never tap a lock screen or a PIN pad; leave the rows open: a later session checks them after the unlock.'
CHECKED = {
    "woke": "harmonify: {phone}'s screen was off or locked; harmonify woke and unlocked it. Run the command again.",
    "pin": ("harmonify: {phone} is locked with a PIN; harmonify pauses the migration until the user unlocks it. "
            "{never} This session ends."),
    "locked": ("harmonify: {phone} may be locked (harmonify can't read its lock on this phone); harmonify pauses the "
               "migration until the user unlocks it. {never} This session ends."),
    "taps_blocked": ("harmonify: {phone} doesn't allow taps or typing over USB (a phone setting only the user can "
                     "change); harmonify pauses the migration. This session ends."),
    "missing": ("harmonify: {phone} isn't connected; harmonify pauses the migration if it stays away 3 minutes. Try "
                "again in a minute."),
}
# an install only the user can get past: the reply, and the loop pauses
USER_ONLY = {
    "not_ours": ("the phone has an app {bundle} that harmonify can't confirm it installed; harmonify pauses the migration to ask "
                 "the user (you can't fix this). This session ends."),
    "storage": ("the HarmonyOS phone doesn't have enough free storage; harmonify pauses the migration until the user "
                "frees space (you can't fix this). This session ends."),
}


def _arguments(request: str, obj: dict) -> dict | None:
    """A request's arguments when its keys are exactly its own set and each value is of its kind; else None."""
    if request in INSTALLS and obj.keys() == BASE | {"built"}:  # what the tool reported, never proof of the HAP
        built = obj["built"]
        return {"built": built} if isinstance(built, str) and HASH.fullmatch(built) else None
    if request != "type-account":
        return {} if obj.keys() == BASE else None
    phone, field = obj.get("phone"), obj.get("field")
    keys = BASE | {"phone", "field"} | ({"x", "y"} if phone == "harmonyos" else set()) | ({"n"} & obj.keys())
    if obj.keys() != keys or phone not in ("harmonyos", "android") or field not in ("user", "password"):
        return None
    xy = [obj[k] for k in ("x", "y") if k in obj]
    if not all(type(v) is int and v in COORDINATE for v in xy):  # type(): a bool is an int
        return None
    if "n" in obj and not (type(obj["n"]) is int and obj["n"] in COORDINATE and obj["n"] >= 1):  # which account
        return None
    return {k: obj[k] for k in keys - BASE}


def parse(line: bytes, allowed: dict[str, frozenset[str]]) -> tuple[str, dict] | None:
    """(the request name, its arguments), or None for anything but a known token, a request that token may ask and
    exactly that request's keys: a fixed list of plain data."""
    try:
        obj = json.loads(line.decode("utf-8"))
    except (ValueError, RecursionError):  # UnicodeDecodeError is a ValueError
        return None
    if not isinstance(obj, dict):
        return None
    token, request = obj.get("token"), obj.get("request")
    if not isinstance(token, str) or not isinstance(request, str) or (args := _arguments(request, obj)) is None:
        return None
    given = token.encode("utf-8", "surrogatepass")  # JSON can carry a lone surrogate
    for key, requests in allowed.items():
        if hmac.compare_digest(given, key.encode("utf-8")) and request in requests:
            return request, args
    return None


def read_line(sock: socket.socket, deadline: float) -> bytes:
    """Up to and including the first newline, read within one overall deadline (not per read, so a client
    sending a byte at a time can't hold the connection); b"" on timeout or a closed connection."""
    buf = bytearray()
    while b"\n" not in buf and len(buf) <= MAX_LINE:
        left = deadline - time.monotonic()
        if left <= 0:
            return b""
        sock.settimeout(left)
        try:
            chunk = sock.recv(min(4096, MAX_LINE + 1 - len(buf)))
        except OSError:
            return b""
        if not chunk:
            break
        buf += chunk
    end = buf.find(b"\n")
    return bytes(buf if end < 0 else buf[: end + 1])


class Server(socketserver.ThreadingTCPServer):
    def server_bind(self) -> None:
        if os.name == "nt":  # no other account can bind the same port beside ours and take the requests
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)  # type: ignore[attr-defined]
        super().server_bind()


class Relay:
    def __init__(self, m: Migration, signer: Signer, bundle: str, log: Callable[[str], None], *,
                 serial: str, lock_path: Path, hdc: Callable[..., str] | None = None, lock_wait: float = 600,
                 emulator: Callable[[], tuple[bool, str]] | None = None,
                 emulator_stop: Callable[[], tuple[bool, str]] | None = None,
                 accounts: list[Account] | None = None, source: Callable[[], str] = lambda: "emulator",
                 adb: Callable[..., str] | None = None,
                 choice: Choice | None = None, devices: Callable[[], list[tuple[Device, Path]]] = lambda: [],
                 events: queue.SimpleQueue | None = None, state: State | None = None,
                 installed: Callable[[str], None] = lambda kind: None, ios: Callable[[], object] = lambda: None,
                 wda_restart: Callable[[], bool] | None = None):
        self.m, self.signer, self.bundle, self.log = m, signer, bundle, log
        self.serial, self.lock_path, self.lock_wait = serial, lock_path, lock_wait
        self.hdc = hdc or self._hdc
        self.accounts = list(accounts or [])  # the test accounts in the order given, in memory only
        self._source = source  # the run's source device, read on each use (source)
        self.ios = ios  # an iOS original's Simulator and WebDriverAgent (ios.device.Device), read on each use
        self.restart_wda = wda_restart  # starts the run's WebDriverAgent again on its port; whether it had to
        self.adb = adb or self._adb
        self.token = secrets.token_urlsafe(32)
        self.emulator = {name: f for name, f in (("emulator", emulator), ("emulator-stop", emulator_stop)) if f}
        # the main round's token only: the build-fix round gets its own set, without type-account
        self.allowed = {self.token: frozenset({"install", "fresh", "as-update", "type-account", "check-devices",
                                               "source-device", "src-fresh", *self.emulator,
                                               *(("wda-restart",) if wda_restart else ())})}
        # check-devices: the run's devices now with their lock files (Phones.used), and the queue the loop drains
        self.devices = devices
        # the app went in anew (Phones.installed, its kind): an install where it wasn't, or the original's data cleared
        self.installed = installed
        self.new = False  # the last install went in where the app wasn't (hap_install.Outcome.new)
        self.events: queue.SimpleQueue = queue.SimpleQueue() if events is None else events
        # the live screen's run: a migration phone's replace is said in its notices, read at that moment (the loop
        # puts new lists there)
        self.state = state
        self.stopping = threading.Event()  # set by refuse(): a request waiting for a lock gives up
        self.mailbox: Mailbox | None = None  # a sandboxed AI tool's request channel (agent_loop starts it)
        # the pair `signer` signs with (None: not checked before signing); a problem met here is set for the loop's
        # poll, which pauses the run (set by a server thread, read and cleared by the loop)
        self.choice = choice
        self.signing_problem: Trouble | None = None
        self.hap = ""  # the sha256 of the last install request's build, for its install record
        self._server: socketserver.ThreadingTCPServer | None = None
        self.build: Callable[[str], tuple[bool, str]] | None = None  # step 3's build service, while it runs
        self.hm_build: Callable[[str], tuple[bool, str]] | None = None  # the agent's HarmonyOS builds (open_hm_build)
        self.build_token = ""

    def open_build(self, build: Callable[[str], tuple[bool, str]]) -> str:
        """A new build-fix token, allowed exactly the two build requests, answered by `build(request)`."""
        self.build, self.build_token = build, secrets.token_urlsafe(32)
        self.allowed[self.build_token] = BUILD
        return self.build_token

    def open_hm_build(self, build: Callable[[str], tuple[bool, str]]) -> None:
        """The main token may ask `harmonyos-build` and `harmonyos-build-wait` too, answered by `build(request)`."""
        self.hm_build = build
        self.allowed[self.token] = self.allowed[self.token] | HM_BUILD

    def revoke(self, token: str) -> None:
        """`token` is never accepted again (the build-fix token when step 3 ends)."""
        self.allowed.pop(token, None)
        if token == self.build_token:
            self.build, self.build_token = None, ""

    @property
    def source(self) -> str:
        """Where the original app runs now ("emulator" or an adb serial): the run's own value, read on each use, so a
        switch to another Android device (a pause's choice, between rounds) counts at once, never a copy."""
        return self._source()

    def _hdc(self, *args: str) -> str:
        return hap_install.run_hdc(self.serial, *args)

    def _source_serial(self) -> str | None:
        """The Android device's adb serial: the emulator's while it runs (its port changes), else the phone's."""
        return source_emulator.serial() if self.source == "emulator" else self.source

    def source_device(self) -> tuple[bool, str]:
        """The `source-device` request: the source device's adb serial once it takes commands, the phone's or
        harmonify's booted emulator's (its port changes when it starts again). harmonify looks, never the tool: the AI
        tool's commands may lack what that takes (Codex's have no session bus for systemd; on Windows the run's
        mutexes may be out of their reach)."""
        if not self.source:  # a source-only run: never an empty serial in adb's -s
            return False, NO_SOURCE
        if self.source != "emulator":
            return True, self.source
        device = source_emulator.booted()
        return (True, device) if device else (False, EMULATOR_DOWN)

    def wda_restart_request(self) -> tuple[bool, str]:
        """The `wda-restart` request: hmfy's iOS command found WebDriverAgent lost (a reset or refused
        connection), so it is started again on the port the round names (ios.device.restart, which leaves one that
        answers again). Never under the Simulator's lock: the asking command holds it."""
        if self.ios() is None or self.restart_wda is None:
            return False, "this run has no WebDriverAgent to start again"
        if self.restart_wda():
            return True, "WebDriverAgent had stopped answering; harmonify started it again"
        return True, "WebDriverAgent answers again"

    def src_fresh(self) -> tuple[bool, str]:
        """The `src-fresh` request: clears the original app's data and starts it, under the source device's lock.
        Only on harmonify's emulator, or on a phone where the last `original-app` record for it says harmonify
        installed that copy `clean` (onto an empty place, or after the user's yes removed the old one) and the phone's
        update time of the app is still that record's (and the installs index's). Anywhere else refused: its data may
        be the owner's. The run's source is read once: a switch meanwhile can't mix one device's proof with another."""
        from harmonify.agent.hmfy.android import LAUNCH_INTENT, LAUNCHERS, closed_after_start, launcher_in
        from harmonify.migration.agent_loop import _package  # agent_loop imports this module

        if getattr(d := self.ios(), "kind", "") == "iphone":  # the customer's iPhone: the run's own signed copy
            from harmonify.ios import device

            return True, device.fresh_iphone(self.m, d)  # type: ignore[arg-type]
        if not (source := self.source):  # a source-only run
            return False, NO_SOURCE
        if (serial := source_emulator.booted() if source == "emulator" else source) is None:
            return False, "the Android emulator isn't running: run hmfy src-boot first"
        if not (package := _package(self.m)):
            return False, "harmonify can't read the original app's ID from its saved APK"
        device = Device("android", serial, "device")
        try:
            with lock(src_lock(source), "src-fresh", wait=self.lock_wait, stop=self.stopping):
                if source != "emulator" and (why := self._unproven(device, package)):
                    return False, UNPROVEN.format(why=why)
                ok, text = phone_state.clear(device, package)
                if not ok:
                    return False, f"clearing the original app's data failed: {text}"
                self.installed("android")  # pm clear reset its permissions too
                if not (act := launcher_in(self.adb(*LAUNCHERS, package), package)):
                    return True, (f"harmonify cleared the original app's data, but found no launcher activity to "
                                  f"start: run hmfy src-launch {package}")
                self.adb("logcat", "-b", "crash", "-c")
                started = self.adb("shell", "am", "start", *LAUNCH_INTENT, "-n", act).strip()
                closed = closed_after_start(self.adb, package)
                return not closed, "\n".join(filter(None, (
                    "harmonify cleared the original app's data and started it (a first start): " + started, closed)))
        except SystemExit as e:  # the lock's BUSY or "stopping"
            return False, str(e.code)

    def _unproven(self, device: Device, package: str) -> str:
        """Why the original app on the phone may hold the owner's data; "" when harmonify can prove it its own."""
        last = [r for r in records.read(self.m) if r.get("type") == "original-app" and r.get("device") == device.serial]
        if not last or last[-1].get("installed") is not True:
            return "harmonify didn't install the original app on this phone"
        if last[-1].get("clean") is not True:
            return "harmonify installed the original app over a copy already on this phone, keeping its data"
        now = phone_state.app_updated(device, package)  # this very install: its record's time, and the index's
        if not now or last[-1].get("updated") != now or not installs.proven("android", device.serial, package, now):
            return "harmonify can't confirm the original app on this phone is still the copy it installed"
        return ""

    def _adb(self, *args: str) -> str:
        try:
            r = sh([str(prog := adb_path()), "-s", self._source_serial() or "", *args], timeout=120,
                   env=os.environ | servers.adb_env(prog))
        except subprocess.TimeoutExpired:
            return f"[Fail]adb {args[0]} timed out"
        except OSError as e:
            return f"[Fail]adb couldn't run: {e}"
        return r.stdout + r.stderr

    def start(self) -> int:
        relay, slots = self, threading.BoundedSemaphore(MAX_CONNECTIONS)

        class Handler(socketserver.BaseRequestHandler):
            def handle(self):
                if not slots.acquire(blocking=False):  # over the cap: closed unlogged, so a flood can't fill the log
                    return
                try:
                    answer = relay.reply(read_line(self.request, time.monotonic() + LINE_SECONDS))
                    if answer:
                        self.request.settimeout(10)
                        self.request.sendall(answer.encode("utf-8"))
                except OSError:  # the tool gave up (its own timeout); the install itself is done
                    pass
                finally:
                    slots.release()

        server = Server(("127.0.0.1", 0), Handler)
        server.daemon_threads = False  # stop() waits for an install in flight: its lock and private folder get cleaned
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self._server = server  # only once it serves: refuse()'s shutdown() waits for serve_forever to end
        return server.server_address[1]

    def port(self) -> int:
        """The TCP port it listens on (0 before start)."""
        return self._server.server_address[1] if self._server else 0

    def masked(self, text: str) -> str:
        """`text` with the signing passwords, the test accounts and the run's other secrets masked."""
        known = tuple(v for a in self.accounts for v in (a.user, a.password))
        return masking.active().text(mask(text, (self.signer.key_pwd, self.signer.keystore_pwd, *known)))

    def refuse(self) -> None:
        """No new requests; one waiting for a lock gives up ("stopping")."""
        self.stopping.set()
        if self._server:
            self._server.shutdown()

    def wait(self) -> None:
        """Waits for the requests in flight (an install already under way finishes)."""
        if self._server:
            self._server.server_close()  # joins the handler threads
            self._server = None

    def stop(self) -> None:
        self.refuse()
        self.wait()

    def reply(self, line: bytes) -> str:
        """The reply line for one request line, or "" (no reply) for a refused one."""
        parsed = parse(line, self.allowed) if len(line) <= MAX_LINE and line.endswith(b"\n") else None
        if parsed is None:
            self.log("request refused")
            return ""
        name, args = parsed
        built = args.get("built", "")  # taken when the request arrives, as the install takes the newest HAP
        if name in BUILD or name in HM_BUILD:  # the output keeps the values of files the agent may read
            build = self.build if name in BUILD else self.hm_build
            try:
                ok, text = build(name) if build is not None else (False, "stopping")
            except (Exception, SystemExit) as e:
                ok, text = False, f"harmonify error while building: {type(e).__name__}: {e}"
            pw = (self.signer.key_pwd, self.signer.keystore_pwd) if self.signer is not None else ()
            text = masking.active().text(mask(text, pw),
                                         keep={"project-readable"})
            self.log(f"request {name}: {(text.splitlines() or [''])[0][:200]}")
            return json.dumps({"ok": ok, "text": text}) + "\n"
        doing = {"emulator": "starting the Android emulator", "emulator-stop": "stopping the Android emulator",
                 "type-account": "typing the test account", "source-device": "looking at the Android device",
                 "src-fresh": "clearing the original app's data", "wda-restart": "starting WebDriverAgent again"}
        try:
            if name == "type-account":
                ok, text = self.type_account(args["phone"], args["field"], args.get("x", 0), args.get("y", 0),
                                             args.get("n", 1))
            elif name == "check-devices":
                ok, text = self.check_devices()
            elif name == "source-device":
                ok, text = self.source_device()
            elif name == "src-fresh":
                ok, text = self.src_fresh()
            elif name == "wda-restart":
                ok, text = self.wda_restart_request()
            elif name == "as-update":
                ok, text = self.as_update(built)
            else:
                ok, text = self.emulator[name]() if name in self.emulator else self.handle(name)
        except (Exception, SystemExit) as e:  # a reply always, never a dropped connection
            ok, text = False, f"harmonify error while {doing.get(name, 'installing')}: {type(e).__name__}: {e}"
        text = self.masked(text)
        first = (text.splitlines() or [""])[0]
        if name == "src-fresh":
            self.log(f"request src-fresh: {'CLEARED' if ok else 'FAILED ' + first}")
        elif name == "wda-restart":
            self.log(f"request wda-restart: {'OK ' if ok else 'FAILED '}{first}")
        elif name in ("type-account", "check-devices", "source-device"):
            pass  # each logs itself (type_account records it, with the phone and the app in front); source-device,
            # asked by every command on the Android device, never
        elif name in self.emulator:
            self.log(f"request {name}: {'OK' if ok else 'FAILED ' + first}")
        else:
            self.log(f"request {name}: {'INSTALLED' if ok else 'INSTALL FAILED ' + first}")
            if name != "as-update":  # it records each of its two installs itself
                self._record(ok, built)
        return json.dumps({"ok": ok, "text": text}) + "\n"

    def type_account(self, phone: str, field: str, x: int, y: int, n: int = 1) -> tuple[bool, str]:
        """Types the `n`-th test account's user name or password on the HarmonyOS phone (at x y) or the Android device
        (the focused field), under that phone's lock; logged and recorded with the app in front, never the value."""
        serial = self.serial if phone == "harmonyos" else self.source
        account = self.accounts[n - 1] if n <= len(self.accounts) else None
        what = "the test account's" if len(self.accounts) < 2 else f"test account {n}'s"
        if not self.accounts:
            ok, text, app = False, NO_ACCOUNT, ""
        elif account is None:
            ok, text, app = False, f"there is no test account {n}: the user gave {len(self.accounts)}", ""
        elif check_account(account.user, account.password) is not None:  # an entry written another way
            ok, text, app = False, "the test account can't be typed (characters the Android phone can't type)", ""
        elif phone == "android" and not self.source:  # a source-only run: never an empty serial in the lock's name
            ok, text, app = False, NO_SOURCE, ""
        elif phone == "android" and self.ios() is None and self._source_serial() is None:
            ok, text, app = False, "the Android emulator isn't running: run hmfy src-boot first", ""
        elif field == "password" and not account.password:  # nothing typed, so no `account` record
            on = "ios" if phone == "android" and self.ios() is not None else phone
            self.log(f"request type-account: the password on {on} {serial}: NO PASSWORD")
            return True, NO_PASSWORD
        elif phone == "android" and (ios := self.ios()) is not None:  # the iOS Simulator, through WDA
            ok, text, app = self._type_ios(ios, account.user if field == "user" else account.password)
            text = f"typed {what} {'user name' if field == 'user' else 'password'}" if ok else \
                mask(text, (account.user, account.password))
        else:
            value = account.user if field == "user" else account.password
            path = self.lock_path if phone == "harmonyos" else src_lock(self.source)
            try:
                with lock(path, "type-account", wait=self.lock_wait, stop=self.stopping):
                    if phone == "harmonyos":
                        app = typing.front_app_harmonyos(self.hdc)
                        ok, text = typing.type_harmonyos(self.hdc, lambda p, r: self.hdc("file", "send", str(p), r),
                                                         x, y, value)
                    else:
                        app = typing.front_app_android(self.adb)
                        ok, text = typing.type_android(self.adb, lambda p, r: self.adb("push", str(p), r), value)
            except SystemExit as e:  # the lock's BUSY or "stopping"
                ok, text, app = False, str(e.code), ""
            text = f"typed {what} {'user name' if field == 'user' else 'password'}" if ok else \
                mask(text, (account.user, account.password))  # the tool's output, before the log line
        if phone == "android" and (d := self.ios()) is not None:  # the run's iOS device, never an Android phone
            phone = "iphone" if getattr(d, "kind", "") == "iphone" else "ios"
        which = f" of test account {n}" if len(self.accounts) > 1 else ""
        self.log(f"request type-account: the {field}{which} on {phone} {serial}, app in front {app or 'unknown'}: "
                 + ("TYPED" if ok else "FAILED " + (text.splitlines() or [""])[0]))
        records.append(self.m, "account", phone=phone, serial=serial, field=field, app=app, ok=ok,
                       **({"n": n} if len(self.accounts) > 1 else {}))
        return ok, text

    def _type_ios(self, ios: object, value: str) -> tuple[bool, str, str]:
        """Typed into the focused field of the run's iOS Simulator by its WebDriverAgent, under the Simulator's lock
        (hmfy's iOS commands'): (ok, the failure, the app in front)."""
        from harmonify.agent.hmfy.ios import LOCK
        from harmonify.devices import wda

        client = wda.Client(ios.port)  # type: ignore[attr-defined]
        try:
            with lock(config.lock_file(LOCK), "type-account", wait=self.lock_wait, stop=self.stopping):
                app = client.active_bundle()
                client.keys(value)
        except SystemExit as e:  # the lock's BUSY or "stopping"
            return False, str(e.code), ""
        except OSError as e:
            return False, f"WebDriverAgent in the iOS Simulator didn't answer: {e}", ""
        return True, "", app

    def check_devices(self) -> tuple[bool, str]:
        """Looks at the run's phones (never at anything the agent sent), wakes and unlocks what it can, and queues a
        PIN or blocked taps for the loop. Each wake takes that phone's lock: the tool asks only after releasing it."""
        found = [(d, phone_state.check(d, lock=path, stop=self.stopping, wait=self.lock_wait))
                 for d, path in self.devices()]
        for d, finding in found:
            if finding in phone_state.PAUSES:
                self.events.put((finding, {"kind": d.kind, "serial": d.serial}))
        self.log("request check-devices: " + (", ".join(f"{d.kind} {d.serial} {f}" for d, f in found) or "no phone"))
        name = {"harmonyos": "the HarmonyOS phone", "android": "the Android phone"}
        lines = [CHECKED[f].format(phone=name[d.kind], never=NEVER) for d, f in found if f != "fine"]
        fine = "both phones look" if len(found) > 1 else f"{name[found[0][0].kind]} looks" if found else \
            "the phones look"
        return True, "\n".join(lines) or f"harmonify: {fine} fine now; run the command again."

    def _newest(self) -> Path | None:
        project = finish.project_dir(self.m)  # work/migrated while a run serves the agent
        root = project.resolve()
        haps = [p for p in project.glob("entry/build/**/outputs/**/*-unsigned.hap")
                if p.resolve().is_relative_to(root) and files.followable(p) and p.is_file()]
        return max(haps, key=lambda p: p.stat().st_mtime).resolve() if haps else None

    def _record(self, ok: bool, built: str = "", **more: bool | str) -> None:
        """An install's record: the build, the round it was installed in and, for one that went in, the code it was
        built from, which a verdict names (hmfy verdict's evidence): `built` as the tool reported it, beside the code
        in ./migrated now; one that went in where the app wasn't is told to `installed`. Never fails the reply."""
        try:
            if ok:  # as final_build: a link or a missing folder is never hashed
                project = finish.project_dir(self.m)
                linked = not os.path.lexists(project) or files.is_link(project)
                more["snapshot"] = "" if linked else endings.project_snapshot(project)
                if built:
                    more["built"] = built
            records.append(self.m, "install", ok=ok, hap=self.hap if ok else "", n=records.last_round(self.m), sync=False,
                           **more)
            if ok and self.new:
                self.installed("harmonyos")
        except Exception:
            pass

    def install_now(self, request: str = "install", hap: Path | None = None,
                    root: Path | None = None) -> hap_install.Outcome:
        """Signs and installs the newest built HAP (or `hap`, under `root`) on the run's phone; an app harmonify didn't
        install is replaced only when the user allowed it for this phone and that very app (the record's `replace`),
        or without asking on a confirmed migration phone, which the screen then says."""
        newest = hap or self._newest()
        if newest is None:
            return hap_install.Outcome(False, "no unsigned .hap: run hmfy build first", "other")
        root = root or finish.project_dir(self.m).parent.resolve()
        seen = installs.seen_in(self.m, "harmonyos", self.serial)  # the user's yes, for that app only
        out = hap_install.install(newest, root=root, signer=self.signer, bundle=self.bundle,
                                  serial=self.serial, lock_path=self.lock_path, hdc=self.hdc, stop=self.stopping,
                                  choice=self.choice, request=request, lock_wait=self.lock_wait, log=self.log,
                                  replace_ok=seen is not None, seen=seen, migration=self.m.name,
                                  held_to=baseline.read(self.m.data))
        if out.trouble is not None:  # the loop's poll takes it and pauses the run
            self.signing_problem = out.trouble
        if out.replaced:  # also when the install failed after the uninstall: the app is gone
            records.append(self.m, "replace", kind="harmonyos", serial=self.serial, app=self.bundle,
                           **({} if seen is not None else {"auto": True}))
            if seen is None and self.state is not None:
                self.state.say(hap_install.replaced_line(self.serial, self.bundle, out.removed))
        if out.replaced or out.ok and seen is not None:  # the yes is spent, needed or not
            installs.used_up(self.m, "harmonyos", self.serial)
        return out

    def handle(self, request: str, hap: Path | None = None, root: Path | None = None) -> tuple[bool, str]:
        out = self.install_now(request, hap, root)
        self.hap, self.new = out.sha256, out.new
        if out.why in USER_ONLY:  # the loop ends the session and pauses until the user acts
            hap = self._newest()
            size = f"{max(1, hap.stat().st_size >> 20)} MB" if hap is not None else "?"
            self.events.put((out.why.replace("not_ours", "replace"), {"kind": "harmonyos", "serial": self.serial} | (
                {"app": self.bundle} if out.why == "not_ours" else {"size": size})))
            return False, USER_ONLY[out.why].format(bundle=self.bundle)
        return out.ok, out.text

    def as_update(self, built: str = "") -> tuple[bool, str]:
        """The `as-update` request: the newest build with its version code lowered by one, installed fresh (a copy
        in a private folder; migrated/ and the build output are never written), started once under the phone lock,
        then the build itself installed over it, so the agent sees what the app does after an update. Each install is
        recorded, the first with `as_update`; either failing ends the request with its text. Both installs come from one
        copy of the build taken when the request arrives, so a build made meanwhile never goes in under `built`."""
        newest = self._newest()
        if newest is None:
            return False, "no unsigned .hap: run hmfy build first"
        with contextlib.ExitStack() as stack:
            try:
                d = stack.enter_context(hap_install.hap_dir())
            except OSError as e:
                if e.errno not in files.NO_SPACE:
                    raise
                return False, hap_install.copy_refused(e, signing.signing_dir() / signing.HAPS)
            build = d / "build-unsigned.hap"
            try:
                hap_install.copy_regular(newest, build, finish.project_dir(self.m).parent.resolve(),
                                         copies=hap_install.AS_UPDATE_COPIES)
                code = hap_patch.lower_version(build, d / "lower-unsigned.hap")
            except OSError as e:
                return False, hap_install.copy_refused(e, d.parent)
            except ValueError as e:
                return False, NO_LOWER.format(e=e)
            ok, kept = self.handle("fresh", d / "lower-unsigned.hap", d)
            # the agent ran install --as-update, logged as install: the verdict's check looks for that command
            kept = kept.replace(hap_install.NOT_CLEARED.format(command="fresh"),
                                hap_install.NOT_CLEARED.format(command="install"))
            self._record(ok, built, as_update=True)
            if not ok:
                return False, kept
            try:
                with lock(self.lock_path, "as-update", wait=self.lock_wait, stop=self.stopping):
                    started = self.hdc("shell", "aa", "start", "-a", "EntryAbility", "-b", self.bundle).strip()
                    time.sleep(3)
            except SystemExit as e:  # the lock's BUSY or "stopping"
                started = str(e.code)
            if "successfully" not in started:
                return False, (f"harmonify installed the lower version ({code}) but couldn't start it: {started}. The "
                               "phone has the lower version now: run hmfy install --as-update again, or hmfy install")
            ok, text = self.handle("install", build, d)
        self._record(ok, built)
        if not ok:
            return False, f"{text}\nThe phone has the lower version ({code}) now: run hmfy install."
        return True, "\n".join(filter(None, (
            f"harmonify installed this build with version code {code}, started it once, then installed the build "
            f"(version code {code + 1}) over it: the app on the phone now runs after an update.", kept)))


MAX_OUT = 1 << 20  # a forwarded command's output, capped
NAME = re.compile(r"[A-Za-z0-9_-]{1,80}\.json")
REPLY_AGE = 1800  # seconds a reply waits for its reader (the tool waits 25 minutes at most)
POLL = 0.1


def run_request(obj: dict) -> list[str] | None:
    """A `run` request's argv (the device command and its arguments), or None: exactly {token, request, args}, args
    a list of strings without NUL, at most MAX_ARGS arguments, the command a declared device command."""
    args = obj.get("args")
    if obj.keys() != {"token", "request", "args"} or not isinstance(args, list) or not 1 <= len(args) <= MAX_ARGS + 1:
        return None
    if not all(isinstance(a, str) and "\0" not in a for a in args) or args[0] not in DEVICE | RECORDS:
        return None
    return args


class Mailbox:
    """A sandboxed AI tool's request channel: `hmfy` writes one request file (the relay's one-line JSON with
    the run's token) into `folder`/requests, renamed into place when complete; this thread reads it without following
    a link (64 KB cap), answers into `folder`/replies (temp name, then renamed), which the agent can read but not
    write, and deletes the request. `forward(argv)` runs a declared device command for the main token (`run`); the
    other requests go to the relay as they would over TCP."""

    def __init__(self, relay: Relay, folder: Path, forward: Callable[[list[str]], tuple[int, str]] | None = None):
        self.relay, self.folder, self.forward = relay, folder, forward
        self.requests, self.replies = folder / "requests", folder / "replies"
        self._stop = threading.Event()
        self._slots = threading.BoundedSemaphore(MAX_CONNECTIONS)
        self._busy: set[str] = set()
        self._thread: threading.Thread | None = None
        self._watch: watch.Folder | None = None
        self.env: dict[str, str] = {}  # the forwarded commands' environment (the loop sets it each round)

    def start(self) -> None:
        """Both folders made fresh (a killed run's stale requests and replies go), then the thread."""
        for sub in ("requests", "replies"):
            files.remove_tree(self.folder, sub)
        config.private_dir(self.folder.parent, own=True)
        config.private_dir(self.folder, own=True)
        for sub in (self.requests, self.replies):  # Windows: as private as the folder, and its sandbox's entry kept
            sub.mkdir(mode=0o777 if os.name == "nt" else 0o700)  # (0o700 there: an access list of its own)
        self._watch = watch.Folder(self.requests)  # a request is taken the moment it is renamed in, not at a poll
        self._thread = threading.Thread(target=self._loop, daemon=True, name=f"mailbox-{self.folder.name}")
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(5)
        if self._watch is not None and (self._thread is None or not self._thread.is_alive()):
            self._watch.close()

    def _loop(self) -> None:
        assert self._watch is not None
        while not self._stop.is_set():
            self._pass()
            self._watch.wait(POLL)  # POLL: only when no change comes

    def _pass(self) -> None:
        """Each request in the folder handed to its own thread (up to MAX_CONNECTIONS), then old replies swept."""
        try:
            names = sorted(e.name for e in os.scandir(self.requests))
        except OSError:
            names = []
        for name in names:
            if name.startswith(".") or name in self._busy:
                continue
            if not NAME.fullmatch(name):
                with contextlib.suppress(OSError):
                    os.unlink(self.requests / name)
                continue
            if not self._slots.acquire(blocking=False):  # over the cap: taken in a later pass
                break
            self._busy.add(name)
            threading.Thread(target=self._one, args=(name,), daemon=True).start()
        self._sweep()

    def _sweep(self) -> None:
        cutoff = time.time() - REPLY_AGE
        with contextlib.suppress(OSError):
            for e in os.scandir(self.replies):
                with contextlib.suppress(OSError):
                    if e.stat(follow_symlinks=False).st_mtime < cutoff:
                        os.unlink(e.path)

    def _read(self, name: str) -> bytes | None:
        """The request's bytes, read without following a link and only from a regular file of at most MAX_LINE.
        Raises PermissionError while Windows still holds a request just renamed in (files.BUSY_GRACE)."""
        try:
            fd = files.open_beneath(self.requests, name, os.O_RDONLY | getattr(os, "O_NONBLOCK", 0))
        except PermissionError:
            raise
        except OSError:
            return None
        with os.fdopen(fd, "rb") as f:
            st = os.fstat(f.fileno())
            if not stat.S_ISREG(st.st_mode) or st.st_size > MAX_LINE:
                return None
            return f.read(MAX_LINE + 1)

    def _one(self, name: str) -> None:
        try:
            try:
                later = False
                try:
                    data = self._read(name)
                except PermissionError:  # just renamed in: read in a later pass, unless it has been refused that long
                    if later := self._young(name):
                        return
                    data = None
                finally:  # gone before any reply: a request is never answered twice
                    if not later:
                        with contextlib.suppress(OSError):
                            os.unlink(self.requests / name)
                reply = self.answer(data) if data is not None and len(data) <= MAX_LINE else None
                if reply is None:
                    self.relay.log("request refused")
                    reply = {"ok": False, "text": "refused"}
            except (Exception, SystemExit) as e:  # a reply always: the waiting command never hangs to its timeout
                try:
                    text = self.relay.masked(f"harmonify error: {type(e).__name__}: {e}")[:MAX_OUT]
                except Exception:  # never the unmasked text
                    text = f"harmonify error: {type(e).__name__}"
                reply = {"code": 1, "out": text, "ok": False, "text": text}  # read by a forwarded and a relay request
            with contextlib.suppress(OSError):
                self._write(name, json.dumps(reply))
        finally:
            self._busy.discard(name)
            self._slots.release()

    def _young(self, name: str) -> bool:
        try:
            age = time.time() - os.stat(self.requests / name, follow_symlinks=False).st_mtime
        except OSError:
            return False
        return 0 <= age < files.BUSY_GRACE  # a time ahead of now is no rename of a moment ago

    def answer(self, data: bytes) -> dict | None:
        """The reply for one request's bytes, or None for a refused one."""
        try:
            obj = json.loads(data.decode("utf-8"))
        except (ValueError, RecursionError):
            return None
        if isinstance(obj, dict) and obj.get("request") == "run":
            token = obj.get("token")
            if self.forward is None or not isinstance(token, str) or not hmac.compare_digest(
                    token.encode("utf-8", "surrogatepass"), self.relay.token.encode()):
                return None
            if (argv := run_request(obj)) is None:
                return None
            code, out = self.forward(argv)
            return {"code": code, "out": self.relay.masked(out)[:MAX_OUT]}
        line = self.relay.reply(data.rstrip(b"\n") + b"\n")
        return json.loads(line) if line else None

    def _write(self, name: str, text: str) -> None:
        fd, tmp = tempfile.mkstemp(dir=self.replies, prefix=".reply-")  # O_EXCL: never follows a link
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        os.chmod(tmp, 0o644)  # the agent reads it (its sandbox user on Windows: the folder's access list)
        files.replace(tmp, self.replies / name)


class _Forks:
    """The round's command server (hmfy/serve.py, POSIX): started through `start` with the first forwarded command's
    environment, and again when that changes or the server has gone. run() gives None when the server didn't take
    the command (gone, or no PID within WAIT seconds): the command then runs as a process of its own."""

    WAIT = 10

    def __init__(self, start: Callable[..., subprocess.Popen], work: Path) -> None:
        self.start, self.work, self.lock = start, work, threading.Lock()
        self.sock: socket.socket | None = None
        self.proc: subprocess.Popen | None = None
        self.env: dict[str, str] | None = None

    def _server(self, env: dict[str, str]) -> socket.socket:
        """The server for `env` (under self.lock)."""
        import sys

        if self.sock is not None and self.env == env and self.proc is not None and self.proc.poll() is None:
            return self.sock
        self.close()
        mine, theirs = socket.socketpair()
        try:
            self.proc = self.start([sys.executable, "-I", "-X", "utf8", "-m", "harmonify.agent.hmfy.serve",
                                    str(theirs.fileno())], cwd=self.work, env=env, stdin=subprocess.DEVNULL,
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, pass_fds=(theirs.fileno(),))
        except BaseException:
            mine.close()
            raise
        finally:
            theirs.close()
        self.sock, self.env = mine, env
        return mine

    def close(self) -> None:
        """The server ends when its socket does (its commands still running finish)."""
        if self.sock is not None:
            self.sock.close()
        self.sock = self.proc = self.env = None

    def run(self, argv: list[str], env: dict[str, str], timeout: float) -> tuple[int, str] | None:
        import select
        import signal

        out_r, out_w = os.pipe()
        st_r, st_w = os.pipe()
        try:
            with self.lock:
                try:
                    socket.send_fds(self._server(env), [json.dumps(argv).encode()], [out_w, st_w])
                except OSError:
                    self.close()
                    os.close(out_r)
                    os.close(st_r)
                    return None
        finally:
            os.close(out_w)
            os.close(st_w)
        with os.fdopen(st_r, "rb") as status, os.fdopen(out_r, "rb") as out:
            first = status.readline() if select.select([status], [], [], self.WAIT)[0] else b""
            if not first.strip().isdigit():  # never forked: it didn't run
                with self.lock:
                    self.close()
                return None
            pid = int(first)

            def kill() -> None:
                with contextlib.suppress(OSError):  # ended just now
                    os.kill(pid, signal.SIGKILL)

            timer = threading.Timer(timeout, kill)
            timer.start()
            try:
                data = out.read(MAX_OUT + 1)
                while out.read(65536):  # drained past the cap so the command never blocks on a full pipe
                    pass
                last = status.readline().strip()
            finally:
                timer.cancel()
        code = int(last) if last.lstrip(b"-").isdigit() else -9
        return code, data[:MAX_OUT].decode("utf-8", "replace")


def forwarder(start: Callable[..., subprocess.Popen], env: Callable[[], dict[str, str]], work: Path,
              stopping: threading.Event, timeout: float = 1800) -> Callable[[list[str]], tuple[int, str]]:
    """Runs a forwarded device command as harmonify's own `python -I -X utf8 -m harmonify.agent.hmfy <command>
    <args>` (argv, no shell) through `start` (the run's unit: it ends with the run), in `work`, with `env()` (the
    current round's values, the TCP relay's port instead of the mailbox: it runs outside the sandbox) and
    HARMONIFY_FORWARDED=1 (never forwarded again): (exit code, its output), the same text the agent would see. POSIX:
    forked from the round's command server (_Forks), which loaded hmfy once; a process of its own when it can't."""
    import sys

    forks = _Forks(start, work) if hasattr(os, "fork") and hasattr(socket, "send_fds") else None

    def run(argv: list[str]) -> tuple[int, str]:
        if stopping.is_set():
            return 1, "stopping"
        env_ = env() | {"HARMONIFY_FORWARDED": "1"}
        if forks is not None and (got := forks.run(argv, env_, timeout)) is not None:
            return got
        p = start([sys.executable, "-I", "-X", "utf8", "-m", "harmonify.agent.hmfy", *argv], cwd=work, env=env_,
                  stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        timer = threading.Timer(timeout, p.kill)
        timer.start()
        try:
            out = p.stdout.read(MAX_OUT + 1) if p.stdout else b""
            if p.stdout:
                while p.stdout.read(65536):  # drained past the cap so the command never blocks on a full pipe
                    pass
            code = p.wait()
        finally:
            timer.cancel()
        return code, out[:MAX_OUT].decode("utf-8", "replace")

    return run
