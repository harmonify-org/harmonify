"""harmonify doctor's checks and their runner, also used by migrate's start and setup's last step. Doctor runs before
setup: it never creates harmonify's folders, starts no server itself and never shows or stores a secret."""

from __future__ import annotations

import http.client
import json
import os
import platform
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Collection
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

import psutil

from harmonify import channel, config, signing, terminal, toolchain
from harmonify.toolchain import huawei, java, paths
from harmonify.agent.hmfy import settings
from harmonify.devices import emulator, matching, servers
from harmonify.devices.matching import output as _listing
from harmonify.messages import Key, Own, printable, t
from harmonify.ai import backend as ai_backend
from harmonify.system import bounded, files, host, network, notify, power, processes, secret_store

Kind = Literal["blocking", "now", "warning"]
KINDS: tuple[Kind, ...] = ("blocking", "now", "warning")
TIMEOUT = 10  # every subprocess call
# A check still running then is reported as failed. The longest bounded check is a phone's: start_servers (60 s), the
# poll for a just-started server (5 s) and the listing (10 s); a bit more on top, and no more.
DEADLINE = 80
# the lowest systems harmonify runs on; the installers refuse below them with the same limits
MIN_KERNEL = (5, 14)  # cgroup.kill (system/processes)
MIN_GLIBC = (2, 31)
MIN_MACOS = (14,)  # Sonoma
MIN_WINDOWS_BUILD = 19045  # Windows 10 22H2; the Windows port's OS check reads it
MEMORY_GIB = 7
FREE_GB = 10
# file systems that can't keep modes or links, and network ones (locks and permissions misbehave there)
BAD_FS = {"vfat", "msdos", "exfat", "ntfs", "ntfs3", "fuseblk", "nfs", "nfs4", "cifs", "smb3", "smbfs", "9p",
          "fuse.sshfs", "afs", "afpfs", "webdav"}  # msdos, exfat, smbfs, afpfs, nfs, webdav: macOS's names
# Windows: the only ones allowed (GetVolumeInformationW's names); a network drive reads "remote", unknown ""
WINDOWS_FS = {"NTFS", "ReFS"}
MCP = Path(__file__).with_name("ai") / "claude_code/mcp.json"


@dataclass(frozen=True)
class Line:
    mark: Literal["ok", "fail", "warn"]
    text: str
    fix: str = ""
    start: bool = False  # a warning a migration's start shows too (its ✗ lines always show)
    note: str = field(default="", compare=False)  # a fine line's few words in its area's grey note
    area: str = field(default="computer", compare=False)  # one of AREAS; run() sets its check's
    command: str = ""  # one to copy, shown on its own line under the text and never wrapped
    prompt: str = field(default="", compare=False)  # the text C's prompt gives instead (one without the command)


@dataclass(frozen=True)
class Check:
    name: str  # English, in the "check itself failed" line the user reports
    kind: Kind
    run: Callable[[], list[Line]]
    pauses: bool = False  # its ✗ fails doctor but not a migration's start: the run pauses on it instead
    area: str = "computer"  # one of AREAS: where doctor shows its lines


def _ok(text: str, note: str = "") -> list[Line]:
    return [Line("ok", text, note=note)]


def _fail(text: str, fix: str) -> list[Line]:
    return [Line("fail", text, fix)]


def _text(e: config.ConfigError) -> str:
    return terminal.error_text(e)



def _harmonify() -> list[Line]:
    text = t("doctor.note.harmonify", version=channel.label())
    return _ok(text, text)


def _os() -> list[Line]:
    if sys.platform == "win32":
        return _windows()
    if sys.platform == "darwin":
        return _macos()
    if (system := platform.system()) != "Linux":
        return [Line("fail", t("os.other", system=system))]  # the reason and what to do are in the one line
    if host.is_wsl():
        return _fail(t("os.wsl"), t("os.wsl.fix"))
    if (cpu := host.cpu()) not in ("x86_64", "amd64"):
        return _fail(t("os.cpu", cpu=cpu), t("os.cpu.fix"))
    if ai_backend.numbers(release := platform.release())[:2] < MIN_KERNEL:
        return _fail(t("os.old", what="Linux", version=release, need=f"Linux {_dotted(MIN_KERNEL)}"), t("os.old.fix"))
    libc = os.confstr("CS_GNU_LIBC_VERSION") if "CS_GNU_LIBC_VERSION" in os.confstr_names else None
    if libc is None or ai_backend.numbers(libc)[:2] < MIN_GLIBC:  # uv's Python and the wheels are built for glibc
        return _fail(t("os.old", what="glibc", version=(libc or "glibc -").split()[-1],
                       need=f"glibc {_dotted(MIN_GLIBC)}"), t("os.old.fix"))
    return _ok(t("os.ok", release=release))


def _windows() -> list[Line]:
    """The installer's rules: the computer's own processor, then the build."""
    if (cpu := host.native_cpu()) not in ("x86_64", "amd64"):
        return _fail(t("os.cpu", cpu=cpu), t("os.cpu.fix"))
    if (build := host.windows_build()) < MIN_WINDOWS_BUILD:
        return _fail(t("os.old", what="Windows build", version=build, need=f"Windows build {MIN_WINDOWS_BUILD}"),
                     t("os.old_windows.fix"))
    return _ok(t("os.ok.windows", version=11 if build >= 22000 else 10, build=build))


def _macos() -> list[Line]:
    """Apple silicon (also for a Python under Rosetta, host.native_cpu) and macOS 14 or newer."""
    if host.native_cpu() != "arm64":
        return _fail(t("os.macos_intel"), t("os.macos_intel.fix"))
    if ai_backend.numbers(version := platform.mac_ver()[0] or "0")[:2] < MIN_MACOS:
        return _fail(t("os.old", what="macOS", version=version, need=f"macOS {_dotted(MIN_MACOS)}"),
                     t("os.old_macos.fix"))
    return _ok(t("os.ok.macos", version=version))


def _dotted(version: tuple[int, ...]) -> str:
    return ".".join(map(str, version))


def _elevated() -> list[Line]:
    """Elevated or root: refused by setup and migrate, ✗ here; nothing to say otherwise."""
    if not host.elevated():
        return []
    return [Line("fail", t("elevated.windows" if sys.platform == "win32" else "elevated.linux"))]


def _sandbox() -> list[Line]:
    """harmonify's sandbox for everything the AI runs and every build of its code: without it, nothing runs."""
    from harmonify.system import box

    got = box.available()
    if got.ok:
        return _ok(t("box.ok", mechanism=got.mechanism))
    return [Line("fail", t("box.missing", mechanism=got.mechanism, why=got.why), got.fix or t("box.missing.fix"))]


