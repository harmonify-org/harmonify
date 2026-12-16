import shutil
import struct
import subprocess
import sys

import pytest

from harmonify.system import host

from conftest import REAL_NATIVE_CPU, git_bash

REAL_MAC_LANGUAGE = host.mac_language  # before conftest's isolate replaces it
REAL_WINDOWS_SHELL = host.windows_shell


@pytest.mark.skipif(sys.platform != "win32", reason="Windows' own shells")
def test_the_shell_harmonify_was_typed_into(tmp_path, monkeypatch):
    """harmonify names the shell it was typed into (cmd.exe, PowerShell 5.1 or 7, Git Bash), through `uv run` or py too,
    so its printed commands are quoted for it: 7 passes a trailing backslash after a space right, 5.1 doesn't."""
    code = "from harmonify.system import host; print(host.windows_shell())"
    probe = f'"{sys.executable}" -c "{code}"'
    runs = {"cmd": f'cmd.exe /d /s /c "{probe}"', "powershell": ["powershell.exe", "-NoProfile", "-Command", f"& {probe}"]}
    if pwsh := shutil.which("pwsh"):
        runs["pwsh"] = [pwsh, "-NoProfile", "-Command", f"& {probe}"]
    if bash := git_bash():
        runs["posix"] = [str(bash), "-c", f"'{sys.executable}' -c '{code}'"]
    if uv := shutil.which("uv"):
        runs["powershell, uv run"] = ["powershell.exe", "-NoProfile", "-Command",
                                      f'& "{uv}" run --no-project --python "{sys.executable}" -- {probe}']
    if shutil.which("py") and sys.prefix != sys.base_prefix:  # the launcher runs the active environment's Python
        runs["cmd, py"] = f'cmd.exe /d /s /c "set "VIRTUAL_ENV={sys.prefix}" && py -c "{code}""'
    got = {k: subprocess.run(v, capture_output=True, text=True, timeout=60) for k, v in runs.items()}
    assert {k: r.stdout.strip() for k, r in got.items()} == {k: k.split()[0].strip(",") for k in runs}, [
        r.stderr for r in got.values()]
    import psutil  # where PowerShell 7 isn't installed: its process name, above the launchers
    from types import SimpleNamespace

    for exe, named in (("pwsh.exe", "pwsh"), ("powershell.exe", "powershell")):
        chain = [SimpleNamespace(name=lambda n=n: n) for n in ("python.exe", "uv.exe", exe)]
        monkeypatch.setattr(psutil, "Process", lambda chain=chain: SimpleNamespace(parents=lambda: chain))
        REAL_WINDOWS_SHELL.cache_clear()
        assert REAL_WINDOWS_SHELL() == named
    REAL_WINDOWS_SHELL.cache_clear()


def test_macos_language_and_processor(monkeypatch):
    """With no language in the environment, macOS's first preferred language; Apple silicon read from the hardware,
    so a Python under Rosetta (x86_64) still finds it."""
    monkeypatch.setattr(sys, "platform", "darwin")
    for k in ("LANGUAGE", "LC_ALL", "LC_MESSAGES", "LANG"):
        monkeypatch.delenv(k, raising=False)
    answers = {"AppleLanguages": '(\n    "zh-Hans-CN",\n    "en-TR"\n)\n', "hw.optional.arm64": "1\n"}
    monkeypatch.setattr(host, "_run", lambda *a: answers.get(a[-1], ""))
    monkeypatch.setattr(host, "cpu", lambda: "x86_64")
    monkeypatch.setattr(host, "mac_language", REAL_MAC_LANGUAGE)
    monkeypatch.setattr(host, "native_cpu", REAL_NATIVE_CPU)  # the reading itself, even where conftest fakes x64
    assert host.ui_locale() == "zh-Hans-CN" and host.native_cpu() == "arm64"
    answers = {"AppleLanguages": "(\n    en\n)\n"}  # a plain name is written without quotes; an Intel Mac: no key
    assert host.native_cpu() == "arm64"  # read once per process: the download loops ask for every archive
    host.native_cpu.cache_clear()
    assert host.ui_locale() == "en" and host.native_cpu() == "x86_64"
    monkeypatch.setenv("LANG", "zh_CN.UTF-8")
    assert host.ui_locale() == "zh_CN.UTF-8"  # the environment first, as on Linux

