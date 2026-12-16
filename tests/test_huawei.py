import json
import os
import re
import shlex
import stat
import sys

import pytest

from harmonify import config, doctor, terminal, toolchain
from harmonify.agent.hmfy import guards
from harmonify.messages import t
from harmonify.system import host
from harmonify.toolchain import huawei, paths, unpack

from test_terminal import fake_keys
from test_toolchain import zipbytes

REAL_ELSEWHERE = huawei._elsewhere  # before conftest's isolate replaces it
NODE = "#!/bin/sh\necho v18.20.1\n"


WINDOWS = sys.platform == "win32"
HDC = "hdc.exe" if WINDOWS else "hdc"  # the zip's hdc for this OS (huawei.inspect's check)


def tools_members(version="6.1.1.280", system="linux-x64", hdc=HDC, windows=WINDOWS, api: str | None = "24"):
    """The tools zip's members, by default in this OS's layout; `windows`: the Windows zip's (no links; node's folder
    holds npm.cmd and the npm package), with .bat stand-ins for its programs."""
    top = "command-line-tools/"
    pkg = {"data": {"platformVersion": "6.1.1", **({} if api is None else {"apiVersion": api})}}
    common = [(top + "version.txt", "file", f"# Command Line Tools({system})\n# Version: {version}\n", 0o600),
              (top + "sdk/default/sdk-pkg.json", "file", json.dumps(pkg), 0o644),
              (top + f"sdk/default/openharmony/toolchains/{hdc}", "file", b"hdc", 0o755),
              (top + "sdk/default/" + guards.VALIDATOR, "file", "class TryCatchValidator {}", 0o644)]
    if windows:
        return common + [(top + "bin/hvigorw.bat", "file", b"@exit /b 0\r\n", 0o755),
                         (top + "bin/ohpm.bat", "file", b"@exit /b 0\r\n", 0o755),
                         (top + "tool/node/node.bat", "file", b"@echo v18.20.1\r\n", 0o755),
                         (top + "tool/node/npm.cmd", "file", b"@exit /b 0\r\n", 0o755),
                         (top + "tool/node/node_modules/npm/bin/npm-cli.js", "file", b"// npm", 0o644)]
    return common + [
            (top + "bin/hvigorw", "file", b"#!/bin/sh\n", 0o755),
            (top + "bin/ohpm", "file", b"#!/bin/sh\n", 0o755),
            (top + "tool/node/bin/node", "file", NODE, 0o755),
            (top + "tool/node/lib/node_modules/npm/bin/npm-cli.js", "file", b"// npm", 0o644),
            (top + "tool/node/bin/npm", "link", "../lib/node_modules/npm/bin/npm-cli.js", 0o777)]


def user_zip(tmp_path, name="commandline-tools-linux-x64-6.1.1.280.zip", **kw):
    z = tmp_path / "Downloads" / name
    z.parent.mkdir(parents=True, exist_ok=True)
    z.write_bytes(zipbytes(tools_members(**kw)))
    return z


@pytest.mark.posix  # the Linux zip's links; the Windows zip has none (its import: the case-fold and crafted tests)
def test_import_keeps_the_links_and_checks_inside_setup(tmp_path, monkeypatch):
    """The step-4 incident: an unpack that loses npm's link breaks every fresh build home. The import must restore it,
    and refuse (leaving nothing used) a result whose links don't match the zip, never touching the user's zip."""
    monkeypatch.setattr(huawei, "KNOWN", {})
    monkeypatch.setattr(huawei, "_this", lambda: "linux-x64")
    z = user_zip(tmp_path)
    before = (z.read_bytes(), z.stat().st_mtime_ns)
    real_unzip = unpack.unzip

    def losing(archive, dest, **kw):  # an unpacker that writes the link as a text file
        real_unzip(archive, dest, **kw)
        npm = next(dest.rglob("tool/node/bin/npm"))
        target = os.readlink(npm)
        npm.unlink()
        npm.write_text(target, encoding="utf-8")

    monkeypatch.setattr(unpack, "unzip", losing)
    with pytest.raises(SystemExit) as e:
        huawei.import_zip(z, ask=lambda q: True)
    assert e.value.key == "huawei.zip_bad"
    root = toolchain.tools_dir()
    assert not list((root / "harmonyos").glob("*/.complete")) and not list(root.glob(".setup-*"))
    assert (z.read_bytes(), z.stat().st_mtime_ns) == before

    monkeypatch.setattr(unpack, "unzip", real_unzip)
    tl = huawei.import_zip(z, ask=lambda q: True)
    assert tl.root == root / "harmonyos/6.1.1.280" and tl.version == "6.1.1.280"
    assert (tl.root / "tool/node/bin/npm").is_symlink() and huawei.check(tl) == []
    assert (z.read_bytes(), z.stat().st_mtime_ns) == before
    assert config.harmonyos_tools_dir() == tl.root  # found without a setting

    for kw, key in (({"version": "5.1.1.850", "api": "20"}, "huawei.old"), ({"system": "windows-x64", "hdc": "hdc.exe"},
                                                                 "huawei.other_os")):
        bad = user_zip(tmp_path / kw.get("version", "w"), **kw)
        monkeypatch.setattr(unpack, "unzip", lambda *a, **k: pytest.fail("unpacked a refused zip"))
        with pytest.raises(SystemExit) as e:
            huawei.import_zip(bad, ask=lambda q: pytest.fail("asked about a refused zip"))
        assert e.value.key == key


