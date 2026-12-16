"""The one toolchain finder every box reads by (box.toolchains): each found folder is read-only in a box, a credential
file in one stays unreadable, and the home, its private folders and the AI tools' homes are never found."""

import contextlib
import os
import subprocess
import sys
from pathlib import Path

import pytest

from harmonify import config
from harmonify.system import box

from test_box import POPEN, _need_box
from test_doctor_sandbox import REAL_RUN  # at import: the test setup stands in for selfcheck.run

DECOYS = (".gradle/gradle.properties", ".gradle/init.d/repos.gradle", ".gradle/caches/9.0/cc-keystore/gradle.keystore",
          ".m2/settings.xml", ".npm/credentials.json", ".local/share/uv/credentials/credentials.toml",
          "tools/bin/.netrc", "tools/bin/release.jks", "tool-1.0/.npmrc", "jdk21/.npmrc",
          "runtime/.npmrc", "runtime/bin/.npmrc",  # harmonify's own runtime and its commands
          "hmos-command-line-tools/.npmrc", "daemon-2/.netrc",
          *(("py313/Scripts/.npmrc", "py313/.npmrc") if sys.platform == "win32" else ()))
CODEX = ".codex/packages/standalone/releases/0.1.0-x"  # Codex's standalone install, linked from PATH
READABLE = (".gradle/caches/modules-2/ok.pom", ".m2/repository/ok.pom", ".npm/_cacache/ok", ".local/share/uv/python/ok",
            "tools/bin/tool", "tool-1.0/bin/tool", "tool-1.0/lib/ok.jar", "jdk/bin/java", f"{CODEX}/bin/codex",
            f"{CODEX}/codex-path/rg", "jdk21/bin/javap", "jdk21/lib/libjli.so", "runtime/bin/hmfy",
            "jdk/lib/security/shipped.p12",  # a vendor SDK's own key store stays readable
            "hmos-command-line-tools/bin/hvigorw", "hmos-command-line-tools/hvigor/bin/hvigorw",  # bin/hvigorw runs ../hvigor: no lib/
            "daemon-2/sbin/d", "daemon-2/share/ok",
            *(("py313/Scripts/tool.exe", "py313/Lib/ok.py") if sys.platform == "win32" else ()))  # Python's Scripts/
NEVER = ("secret.txt", ".ssh/id_rsa", ".codex/auth.json", ".config/gh/hosts.yml", "project/lib/app.py")


@pytest.fixture
def home(tmp_path, monkeypatch):
    h = tmp_path / "home"
    for f in (*DECOYS, *READABLE, *NEVER):
        (h / f).parent.mkdir(parents=True, exist_ok=True)
        (h / f).write_text("DECOY" if f in DECOYS or f in NEVER else "ok")
    (h / "tools/bin/linked").symlink_to(h / "tool-1.0/bin/tool")  # a PATH link: its install folder is found
    (h / "tools/bin/codex").symlink_to(h / CODEX / "bin/codex")  # as ~/.local/bin/codex: its release is found
    (h / "project/bin").mkdir(parents=True)  # a project's own bin/ on PATH: not its project
    (h / "project/.git").mkdir()
    (tmp_path / "p/App_1/tool/bin").mkdir(parents=True)  # a bin/ in harmonify's migrations folder (the tests')
    (tmp_path / "p/App_1/tool/lib").mkdir()
    monkeypatch.setenv("HOME", str(h))
    monkeypatch.setenv("JAVA_HOME", str(h / "jdk"))
    for k in ("GRADLE_USER_HOME", "XDG_CACHE_HOME", "XDG_DATA_HOME", "UV_CACHE_DIR", "UV_PYTHON_INSTALL_DIR",
              "npm_config_cache", "PNPM_HOME", "CODEX_HOME", "CLAUDE_CONFIG_DIR", "ANDROID_HOME", "ANDROID_SDK_ROOT"):
        monkeypatch.delenv(k, raising=False)
    if os.name == "nt":  # Windows' npm and uv keep theirs under AppData (box._stores): here, where this test plants them
        monkeypatch.setenv("npm_config_cache", str(h / ".npm"))
        monkeypatch.setenv("UV_PYTHON_INSTALL_DIR", str(h / ".local/share/uv"))
    # PATH names the tools, a JDK's bin/ (its install found), a project's bin/, and also the home itself, its .ssh and
    # Codex's home: none of those is ever found
    monkeypatch.setenv("PATH", os.pathsep.join([str(h / "tools/bin"), str(h / "jdk21/bin"), str(h / "project/bin"),
                                                str(h / "hmos-command-line-tools/bin"), str(h / "daemon-2/sbin"),
                                                str(tmp_path / "p/App_1/tool/bin"),  # in the migrations folder
                                                *([str(h / "py313/Scripts")] if sys.platform == "win32" else []),
                                                str(h), str(h / ".ssh"), str(h / ".codex"), "/usr/bin", "/bin"]))
    real = box.program_paths  # harmonify's own runtime, installed in the home
    monkeypatch.setattr(box, "program_paths", lambda: (*real(), h / "runtime"))
    monkeypatch.setattr(box, "TEMPS", ())  # the test's own folder is a temp one (the guard: test_the_finder_never...)
    box._toolchains.cache_clear()
    box._secrets.cache_clear()
    yield h
    box._toolchains.cache_clear()
    box._secrets.cache_clear()