@pytest.mark.skipif(sys.platform != "darwin", reason="macOS's own mounts")
def test_macos_file_system(tmp_path, monkeypatch):
    """The mount holding a folder; one typed in another case (APFS and SMB open it) is still found on its share."""
    from types import SimpleNamespace

    import psutil

    assert host.filesystem(tmp_path) == "apfs"
    share = tmp_path / "Team"
    (share / "app").mkdir(parents=True)
    mounts = psutil.disk_partitions(all=True) + [SimpleNamespace(mountpoint=str(share), fstype="smbfs", opts="rw")]
    monkeypatch.setattr(psutil, "disk_partitions", lambda all=False: mounts)
    assert host.filesystem(tmp_path / "team/app") == "smbfs"

@pytest.mark.posix  # macOS's paths, faked on a POSIX system
def test_macos_privacy_refusals_name_their_folder(tmp_path, monkeypatch):
    """macOS refuses a terminal app's read in Desktop, Documents or Downloads with EPERM until it is allowed: the copy
    of a project there says where to allow it; a file's own permissions (EACCES) don't."""
    import errno
    import os
    import shutil
    from pathlib import Path

    from harmonify import config
    from harmonify.migration import scaffold

    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setenv("HOME", str(tmp_path))
    project = tmp_path / "Documents/Cool"
    (project / "app").mkdir(parents=True)
    (project / "app/build.gradle").write_text("x")
    refused = PermissionError(errno.EPERM, "Operation not permitted")
    real_listdir = os.listdir
    monkeypatch.setattr(os, "listdir", lambda p: (_ for _ in ()).throw(refused) if Path(p).name in (
        "Documents", "Downloads") else real_listdir(p))  # macOS refuses the protected folder's own listing too
    assert host.privacy_folder(project / "app", refused) == "privacy.documents"
    assert host.privacy_folder(tmp_path / "documents/Cool", refused) == "privacy.documents"  # APFS: the same folder
    assert host.privacy_folder(project, PermissionError(errno.EACCES, "Permission denied")) is None
    assert host.privacy_folder(tmp_path / "elsewhere", refused) is None
    assert host.privacy_folder(b"/x", refused) is None and host.privacy_folder(3, refused) is None  # os.listdir(fd)

    # iCloud Drive by its folder; a volume of this Mac (an SSD, a stick) or a network one by its mount's options
    import psutil
    from types import SimpleNamespace

    cloud = tmp_path / "Library/Mobile Documents/com~apple~CloudDocs/Cool"
    usb, share = tmp_path / "Volumes/STICK", tmp_path / "Volumes/share"
    for f in (cloud, usb / "Cool", share / "Cool"):
        f.mkdir(parents=True)
    mounts = [SimpleNamespace(mountpoint="/", fstype="apfs", opts="ro,local,rootfs,journaled"),  # as on macOS 26
              SimpleNamespace(mountpoint=str(usb), fstype="exfat", opts="rw,nosuid,local,nodev"),
              SimpleNamespace(mountpoint=str(share), fstype="smbfs", opts="rw,nosuid,nodev,automounted")]
    monkeypatch.setattr(psutil, "disk_partitions", lambda all=False: mounts)
    monkeypatch.setattr(os, "listdir", lambda p: (_ for _ in ()).throw(refused) if Path(p).name in (
        "Documents", "Downloads", "com~apple~CloudDocs", "STICK", "share") else real_listdir(p))  # not its parent
    assert [host.privacy_folder(f, refused) for f in (cloud, usb / "Cool", share / "Cool")] == [
        "privacy.icloud", "privacy.removable", "privacy.network"]
    monkeypatch.setattr(os, "listdir", real_listdir)  # allowed: a refusal there has another cause
    assert host.privacy_folder(usb / "Cool", refused) is None
    monkeypatch.setattr(os, "listdir", lambda p: (_ for _ in ()).throw(refused) if Path(p).name in (
        "Documents", "Downloads") else real_listdir(p))

    def copy2(src, dst):
        raise PermissionError(errno.EPERM, "Operation not permitted", src)
    monkeypatch.setattr(shutil, "copy2", copy2)
    with pytest.raises(config.ConfigError) as e:
        scaffold._copy(project, tmp_path / "copy")
    assert e.value.key == "privacy.folder.macos" and e.value.params["folder"] == "privacy.documents"

