"""`harmonify setup` as a brand-new customer meets it, for test_setup_screens: run as `python -X utf8 -I
setup_child.py` with a throwaway HOME. The real code, except what would reach outside the test. STEPS=a,b,c walks only
those steps; each screen's lines are appended to $FRAMES (one JSON object a line)."""

import json
import os
import subprocess
from pathlib import Path
from types import SimpleNamespace

from keyring.backend import KeyringBackend

import harmonify.system.secret_store as ss
from harmonify import config, doctor, setup, terminal
from harmonify.ai import backend, codex
from harmonify.devices import matching
from harmonify.setup import ai, tools
from harmonify.system import host, network, usb
from harmonify.terminal import canvas
from harmonify.toolchain import android_sdk, huawei, java, xcode


class Memory(KeyringBackend):
    priority = 1  # type: ignore[assignment]

    def __init__(self) -> None:
        super().__init__()
        self.data: dict[tuple[str, str], str] = {}

    def get_password(self, service, username):
        return self.data.get((service, username))

    def set_password(self, service, username, password):
        self.data[(service, username)] = password

    def delete_password(self, service, username):
        self.data.pop((service, username), None)


MEM = Memory()
ss.backend = lambda: MEM
ss.available = lambda: None
ss.has = lambda name: (ss.SERVICE, name) in MEM.data

network.region_is_china = lambda: False
network._os_proxy = lambda: None
network.api_probe = lambda: "ok"
network.probe_all = lambda hosts: {}

HOME = Path.home()
codex.Codex.program = lambda self: HOME / "standin" / "codex"
codex.Codex.checks = lambda self, m, kind="migrate": codex.Limits([], [], {})
logins = iter([backend.Login(False)])
codex.Codex.login = lambda self: next(logins, backend.Login(True, "subscription"))
ai.subprocess = SimpleNamespace(run=lambda argv, **kw: subprocess.CompletedProcess(argv, 0))  # type: ignore[assignment]

huawei.find = lambda: []
downloads = HOME / "Downloads"
downloads.mkdir(parents=True, exist_ok=True)
host.downloads_dir = lambda: downloads


def _jdk(version: str) -> java.Jdk:
    home = HOME / "jdks" / f"jdk-{version}"
    (home / "bin").mkdir(parents=True, exist_ok=True)
    (home / "bin" / "java").write_text("#!/bin/sh\nexit 0\n")
    (home / "bin" / "java").chmod(0o755)
    (home / "release").write_text(f'JAVA_VERSION="{version}"\n')
    return java.Jdk(home, version)


JDKS = [_jdk("21.0.5"), _jdk("17.0.13")]
tools.java_choices = lambda tools_version: JDKS

LICENCE = android_sdk.Licence("android-sdk-license", "\n".join(f"Licence line {i}." for i in range(1, 201)))
android_sdk.device_parts = lambda kind: ["adb"]


def _prepare(kind, *, ask, ask_licence, also=(), out=None):
    if not ask_licence(LICENCE):
        raise config.ConfigError.keyed("android.licence_declined")
    return None


android_sdk.prepare = _prepare
matching.listed = lambda kind, details=True, udids=False: []
usb.rule_installed = lambda path=usb.RULE_PATH: True
xcode.installed = lambda: None  # a Mac without Xcode: its step waits
xcode.found = lambda: False  # nor one never opened (this Mac's own Xcode)


def _check(name: str, kind: str) -> doctor.Check:
    return doctor.Check(name, kind, list)  # type: ignore[arg-type]


doctor.run = lambda *a, **kw: [
    (_check("servers", "blocking"), [doctor.Line("fail", "adb's server belongs to another program", "close it"),
                                     doctor.Line("fail", "hdc's server belongs to another program", "close it")]),
    (_check("HarmonyOS phone", "now"), [doctor.Line("fail", "No HarmonyOS phone is connected", "plug it in")]),
    (_check("memory", "warning"), [doctor.Line("warn", "This computer has 8 GB of memory", "")]),
]

shown, written = canvas.show, terminal._write


def _frame(where, lines):
    with open(os.environ["FRAMES"], "a", encoding="utf-8") as f:
        f.write(json.dumps({"where": where, "lines": lines}) + "\n")


def _show(lines, row=None, col=None, *, where):
    _frame(where, lines)
    shown(lines, row, col, where=where)


def _write(out):
    if out.startswith(terminal.CLEAR):  # a page: a framed screen with no question, printed
        _frame("top", out[len(terminal.CLEAR):].rstrip("\r\n").split("\r\n"))
    written(out)


canvas.show, terminal._write = _show, _write
only = [int(x) for x in os.environ.get("STEPS", "").split(",") if x]
raise SystemExit(setup.run_setup(start=only[0], only=only) if only else setup.run_setup())