def test_a_zip_below_the_floor_is_refused_before_any_question(tmp_path, monkeypatch):
    """Tools below the app's minimum API are refused from the zip's sdk-pkg.json, before any 6.5 GB unpack."""
    from harmonify import terminal
    from harmonify.setup import tools

    monkeypatch.setattr(huawei, "_this", lambda: "linux-x64")
    name = "commandline-tools-linux-x64-5.1.1.850.zip"
    answers, notes = iter([str(user_zip(tmp_path, name=name, version="5.1.1.850", api="20")), None]), []
    monkeypatch.setattr(terminal, "wait", lambda prompt, poll, **k: next(answers))  # the zip's path, then Esc
    monkeypatch.setattr(terminal, "note", lambda text, **k: notes.append(text))
    monkeypatch.setattr(terminal, "confirm", lambda *a, **k: pytest.fail("asked about a refused zip"))
    monkeypatch.setattr(unpack, "unzip", lambda *a, **k: pytest.fail("unpacked a refused zip"))
    assert tools._command_line_tools() is None
    assert notes == [t("huawei.old", zip=name, version="5.1.1.850", min=guards.MIN_API, **huawei.DOWNLOAD_SITES)]
    assert not (toolchain.tools_dir() / "harmonyos").exists()
    assert huawei.refused(user_zip(tmp_path / "a", version="6.0.1.251", api="21"))[0] == "6.0.1.251"
    for api in (None, "x"):  # a future layout: never refused as too old, never a bad zip
        huawei.refused(user_zip(tmp_path / str(api), api=api))


def test_the_unknown_zip_question_never_answers_itself(tmp_path, monkeypatch):
    """The warm-up runs the zip's code: the question about a zip harmonify doesn't know must have no default yes and
    no timeout (an unattended setup must not unpack it)."""
    from harmonify import terminal
    from harmonify.setup import tools

    monkeypatch.setattr(huawei, "KNOWN", {})
    monkeypatch.setattr(huawei, "_this", lambda: "linux-x64")
    z = user_zip(tmp_path)
    answers, asked = iter([str(z), None]), []
    monkeypatch.setattr(terminal, "wait", lambda prompt, poll, **k: next(answers))  # the zip's path, then Esc
    monkeypatch.setattr(terminal, "page", lambda *a, **k: None)
    monkeypatch.setattr(terminal, "confirm", lambda question, **k: asked.append((question, k)) and False)
    assert tools._command_line_tools() is None
    [(unknown, k)] = asked
    assert unknown == t("huawei.unknown", zip=z.name)
    assert k["default"] is not True and k.get("timeout") is None