def _setup(only: Collection[int] | None = None) -> list[Line]:
    """Setup's required steps done (`only`: of these step numbers)."""
    from harmonify import setup

    try:
        missing = setup.unfinished(live=True, required=True, only=only)
    except config.ConfigError:  # the settings folder or config.json: the folders check's line, with its fix
        return []
    if not missing:
        return _ok(t("doctor.setup.ok"))
    return _fail(t("doctor.setup.fail", steps=", ".join(str(setup.position(n)) for n in missing)),
                 t("doctor.setup.fix", n=setup.position(setup.first_unfinished(True) if only is None else missing[0])))


def _supervision() -> list[Line]:
    if sys.platform == "win32":
        return _jobs()
    mac = ".macos" if sys.platform == "darwin" else ""
    if (why := processes.check_supervision(TIMEOUT)) is None:
        return _ok(t("proc.ok" + mac))
    return _fail(t("proc.fail" + mac, detail=why or "cgroup.kill"), t("proc.fix" + mac))


def _jobs() -> list[Line]:
    """A job takes a suspended child that ends once resumed (system/jobs): every unit of a run starts that way. A job
    this harmonify runs in may refuse it (a program that started harmonify in a job of its own)."""
    from harmonify.system import jobs

    try:
        r = jobs.run([host.system32("cmd.exe"), "/c", "exit"], TIMEOUT, stdin=subprocess.DEVNULL)  # no console key
        why = f"exit {r.returncode}" if r.returncode else ""
    except (OSError, subprocess.TimeoutExpired, psutil.Error) as e:  # psutil: the resume
        why = str(e) or type(e).__name__
    if not why:
        return _ok(t("proc.ok.windows"))
    return _fail(t("proc.fail.windows", detail=why), t("proc.fix.windows"))


def _write_fix(p: Path | str) -> str:
    """How to make a folder of the user's writable again: chmod means nothing on Windows."""
    return t("folders.fix.unwritable_windows" if os.name == "nt" else "folders.fix", path=p)


def _unwritable(p: Path) -> list[Line]:
    """A folder of harmonify's it can't write to: macOS's privacy setting named when it is the cause (its folder
    refuses even a listing), else the permissions' fix."""
    import errno

    if os.name != "nt" and (folder := host.privacy_folder(p, PermissionError(errno.EPERM, ""))):
        return [Line("fail", t("privacy.folder_write.macos", path=p, folder=folder))]
    return _fail(t("folders.unwritable", path=p), _write_fix(p))


def _folders() -> list[Line]:
    base = config.config_path()
    # the folder itself, or the one it will be made in: config.config_file() names the same folder when it can't be
    # entered, so every other check's line about it folds into this one, with its fix
    if not os.path.isdir(top := host.existing(base)):  # a file there or above it: config's own text, folded
        return [Line("fail", t("config.not_folder", path=top))]
    if not files.writable(top):
        return _unwritable(top)
    tools = toolchain.tools_path()
    if tools.exists():  # its rules matter once it holds tools; before that, only a download would make it
        try:
            toolchain.tools_dir()
        except config.ConfigError as e:
            # Windows: the tool folder is always the root's, and the text names the way on
            return _fail(_text(e), "" if sys.platform == "win32" else t("config.tools_dir_fix"))
    for p in (base, base / "locks", base / "signing", tools):  # each only if present: doctor runs before setup
        try:
            st = p.stat()
        except FileNotFoundError:
            continue
        if not stat.S_ISDIR(st.st_mode):  # config's own text: the other checks' copies of it fold into this line
            return [Line("fail", t("config.not_folder", path=p))]
        # config.private_dir's rule, without creating or changing anything; Windows: what it refuses whatever the folder
        if os.name == "nt":
            from harmonify.system import win32

            try:
                owner = win32.security(p)[0]
            except PermissionError:  # the owner can always read it: another account's
                owner = ""
            if owner not in (win32.user_sid(), win32.ADMINS):
                return _fail(t("folders.fail", path=p), t("folders.fix.windows"))
        elif st.st_uid != os.getuid() or st.st_mode & 0o022:
            return _fail(t("folders.fail", path=p), t("folders.fix", path=p))
        if not files.writable(p):  # e.g. mode 500: harmonify writes in each of them
            return _unwritable(p)
    return [Line("ok", t("folders.ok")), *([Line("ok", t("tools_dir.ok", path=tools))] if tools.exists() else [])]


def _keeps_modes_and_links(folder: Path) -> bool:
    """A mode-700 folder and a link made in a temp folder there stick. True when nothing can be written there: the
    migrations folder check reports that."""
    try:
        tmp = Path(tempfile.mkdtemp(prefix="harmonify-doctor-", dir=host.existing(folder)))
    except OSError:
        return True
    try:
        (tmp / "private").mkdir(mode=0o700)
        (tmp / "link").symlink_to("private")
        return stat.S_IMODE((tmp / "private").stat().st_mode) == 0o700 and (tmp / "link").is_symlink()
    except OSError:
        return False
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _disk() -> list[Line]:
    lines = []
    try:
        tools = [p] if (p := toolchain.tools_dir()).exists() else []
    except config.ConfigError:  # the folders check says why
        tools = []
    windows = sys.platform == "win32"  # no mode bits, and links need a privilege: the file system's name decides
    for p in (config.config_path(), config.migrations_path(), *tools):
        fs = host.filesystem(p)
        if fs not in WINDOWS_FS if windows else fs in BAD_FS or not _keeps_modes_and_links(p):
            lines += _fail(t("disk.fail", path=p, fs=fs or "?"), t({"win32": "disk.fix.windows", "darwin": "disk.fix.macos"}
                                                                  .get(sys.platform, "disk.fix")))
        else:
            lines += _ok(t("disk.ok", path=p, fs=fs or "?"))
    return lines


def _migrations() -> list[Line]:
    p = config.migrations_path()
    try:
        config.migrations_dir()  # its rules: the characters hvigor refuses, Claude Code's limits
    except config.ConfigError as e:  # Windows: always the root's Projects, and the text names the way on
        return _fail(_text(e), "" if sys.platform == "win32" else t("migrations.fix"))
    found = host.existing(p)
    if not (found.is_dir() and files.writable(found)):
        return _fail(t("migrations.fail", path=p), t("migrations.fix.windows" if sys.platform == "win32"
                                                     else "migrations.fix"))
    return _ok(t("migrations.ok", path=p))


def _git() -> list[Line]:
    """Windows: Git for Windows, whose Git Bash runs the agent's commands under Claude Code."""
    if sys.platform != "win32":
        return []
    from harmonify.system import git

    if (bash := git.bash()) is None:
        return _fail(t("git.fail"), t("git.fix"))
    return _ok(t("git.ok", path=bash.parent.parent))


def _tools_fix() -> str:
    return t("tools.fix", file=huawei.file_name("<version>"), **huawei.DOWNLOAD_SITES)