def test_the_finder_finds_the_stores_path_folders_installs_and_sdks_and_hides_their_credentials_by_name(home):
    found = box.toolchains()
    ro = {os.path.realpath(p) for p in found.ro}
    for f in (".gradle", ".m2", ".npm", ".local/share/uv", "tools/bin", "tool-1.0", "jdk", CODEX, "jdk21", "runtime",
              "project/bin", "hmos-command-line-tools", "daemon-2", *(("py313",) if sys.platform == "win32" else ())):
        assert os.path.realpath(home / f) in ro, f
    assert os.path.realpath(home / "project") not in ro
    assert not any(Path(r).is_relative_to(config.migrations_path()) for r in ro), ro  # never, nor its install
    # the HarmonyOS tools on PATH, not set up as the SDK (bin/hvigorw runs ../hvigor): read as an install
    assert not any(Path(os.path.realpath(home / "hmos-command-line-tools")) == Path(os.path.realpath(s))
                   for s in box._sdks())
    for f in (".codex", ".codex/packages", ".codex/packages/standalone/releases", ".codex/auth.json"):
        assert not box._found(home / f, ()), f  # of Codex's home, one release's program files only
    for f in (".local", ".local/share"):  # a home's catch-all folders, never whole (WIDE, by / on every OS)
        assert not box._found(home / f, ()), f
    assert not any(Path(r) == Path(os.path.realpath(home)) or Path(os.path.realpath(home)).is_relative_to(r)
                   or Path(r).is_relative_to(os.path.realpath(home / n)) for r in ro for n in (".ssh", ".config")), ro
    assert all(Path(r).is_relative_to(os.path.realpath(home / CODEX)) for r in ro
               if Path(r).is_relative_to(os.path.realpath(home / ".codex"))), ro
    hidden = [Path(os.path.realpath(p)) for p in found.hidden]
    for f in DECOYS:  # each hidden, itself or by its folder (Gradle's init.d)
        assert any(Path(os.path.realpath(home / f)).is_relative_to(h) for h in hidden), f
    assert not any(Path(os.path.realpath(home / f)).is_relative_to(h) for f in READABLE for h in hidden)