@pytest.mark.posix  # macOS's paths, faked on a POSIX system
def test_the_command_line_names_an_intel_only_tool_and_a_refused_folder(tmp_path, monkeypatch, capsys):
    """macOS: a program built for Intel Macs only (errno 86) and a privacy refusal reaching the command line each
    get one plain line, never a traceback; elsewhere the error is raised as before."""
    import errno

    from harmonify import cli

    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(cli, "_temp_folder", lambda: None)
    monkeypatch.setattr(cli.host.os, "listdir", lambda p: (_ for _ in ()).throw(PermissionError(errno.EPERM, "x")))
    for error in (OSError(cli.EBADARCH, "Bad CPU type in executable", "/tools/hdc"),
                  PermissionError(errno.EPERM, "Operation not permitted", str(tmp_path / "Desktop/Cool"))):
        monkeypatch.setattr(cli, "_dispatch", lambda args, e=error: (_ for _ in ()).throw(e))
        assert cli._main(["migrate"]) == 1
    err = capsys.readouterr().err.splitlines()
    assert err[0].startswith("harmonify: hdc is built for Intel Macs only") and "Desktop folder" in err[1]
    monkeypatch.setattr(sys, "platform", "linux")
    with pytest.raises(OSError):
        cli._main(["migrate"])

@pytest.mark.posix  # macOS's paths, faked on a POSIX system
def test_macos_compares_names_as_apfs_does(tmp_path, monkeypatch):
    """APFS ignores case and Unicode normalisation: a folder the AI names in another case or form is the same one
    (here the report's check that a path is inside a root); Linux compares names as they are."""
    from harmonify.report import facts

    monkeypatch.setattr(sys, "platform", "darwin")
    assert host.fold("/Users/u/Café/App") == host.fold("/users/u/café/app")
    assert facts._under("/Users/u/WORK/src/a.kt", {"/Users/u/work"})
    from harmonify.android import project
    from harmonify.migration import rules

    app = tmp_path / "app"  # a rename that only changes the case (aapt2 refuses capitals): a change, listed once
    app.mkdir()
    (app / "Utils.kt").write_text("x")
    before = project.fingerprint(tmp_path)
    (app / "Utils.kt").rename(app / "utils.kt")
    after = project.fingerprint(tmp_path)
    assert before[0] != after[0] and rules.changed_files(before[1], after[1]) == ["app/utils.kt"]
    assert rules.changed_files({"app/a.kt": "h"}, {"app/a.kt": "h"}) == []
    assert rules.changed_files({"app/Cafe\u0301.kt": "h"}, {"app/Caf\u00e9.kt": "h"}) == []  # one name, two forms
    monkeypatch.setattr(sys, "platform", "linux")
    assert host.fold("/A") == "/A" and not facts._under("/Users/u/WORK/src/a.kt", {"/Users/u/work"})

@pytest.mark.posix  # macOS's paths, faked on a POSIX system
@pytest.mark.parametrize("stat_refused", [False, True])
def test_migrate_says_a_refused_folder_before_anything_else(tmp_path, monkeypatch, stat_refused):
    """A project or zip in a folder macOS's privacy setting refuses is said as that, before anything else."""
    import errno
    import os

    from harmonify import config
    from harmonify.cli import migrate

    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setenv("HOME", str(tmp_path))
    project, zip_ = tmp_path / "Documents/Cool", tmp_path / "Downloads/Cool.zip"
    project.mkdir(parents=True)
    zip_.parent.mkdir()
    zip_.write_bytes(b"PK\x05\x06" + b"\0" * 18)
    guarded = {tmp_path / "Documents", tmp_path / "Downloads"}

    def refusing(real, stat_call=False):
        def call(p, *a, **k):
            if (not stat_call or stat_refused) and any(g == Path(p) or g in Path(p).parents for g in guarded):
                raise PermissionError(errno.EPERM, "Operation not permitted", str(p))
            return real(p, *a, **k)
        return call
    from pathlib import Path
    monkeypatch.setattr(os, "listdir", refusing(os.listdir))
    monkeypatch.setattr(os, "open", refusing(os.open))
    monkeypatch.setattr(os, "stat", refusing(os.stat, stat_call=True))
    for given, folder in ((project, "Documents"), (zip_, "Downloads")):
        with pytest.raises(config.ConfigError) as e:
            migrate._start(str(given), None, False)
        assert e.value.key == "privacy.folder.macos" and e.value.params["folder"] == f"privacy.{folder.lower()}"
    guarded.clear()
    assert host.privacy_folder(project, PermissionError(errno.EPERM, "x")) is None  # macOS lists it: not its setting