def _tools() -> list[Line]:
    try:
        root = config.harmonyos_tools_dir()
    except config.ConfigError as e:
        return _fail(_text(e), _tools_fix())
    tl = huawei.tools(root)
    if problems := huawei.check(tl):
        fixes = {"tools.hook": t("tools.hook.fix"), "tools.quarantined.macos": "", "tools.quarantined.macos.zip": ""}  # its text says what to do
        return [Line("fail", p.text(), fixes.get(p.key, _tools_fix()), command=str(p.params.get("command", "")),
                     prompt=t("tools.quarantined.macos.zip") if p.params.get("command") else "") for p in problems]
    lines = _ok(t("tools.ok", version=tl.version, path=root), t("doctor.note.tools", version=tl.version))
    if (over := huawei.passed_over()) is not None:
        lines.append(Line("warn", over[0], t("tools.passed_over.fix")))
    if text := huawei.warning(tl.version, huawei.sdk_api(root)):
        lines.append(Line("warn", text))
    try:
        b = ai_backend.get(config.get("ai")[0])
    except config.ConfigError:  # the AI check says why
        return lines
    # the build home of the configured AI's builds: a warm-up killed before its build finished left no marker
    return lines + [Line("ok", t("tools.warm.ok")) if huawei.warmed(tl, b) else Line("warn", t("tools.warm.missing"))]


def _java() -> list[Line]:
    try:
        tools = java.tools_version(config.harmonyos_tools_dir())
    except config.ConfigError:
        tools = None  # the tools check says so
    try:
        jdks = java.find()
    except config.ConfigError as e:
        return _fail(_text(e), t("java.fix"))
    if (jdk := java.pick(jdks, tools)) is None:
        return _fail(t("config.no_java", file=config.config_file()), t("java.fix"))
    lines = []
    # the user's choice doesn't fit: never skipped silently (with the tools unknown, their ✗ comes first)
    if config.value("java_home") and jdk is not jdks[0] and (tools is not None or jdks[0].version is None):
        lines.append(Line("warn", _misfit(jdks[0], tools), t("java.fix")))
    elif config.value("java_home") and jdk is not jdks[0] and not java.usable(jdks[0]):
        lines.append(Line("warn", t("box.java_admin", path=jdks[0].home), t("java.fix")))
    if jdk.version is None or tools is not None and jdk.major not in java.need(tools):
        return lines + [Line("fail", _misfit(jdk, tools), t("java.fix"))]
    if not java.usable(jdk):  # Windows: every Java that fits is an administrator's, outside Program Files
        return lines + [Line("fail", t("box.java_admin", path=jdk.home), t("java.fix"))]
    return lines + _ok(t("java.ok", version=jdk.version, path=jdk.home), f"Java {jdk.version}")


def _misfit(jdk: java.Jdk, tools: str | None) -> str:
    if jdk.version is None:
        program = paths.java(jdk.home)  # macOS: one built for Intel Macs only is java.find's None too
        return t("intel_only.macos", tool=program) if host.intel_only(program) else \
            t("config.no_java_here", path=jdk.home)
    return t("java.wrong", version=jdk.version, tools=tools, need="/".join(map(str, java.need(tools))))


def _store() -> Key:
    return Key({"win32": "secrets.store.windows", "darwin": "secrets.store.macos"}.get(sys.platform,
                                                                                       "secrets.store.linux"))


def _store_fix() -> str:
    return "secrets.fix.macos" if sys.platform == "darwin" else "secrets.fix"


def _secrets() -> list[Line]:
    if secret_store.available() is None:
        return _ok(t("secrets.ok", store=_store()), t(_store()))
    return _fail(t("secrets.fail", store=_store()), t(_store_fix()))


def _signing_files() -> tuple[signing.Key, signing.Profile | None] | None:
    """The default key and (one profile for all apps) profile, when the files check passes."""
    data = signing.state() if os.path.isdir(config.config_path()) else None
    if data is None or (key := signing.key_facts(data.get("key"))) is None:
        return None
    if signing.mode() != "shared":  # a profile for each app: no default profile is used, whatever signing.json kept
        return key, None
    profile = signing.saved_profile(data.get("profile"))
    return None if profile is None else (key, profile)


def _signing() -> list[Line]:
    """The files and their passwords. An older setup's signing asks for the files once more."""
    fix = t("signing.fix", command=signing.command())
    # before setup (signing's own lookup would create the folder); os.path: a folder that can't be entered is the
    # folders check's line
    if not os.path.isdir(config.config_path()):
        return _fail(t("signing.fail", detail=t("signing.no_setup")), fix)
    if signing.state() is None and signing.config_path().is_file():
        return _fail(t("signing.old_setup"), "")
    if (found := _signing_files()) is None:
        return _fail(t("signing.fail", detail=t("signing.no_setup")), fix)
    key, profile = found
    copies = [signing.key_dir(key.kid) / "keystore.p12", signing.key_dir(key.kid) / "cert.cer"]
    if not all(p.is_file() for p in copies + ([signing.profile_file(profile.pid)] if profile else [])):
        return _fail(t("signing.fail", detail=t("signing.no_setup")), fix)
    try:  # never a value
        present = secret_store.has(f"{signing.KEY_PWD}/{key.kid}") and \
            secret_store.has(f"{signing.KEYSTORE_PWD}/{key.kid}")
    except secret_store.SecretStoreError:  # e.g. no answer: not knowing isn't "missing"
        return _fail(t("signing.fail", detail=t("secrets.fail", store=_store())), t(_store_fix()))
    if not present:
        return _fail(t("signing.fail", detail=t("signing.no_passwords")), fix)
    return _ok(t("signing.ok"), t("doctor.note.project_signing") if config.value("project_signing") == "on" else "")