def test_the_finder_never_finds_a_temp_folder_the_root_or_harmonifys_own(monkeypatch, tmp_path):
    assert not box._found(Path("/"), ())
    assert not box._found(Path("/tmp"), ()) and not box._found(Path(os.path.expanduser("~")), ())
    if hasattr(os, "getuid"):  # the account's own home, though HOME names the test's
        import pwd

        assert not box._found(Path(pwd.getpwuid(os.getuid()).pw_dir), ())
    others = []
    for b in ("/home", "/Users") if hasattr(os, "getuid") else ():  # macOS's /home: an automount nobody may list
        with contextlib.suppress(OSError):
            others += [h for h in Path(b).iterdir() if h.is_dir() and h.stat().st_uid != os.getuid()]
    if os.name == "nt":  # another profile folder (C:\Users\<other>, Public, All Users' ProgramData), whoever owns it
        from harmonify.system import win32

        with contextlib.suppress(OSError):  # the account's own as Windows names it: the test's USERPROFILE is elsewhere
            mine = Path(os.path.realpath(win32.known_folder("{5E6C858F-0E22-4760-9AFE-EA3317B67173}")))
            others = [h for h in mine.parent.iterdir() if h.is_dir() and Path(os.path.realpath(h)) != mine]
        assert others
    assert not any(box._found(h, ()) for h in (others if os.name == "nt" else others[:3]))  # another account's: never
    (tmp_path / "migrations/App").mkdir(parents=True)
    assert not box._found(tmp_path / "migrations/App", (str(tmp_path / "migrations"),))  # inside harmonify's own
    assert not box._found(tmp_path, (str(tmp_path / "migrations"),))  # or holding it


@pytest.mark.posix
def test_a_decoy_secret_in_every_found_toolchain_folder_is_unreadable_from_a_box(home, tmp_path, monkeypatch):
    """Through a real box, a decoy secret in every found toolchain folder is unreadable and the rest readable."""
    monkeypatch.setattr(box, "popen", POPEN)
    _need_box()
    rw = tmp_path / "rw"
    rw.mkdir()
    policy = box.Policy(rw=(rw,), env={"PATH": "/usr/bin:/bin"}, cwd=rw)
    files = {f: home / f for f in (*DECOYS, *READABLE, *NEVER)}
    script = "; ".join(f"cat {p} >/dev/null 2>&1 && echo 'READ {f}' || echo 'NOT {f}'" for f, p in files.items())
    p = box.popen(policy, ["/bin/sh", "-c", script], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                  stderr=subprocess.STDOUT)
    out = p.communicate(timeout=60)[0].decode()
    assert {f for f in DECOYS + NEVER if f"READ {f}" in out} == set(), out
    assert {f for f in READABLE if f"NOT {f}" in out} == set(), out


@pytest.mark.posix
def test_the_session_check_still_passes_with_toolchains_in_the_home_and_still_sees_the_home(home, tmp_path,
                                                                                            monkeypatch):
    """The session self-check passes with toolchains in the home, and still names a box that shows the whole home."""
    from harmonify.system.box import linux

    monkeypatch.setattr(box, "popen", POPEN)
    _need_box()
    assert REAL_RUN(tmp_path / "check") == ""
    if box._os() is linux:  # a box that showed the whole home: named
        real = linux.args
        monkeypatch.setattr(linux, "args", lambda policy, *a, **k: real(
            box.Policy(**{**policy.__dict__, "ro": (*policy.ro, home)}), *a, **k))
        assert "reading the home folder" in REAL_RUN(tmp_path / "check")


