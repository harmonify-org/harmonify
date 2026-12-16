"""Setup steps 2 (Git for Windows), 7 (the HarmonyOS tools) and 8 (Java). Every download or import runs under the
shared lock, taken around it only."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import IO

from harmonify import config, terminal, toolchain
from harmonify.agent.hmfy import guards
from harmonify.ai.backend import numbers
from harmonify.messages import t
from harmonify.setup import Ctx, Outcome, Step
from harmonify.setup.basics import _error
from harmonify.system import host
from harmonify.toolchain import huawei, java, paths, temurin, xcode

# Portable Git, pinned: version, the release asset (x64, the only Windows CPU harmonify supports), size, SHA-256
GIT = ("2.56.0.3", "https://github.com/git-for-windows/git/releases/download/v2.56.0.windows.3/"
       "PortableGit-2.56.0.3-64-bit.7z.exe", 60079112,
       "4fc27b779829a36df77911e3f4dea09c66c790dd6c5f7dfa3b6a5479f1fe354f")
GIT_PAGE = "https://git-scm.com/downloads/win"
KINDS = {"clt": "Command Line Tools", "deveco": "DevEco Studio"}  # product names, never translated
TIMEOUT = 10


def _shared():
    from harmonify.migration import index

    return index.shared("setup")


def portable_git() -> toolchain.Tool:
    version, url, size, sha = GIT
    return toolchain.Tool("git", version, "setup.step.2", (), url, size, ("sha256", sha), "7z.exe", 6 * size)


def _git_version(bash: Path) -> str:
    """Git's own version beside its bash ("2.47.1"), "?" when it can't be read."""
    root = bash.parent.parent
    git = next((p for p in (host.tool(root / "cmd/git"), host.tool(root / "bin/git")) if p.is_file()), None)
    try:
        out = subprocess.run([str(git), "--version"], stdin=subprocess.DEVNULL, capture_output=True, encoding="utf-8",
                             errors="replace", timeout=TIMEOUT).stdout if git else ""
    except (OSError, subprocess.TimeoutExpired):
        out = ""
    found = re.search(r"\d+(?:\.\d+)+", out)
    return found[0] if found else "?"


def _root_checked() -> bool:
    """Windows: a root folder another account owns stops setup (one Windows account per PC)."""
    if (root := config.windows_root()) is None:
        return True
    try:
        config.private_dir(root, "root", own=True)
        return True
    except config.ConfigError as e:
        terminal.note(_error(e), err=True)
        return False


def git_step(ctx: Ctx) -> Outcome:
    from harmonify.system import git  # the one Git Bash finder

    if not _root_checked():
        return "stop"
    if git.bash() is None:
        tool = portable_git()
        i = terminal.menu(t("setup.git.need"), [t("setup.git.download", size=toolchain.size(tool.size, up=True)),
                                               t("setup.git.myself")], default=0)
        if i is None:
            return "stop"
        if i == 0:
            try:
                with _shared():
                    toolchain.install(tool, ask=lambda q: True, asked=True)
            except config.ConfigError as e:
                terminal.note(_error(e), err=True)
                return "stop"
        elif not isinstance(terminal.wait(t("setup.git.wait"), git.bash, typed=False, link=GIT_PAGE,
                                          esc=t("setup.esc.later")), Path):
            return "stop"
        if git.bash() is None:
            return "stop"
    return "done"


def _git_holds() -> bool:
    from harmonify.system import git

    return git.bash() is not None


def _git_answer() -> str:
    from harmonify.system import git

    bash = git.bash()
    return t("setup.answer.git", version=_git_version(bash)) if bash else ""


def _item(tl: huawei.Tools) -> str:
    return t("setup.tools.item", kind=KINDS[tl.kind], version=tl.version or "?", path=terminal.short_path(tl.root))


def _command_note(problems: list[huawei.Problem]) -> None:
    """A refusal's command to copy (macOS's mark), on its own line under it, never wrapped."""
    for p in problems:
        if command := p.params.get("command"):
            terminal.note(str(command), err=True, wrap=False)


def _refused(tl: huawei.Tools, problems: list[huawei.Problem], named: bool = False) -> tuple[str, str]:
    """One plain line for a refused tools folder (too old, another computer's, marked by macOS, else incomplete),
    named when it was found rather than typed; and the technical text of every problem, for behind `?`."""
    old = next((p for p in problems if p.key == "tools.old"), None)
    other = next((p for p in problems if p.key in ("huawei.other_os", "intel_only.macos", "tools.quarantined.macos",
                                                    "tools.quarantined.macos.zip")), None)
    if old:
        line = t("setup.tools.old", path=terminal.short_path(tl.root), version=tl.version, min=guards.MIN_API)
    elif other:
        line = other.text()
    elif any(p.key == "config.harmonyos_tools_chars" for p in problems):
        line = t("setup.tools.chars", path=terminal.short_path(tl.root))
    else:
        hook = any(p.key == "tools.hook" for p in problems)
        line = huawei.hook_fix("tools.hook", t("tools.hook")) if hook else t("setup.tools.incomplete")
        if named:
            line = f"{terminal.short_path(tl.root)}: {line}"
    return line, "\n".join(p.text() for p in problems)


def _unpacked_into(p: Path) -> Path | None:
    """The tools in the folder an unzip made: its only subfolder, when version.txt is there; None when unreadable."""
    try:
        dirs = [c for c in p.iterdir() if c.is_dir()]
        return dirs[0] if len(dirs) == 1 and (dirs[0] / "version.txt").is_file() else None
    except OSError:  # a folder another user owns (lost+found)
        return None


def _folder(raw: str) -> tuple[huawei.Tools | None, str]:
    """A typed tools folder, when it works; else why not is noted, and the technical text comes back. The folder an
    unzip made works too: Huawei's zip has one top folder, so the tools are its only subfolder (where version.txt is)."""
    p = Path(os.path.normpath(os.path.expanduser(terminal.answer_path(raw))))
    if not p.is_dir():
        key = "config.not_folder" if p.exists() else "setup.tools.missing"
        terminal.note(t(key, path=terminal.short_path(p)), err=True)
        return None, ""
    if (problems := huawei.check(tl := huawei.tools(p))) and (inner := _unpacked_into(p)) is not None:
        problems = huawei.check(tl := huawei.tools(inner))
    if problems:
        line, more = _refused(tl, problems)
        terminal.note(line, err=True)
        _command_note(problems)
        return None, more
    return tl, ""


def _command_line_tools(more: str = "", working: huawei.Tools | None = None) -> huawei.Tools | None:
    """The Command Line Tools from the path the user drags or types (harmonify never looks in Downloads itself): a zip
    is checked and imported into the tool folder, an unpacked folder is used where it is. Both Download Centers'
    addresses show; they open only on O. `working`: the working tools picked from step 7's list; a zip older than them
    is imported only after a yes, and Esc goes back to that list."""
    while True:
        got = terminal.wait(t("setup.tools.wait"), lambda: None,
                            why=[t("setup.tools.need", file=huawei.file_name("<version>")), t("setup.tools.where")],
                            more="\n".join(filter(None, (t("setup.tools.sites"), more))),
                            link=tuple(huawei.DOWNLOAD_SITES.values()),
                            esc=t("setup.esc.back" if working else "setup.esc.later"))
        if got is None:
            return None
        p = Path(os.path.normpath(os.path.expanduser(terminal.answer_path(got))))
        if e := config.unreadable(p):  # a zip or folder in Downloads: never "damaged" or "missing"
            terminal.note(_error(e), err=True)
            continue
        if not p.is_file():
            tl, more = _folder(got)
            if tl is not None:
                return tl
            continue
        try:
            version, _ = huawei.refused(p)  # too old, another computer's or unreadable: said before "Unpacking"
            if working and huawei.newer(working.version, version) and not terminal.confirm(  # the same: not asked
                    t("setup.tools.older", file=p.name, version=working.version), default=False):
                continue
            terminal.page([t("setup.tools.found_zip", file=p.name)], keep_notes=True)  # shown while it unpacks
            with _shared():
                tl = huawei.import_zip(p, ask=lambda q: bool(terminal.confirm(q, default=None)))
            terminal.note(t("setup.tools.zip_done", file=p.name, path=terminal.short_path(tl.root)))  # its disk back
            return tl
        except toolchain.Declined:
            pass
        except config.ConfigError as e:
            more = huawei.hook_fix(e.key, _error(e))
            terminal.note(more, err=True)


def _pick(good: list[huawei.Tools]) -> huawei.Tools | None:
    """Working tools found: which to use (the saved ones, else the newest, on Enter), or a zip the customer downloaded
    (a newer version, say). Outside a terminal one install is taken as it is: a scripted setup asks nothing."""
    if len(good) == 1 and not terminal.is_interactive():
        return good[0]
    current = config.value("harmonyos_tools_dir")
    default = next((i for i, tl in enumerate(good) if current and os.path.normpath(current) == str(tl.root)), 0)
    while True:
        i = terminal.menu(t("setup.tools.pick"), [*map(_item, good), t("setup.tools.use_zip")], default=default)
        if i is None:
            return None
        if i < len(good):
            return good[i]
        if (tl := _command_line_tools(working=good[default])) is not None:
            return tl  # Esc while waiting: back to this list, the working tools kept


def tools_step(ctx: Ctx) -> Outcome:
    checked = [(tl, huawei.check(tl)) for tl in huawei.find()]
    good, more = [tl for tl, problems in checked if not problems], ""
    for i, (tl, problems) in enumerate(checked):
        if not problems:
            continue
        line, more = _refused(tl, problems, named=not good)
        if good:  # a good install makes the others not matter, but for the saved one, find()'s first
            if not i and (over := huawei.passed_over()):
                terminal.note(terminal.WARNING + over[0], err=True)
            continue
        terminal.note(line, err=True)
        _command_note(problems)
    good.sort(key=lambda tl: numbers(tl.version), reverse=True)
    # every system: harmonify makes the signing key itself, DevEco isn't needed
    chosen = _pick(good) if good else _command_line_tools(more)
    if chosen is None:
        return "stop"
    config.set_value("harmonyos_tools_dir", str(chosen.root))
    if text := huawei.warning(chosen.version, huawei.sdk_api(chosen.root)):  # never blocks: the tools stay saved
        if terminal.is_interactive():
            terminal.menu(text, [t("setup.go_on")], esc=t("setup.esc.continue"))  # Esc or Enter, both go on
        else:  # a scripted setup doesn't stop on a warning
            terminal.note(text)
    return "done"


def _tools_hold() -> bool:
    """The saved tools are there, new enough (their SDK's API isn't below the app's lowest, or can't be read) and not
    marked by macOS (step 7 then says how to fix it). No program started."""
    if not (v := config.value("harmonyos_tools_dir")):
        return False
    root = Path(v)
    api = huawei.sdk_api(root)
    return java.tools_version(root) is not None and (api is None or api >= guards.MIN_API) and not huawei.marked(root)


def _tools_answer() -> str:
    v = config.value("harmonyos_tools_dir")
    if not v:
        return ""
    tl = huawei.tools(Path(v))
    return t("setup.answer.tools", kind=KINDS[tl.kind], version=tl.version or "?")


def _tools_version() -> str | None:
    try:
        return java.tools_version(config.harmonyos_tools_dir())
    except config.ConfigError:
        return None


def java_choices(tools: str | None) -> list[java.Jdk]:
    """The Javas found (java.find) that fit the HarmonyOS tools `tools` (doctor's rule), newest first;
    a folder without its java program (a JRE without bin/java, a broken one) never."""
    fits = [j for j in java.find() if j.version is not None and j.major in java.need(tools)]
    return sorted(fits, key=lambda j: numbers(j.version or ""), reverse=True)


def _usable_java(tools: str | None) -> list[java.Jdk]:
    """java_choices a build's box can read (java.usable); when none can, says so calmly for the first, and Temurin 21
    is offered as with none found."""
    choices = java_choices(tools)
    if (usable := [j for j in choices if java.usable(j)]) or not choices:
        return usable
    terminal.note(t("java.box_own", path=terminal.short_path(choices[0].home), major=21))
    return []


def _temurin(tools: str | None) -> java.Jdk | None:
    """No Java fits: Temurin 21 (it fits every HarmonyOS tools version) offered into the tool folder."""
    try:
        tool = temurin.latest(21)
        if not terminal.confirm(t("setup.java.offer", major=21, size=toolchain.size(tool.size, up=True)), default=True,
                                why=[t("setup.java.none", tools=tools or "?",
                                       need="/".join(map(str, java.need(tools))))]):
            return None
        with _shared():
            home = paths.jdk_home(toolchain.install(tool, ask=lambda q: True, asked=True))
    except config.ConfigError as e:
        terminal.note(_error(e), err=True)
        return None
    return java.Jdk(home, java.version(home))


def java_step(ctx: Ctx) -> Outcome:
    tools = _tools_version()
    if not (choices := _usable_java(tools)):
        jdk = _temurin(tools)
    elif len(choices) == 1:
        jdk = choices[0]
    else:
        current = config.value("java_home")
        default = next((i for i, j in enumerate(choices)
                        if current and os.path.realpath(current) == os.path.realpath(j.home)), 0)
        items = [t("setup.java.item", version=j.version, path=terminal.short_path(j.home)) for j in choices]
        items[0] = t("term.recommended", option=items[0])
        i = terminal.menu(t("setup.java.pick"), items, default=default)
        jdk = None if i is None else choices[i]
    if jdk is None:
        return "stop"
    config.set_value("java_home", str(jdk.home))
    return "done"


def _java_holds() -> bool:
    if not (v := config.value("java_home")):
        return False
    home = Path(v)
    found = java.version(home) if paths.java(home).is_file() else None
    return found is not None and java.major(found) in java.need(_tools_version()) and java.usable(java.Jdk(home, found))


def _java_answer() -> str:
    v = config.value("java_home")
    return t("setup.answer.java", version=java.version(Path(v)) or "?") if v else ""


def _supported_xcode() -> xcode.Xcode | None:
    return x if (x := xcode.installed()) is not None and xcode.supported(x) else None


def _waiting_for(x: xcode.Xcode | None) -> str:
    """What the Xcode wait waits for: its update (`x` too old), its first opening (installed but never answering),
    or its install."""
    return "old" if x is not None else "closed" if xcode.found() else "none"


WAITS = {"old": "setup.xcode.wait_update", "closed": "setup.xcode.wait_open", "none": "setup.xcode.wait"}


def xcode_step(ctx: Ctx) -> Outcome:
    """Xcode, which the customer installs (it needs their Apple Account): waited for, with O for its App Store page;
    then the iOS Simulator, offered for download only when Xcode has none. Optional: Esc is "do this later"."""
    x = xcode.installed()
    while x is None or not xcode.supported(x):
        state = _waiting_for(x)
        why = t("setup.xcode.old.macos", version=x.version, min=xcode.MIN_MAJOR) if x else \
            t("setup.xcode.closed.macos" if state == "closed" else "setup.xcode.need.macos")

        def poll(state: str = state) -> tuple[xcode.Xcode | None] | None:
            xcode.forget()  # afresh each poll: it is installed, opened or updated meanwhile
            now = xcode.installed()
            ready = now is not None and xcode.supported(now)
            return (now,) if ready or _waiting_for(now) != state else None  # changed: the screen says the new wait

        got = terminal.wait(t(WAITS[state]), poll, typed=False, why=[why],
                            link="" if state == "closed" else xcode.APP_STORE, esc=t("setup.esc.later"))
        if not isinstance(got, tuple):
            return "skipped"
        x = got[0]
    if (found := xcode.runtimes(x)) is None:  # simctl couldn't be asked: Xcode isn't set up, so no download either
        terminal.note(t("setup.xcode.unknown", version=x.version))
        return "skipped"
    if found:
        terminal.note(t("setup.xcode.ready", version=x.version, runtime=found[0].name))
        return "done"
    if terminal.menu(t("setup.xcode.runtime_ask"), [t("term.yes"), t("setup.later")], default=0,
                     why=[t("setup.xcode.runtime_why", version=x.version, gb=xcode.RUNTIME_GB)]) != 0:
        return "skipped"
    if (free := _runtime_free()) < xcode.RUNTIME_GB * 1e9:
        terminal.note(t("setup.xcode.space", gb=xcode.RUNTIME_GB, free=f"{free / 1e9:.1f}"))
        return "skipped"
    with tempfile.TemporaryFile() as err:
        proc = xcode.download(x, err)
        try:
            got = terminal.wait(t("setup.xcode.downloading", gb=xcode.RUNTIME_GB),
                                lambda: True if proc.poll() is not None else None, typed=False,
                                esc=t("setup.esc.later"),
                                hints=lambda waited: ([t("setup.xcode.elapsed", min=int(waited // 60))], ""))
        finally:
            if proc.poll() is None:  # Esc or Ctrl+C: Xcode's download stops with it, and has ended on return
                proc.terminate()
                try:
                    proc.wait(timeout=30)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()
        if got is not True:
            return "skipped"
        xcode.forget()  # the runtimes read before the download said none
        if proc.returncode != 0 or not (found := xcode.runtimes(x)):
            line = _last_line(err)
            terminal.note("\n".join([t("setup.xcode.failed"), *([t("setup.xcode.failed_why", line=line)] if line
                                                                 else [])]), err=True)
            return "skipped"
    terminal.note(t("setup.xcode.ready", version=x.version, runtime=found[0].name))
    return "done"


def _runtime_free() -> int:
    """Free bytes on the volume the runtime goes to: its folder's, or the nearest folder above it that exists."""
    p = xcode.RUNTIMES_DIR
    while not p.exists() and p != p.parent:
        p = p.parent
    return shutil.disk_usage(p).free


def _last_line(err: IO[bytes]) -> str:
    """The last line with text that xcodebuild wrote to `err` (its last 64 KB read)."""
    err.seek(0, os.SEEK_END)
    err.seek(max(0, err.tell() - 65536))
    lines = [line.strip() for line in err.read().decode("utf-8", "replace").splitlines()]
    return next((line for line in reversed(lines) if line), "")


def _xcode_holds() -> bool:
    return (x := _supported_xcode()) is not None and bool(xcode.runtimes(x))


def _xcode_answer() -> str:
    if (x := _supported_xcode()) is None or not (found := xcode.runtimes(x)):
        return ""
    return t("setup.answer.xcode", version=x.version, runtime=found[0].name)


STEPS = [
    Step(2, "setup.step.2", git_step, check=_git_holds, required=True, windows_only=True, answer=_git_answer),
    Step(7, "setup.step.7", tools_step, check=_tools_hold, required=True, answer=_tools_answer),
    Step(8, "setup.step.8", java_step, check=_java_holds, required=True, answer=_java_answer),
    Step(16, "setup.step.16", xcode_step, check=_xcode_holds, answer=_xcode_answer),
]