def _ai(ai: str | None = None, starting: bool = False) -> list[Line]:
    """The AI tool of `ai` (the `ai` setting's by default): installed, not older than tested (newer is !), and the
    login a round would use, worked out live: its kind, never a key's value."""
    b = ai_backend.get(ai or config.get("ai")[0])
    if (program := b.program()) is not None and host.intel_only(program):  # macOS: no Rosetta
        return _fail(t("intel_only.macos", tool=program), t("ai.missing.install", install=b.installer()[-1]))
    if program is None or (version := b.version()) is None:
        # setup installs the AI setting's tool: another one, a migration's own, by its installer
        fix = t("ai.missing.fix", tool=b.tool) if b.name == config.get("ai")[0] else \
            t("ai.missing.install", install=b.installer()[-1])
        return _fail(t("ai.missing", tool=b.tool), fix)
    oldest, newest = b.tested
    if ai_backend.numbers(version) < ai_backend.numbers(oldest):
        return _fail(t("ai.old", tool=b.tool, version=version, oldest=oldest),
                     t("ai.old.fix", command=b.update_command()))
    newer = [Line("warn", t("ai.new", tool=b.tool, version=version, newest=newest))] \
        if ai_backend.numbers(version) > ai_backend.numbers(newest) else []
    try:
        state = b.live(fresh=True)
    except config.ConfigError as e:  # a provider variable, a login in its settings, or a status it can't tell
        return _fail(_text(e), "") + newer
    if not state.ok and b.name == "custom":  # no address, model or passed test yet
        return _fail(t("ai.custom.unset"), t("ai.custom.unset.fix")) + newer
    if not state.ok:
        return _fail(t("ai.logged_out", tool=b.tool), t("ai.logged_out.fix", command=b.customer_login_text())) + newer
    if b.driver == "codex":  # its company settings and doctor read next: a login is no use without them
        newer += _codex(b, version)
        if any(line.mark == "fail" for line in newer):
            return newer
    if b.name == "custom":  # the customer's own AI service: what it is, its key by presence, and what wasn't tested
        s = b.service  # type: ignore[attr-defined]
        return [*_ok(t("ai.ok.custom", tool=b.tool, version=version, how=b.how_words(state.how))),
                *_ok(t("ai.custom.key.saved" if s.key else "ai.custom.key.none", host=s.host)),
                Line("warn", t("ai.custom.no_images" if not s.images else "ai.custom.untested", model=s.model)), *newer]
    lines = _ok(t("ai.ok", tool=b.tool, version=version, how=b.how_words(state.how, state.source, state.plan)))
    if state.both:  # which of the two the runs use, and how to change it
        choice, other = ("api_key", "subscription") if state.how in ai_backend.KEY_KINDS else ("subscription", "api_key")
        lines += _ok(t("ai.login_both", tool=b.tool, name=b.login_var("api_key_env"),
                       choice=t(f"config.value.{choice}"), key=f"{b.name}_login", other=other))
    lines += newer
    if state.plan in ("team", "enterprise") and state.org:  # its server-managed settings can't be seen
        lines.append(Line("warn", t("ai.org", org=state.org)))
    return lines


def _codex(b: ai_backend.Backend, version: str) -> list[Line]:
    """GPT's own checks: the company layers' refusals (✗; a setting that loosens harmonify's limits is !, shown at a
    migration's start too), then the new features harmonify hasn't reviewed, which its rounds leave on (!)."""
    from harmonify.ai import codex

    try:
        lim = b.checks(None)  # type: ignore[attr-defined]
        program = b.program()
        new = codex.new_features(codex.features_list(program, b.tool_env(codex.empty_home()))) if program else []  # type: ignore[attr-defined]
    except config.ConfigError as e:
        return _fail(_text(e), "")
    lines = [Line("warn", t("ai.codex_loosened", what="; ".join(lim.loosened)), start=True)] if lim.loosened else []
    return [Line("ok", t("ai.codex_sandbox_ready")), *lines,
            *([Line("warn", t("ai.codex_new_features", version=version, names=", ".join(new)))] if new else [])]


def _ai_managed() -> list[Line]:
    """Company-managed settings of the AI tool, by their places' existence only."""
    b = ai_backend.get(config.get("ai")[0])
    return [Line("warn", t("ai.managed", tool=b.tool, where=", ".join(found)))] if (found := b.managed()) else []


def _consent() -> list[Line]:
    """The consent for the default AI's provider: not a fault when missing, migrate asks for it."""
    from harmonify import consent

    b = ai_backend.get(config.get("ai")[0])
    provider = b.consent_id
    try:
        if not b.live().how:  # signed out: the AI check says so, and the acknowledgement waits for a sign-in
            return []
        agreed = consent.given(provider)  # the acknowledgement for today's login kind
    except config.ConfigError:  # can't tell: the AI check says why
        return []
    if agreed and (s := consent.status(provider)) is not None:
        return _ok(t("consent.doctor_given", provider=b.provider, date=s[2][:10], n=consent.shown_version(s)))
    return [Line("warn", t("consent.doctor_missing", provider=b.provider))]


def _ai_reachable() -> list[Line]:
    """The AI's service answers now (the probe the loop's network wait uses)."""
    b = ai_backend.get(config.get("ai")[0])
    if network.reachable(b.api_url(b.login_kind(None))):
        return _ok(t("ai.reachable.ok", provider=b.provider))
    return [Line("warn", t("ai.reachable.warn", provider=b.provider), t("ai.reachable.fix"))]


def _signing_match() -> list[Line]:
    """The default profile is a debug profile made for the key's certificate (blocking; no password needed)."""
    if (found := _signing_files()) is None or found[1] is None:
        return []  # the files check says so, or a profile for each app
    key, profile = found
    if profile.type != "debug":
        return _fail(t("signing.profile_release", file=profile.name), t("signing.fix", command=signing.command()))
    if profile.dev_cert_sha256 != key.leaf_sha256:
        return _fail(t("signing.profile_not_cert", profile=profile.name), t("signing.fix", command=signing.command()))
    return _ok(t("signing.ok_together"))


def _signing_expiry() -> list[Line]:
    """Expired: ✗, but a migration pauses on it rather than refusing to start. Ending within 30 days: !."""
    if (found := _signing_files()) is None:
        return []
    key, profile = found
    now, fix = datetime.now(timezone.utc), t("signing.renew.fix", command=signing.command())
    # the profile alone: never sends a customer with a good certificate into a renewal (3 certificates per account)
    profile_fix = t("signing.renew_profile.fix", command=signing.command())
    if key.cert_not_after <= now:
        return _fail(t("signing.cert_expired", date=signing.day(key.cert_not_after)), fix)
    if profile is not None and profile.not_after <= now:
        return _fail(t("signing.profile_expired", date=signing.day(profile.not_after)), profile_fix)
    if (soon := signing.expires_soon(key, profile, now)) is not None:
        first = profile_fix if profile is not None and profile.not_after < key.cert_not_after else fix
        return [Line("warn", t("signing.expires_soon", date=soon.isoformat(), days=(soon - now.astimezone().date()).days), first)]
    ends = min(key.cert_not_after, profile.not_after) if profile else key.cert_not_after
    return _ok(t("signing.valid_until", date=signing.day(ends)), t("doctor.note.signing", date=signing.day(ends)))


def _proxy() -> list[Line]:
    """The proxy works for harmonify's tools: no proxy script without an address, no domain login, and a login when
    it asks for one (the saved one belongs to this proxy and isn't refused)."""
    p = network.proxy()
    # a SOCKS or https:// variable: refused, never a silent direct connection. It blocks unless an http:// proxy
    # found after it is used
    lines = [Line("warn" if isinstance(p, network.Proxy) else "fail", text, t("network.env_refused.fix"))
             for text in network.refused()]
    if isinstance(p, network.Script):
        return lines + _fail(t("network.script_fail"), t("network.script.fix"))
    if p is None:
        return lines or _ok(t("network.direct"), t("doctor.note.no_proxy"))
    return lines + _proxy_reached(p)