def test_a_zip_bomb_in_downloads_is_refused_with_bounded_memory(tmp_path):
    """Any file in Downloads named like Huawei's zip is read at every migrate start: a tiny member that lies about its
    size must never be decompressed whole (bzip2 and lzma decompress a member in one call)."""
    import io
    import struct
    import tracemalloc
    import zipfile

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr(zipfile.ZipInfo("command-line-tools/version.txt"), b"\0" * (20 << 20),
                   compress_type=zipfile.ZIP_BZIP2)
        z.writestr("command-line-tools/sdk/default/sdk-pkg.json", '{"data": {"platformVersion": "6.1.1"}}')
    data = bytearray(buf.getvalue())
    at = data.index(b"PK\x01\x02")  # the central directory's first entry: version.txt says it holds 100 bytes
    data[at + 24:at + 28] = struct.pack("<I", 100)
    bomb = tmp_path / "commandline-tools-linux-x64-6.1.1.280.zip"
    bomb.write_bytes(bytes(data))
    assert len(data) < 4096
    tracemalloc.start()
    try:
        with pytest.raises(SystemExit) as e:
            huawei.refused(bomb)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert e.value.key == "huawei.zip_bad" and peak < 2 << 20  # never the 20 MB inside


HUGE = "# Command Line Tools(linux-x64)\n# Version: " + "1" * 5000 + ".1\n"


@pytest.mark.parametrize("member, field, value", [
    ("version.txt", "flag", 0x01), ("version.txt", "flag", 0x20), ("version.txt", "flag", 0x40),  # read by refused()
    ("version.txt", "deflate", 0),  # a corrupt deflate stream: zlib.error
    ("version.txt", "text", HUGE),  # int() refuses a 5000-digit run
    ("version.txt", "text", "# Command Line Tools(linux-x64)\n"),  # no version line: sdk-pkg.json's, a path here
    ("bin/hvigorw", "flag", 0x01), ("bin/hvigorw", "flag", 0x40), ("bin/hvigorw", "method", 99),  # read by unzip
    ("bin/hvigorw", "lzma", 0),  # a corrupt lzma member: LZMAError
    ("bin/ohpm/x", "add", 0),  # a member under a file member: FileExistsError half way
    ("bin/OHPM/", "add", 0)])  # a folder where the file bin/ohpm is, on a case-insensitive file system (faked)
def test_a_crafted_zip_is_refused_not_a_traceback(tmp_path, monkeypatch, member, field, value):
    """A crafted zip, whatever zipfile or the unpack raises for it, is refused with the zip text, never a traceback."""
    import io
    import struct
    import zipfile

    monkeypatch.setattr(huawei, "KNOWN", {})
    monkeypatch.setattr(huawei, "_this", lambda: "linux-x64")
    monkeypatch.setattr(unpack, "CASE_INSENSITIVE", True)
    members = tools_members()
    top = "command-line-tools/"
    if WINDOWS:  # the Windows zip's programs are .bat files
        member = member.replace("hvigorw", "hvigorw.bat").replace("ohpm", "ohpm.bat").replace("OHPM", "OHPM.BAT")
    if field == "text":
        members[0] = (top + "version.txt", "file", value, 0o600)
        members[1] = (top + "sdk/default/sdk-pkg.json", "file", '{"data": {"platformVersion": "6.1.1/../../x"}}', 0o644)
    if field == "add":
        members.append((top + member, "file", b"" if member.endswith("/") else b"x", 0o755))
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for name, kind, data, mode in members:
            info = zipfile.ZipInfo(name)
            info.create_system = 3
            info.compress_type = zipfile.ZIP_LZMA if field == "lzma" and name == top + member else zipfile.ZIP_DEFLATED
            info.external_attr = ((stat.S_IFLNK if kind == "link" else stat.S_IFREG) | mode) << 16
            z.writestr(info, data)
    data = bytearray(buf.getvalue())
    if field in ("flag", "method", "deflate", "lzma"):
        at = data.index(b"PK\x01\x02")  # the central directory: walked to the member
        while data[at + 46:at + 46 + struct.unpack("<H", data[at + 28:at + 30])[0]] != (top + member).encode():
            at = data.index(b"PK\x01\x02", at + 4)
        if field == "flag":
            data[at + 8:at + 10] = struct.pack("<H", value)
        elif field == "method":
            data[at + 10:at + 12] = struct.pack("<H", value)
        else:  # the member's compressed bytes start after its local header
            local = struct.unpack("<I", data[at + 42:at + 46])[0]
            body = local + 30 + sum(struct.unpack("<HH", data[local + 26:local + 30]))
            skip = 9 if field == "lzma" else 0  # lzma: past its own header and properties, into the stream
            data[body + skip:body + skip + 6] = b"\xff" * 6
    z = tmp_path / "Downloads/commandline-tools-linux-x64-6.1.1.280.zip"
    z.parent.mkdir()
    z.write_bytes(bytes(data))
    with pytest.raises(SystemExit) as e:
        huawei.import_zip(z, ask=lambda q: True)
    assert e.value.key == "huawei.zip_bad"
    root = toolchain.tools_dir()
    assert not list((root / "harmonyos").glob("*/.complete")) and not list(root.glob(".setup-*"))
    assert not (tmp_path / "x").exists()
    if member == "bin/OHPM/" and sys.platform not in ("win32", "darwin"):  # where names don't fold, both are kept
        monkeypatch.setattr(unpack, "CASE_INSENSITIVE", False)
        tl = huawei.import_zip(z, ask=lambda q: True)
        assert (tl.root / "bin/OHPM").is_dir() and (tl.root / "bin/ohpm").is_file()