@pytest.mark.posix  # macOS's paths, faked on a POSIX system
def test_macos_paths_typed_in_another_case_are_the_same(tmp_path, monkeypatch):
    """APFS opens a path typed in another case, so every comparison of harmonify's own folders folds case."""
    from harmonify import uninstall
    from harmonify.agent.buildfix import __main__ as buildfix
    from harmonify.migration.activity import Activity

    monkeypatch.setattr(sys, "platform", "darwin")
    assert uninstall.inside_any(tmp_path / ".Harmonify/keep", [tmp_path / ".harmonify"])
    assert uninstall.holds_migration(tmp_path / "Projects", [tmp_path / "projects/Notes"])
    monkeypatch.setattr(buildfix, "SKIP", frozenset({host.fold("app/keystore.properties"), host.fold("app/secret")}))
    assert buildfix._skipped("APP/KEYSTORE.properties") and buildfix._skipped("App/Secret/x.json")
    work = tmp_path / "HarmonifyProjects/Cool"
    assert Activity(work, None)._where(str(tmp_path / "harmonifyprojects/Cool/src/Main.ets")) == "src/Main.ets"


def test_a_path_under_a_withheld_folder_stays_withheld_on_windows(monkeypatch):
    """Windows' fold (ntpath.normcase) turns / into \\: a file under a withheld or build folder is still never
    listed or searched by the build-fix tool."""
    import ntpath

    from harmonify.agent.buildfix import __main__ as buildfix

    monkeypatch.setattr(host, "fold", ntpath.normcase)
    monkeypatch.setattr(buildfix, "SKIP", frozenset(map(buildfix._key, ["app/build"])))
    assert buildfix._skipped("app/build/intermediates/x.xml") and buildfix._skipped("App/Build")
    assert not buildfix._skipped("app/buildSrc/x.kt")


@pytest.mark.skipif(sys.platform != "darwin", reason="APFS's case-insensitive names")
def test_a_migration_typed_in_another_case_is_the_same_entry(tmp_path, monkeypatch):
    """APFS opens a migration folder typed in another case: the index keeps one entry, by the folder's own name, so
    a continue is never taken for a duplicate; so does a migrations folder set in another case."""
    from harmonify import config
    from harmonify.migration import index
    from test_index import make

    m = make("Notes_20261101-120000")
    first = index.find(str(m.folder))[0]
    again = index.find(str(m.folder.parent / "notes_20261101-120000"))
    assert [e.folder for e in again] == [first.folder] and len(index.entries()) == 1
    top = m.folder.parent
    monkeypatch.setattr(config, "migrations_path", lambda: top.with_name(top.name.swapcase()))
    assert [e.folder for e in index.entries()] == [first.folder]


@pytest.mark.skipif(sys.platform != "darwin", reason="APFS's case-insensitive names")
def test_a_migration_renamed_in_another_case_stays_one_entry(tmp_path):
    """A case-only rename in Finder: APFS still opens the old spelling, yet the entry moves to the new one, never a
    duplicate whose "remove one" would delete the only folder; an index that already holds both spellings heals."""
    import json

    from harmonify import config
    from harmonify.migration import index
    from test_index import make

    config.config_dir()  # the index is saved only into an existing settings folder
    m = make("Notes_20261101-120000")
    index.entries()
    renamed = m.folder.with_name("notes_20261101-120000")
    m.folder.rename(renamed)
    assert [(v.entry.folder, v.state, v.twin) for v in index.views()] == [(renamed, "stopped", None)]
    saved = json.loads(index._path().read_text())
    saved["migrations"].append(saved["migrations"][0] | {"folder": str(m.folder)})
    index._path().write_text(json.dumps(saved))
    assert [e.folder for e in index.entries()] == [renamed]