def _proxy_reached(p: network.Proxy) -> list[Line]:
    got = network.api_probe()
    if got == "domain_login":
        return _fail(t("network.domain_login", host=p.hostport()), t("network.domain_login.fix"))
    if got == "login_needed" and (saved := network.login_for()) and saved != p.hostport():
        return _fail(t("network.login_other_proxy", saved=saved, current=p.hostport()), t("network.login.fix"))
    if got in ("login_needed", "login_refused"):
        return _fail(t(f"network.{got}", host=p.hostport()), t("network.login.fix"))
    return _ok(t("network.ok", proxy=p.shown()), t("doctor.note.proxy", proxy=p.shown()))


def _servers() -> list[Line]:
    lines = []
    for name, port in (("hdc", servers.hdc_port()), ("adb", servers.adb_port())):
        if isinstance(servers.server_program(port, name), servers.Unknown):
            lines += _fail(t("servers.fail", name=name, port=port), t("servers.fix"))
    return lines or _ok(t("servers.ok"))


def _none(text: str, fix: str = "") -> Line:
    """No phone connected: ✗ until setup is complete, then !."""
    from harmonify import setup

    return Line("warn" if setup.complete() else "fail", text, fix)


def _no_phone(text: str, fix: str = "") -> Line:
    """_none for no phone listed; on macOS with the answer to the Mac's "allow the accessory" question too."""
    return _none(text, " ".join(filter(None, (fix, t("setup.accessory.macos") if sys.platform == "darwin" else ""))))


def _server(name: str, port: int) -> Path | list[Line]:
    """The running server's program after start_servers, else the line saying why there is none. Listing only talks
    to a running server of ours, so it can't start one that would hold doctor's pipes."""
    log: list[str] = []
    servers.start_servers(log.append, name)  # outside doctor, allowed-list environment, no pipes
    end = time.monotonic() + (0 if log else 5)  # a server just started may need a moment to listen
    while isinstance(found := servers.server_program(port, name), servers.Free) and time.monotonic() < end:
        time.sleep(0.2)
    match found:
        case servers.Ours(path):
            return path
        case servers.Unknown():
            return [Line("warn", t("servers.fail", name=name, port=port), t("servers.fix"))]
    why = "; ".join(m.removeprefix(f"couldn't start the {name} server: ") for m in log)  # the line says that already
    return [Line("warn", t("servers.not_started", name=name, detail=why or "?"), t("servers.not_started.fix"))]


def _devices(found: dict[str, str], ready: str, ok_key: str, system: str) -> list[Line]:
    """One ✓ line for the ready ones, one ! line (with its fix) per device in another state."""
    good = [s for s, state in found.items() if state.lower() == ready]
    lines = [Line("ok", t(ok_key, serials=", ".join(good)), note=f"{system} {', '.join(good)}")] if good else []
    for serial, state in found.items():
        if state.lower() in ("unauthorized", "offline"):
            lines.append(Line("warn", t(f"device.{state.lower()}", serial=serial), t(f"device.{state.lower()}.fix")))
        elif state.lower() != ready:
            lines.append(Line("warn", t("device.other", serial=serial, state=state), t("phone.none.fix")))
    return lines


def _found(kind: matching.Kind, argv: list[str], env: dict[str, str] | None = None) -> tuple[dict[str, str], list[Line]]:
    """Serial -> state of the listed devices; once a phone of `kind` is confirmed, only the confirmed ones, and a
    line for each other ready one while none of the confirmed is ready (never dropped without a word)."""
    found = {d.serial: d.state for d in matching.parse(kind, _listing(argv, env))}
    if not (confirmed := config.phones()[kind]):
        return found, []
    ready = [s for s, state in found.items() if state.lower() == matching.READY[kind]]
    others = [] if set(ready) & set(confirmed) else [
        s for s in ready if not (s.startswith("emulator-") and emulator._named_ours(s))]
    return ({s: state for s, state in found.items() if s in confirmed},
            [Line("warn", t("device.unconfirmed", serial=s), t("device.unconfirmed.fix")) for s in others])


def _harmonyos_targets() -> tuple[Path, dict[str, str], list[Line]] | list[Line]:
    """hdc's program, the HarmonyOS devices (serial: state; only the confirmed ones once a phone is confirmed) and
    the lines for the others, else the lines saying why there are none."""
    path = _server("hdc", servers.hdc_port())
    if isinstance(path, list):
        return path
    found, others = _found("harmonyos", [str(path), "-p", "list", "targets", "-v"])
    if not found and (confirmed := config.phones()["harmonyos"]):
        return [*(_no_phone(t("phone.missing", serial=s), t("phone.none.fix")) for s in confirmed), *others]
    return path, found, others


def _udid(hdc: Path, serial: str) -> str:
    """The phone's device ID (UDID, 64 hex), as a debug profile lists it; "" when it can't be read."""
    try:
        out = _listing([str(hdc), "-p", "-t", serial, "shell", "bm", "get", "--udid"])
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return m[0] if (m := re.search(r"\b[0-9A-Fa-f]{64}\b", out)) else ""


def _harmonyos_phone() -> list[Line]:
    found = _harmonyos_targets()
    if isinstance(found, list):
        return found
    path, targets, others = found
    lines = _devices(targets, "connected", "phone.ok", "HarmonyOS") or [_no_phone(t("phone.none"), t("phone.none.fix"))]
    lines += others
    signed = _signing_files()
    if signed is None or signed[1] is None:  # no default profile to be in: the signing lines say why
        return lines
    for serial in (s for s, state in targets.items() if state.lower() == "connected"):
        udid = _udid(path, serial)
        if udid and udid in signed[1].udids:
            lines.append(Line("ok", t("signing.phone_in", serial=serial)))
        elif udid:
            lines.append(Line("warn", t("signing.phone_not_in", serial=serial, udid=udid),
                              t("signing.phone_not_in.fix", command=signing.command())))
    return lines


def _android_phone() -> list[Line]:
    if config.source_apps() == "ios":  # no Android device set up for iOS apps only
        return []
    if settings.adb_missing():
        return [_none(t("android.adb_missing"))]
    path = _server("adb", servers.adb_port())
    if isinstance(path, list):
        return path
    found, others = _found("android", [str(path), "devices"], os.environ | servers.adb_env(path))  # its own adb's HOME
    if config.get("android_device")[0] == "emulator":  # a real phone is never used then, so never asked about
        others = []
    return (_devices(found, "device", "android.ok", "Android") or [_no_phone(t("android.none"))]) + others


def _xcode() -> list[Line]:
    """Xcode, on a Mac whose Your apps pick has iOS apps."""
    return [] if config.source_apps() == "android" else xcode_lines()


def _simulator() -> list[Line]:
    return [] if config.source_apps() == "android" else simulator_lines()