def test_two_files_differing_only_in_case_keep_the_first_where_names_fold(tmp_path, monkeypatch):
    """Huawei's real zip holds Linux header pairs like xt_MARK.h and xt_mark.h: where names fold (Windows, macOS;
    faked here) the import must still work, keeping the first of the pair as an unzipper there does."""
    monkeypatch.setattr(huawei, "KNOWN", {})
    monkeypatch.setattr(huawei, "_this", lambda: "linux-x64")
    monkeypatch.setattr(unpack, "CASE_INSENSITIVE", True)
    top = "command-line-tools/sdk/default/openharmony/native/sysroot/usr/include/linux/netfilter/"
    z = tmp_path / "Downloads/commandline-tools-linux-x64-6.1.1.280.zip"
    z.parent.mkdir()
    z.write_bytes(zipbytes([*tools_members(), (top + "xt_MARK.h", "file", "upper", 0o644),
                            (top + "xt_mark.h", "file", "lower", 0o644)]))
    tl = huawei.import_zip(z, ask=lambda q: True)
    folder = tl.root / "sdk/default/openharmony/native/sysroot/usr/include/linux/netfilter"
    assert [p.name for p in folder.iterdir()] == ["xt_MARK.h"] and (folder / "xt_MARK.h").read_text(encoding="utf-8") == "upper"


def test_anything_the_unpack_raises_is_a_bad_zip(tmp_path, monkeypatch):
    """Crash safety, the archive boundary: whatever reading the members raises (here an exception no list names) is
    the bad-zip text and the half-made folder goes; a full disk and a folder that refuses the write keep their own."""
    import errno

    monkeypatch.setattr(huawei, "KNOWN", {})
    monkeypatch.setattr(huawei, "_this", lambda: "linux-x64")
    z = user_zip(tmp_path)

    def raising(error):
        def unzip(archive, dest, **kw):
            (dest / "half").write_text("x", encoding="utf-8")
            raise error
        return unzip

    monkeypatch.setattr(unpack, "unzip", raising(LookupError("what no list names")))
    with pytest.raises(SystemExit) as e:
        huawei.import_zip(z, ask=lambda q: True)
    assert e.value.key == "huawei.zip_bad" and not list(toolchain.tools_dir().glob(".setup-*"))
    monkeypatch.setattr(unpack, "unzip", raising(OSError(errno.ENOSPC, "No space left on device")))
    with pytest.raises(SystemExit) as e:
        huawei.import_zip(z, ask=lambda q: True)
    assert e.value.key == "download.space"
    monkeypatch.setattr(unpack, "unzip", raising(PermissionError(errno.EACCES, "Permission denied")))
    with pytest.raises(SystemExit) as e:  # the folder refused the write: its own text, not a damaged zip
        huawei.import_zip(z, ask=lambda q: True)
    assert e.value.key == "folders.unwritable" and e.value.params["path"] == toolchain.tools_dir()