@pytest.mark.posix
def test_a_folder_named_through_a_link_inside_a_found_store_is_read_by_both_names(home, tmp_path, monkeypatch):
    """A folder named by a link in uv's store (cpython-3.13 -> cpython-3.13.13) is read by both names in a box."""
    monkeypatch.setattr(box, "popen", POPEN)
    _need_box()
    store = home / ".local/share/uv/python"
    (store / "cpython-3.13.13/bin").mkdir(parents=True)
    (store / "cpython-3.13.13/bin/py").write_text("ok")
    (store / "cpython-3.13").symlink_to("cpython-3.13.13")
    monkeypatch.setenv("PATH", f"{store / 'cpython-3.13/bin'}{os.pathsep}/usr/bin{os.pathsep}/bin")
    box._toolchains.cache_clear()
    rw = tmp_path / "rw"
    rw.mkdir()
    p = box.popen(box.Policy(rw=(rw,), env={"PATH": "/usr/bin:/bin"}, cwd=rw),
                  ["/bin/sh", "-c", f"cat {store}/cpython-3.13/bin/py {store}/cpython-3.13.13/bin/py"],
                  stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    assert p.communicate(timeout=60)[0].decode() == "okok"


@pytest.mark.posix
def test_the_install_around_a_path_bin_folder_runs_in_a_box(home, tmp_path, monkeypatch):
    """A JDK's bin/javap loading ../lib and hvigorw running ../hvigor both run in a box as unboxed."""
    monkeypatch.setattr(box, "popen", POPEN)
    _need_box()
    scripts = {"jdk21/bin/hm-javap": 'cat "$(dirname "$0")/../lib/libjli.so"',
               "hmos-command-line-tools/bin/hm-hvigorw": 'exec "$(dirname "$0")/../hvigor/bin/hvigorw"',
               "hmos-command-line-tools/hvigor/bin/hvigorw": "echo hvigor-ok"}
    for rel, body in scripts.items():
        (home / rel).write_text(f"#!/bin/sh\n{body}\n")
        (home / rel).chmod(0o755)
    box._toolchains.cache_clear()
    rw = tmp_path / "rw"
    rw.mkdir()
    p = box.popen(box.Policy(rw=(rw,), env={"PATH": os.environ["PATH"]}, cwd=rw),
                  ["/bin/sh", "-c", "hm-javap; echo; hm-hvigorw"],
                  stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    assert p.communicate(timeout=60)[0].decode().split() == ["ok", "hvigor-ok"]


@pytest.mark.posix
def test_a_path_folder_named_through_a_link_keeps_its_relative_links_working_in_a_box(home, tmp_path, monkeypatch):
    """fnm's PATH folder, a link to the Node install, keeps bin/npm's relative link working in a box."""
    monkeypatch.setattr(box, "popen", POPEN)
    _need_box()
    install = home / ".local/share/fnm/node-versions/v24/installation"
    (install / "lib/node_modules/npm/bin").mkdir(parents=True)
    (install / "lib/node_modules/npm/bin/npm-cli.js").write_text("npm-ok")
    (install / "bin").mkdir()
    (install / "bin/npm").symlink_to("../lib/node_modules/npm/bin/npm-cli.js")
    for decoy in (install / ".npmrc", install / "bin/.npmrc"):  # credential names: hidden by both names
        decoy.write_text("DECOY")
    (tmp_path / "multishells").mkdir()
    (tmp_path / "multishells/123").symlink_to(install)
    monkeypatch.setenv("PATH", f"{tmp_path / 'multishells/123/bin'}{os.pathsep}/usr/bin{os.pathsep}/bin")
    box._toolchains.cache_clear()
    rw = tmp_path / "rw"
    rw.mkdir()
    p = box.popen(box.Policy(rw=(rw,), env={"PATH": "/usr/bin:/bin"}, cwd=rw),
                  ["/bin/sh", "-c", f"cat {tmp_path}/multishells/123/bin/npm; cat {tmp_path}/multishells/123/.npmrc "
                                    f"{tmp_path}/multishells/123/bin/.npmrc {install}/.npmrc {install}/bin/.npmrc"],
                  stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    assert p.communicate(timeout=60)[0].decode() == "npm-ok"


@pytest.mark.parametrize("nested", [True, False], ids=["nested", "hoisted"])
def test_the_finder_finds_an_npm_installed_codex_and_its_vendor_package(home, monkeypatch, nested):
    """An npm-installed Codex (0.167.0's layout) and its platform package are found by PATH, link and binary."""
    lib = home / ".npm-global/lib/node_modules/@openai"
    vendor = (lib / "codex/node_modules/@openai" if nested else lib) / "codex-linux-x64/vendor/x86_64-unknown-linux-musl"
    for f in (lib / "codex/bin/codex.js", vendor / "bin/codex", vendor / "codex-path/rg"):
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text("ok")
    (home / ".npm-global/bin").mkdir()
    (home / ".npm-global/bin/codex").symlink_to("../lib/node_modules/@openai/codex/bin/codex.js")
    monkeypatch.setenv("PATH", f"{home / '.npm-global/bin'}{os.pathsep}/usr/bin")
    for using in ((), (home / ".npm-global/bin/codex",), (vendor / "bin/codex",)):
        box._toolchains.cache_clear()
        ro = [Path(os.path.realpath(p)) for p in box.toolchains(*using).ro]
        for want in (vendor, lib / "codex"):  # the binary's package, and codex.js's (PATH names its link)
            assert any(Path(os.path.realpath(want)).is_relative_to(r) for r in ro), (using, want, ro)