def xcode_lines() -> list[Line]:
    """Xcode's line: missing, too old, or found (an iOS migration's start blocks on the first two)."""
    from harmonify.toolchain import xcode

    if (x := xcode.installed()) is None:
        return _fail(t("xcode.closed"), t("xcode.closed.fix")) if xcode.found() else \
            _fail(t("xcode.none"), t("xcode.none.fix"))
    if not xcode.supported(x):
        return _fail(t("xcode.old", version=x.version, min=xcode.MIN_MAJOR), t("xcode.old.fix"))
    return [Line("ok", t("xcode.ok", version=x.version, path=str(x.app)))]


def _iphone() -> list[Line]:
    """The iPhone picked for iOS originals (ios_device), plugged in with Developer Mode on."""
    if config.source_apps() == "android" or config.value("ios_device") != "iphone":
        return []
    from harmonify.devices import iphone
    from harmonify.toolchain import xcode

    x = xcode.installed()
    if (found := iphone.phones(x.developer if x else "")) is None:
        return _fail(t("iphone.unknown"), t("iphone.unknown.fix"))
    want = iphone.saved().get("udid")  # the one setup picked; before that, the first plugged in
    if (p := next((f for f in found if f.udid == want or not want), None)) is None:
        return _fail(t("iphone.none"), t("iphone.none.fix"))
    if not p.developer_mode:
        return _fail(t("iphone.developer_mode", name=p.name), t("iphone.developer_mode.fix"))
    return [Line("ok", t("iphone.ok", name=p.name, version=p.version))]


def simulator_lines() -> list[Line]:
    """The iOS Simulator runtimes of the Xcode found; nothing when there is none (the Xcode line says it)."""
    from harmonify.toolchain import xcode

    if (x := xcode.installed()) is None or not xcode.supported(x):
        return []
    if (found := xcode.runtimes(x)) is None:  # simctl failed or timed out: Xcode isn't set up, never "none"
        return _fail(t("simulator.unknown", version=x.version), t("simulator.unknown.fix"))
    if not found:
        return _fail(t("simulator.none", version=x.version), t("simulator.none.fix", gb=xcode.RUNTIME_GB))
    names = found[0].name + (f" ({t('simulator.also', others=', '.join(r.name for r in found[1:]))})"
                             if len(found) > 1 else "")
    return [Line("ok", t("simulator.ok", runtimes=names))]



def _virtualisation(kind: str | None = None) -> list[Line]:
    """The emulator's acceleration: ✗ when the migration starting (its Android device `kind`), or else this
    computer's migrations, use the emulator; else !. A check that couldn't run is only !, never a false ✗."""
    if kind == "ios" or (kind is None and config.source_apps() == "ios"):  # no emulator for an iOS app
        return []
    how, why = emulator.accel()
    if how:
        ending = [Line("warn", t("virt.aehd_ending"), t("virt.aehd_ending.fix"))] if how == "aehd" else []
        return [Line("ok", t("virt.ok", how=Key(f"virt.how.{how}")), note=t(f"virt.how.{how}")), *ending]
    mark: Literal["fail", "warn"] = "fail" if (kind or config.get("android_device")[0]) == "emulator" else "warn"
    hint = " " + t("android.phone_hint")
    if why == "linux":
        from harmonify import setup

        return [Line(mark, t("virt.fail.linux"), t("virt.fix.linux", n=setup.position(9)) + hint)]
    if why in ("feature", "firmware"):
        return [Line(mark, t("virt.fail.windows"), t(f"virt.fix.windows_{why}") + hint)]
    if why == "macos":  # no Hypervisor.framework: a Mac in a virtual machine, say
        return [Line(mark, t("virt.fail.macos"), t("virt.fix.emulator"))]
    if why == "emulator":  # its own no: no Windows step or restart would change it
        return [Line(mark, t("virt.fail.emulator"), t("virt.fix.emulator"))]
    if why == "unknown":
        return [Line("warn", t("virt.unknown.windows"))]
    return []  # macOS: step 7


def _smart_app_control() -> list[Line]:
    """Windows Smart App Control: on is !, the installer's verdict; evaluation blocks nothing yet."""
    match host.sac_state():
        case "on":
            return [Line("warn", t("sac.warn"), t("sac.fix"))]
        case "evaluation":
            return _ok(t("sac.evaluation"))
        case "off":
            return _ok(t("sac.ok"))
    return []  # not Windows, or a Windows without it


def _long_paths() -> list[Line]:
    """Windows' long-path setting (setup offers it in step 12): off, a build in a deep folder can fail."""
    if sys.platform != "win32":
        return []
    if host.long_paths():
        return _ok(t("longpaths.ok"))
    return [Line("warn", t("longpaths.warn"), t("longpaths.fix"))]


def _sandbox_route(ai: str | None = None) -> list[Line]:
    """✗ with the exact fix when the sandbox of `ai`'s commands (a migration's own AI; the `ai` setting's by default)
    can't start on this computer (box.available), else none."""
    from harmonify.system import box

    try:
        driver = ai_backend.get(ai or config.get("ai")[0]).driver
    except config.ConfigError:  # an AI config.json names that harmonify doesn't know: the AI check says so
        driver = ""
    got = box.available(driver)
    if got.ok:
        return []
    return _fail(t("box.check.unavailable", mechanism=got.mechanism, why=got.why),
                 t("box.check.fix", fix=got.fix or t("box.missing.fix")))


def _sandbox_self_test(ai: str | None = None) -> list[Line]:
    """harmonify's sandbox starts on this computer for `ai`'s commands and holds (nothing outside read, written or
    reached), and how many toolchain folders every box reads."""
    from harmonify.system import box
    from harmonify.system.box import selfcheck

    if failed := _sandbox_route(ai):
        return failed
    got = box.available()
    try:
        leak = selfcheck.run(config.config_dir() / "box-check-doctor")
        found = len(box.toolchains().ro)
    except (OSError, config.ConfigError) as e:
        leak = f"no check ({e})"
    if leak:
        return _fail(t("box.check.leaked", mechanism=got.mechanism, what=leak), t("box.check.leaked.fix"))
    shown = got.mechanism
    if sys.platform == "win32":  # Claude's commands in Windows' process container where this Windows has one
        from harmonify.system.box import windows

        engine, why = windows.claude_box()
        shown += "; " + (t("box.check.claude_old", mechanism=engine, why=why) if why else
                         t("box.check.claude", mechanism=engine))
    return _ok(t("box.check.ok", mechanism=shown), t("box.check.note", mechanism=shown, found=found))


def _memory() -> list[Line]:
    have = psutil.virtual_memory().total / 2**30
    if have >= MEMORY_GIB:
        return _ok(t("memory.ok", have=f"{have:.1f}"), t("doctor.note.memory", have=f"{have:.1f}"))
    return [Line("warn", t("memory.warn", have=f"{have:.1f}", need=MEMORY_GIB), t("memory.fix"))]