def test_a_broken_import_is_not_deleted_during_another_build(tmp_path, monkeypatch):
    """A broken import is redone, but never while another build holds the build lock, which would lose its tools."""
    from harmonify.agent.hmfy import locks
    from harmonify.toolchain import hvigor

    monkeypatch.setattr(huawei, "KNOWN", {})
    monkeypatch.setattr(huawei, "_this", lambda: "linux-x64")
    z = user_zip(tmp_path)
    tl = huawei.import_zip(z, ask=lambda q: True)
    paths.node(tl.root).write_text("@exit /b 1\r\n" if WINDOWS else "#!/bin/sh\nexit 1\n", encoding="utf-8")  # node fails
    assert huawei.check(tl)
    monkeypatch.setattr(toolchain, "VERSION_WAIT", 0)
    with locks.lock(hvigor.build_lock(), "build", wait=0):
        with pytest.raises(SystemExit) as e:
            huawei.import_zip(z, ask=lambda q: True)
        assert e.value.key == "lock.busy" and "build" in e.value.params["holder"]
        assert toolchain.complete(tl.root) and huawei.check(tl)  # still there, still the broken one
    tl = huawei.import_zip(z, ask=lambda q: True)
    assert huawei.check(tl) == []


def test_an_unknown_zip_asks_and_no_answer_is_no(tmp_path, monkeypatch):
    """The warm-up runs the zip's code: a file dropped into Downloads must never be unpacked by default."""
    monkeypatch.setattr(huawei, "KNOWN", {})
    monkeypatch.setattr(huawei, "_this", lambda: "linux-x64")
    z = user_zip(tmp_path)
    asked = []
    with pytest.raises(toolchain.Declined):
        huawei.import_zip(z, ask=lambda q: asked.append(q) or False)  # the caller's empty answer: [y/N]
    assert asked == [t("huawei.unknown", zip=z.name)] and not (toolchain.tools_dir() / "harmonyos").exists()
    monkeypatch.setattr(huawei, "KNOWN", {z.name: huawei.Known(toolchain._digest(z, "sha256"))})
    huawei.import_zip(z, ask=lambda q: pytest.fail("asked about a known zip"))


def test_tools_that_lost_their_links_name_the_zip(tmp_path, monkeypatch):
    """A tools folder unpacked by an unzip that dropped links (Windows: lost npm's package) fails doctor (no ~/.hvigor
    fallback any more), and the fix names the zip pattern for this computer."""
    from test_toolchain import fake_jdk

    unpack.unzip(user_zip(tmp_path / "src"), tmp_path / "x")
    broken = tmp_path / "x/command-line-tools"
    if WINDOWS:
        (broken / "tool/node/node_modules/npm/bin/npm-cli.js").unlink()
    else:
        npm = broken / "tool/node/bin/npm"
        npm.unlink()
        npm.write_text("../lib/node_modules/npm/bin/npm-cli.js", encoding="utf-8")
    (config.config_dir() / "config.json").write_text(json.dumps(
        {"harmonyos_tools_dir": str(broken), "java_home": str(fake_jdk(tmp_path / "jdk", 21))}), encoding="utf-8")
    monkeypatch.setattr(huawei, "_this", lambda: "windows-x64" if WINDOWS else "linux-x64")
    lines = doctor._tools()
    assert [(line.mark, line.text) for line in lines] == [("fail", t("tools.npm.windows" if WINDOWS else "tools.npm"))]
    assert huawei.file_name("<version>") in lines[0].fix
    assert all(url in lines[0].fix for url in huawei.DOWNLOAD_SITES.values())  # both: they offer different versions