@pytest.mark.posix  # macOS's paths, faked on a POSIX system
def test_every_reader_and_writer_names_a_refused_folder(tmp_path, monkeypatch, capsys):
    """Every reader and writer names a folder macOS's privacy setting refuses, never "damaged" or "not a file"."""
    import errno
    import os
    from pathlib import Path

    from harmonify import config, terminal
    from harmonify.cli import migrate, signing_flow
    from harmonify.messages import Key, t
    from harmonify.migration import scaffold
    from harmonify.setup import tools

    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setenv("HOME", str(tmp_path))
    project, downloads = tmp_path / "Documents/Cool", tmp_path / "Downloads"
    (project / "app").mkdir(parents=True)
    (project / "app/build.gradle").write_text("x")
    downloads.mkdir()
    for name in ("app.apk", "tools.zip", "app.cer", "app.p7b"):
        (downloads / name).write_bytes(b"PK")
    guarded = (tmp_path / "Documents", downloads)

    def refusing(real):
        def call(p, *a, **k):
            if isinstance(p, (str, os.PathLike)) and any(g == Path(p) or g in Path(p).parents for g in guarded):
                raise PermissionError(errno.EPERM, "Operation not permitted", os.fspath(p))
            return real(p, *a, **k)
        return call
    for name in ("listdir", "scandir", "open", "mkdir"):
        monkeypatch.setattr(os, name, refusing(getattr(os, name)))

    def key(call):
        with pytest.raises(config.ConfigError) as e:
            call()
        return e.value.key, e.value.params.get("folder")
    assert key(lambda: scaffold._copy(project, tmp_path / "copy")) == ("privacy.folder.macos", "privacy.documents")
    assert key(lambda: migrate._apk(str(downloads / "app.apk"))) == ("privacy.folder.macos", "privacy.downloads")
    assert key(lambda: config.private_dir(tmp_path / "Documents/HarmonyOS")) == ("privacy.folder_write.macos",
                                                                                  "privacy.documents")
    # a path typed into a setting: the company certificate (never "isn't a certificate file"), a tools folder
    assert key(lambda: config.set_value("company_certificate", str(downloads / "app.cer"))) == (
        "privacy.folder.macos", "privacy.downloads")
    assert key(lambda: config.set_value("harmonyos_tools_dir", str(project))) == ("privacy.folder.macos",
                                                                                   "privacy.documents")

    head, tail = t("privacy.folder.macos", path="PATH", folder=Key("privacy.downloads")).split("PATH")
    noted = []
    monkeypatch.setattr(terminal, "note", lambda text, **k: noted.append(text))
    for name, ask in (("tools.zip", tools._command_line_tools), ("app.cer", lambda: signing_flow._path("x")),
                      ("app.cer", lambda: signing_flow._ask_cert(b"", None, None, "keys.p12", "app")),
                      ("app.p7b", lambda: signing_flow.give_profile(None))):  # type: ignore[arg-type]
        answers = iter([str(downloads / name), None])  # dragged in, then Esc
        monkeypatch.setattr(terminal, "wait", lambda prompt, poll, **k: next(answers))
        monkeypatch.setattr(terminal, "text", lambda prompt, **k: next(answers) or "")
        assert ask() is None
        said = noted.pop()  # setup shortens the path, signing doesn't
        assert said.startswith(head) and said.endswith(f"Downloads/{name}{tail}") and not noted


def test_a_python_under_rosetta_picks_apple_silicons_downloads(monkeypatch):
    """A Terminal set to open with Rosetta runs an x86_64 Python: the tools zip and the Android SDK's archives are
    still the Mac's own (doctor reads the processor the same way)."""
    from harmonify.toolchain import android_sdk, huawei

    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(host, "native_cpu", REAL_NATIVE_CPU)  # the reading itself, even where conftest fakes x64
    monkeypatch.setattr(host, "cpu", lambda: "x86_64")
    monkeypatch.setattr(host, "_run", lambda *a: "1\n" if a[-1] == "hw.optional.arm64" else "")
    assert huawei._this() == "mac-arm64" and android_sdk._arch() == "aarch64"


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS's BSD flags")
def test_a_file_locked_in_finder_copies_unlocked(tmp_path):
    """A project file locked in Finder (UF_IMMUTABLE): its copy isn't, so the migration can make it read-only and
    delete it; the project's own file keeps its lock."""
    import os
    import stat

    from harmonify.migration import scaffold

    project = tmp_path / "Cool"
    (project / "app").mkdir(parents=True)
    locked = project / "app/locked.kt"
    locked.write_text("x")
    os.chflags(locked, stat.UF_IMMUTABLE)
    try:
        scaffold._copy(project, tmp_path / "copy")
        assert not os.stat(tmp_path / "copy/app/locked.kt").st_flags & stat.UF_IMMUTABLE
        assert os.stat(locked).st_flags & stat.UF_IMMUTABLE
        scaffold.read_only(tmp_path / "copy")
        scaffold.remove(tmp_path / "copy")
        assert not (tmp_path / "copy").exists()
    finally:
        os.chflags(locked, 0)


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS's BSD flags")
def test_a_copy_that_fails_partway_leaves_no_locked_file(tmp_path, monkeypatch):
    """A copy stopped after a Finder-locked file was copied: the half copy is still deletable."""
    import os
    import shutil
    import stat

    from harmonify import config
    from harmonify.migration import scaffold

    def fail_after(src, dst):
        shutil.copy2(src, dst)
        raise scaffold._Unreadable(src)

    project = tmp_path / "Cool"
    project.mkdir()
    locked = project / "locked.kt"
    locked.write_text("x")
    os.chflags(locked, stat.UF_IMMUTABLE)
    monkeypatch.setattr(scaffold, "_copy_file", fail_after)
    try:
        with pytest.raises(config.ConfigError):
            scaffold._copy(project, tmp_path / "copy")
        scaffold.remove(tmp_path / "copy")
        assert not (tmp_path / "copy").exists()
    finally:
        for p in tmp_path.rglob("*"):
            os.chflags(p, 0, follow_symlinks=False)


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS's BSD flags")
def test_sweep_deletes_a_killed_setup_holding_a_locked_file(tmp_path):
    """A migrate killed mid-copy never ran _copy's unflag: the Finder-locked file in its .setup folder keeps its lock,
    and the next sweep still deletes the folder."""
    import os
    import stat

    from harmonify.migration import scaffold

    setup = tmp_path / ".Cool_20250101-000000.setup"
    (setup / "original").mkdir(parents=True)
    locked = setup / "original/locked.kt"
    locked.write_text("x")
    os.chflags(locked, stat.UF_IMMUTABLE)
    os.utime(setup, (0, 0))  # not one made this minute
    try:
        scaffold.sweep(tmp_path)
        assert not setup.exists()
    finally:
        for p in tmp_path.rglob("*"):
            os.chflags(p, 0, follow_symlinks=False)