def _disk_free() -> list[Line]:
    p = config.migrations_path()
    have = shutil.disk_usage(host.existing(p)).free / 1e9
    if have >= FREE_GB:
        return _ok(t("disk_free.ok", free=f"{have:.1f}"), t("doctor.note.free", free=f"{have:.1f}"))
    return [Line("warn", t("disk_free.warn", have=f"{have:.1f}", need=FREE_GB, path=p),
                 t("disk_free.fix.windows" if sys.platform == "win32" else "disk_free.fix"))]


def _keep_awake() -> list[Line]:
    with power.awake("harmonify doctor checks keep-awake") as why:  # one lock, opened and closed at once
        pass
    mac = sys.platform == "darwin"  # a closed lid still sleeps
    if why is None:
        return _ok(t("keep_awake.ok.macos" if mac else "keep_awake.ok"), t("doctor.note.awake"))
    return [Line("warn", t("keep_awake.warn", why=why), t("keep_awake.fix.macos" if mac else "keep_awake.fix"))]


def _notifications() -> list[Line]:
    if (why := notify.available()) is None:
        return _ok(t("notifications.ok"))
    if sys.platform == "darwin":  # the terminal shows them (setup asks whether one showed), or the bell only
        name = notify.terminal_app()
        return _ok(t("notifications.terminal.macos", terminal=name)) if name else \
            [Line("warn", t("notifications.bell_only.macos"))]
    if why == "unconfirmed":
        return [Line("warn", t("notifications.unconfirmed"))]
    return [Line("warn", t("notifications.warn", why=why), t("notifications.fix"))]


def _download_servers() -> list[Line]:
    """The download servers this computer will use answer through the proxy, with the certificates the tools get.
    "Untrusted" only when the OS verifier rejects the certificate too."""
    states = network.probe_all(network.download_hosts())
    if all(s == "ok" for s in states.values()):
        return _ok(t("network.servers_ok", hosts=", ".join(states)), t("doctor.note.download", n=len(states)))
    proxied = isinstance(network.proxy(), network.Proxy)
    lines = []
    for name, got in states.items():
        if got == "untrusted":
            lines.append(Line("warn", t("network.untrusted", host=name), t("network.untrusted.fix")))
        elif got in ("login_needed", "login_refused", "domain_login"):
            lines.append(Line("warn", t("network.server_fail", host=name), t("network.login.fix")))
        elif got != "ok":
            fix = "network.server_fail.proxy" if proxied or network.china() else "network.server_fail.china"
            lines.append(Line("warn", t("network.server_fail", host=name), t(fix)))
    return lines


def _hulistmi() -> list[Line]:
    url = json.loads(MCP.read_text(encoding="utf-8"))["mcpServers"]["hulistmi"]["url"]
    try:  # harmonify's proxy and certificates; bounded: urlopen's timeout leaves out the DNS lookup
        bounded(lambda: network.urlopen(urllib.request.Request(url, method="HEAD"), timeout=5).close(), 5)
    except urllib.error.HTTPError:
        pass  # it answered
    except (OSError, http.client.HTTPException):
        return [Line("warn", t("hulistmi.warn"), t("hulistmi.fix"))]
    return _ok(t("hulistmi.ok"), "hulistmi")


CHECKS: list[Check] = [  # registry order is the print order
    Check("harmonify", "warning", _harmonify),
    Check("operating system", "blocking", _os),
    Check("elevated", "blocking", _elevated),
    Check("sandbox", "blocking", _sandbox),
    Check("setup", "blocking", _setup),
    Check("systemd" if sys.platform == "linux" else "process control", "blocking", _supervision),
    Check("folders", "blocking", _folders),
    Check("disk", "blocking", _disk),
    Check("migrations folder", "blocking", _migrations),
    Check("Git for Windows", "blocking", _git),
    Check("HarmonyOS tools", "blocking", _tools, area="harmonyos"),
    Check("Java", "blocking", _java, area="java"),
    Check("password store", "blocking", _secrets, area="secrets"),
    Check("signing", "blocking", _signing, area="harmonyos"),
    Check("signing match", "blocking", _signing_match, area="harmonyos"),
    Check("signing expiry", "blocking", _signing_expiry, pauses=True, area="harmonyos"),
    Check("servers", "blocking", _servers, area="java"),
    Check("proxy", "blocking", _proxy, area="network"),
    Check("AI tool", "blocking", _ai, area="ai"),
    Check("HarmonyOS phone", "now", _harmonyos_phone, area="phones"),
    Check("Android phone", "now", _android_phone, area="phones"),
    Check("Xcode", "now", _xcode, area="phones"),  # "now": an Android migration on a Mac set up for both never waits for Xcode
    Check("iOS Simulator", "now", _simulator, area="phones"),
    Check("iPhone", "now", _iphone, area="phones"),
    Check("AI service", "now", _ai_reachable, area="ai"),
    Check("AI consent", "now", _consent, area="ai"),
    Check("download servers", "now", _download_servers, area="network"),
    Check("virtualisation", "blocking", _virtualisation),
    Check("Smart App Control", "warning", _smart_app_control),
    Check("long paths", "warning", _long_paths),
    Check("sandbox self-test", "now", _sandbox_self_test),  # every AI session runs it first: no start waits on it
    Check("memory", "warning", _memory),
    Check("free space", "warning", _disk_free),
    Check("keep-awake", "warning", _keep_awake),
    Check("notifications", "warning", _notifications, area="notifications"),
    Check("hulistmi", "warning", _hulistmi, area="network"),
    Check("AI settings", "warning", _ai_managed, area="ai"),
]


def _crashed(check: Check, error: str) -> list[Line]:
    return _fail(t("doctor.crashed", name=check.name, error=error), t("doctor.crashed.fix"))


def _safe(check: Check) -> list[Line]:
    try:
        return check.run()
    except config.ConfigError as e:
        if e.key:  # e.g. a broken config.json: its own text says what is wrong
            try:
                fix = t("doctor.config_fix", file=config.config_file())
            except config.ConfigError:  # the config folder itself is the problem: the text names it
                fix = ""
            return [Line("fail", _text(e), fix)]
        return _crashed(check, type(e).__name__)
    except BaseException as e:  # SystemExit (ConfigError) too: a crashed check is ✗ whatever its kind
        return _crashed(check, type(e).__name__)