def test_a_saved_folder_that_stopped_working_is_named_beside_the_tools_in_use(tmp_path, monkeypatch, capsys):
    """The saved harmonyos_tools_dir was deleted and another tools folder works. harmonify uses that one, and
    harmonify config and doctor name the folder in use and say why the saved one isn't."""
    from harmonify.cli import config as config_cli

    system = "windows-x64" if WINDOWS else "linux-x64"
    monkeypatch.setattr(huawei, "KNOWN", {})
    monkeypatch.setattr(huawei, "_this", lambda: system)
    z = user_zip(tmp_path, name=f"commandline-tools-{system}-6.1.1.280.zip", system=system)
    used = huawei.import_zip(z, ask=lambda q: True).root
    settings, gone = config.config_dir() / "config.json", tmp_path / "gone"
    for saved in (None, used, "tools/x"):  # nothing saved, the saved folder works, or a hand-typed value
        # harmonify refuses (doctor names that one): nothing passed over
        settings.write_text(json.dumps({"harmonyos_tools_dir": str(saved)} if saved else {}), encoding="utf-8")
        assert huawei.passed_over() is None
    settings.write_text(json.dumps({"harmonyos_tools_dir": str(gone)}), encoding="utf-8")
    why, in_use = huawei.passed_over()
    assert in_use == used == config.harmonyos_tools_dir()
    assert why == t("tools.passed_over.named", why=t("config.no_tools_here", path=gone))  # the path said once
    assert config_cli.run(["harmonyos_tools_dir"]) == 0
    assert capsys.readouterr().out == f"harmonyos_tools_dir = {used} ({t('config.source.found')})\n! {why}\n"  # a warning line
    assert config_cli._row("harmonyos_tools_dir")[1:3] == ([str(used), f"! {why}"], "")
    assert ("warn", why, t("tools.passed_over.fix")) in [(x.mark, x.text, x.fix) for x in doctor._tools()]
    fake_keys(monkeypatch, ["r"])  # R on the setting's own screen: back to the folder found, nothing passed over
    with terminal.framed("", ""):
        config_cli._edit("harmonyos_tools_dir")
    assert config.value("harmonyos_tools_dir") == "" and huawei.passed_over() is None
    assert config_cli._row("harmonyos_tools_dir")[1] == [str(used)]  # the row it goes back to has no warning left
    # macOS's download mark on the saved folder: no command to type here, so the zip's way out, the folder named
    settings.write_text(json.dumps({"harmonyos_tools_dir": str(gone)}), encoding="utf-8")
    marked = huawei.Problem("tools.quarantined.macos", {"path": gone, "command": "xattr -dr com.apple.quarantine"})
    check = huawei.check
    monkeypatch.setattr(huawei, "check", lambda tl: [marked] if tl.root == gone else check(tl))
    assert huawei.passed_over()[0] == t("tools.passed_over", path=gone, why=t("tools.quarantined.macos.zip"))


@pytest.mark.posix  # DevEco Studio's macOS bundle, faked on a POSIX system
def test_macos_finds_deveco_studios_tools_and_checks_them_like_any_other(tmp_path, monkeypatch):
    """macOS: the tools inside DevEco Studio's app bundle (sdk/ and tools/ in Contents, node in tools/node/bin) are
    found and pass the same check; a broken one is refused as any other."""
    deveco = {"bin/hvigorw": "tools/hvigor/bin/hvigorw", "bin/ohpm": "tools/ohpm/bin/ohpm", "tool/node/": "tools/node/"}
    members = []
    for name, kind, data, mode in tools_members(windows=False):
        if not name.endswith("version.txt"):  # DevEco Studio has none
            for old, new in deveco.items():
                name = name.replace(f"command-line-tools/{old}", f"command-line-tools/{new}")
            members.append((name, kind, data, mode))
    (tmp_path / "t.zip").write_bytes(zipbytes(members))
    unpack.unzip(tmp_path / "t.zip", tmp_path / "x")
    root = tmp_path / "DevEco-Studio.app/Contents"
    root.parent.mkdir()
    (tmp_path / "x/command-line-tools").rename(root)
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(huawei, "_elsewhere", REAL_ELSEWHERE)
    monkeypatch.setattr(huawei, "MAC_DEVECO", root)
    monkeypatch.setattr(host, "which", lambda name: None)
    (tl,) = huawei.find()
    assert (tl.root, tl.kind, huawei.check(tl)) == (root, "deveco", [])
    (root / "tools/node/bin/node").unlink()
    assert [p.key for p in huawei.check(tl)] == ["tools.node"]