X86_64, ARM64 = 0x01000007, 0x0100000C  # Mach-O cputypes


def macho(*cpus: int, fat: int = 0) -> bytes:
    """A Mach-O header: thin 64-bit (little-endian, as on a Mac) for one processor; fat=32 or 64 lists them all."""
    if not fat:
        return struct.pack("<II", 0xFEEDFACF, cpus[0]) + bytes(24)
    magic, rest = (0xCAFEBABF, 24) if fat == 64 else (0xCAFEBABE, 12)
    return struct.pack(">II", magic, len(cpus)) + b"".join(struct.pack(">II", c, 0) + bytes(rest) for c in cpus)


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS's own download mark")
def test_macos_a_program_marked_as_downloaded_and_not_yet_opened_is_quarantined(tmp_path):
    """macOS: a file with the download mark whose first-run check hasn't passed (0x40 unset in its flags, as a browser
    leaves it) is quarantined; once passed (DevEco Studio opened once: 03c1) or without the mark it isn't. Never run."""
    program = tmp_path / "node"
    program.write_bytes(b"#!/bin/sh\n")
    assert not host.quarantined(program)
    for flags, marked in (("0083", True), ("0081", True), ("00c3", False), ("03c1", False)):
        subprocess.run(["/usr/bin/xattr", "-w", "com.apple.quarantine", f"{flags};6a6efd2d;Safari;", str(program)],
                       check=True)
        assert host.quarantined(program) is marked, flags
    assert not host.quarantined(tmp_path / "missing")


@pytest.mark.posix  # a faked macOS
def test_an_intel_only_program_is_read_from_its_mach_o_header(tmp_path, monkeypatch):
    """macOS without Rosetta: a program for Intel Macs only (thin x86_64, or fat with no arm64) is told from its
    header, never run; an arm64 or universal one, a script, a Java class file (fat's magic) or no file never is."""
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(host, "rosetta", lambda: False)
    cases = {"thin-x86": (macho(X86_64), True), "thin-arm": (macho(ARM64), False),
             "fat-both": (macho(X86_64, ARM64, fat=32), False), "fat-x86": (macho(X86_64, fat=32), True),
             "fat64-x86": (macho(X86_64, fat=64), True), "script": (b"#!/bin/sh\necho 1\n", False),
             "class": (bytes.fromhex("cafebabe00000041") + bytes(40), False)}
    for name, (head, intel) in cases.items():
        (tmp_path / name).write_bytes(head)
        assert host.intel_only(tmp_path / name) is intel, name
    assert not host.intel_only(tmp_path / "missing")
    monkeypatch.setattr(host, "rosetta", lambda: True)  # Rosetta installed, or an Intel Mac
    assert not host.intel_only(tmp_path / "thin-x86")