def run(kinds: Collection[Kind] = KINDS, names: Collection[str] | None = None,
        ai: str | None = None, kind: str | None = None,
        setup_steps: Collection[int] | None = None) -> list[tuple[Check, list[Line]]]:
    """Runs the checks of `kinds` (and `names`, when given) side by side; their lines in registry order. Daemon
    threads, so a check that hangs past DEADLINE is reported and can't hold the exit either. `ai`: the AI of the
    migration starting, whose tool the AI check looks at; else the settings'. `kind`: its Android device, which
    the virtualisation check judges; else the setting."""
    chosen = [c for c in CHECKS if c.kind in kinds and (names is None or c.name in names)]
    if ai is not None:  # a migration's start: its own AI, and its own sandbox
        chosen = [replace(c, run=lambda: _ai(ai, starting=True)) if c.run is _ai else
                  replace(c, run=lambda: _sandbox_self_test(ai)) if c.run is _sandbox_self_test else c for c in chosen]
    if kind is not None:
        chosen = [replace(c, run=lambda: _virtualisation(kind)) if c.run is _virtualisation else c for c in chosen]
    if setup_steps is not None:  # only the setup steps the command uses (install's)
        chosen = [replace(c, run=lambda: _setup(setup_steps)) if c.run is _setup else c for c in chosen]
    results: dict[int, list[Line]] = {}

    def work(i: int, check: Check) -> None:
        results[i] = _safe(check)

    threads = [threading.Thread(target=work, args=(i, c), daemon=True) for i, c in enumerate(chosen)]
    for th in threads:
        th.start()
    end = time.monotonic() + DEADLINE
    for th in threads:
        th.join(max(0.0, end - time.monotonic()))
    seen: set[tuple[str, str]] = set()
    out = []
    for i, c in enumerate(chosen):
        lines = []
        for line in results[i] if i in results else _crashed(c, "TimeoutError"):
            if line.mark == "fail" and (line.mark, line.text) in seen:
                continue  # one broken setting read by several checks: shown and counted once, with the first fix
            seen.add((line.mark, line.text))
            lines.append(replace(line, area=c.area))
        out.append((c, lines))
    return out


def failed(results: list[tuple[Check, list[Line]]]) -> list[Line]:
    return [line for _, lines in results for line in lines if line.mark == "fail"]


AREAS = ("computer", "secrets", "harmonyos", "java", "ai", "phones", "network", "notifications")  # the print order
AI_NAMES = {"gpt": "GPT", "claude": "Claude"}
# fixes the fix prompt leaves to the user: setup needs them, and the agent stays out of harmonify's settings
USERS_OWN = ("harmonify setup", "harmonify config", "config.json")


@dataclass(frozen=True)
class Area:
    name: str
    note: str
    lines: list[Line]

    @property
    def mark(self) -> Literal["ok", "fail", "warn"]:
        """The worst of its lines'."""
        marks = {line.mark for line in self.lines}
        return "fail" if "fail" in marks else "warn" if "warn" in marks else "ok"


def _ai_note(ai: str | None) -> str:
    """The AI area's note, also when it fails: the AI chosen and its tool, the only one checked."""
    try:
        b = ai_backend.get(ai or config.get("ai")[0])
    except config.ConfigError:  # the AI check says why
        return ""
    return t("doctor.note.ai", ai=AI_NAMES.get(b.name, b.provider), tool=b.tool)


def areas(lines: list[Line], ai: str | None = None) -> list[Area]:
    """Every area, in AREAS' order, with its lines; a fine area's note gathers its lines' notes. `ai`: the migration's
    AI, else the setting's."""
    out = []
    for key in AREAS:
        mine = [line for line in lines if line.area == key]
        ok = all(line.mark == "ok" for line in mine)
        notes = [_ai_note(ai) if key == "ai" else "", *(line.note for line in mine if ok)]
        out.append(Area(t(f"doctor.area.{key}"), t("doctor.note_sep").join(n for n in notes if n), mine))
    return out


def sentence(text: str) -> str:
    """`text` ending in a full stop (the language's) unless it ends in one already."""
    return text if text.endswith((".", "。", "!", "！", "?", "？", ":", "：")) else t("doctor.sentence", text=text)


def fix_prompt(found: list[Area], system: str) -> str:
    """A prompt for the user's own AI agent (Claude Code, Codex, ...) to fix the ✗ and ! lines on this computer: each
    with harmonify's fix, but `harmonify setup` and harmonify's settings are left to the user. Only the lines' own
    texts, which never hold a secret; nothing from the fine lines."""
    items = []
    for line in (line for area in found for line in area.lines if line.mark != "ok"):
        text = line.prompt or line.text
        item = "- " + (t("doctor.prompt.warning", text=text) if line.mark == "warn" else sentence(text))
        if line.fix and not any(own in line.fix for own in USERS_OWN):
            item += "\n  " + t("doctor.prompt.fix", fix=line.fix).replace("\n", "\n  ")
        items.append(item)
    lines = "\n".join(items).split("\n")  # harmonify's own lines, and their line breaks; a control in one escaped
    return t("doctor.prompt", system=system, problems=Own("\n".join(map(printable, lines))))


def start_checks(ai: str | None = None, kind: str | None = None) -> list[Line]:
    """What blocks a migration's start for its AI `ai` and Android device `kind` (✗; a check that pauses the run
    instead doesn't), and the warnings a start shows too."""
    return [line for c, lines in run(("blocking",), ai=ai, kind=kind) if not c.pauses
            for line in lines if line.mark == "fail" or line.start] + _sandbox_route(ai)


def inspection_checks(ai: str | None) -> list[Line]:
    """The host and recorded AI tool checks a read-only code check needs."""
    process = "systemd" if sys.platform == "linux" else "process control"
    names = ("operating system", process, "proxy", "AI tool")
    if ai and ai_backend.get(ai).driver == "claude":  # Claude Code's commands run in Git Bash, whatever the account
        names += ("Git for Windows",)
    return [line for _, lines in run(("blocking",), names=names, ai=ai) for line in lines
            if line.mark == "fail" or line.start] + _sandbox_route(ai)


INSTALL_STEPS = (7, 8, 11)  # the setup steps `harmonify install` uses: HarmonyOS tools, Java, signing files


def install_failures(signing: bool = True) -> list[Line]:
    """`harmonify install`'s blocking checks: a migration start's, minus what only a migration needs and what signing
    checks itself. Without `signing` (`harmonify format` only builds): minus the signing files and the phones'
    servers too."""
    unused = [_ai, _virtualisation, _git, *(() if signing else (_signing, _signing_match, _secrets, _servers))]
    names = [c.name for c in CHECKS if c.run not in unused and not c.pauses]
    return failed(run(("blocking",), names, setup_steps=INSTALL_STEPS if signing else INSTALL_STEPS[:2]))


EARLY = ("operating system", "folders", "disk")  # quick, and a download can't fix them


def early_failures(kind: str | None = None) -> list[Line]:
    """The quick blocking checks migrate runs before it offers a download, so nothing is downloaded for a computer
    those checks refuse; for an emulator migration (`kind`) the acceleration too (no emulator download without it)."""
    return failed(run(("blocking",), names=(*EARLY, "virtualisation") if kind == "emulator" else EARLY, kind=kind))