@pytest.mark.posix  # a folder that is its owner's alone
def test_tools_this_account_may_not_read_are_an_answer_not_an_error(tmp_path, monkeypatch):
    """Another account's DevEco Studio (its app folder is the owner's alone) isn't offered as tools, and a saved
    folder like it is named as one without tools."""
    theirs = tmp_path / "DevEco-Studio.app/Contents"
    (theirs / "sdk/default").mkdir(parents=True)
    on_path = tmp_path / "clt/bin/hvigorw"  # found on PATH, its SDK another account's
    (on_path.parent.parent / "sdk/default").mkdir(parents=True)
    on_path.parent.mkdir()
    on_path.write_text("")
    monkeypatch.setattr(huawei, "_elsewhere", REAL_ELSEWHERE)
    monkeypatch.setattr(huawei, "MAC_DEVECO", theirs)
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(host, "which", lambda name: on_path)
    monkeypatch.setenv("HOME", str(tmp_path))
    theirs.parent.chmod(0)
    (on_path.parent.parent / "sdk").chmod(0)
    try:
        assert huawei.find() == []
        (config.config_dir() / "config.json").write_text(json.dumps({"harmonyos_tools_dir": str(theirs)}))
        (tl,) = huawei.find()
        assert (tl.root, [p.key for p in huawei.check(tl)]) == (theirs, ["config.no_tools_here"])
    finally:
        theirs.parent.chmod(0o700)
        (on_path.parent.parent / "sdk").chmod(0o700)


@pytest.mark.posix  # a faked macOS
def test_macos_tools_with_an_intel_only_program_are_refused(tmp_path, monkeypatch):
    """macOS without Rosetta: HarmonyOS tools (an Intel Mac's DevEco Studio) whose hdc or node is built for Intel
    Macs only fail the tools check, naming the program."""
    from test_host import X86_64, macho

    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(host, "rosetta", lambda: False)
    (tmp_path / "t.zip").write_bytes(zipbytes(tools_members(windows=False)))
    unpack.unzip(tmp_path / "t.zip", tmp_path / "x")
    tl = huawei.tools(root := tmp_path / "x/command-line-tools")
    assert huawei.check(tl) == []
    paths.hdc(root).write_bytes(macho(X86_64))
    assert [(p.key, p.params) for p in huawei.check(tl)] == [("intel_only.macos", {"tool": paths.hdc(root)})]


@pytest.mark.posix  # a faked macOS
def test_macos_tools_marked_as_downloaded_say_so_and_their_node_never_runs(tmp_path, monkeypatch):
    """macOS: tools marked as downloaded, whose first node or addon run waits for a click, are said so and never run.

    A marked hdc alone too: phone discovery would run it."""
    monkeypatch.setattr(huawei, "_this", lambda: "linux-x64")
    folder = tmp_path / """it's "x" $HOME"""  # the command it gives is quoted for the shell
    unpack.unzip(user_zip(tmp_path / "src"), folder)
    root = folder / "command-line-tools"
    addon = root / "hvigor/hvigor-ohos-plugin/node_modules/oxc-resolver/resolver.darwin-arm64.node"
    addon.parent.mkdir(parents=True)
    addon.write_bytes(b"")
    ran = tmp_path / "ran"
    paths.node(root).write_text(f"#!/bin/sh\ntouch '{ran}'\necho v18.20.1\n", encoding="utf-8")
    (config.config_dir() / "config.json").write_text(json.dumps({"harmonyos_tools_dir": str(root)}), encoding="utf-8")
    monkeypatch.setattr(sys, "platform", "darwin")
    for marked in (paths.node(root), paths.hdc(root), addon):
        monkeypatch.setattr(host, "quarantined", lambda p, marked=marked: p == marked, raising=False)
        lines = doctor._tools()
        assert [(line.mark, line.text, line.fix) for line in lines] == [("fail", t("tools.quarantined.macos"), "")], marked
        assert shlex.split(lines[0].command) == ["xattr", "-dr", "com.apple.quarantine", str(root)]
        assert not ran.exists()
    # at 80 columns, in both languages, the command is a line of its own, whole (the terminal wraps it)
    from harmonify.cli import doctor as doctor_cli

    for language in ("en", "zh"):
        config.set_value("language", language)
        shown = [*doctor_cli.shown_lines(doctor._tools(), 80), *doctor_cli.shown_areas(doctor.areas(doctor._tools()), 80)]
        whole = [row for row in shown if row.strip() == lines[0].command]
        assert len(whole) == 2 and len(lines[0].command) > 80, shown
        assert not any("xattr" in row for row in shown if row not in whole), shown
        # doctor's C: the copied prompt has no command below its text, so it gives the zip-only text
        prompt = doctor.fix_prompt(doctor.areas(doctor._tools()), "macOS 26")
        assert t("tools.quarantined.macos.zip") in prompt and t("tools.quarantined.macos") not in prompt, prompt
        assert "xattr" not in prompt, prompt
    # a folder name printable() would change (here a bidi mark) can't be typed as shown: the zip only
    odd = folder.rename(tmp_path / "x\u202ey")
    (config.config_dir() / "config.json").write_text(json.dumps({"harmonyos_tools_dir": str(odd / "command-line-tools")}),
                                                     encoding="utf-8")
    config.set_value("language", "en")
    monkeypatch.setattr(host, "quarantined", lambda p: True, raising=False)
    lines = doctor._tools()
    assert [(line.mark, line.text, line.fix, line.command) for line in lines] == [
        ("fail", t("tools.quarantined.macos.zip"), "", "")]
    assert not any("xattr" in row for row in doctor_cli.shown_areas(doctor.areas(lines), 80))


def test_a_mac_zip_with_its_metadata_folder_first_is_read(tmp_path, monkeypatch):
    """Huawei's Mac tools zip can list __MACOSX/ first: its version is still read from the tools' own top folder, the
    one unpack keeps."""
    system = "windows-x64" if WINDOWS else "linux-x64"
    monkeypatch.setattr(huawei, "_this", lambda: system)
    zip_ = tmp_path / "t.zip"
    zip_.write_bytes(zipbytes([("__MACOSX/command-line-tools/._version.txt", "file", b"\0\5\26\7", 0o644),
                               *tools_members(system=system)]))
    assert huawei.refused(zip_)[0] == "6.1.1.280"


@pytest.mark.parametrize("api, keys, minimum", [("20", ["tools.old"], False), ("21", [], True),
                                                ("24", ["tools.hook"], False), (None, ["tools.hook"], False),
                                                ("x", ["tools.hook"], False), ("0", ["tools.hook"], False),
                                                ("021", ["tools.hook"], False)])
def test_check_follows_the_sdk_api(tmp_path, monkeypatch, api, keys, minimum):
    """The SDK's API decides: below the app's minimum too old; at it fine with no guard patch to find; above it, or
    unreadable (a future layout), the patch is needed ("update harmonify"), never "too old"."""
    monkeypatch.setattr(huawei, "_this", lambda: "windows-x64" if WINDOWS else "linux-x64")
    unpack.unzip(user_zip(tmp_path, api=api), tmp_path / "x")
    root = tmp_path / "x/command-line-tools"
    (root / "sdk/default" / guards.VALIDATOR).unlink()  # no hook
    tl = huawei.tools(root)
    assert [p.key for p in huawei.check(tl)] == keys and huawei.at_minimum(tl.root) is minimum


def test_only_a_newer_release_than_yours_warns(monkeypatch):
    monkeypatch.setattr(huawei, "_this", lambda: "linux-x64")
    monkeypatch.setattr(huawei, "KNOWN", {
        "commandline-tools-linux-x64-6.1.1.280.zip": huawei.Known("a" * 64),
        "commandline-tools-linux-x64-26.0.0.865.zip": huawei.Known("b" * 64),
        "commandline-tools-windows-x64-27.0.0.1.zip": huawei.Known("d" * 64),  # another computer's: never counts
        "commandline-tools-linux-x64-27.0.0.100.zip": huawei.Known("c" * 64, beta=True)})
    assert huawei.latest() == (26, 0, 0, 865)
    assert huawei.older_than_latest("6.1.1.280") and huawei.older_than_latest("6.0.1")
    assert not any(huawei.older_than_latest(v) for v in ("26.0.0.865", "26.0.0", "26.0.1.1", ""))
    assert huawei.warning("26.0.0.865", 26) == ""
    assert t("tools.at_minimum", api=guards.MIN_API) in huawei.warning("6.0.1.251", guards.MIN_API)


def test_every_known_entry_is_a_huawei_name_with_a_checksum():
    assert all(huawei.NAME.fullmatch(name) for name in huawei.KNOWN)  # latest() reads versions from the names
    shas = [k.sha256 for k in huawei.KNOWN.values()]
    assert all(re.fullmatch(r"[0-9a-f]{64}", s) for s in shas) and len(set(shas)) == len(shas)
    assert huawei.latest() > (6, 1, 1, 280)  # the appendix's releases are in
