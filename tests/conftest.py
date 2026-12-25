import atexit
import contextlib
import functools
import json
import os
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
import webbrowser
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

# the account's own environment, before this file and `isolate` change it: the replay (test_replay) runs as a customer
REAL_ENV = dict(os.environ)
# before any harmonify import or test module: nothing in a test run may reach the real ~/.harmonify
os.environ["HARMONIFY_CONFIG_DIR"] = tempfile.mkdtemp(prefix="harmonify-test-config-")
atexit.register(shutil.rmtree, os.environ["HARMONIFY_CONFIG_DIR"], True)
SYSTEM_DRIVE = ""
if os.name == "nt":
    # nor %ProgramData%\Harmonify: Windows finds the ProgramData known folder at %SystemDrive%\ProgramData of the
    # asking process, so every child a test starts (any depth, `python -I` too; env.allowed passes SYSTEMDRIVE) gets a
    # throwaway root here. A test's own process gets tmp_path's (`isolate`). At the top of the drive where it may be
    # made there: a child's <root>\Projects must fit in 89 characters (config.PATH_ROOM), as C:\ProgramData's does
    try:
        SYSTEM_DRIVE = tempfile.mkdtemp(prefix="hmtest-", dir=os.environ["SystemDrive"] + "\\")
    except OSError:
        SYSTEM_DRIVE = tempfile.mkdtemp(prefix="hmtest-")
    os.mkdir(os.path.join(SYSTEM_DRIVE, "ProgramData"))
    os.makedirs(os.path.join(SYSTEM_DRIVE, "Users", "Public", "Documents"))  # Codex also checks the Public known folder
    os.environ["SystemDrive"] = SYSTEM_DRIVE
    atexit.register(shutil.rmtree, SYSTEM_DRIVE, True)
REAL_XDG_RUNTIME_DIR = os.environ.get("XDG_RUNTIME_DIR")  # `isolate` replaces it, which cuts the systemd user bus

import pytest  # noqa: E402

from harmonify import config, messages, setup, signing  # noqa: E402
from harmonify.ai import backend as ai_backend, codex  # noqa: E402
from harmonify.ai import claude_code  # noqa: E402
from harmonify.ai.claude_code import ClaudeCode  # noqa: E402
from harmonify.ai.custom import model as custom_model  # noqa: E402
from harmonify.agent.hmfy import settings  # noqa: E402
from harmonify.devices import emulator, phone_state, servers, simulator  # noqa: E402
from harmonify.migration import agent_loop  # noqa: E402
from harmonify import masking  # noqa: E402
from harmonify.ios import pdf_image, sf_symbol  # noqa: E402
from harmonify.system import admin, box, dbus, disk, files, host, macprefs, network, notify, power, secret_store, trust  # noqa: E402
from harmonify.system.box import selfcheck  # noqa: E402
from harmonify.system import env as system_env  # noqa: E402
from harmonify.toolchain import deveco_cli, formatter, huawei, java, paths, xcode  # noqa: E402

if os.name == "nt":  # the children's root, made as every command's start makes it (cli._temp_folder): a reader refuses
    config.private_dir(Path(SYSTEM_DRIVE, "ProgramData", "Harmonify"))  # a missing one

REAL_BYTECODE = ai_backend._bytecode  # stubbed below: its own test puts it back
REAL_NATIVE_CPU = host.native_cpu  # PRETEND_X64 replaces it: the tests of the reading itself put it back

# harmonify refuses ARM off macOS, and a CI runner may be ARM: there the CPU checks are told x64, so the tests behind them
# still run (test_installers does the same for the installers). A real x64 computer fakes nothing and goes through them
PRETEND_X64 = sys.platform != "darwin" and host.native_cpu() not in ("x86_64", "amd64")


def pytest_terminal_summary(terminalreporter):
    if PRETEND_X64:
        terminalreporter.write_line("this ARM computer pretended x64 for the CPU checks: only a run on real x64 tests them")


def _no_box(policy, argv, *, start=subprocess.Popen, **kw):
    """box.popen for the tests that aren't about the box: `argv` with the policy's environment and folder only, its
    fake tools free to keep their call logs anywhere."""
    return start(argv, env=dict(policy.env), cwd=policy.cwd, **kw)


def _no_bus(*args, **kwargs):
    raise OSError("no D-Bus in tests")


def _symlink_refusal() -> str:
    """Why this account can't make a symlink ("" when it can): Windows lets only Developer Mode or the "Create symbolic
    links" right make one. Junctions need neither (tests that only need a folder link make those)."""
    probe = tempfile.mkdtemp(prefix="harmonify-symlink-probe-")
    try:
        os.symlink(probe, os.path.join(probe, "link"), target_is_directory=True)
    except OSError as e:
        return str(e)
    finally:
        shutil.rmtree(probe, ignore_errors=True)
    return ""


@functools.cache
def links_followable() -> bool:
    """False where this account can make a link but nobody can go through it (Windows 11 26H2 as a standard user:
    WinError 448). Tests whose links stay inside a project expect them left out there, as harmonify does."""
    probe = tempfile.mkdtemp(prefix="harmonify-follow-probe-")
    try:
        os.symlink(probe, os.path.join(probe, "link"), target_is_directory=True)
        return files.followable(os.path.join(probe, "link"))
    except OSError:  # no symlinks at all: the tests that make them are skipped
        return True
    finally:
        shutil.rmtree(probe, ignore_errors=True)


def git_bash() -> Path | None:
    """Windows: Git's own bash.exe, from the folder that holds git-bash.exe (git itself may be in cmd, bin or
    mingw64\\bin under it), else None. Never System32's bash.exe, which is WSL's."""
    git = Path(shutil.which("git") or ".").resolve()
    return next((p / "bin" / "bash.exe" for p in git.parents if (p / "git-bash.exe").is_file()), None)


def pasted(words, tmp_path, shells=("cmd", "powershell")):
    """The arguments real cmd.exe, Windows PowerShell 5.1, PowerShell 7 (pwsh, where installed) and Git Bash pass to a
    program for `words` typed after its name: the shells, never harmonify's own quoting, say what a printed
    command does."""
    echo = tmp_path / "echo_argv.py"
    echo.write_text("import json, sys\nprint(json.dumps(sys.argv[1:]))\n")
    program = f'"{sys.executable}" "{echo}"'
    lines = {"cmd": f'cmd.exe /d /s /c "{program} {words}"',
             "powershell": ["powershell.exe", "-NoProfile", "-Command", f"& {program} {words}"],
             "pwsh": [shutil.which("pwsh") or "pwsh.exe", "-NoProfile", "-Command", f"& {program} {words}"],
             "bash": [str(git_bash()), "-c", f"'{sys.executable}' '{echo}' {words}"]}
    seen = {}
    for shell in shells:
        out = subprocess.run(lines[shell], capture_output=True, text=True, timeout=180).stdout
        seen[shell] = json.loads(out) if out.startswith("[") else out
    return seen


def pytest_configure(config):
    if sys.platform == "darwin":  # macOS's temp folder is long: a test's migrations folder would be too long for the AI tool
        tempfile.tempdir = "/private/tmp"


@pytest.hookimpl(wrapper=True)
def pytest_runtest_makereport(item, call):
    report = yield
    # a lone surrogate in a test's captured output (test_log logs one) can't be sent from a pytest-xdist worker: the
    # whole run would end there
    report.sections = [(name, text.encode("utf-8", "backslashreplace").decode()) for name, text in report.sections]
    return report


def pytest_collection_modifyitems(config, items):
    """`posix` tests are skipped on Windows, `windows` tests everywhere else, `linux` tests off Linux, and `symlinks`
    tests where this account can't make a symlink (probed once)."""
    other = "posix" if os.name == "nt" else "windows"
    refusal = _symlink_refusal() if any(item.get_closest_marker("symlinks") for item in items) else ""
    for item in items:
        if item.get_closest_marker(other):
            item.add_marker(pytest.mark.skip(reason=f"{other} only"))
        elif sys.platform != "linux" and item.get_closest_marker("linux"):
            item.add_marker(pytest.mark.skip(reason="linux only"))
        elif refusal and item.get_closest_marker("symlinks"):
            item.add_marker(pytest.mark.skip(reason=f"this account can't make symlinks here ({refusal}): on Windows, "
                                                    "turn on Developer Mode to run this test"))


@pytest.fixture(autouse=True)
def isolate(tmp_path, monkeypatch, request):
    # CLI unit tests describe a normal user session, even when pytest runs elevated (as over SSH on Windows). Native
    # box tests read the real token.
    monkeypatch.setattr(host, "elevated", lambda: False)
    monkeypatch.setattr(host, "windows_shell", lambda: "")  # never the shell pytest runs in: test_identity sets one
    box._toolchains.cache_clear()  # each test has different PATH, home, settings and installed tools
    box._secrets.cache_clear()
    codex.fast_probe.cache_clear()  # each test its own Codex, or none
    monkeypatch.setattr(codex, "_turned_off", False)
    host.native_cpu.cache_clear()  # a test fakes the platform or the processor; before PRETEND_X64 swaps it out
    if PRETEND_X64:
        monkeypatch.setattr(host, "cpu", lambda: "x86_64")
        monkeypatch.setattr(host, "native_cpu", lambda: "x86_64")
    store: dict[str, str] = {}
    monkeypatch.setattr(secret_store, "get", store.get)
    monkeypatch.setattr(secret_store, "_write", store.__setitem__)  # put/delete stay real: the ledger goes to the
    monkeypatch.setattr(secret_store, "_remove", lambda name: store.pop(name, None))  # throwaway config folder
    monkeypatch.setattr(secret_store, "has", store.__contains__)  # no test searches the real password store
    monkeypatch.setattr(secret_store, "available", lambda: None)
    # no test, nor any child it starts, takes a real sleep lock or shows a real notification
    monkeypatch.setattr(dbus, "call", _no_bus)
    monkeypatch.delenv("DBUS_SESSION_BUS_ADDRESS", raising=False)
    monkeypatch.setenv("DBUS_SYSTEM_BUS_ADDRESS", f"unix:path={tmp_path / 'no-system-bus'}")
    monkeypatch.setattr(power, "on_battery", lambda: None)
    # harmonify's sandbox counts as there and checked: the tests of the box itself (test_box, tests/canary) use the real
    # one, which CI's Linux and macOS runners must have
    monkeypatch.setattr(box, "available", lambda ai="": box.Availability(True, "test"))
    monkeypatch.setattr(box, "links_blocked", lambda: False)  # this sign-in's own: test_box_windows checks the real one
    monkeypatch.setattr(selfcheck, "run", lambda scratch: "")
    monkeypatch.setattr(ClaudeCode, "check_commands", lambda self, m, kind, env: None)  # likewise: tests/canary's real
    monkeypatch.setattr(ClaudeCode, "check_box", lambda self, kind="migrate": None)  # Windows' route check:
    # test_box_windows runs it
    monkeypatch.setattr(box, "popen", _no_box)
    # the formatter needs the HarmonyOS tools and, on Windows, the box's drive letters: its own tests stand in for it
    monkeypatch.setattr(formatter, "_run", lambda app, *joins: {})
    # nor compile every installed Python package, once in each worker's first session (up to 30 s on Windows)
    monkeypatch.setattr(ai_backend, "_bytecode", lambda: None)
    # nor compile the Mac's two Swift helpers for each iOS migration a test makes (6 s each): as on a Mac without Xcode
    monkeypatch.setattr(sf_symbol, "tracer", lambda folder: None)
    monkeypatch.setattr(pdf_image, "renderer", lambda folder: None)
    # the tests' tool folder is in pytest's temp folder: it counts as outside one (the rule's own test puts it back)
    monkeypatch.setattr(files, "in_temp", lambda p: False)
    if os.name == "nt" or sys.platform == "darwin":  # a PowerShell script or osascript: failed as the bus is on Linux
        monkeypatch.setattr(notify, "send", lambda title, body: notify._log(OSError("no notifications in tests")))
    # no test reaches a real phone's shell (the poll looks at the screens): a test that needs one gives its own
    monkeypatch.setattr(phone_state, "_shell", lambda device, command: None)
    monkeypatch.setattr(phone_state, "_held", set())  # a lock held by one test never reaches the next
    # no test starts a real adb or hdc server (it would outlive the run and claim plugged-in phones), nor finds one
    # already running (its phones are real) or this computer's Android SDK: a test that needs any gives its own
    monkeypatch.setattr(servers, "start_servers", lambda log, *names: None)
    # nor downloads Huawei's DevEco CLI, finds this computer's copy of it or opens the real browser for its
    # sign-in: test_signing_deveco gives a stand-in
    monkeypatch.setattr(deveco_cli, "installed", lambda: None)
    monkeypatch.setattr(deveco_cli, "install", lambda: pytest.fail("a test downloaded DevEco CLI"))
    monkeypatch.setattr(webbrowser, "open", lambda *a, **k: False)
    monkeypatch.setattr(servers, "listening", lambda ports: [])
    monkeypatch.setattr(emulator, "listening", lambda ports: [])
    monkeypatch.setattr(agent_loop, "start_servers", lambda log, *names: None)  # bound at its import
    for var in ("ANDROID_HOME", "ANDROID_SDK_ROOT", "HARMONIFY_ANDROID_SDK_HOME"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr(config, "_android_homes", lambda: ())
    # nor this Mac's Xcode (doctor and setup look for it while no pick is saved: "both"); test_xcode gives its own
    monkeypatch.setattr(xcode, "_run", lambda *argv, developer="", timeout=10: "")
    monkeypatch.setattr(xcode, "APPLICATIONS", tmp_path / "no-applications")
    monkeypatch.setattr(xcode, "_cache", {})  # what one test's Xcode answered never reaches the next
    # a Simulator's lock (simulator.LOCK) never in this user's real temp folder, where a live run's are
    (tmp_path / "user-temp").mkdir()
    monkeypatch.setattr(simulator, "_locks", lambda: tmp_path / "user-temp")
    monkeypatch.setattr(disk, "low", lambda paths, need=disk.NEED: [])  # never this machine's free space
    monkeypatch.setattr(admin, "_windows", lambda argv: "refused")  # no test raises a real UAC prompt (it would wait)
    monkeypatch.setattr(masking, "_active", masking.Mask())  # a mask left active by a test's exception ends with it
    # the loop sets its own stop handlers (and leaves them ignored after a stop): never into the next test, whose
    # Ctrl+C (interrupt_main on Windows) would then do nothing
    handlers = {s: signal.getsignal(s) for s in agent_loop.SIGNALS}
    request.addfinalizer(lambda: [signal.signal(s, h) for s, h in handlers.items()])
    homes = (("XDG_RUNTIME_DIR", "run"), ("TMPDIR", "tmp"))
    if os.name == "nt":  # Windows reads the home, temp and app-data folders from these
        homes += (("TEMP", "tmp"), ("TMP", "tmp"), ("APPDATA", "appdata"))
        # Native Codex makes its package in the account's registered LocalAppData, but Windows derives a command's
        # TEMP from the LOCALAPPDATA variable, so a fake value names a missing temp folder (Codex 0.164 and 0.167).
        # Native Codex tests keep the real value; everything else of theirs stays isolated below.
        if not request.node.get_closest_marker("codex"):
            homes += (("LOCALAPPDATA", "localappdata"),)
    # never the real home, in this process or any child it starts (where the in-process replacements below don't
    # reach: a child's ~/HarmonifyProjects would be the owner's). Named, not made: a test that needs it makes it
    signing_jdk = signing_tools = None
    if "hap_tool" in request.fixturenames:  # hap-sign-tool's tests keep the JDK and tools it found, before the home moves
        with contextlib.suppress(config.ConfigError):
            signing_jdk, signing_tools = config.java_home(), config.harmonyos_tools_dir()
    for var in ("USERPROFILE", "HOME") if os.name == "nt" else ("HOME",):
        monkeypatch.setenv(var, str(tmp_path / "home"))
    for var, name in homes:
        (tmp_path / name).mkdir(exist_ok=True)
        monkeypatch.setenv(var, str(tmp_path / name))
    monkeypatch.setattr(tempfile, "tempdir", None)
    monkeypatch.setenv("HARMONIFY_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setattr(config, "default_migrations_dir", lambda: tmp_path / "p")  # short: tmp_path takes up to 30 for the test name
    # never this computer's %ProgramData%\Harmonify, long-path setting or its temp folder left by an earlier
    # test; not named Harmonify: tests name their own folders so (off Windows there is no root at all)
    if os.name == "nt":
        root = tmp_path.with_name(f"{tmp_path.name}-root")  # beside tmp_path: tests that list or count it see no root
        monkeypatch.setattr(config, "windows_root", lambda: root)
        # made as every command's start claims it (cli._temp_folder): a read refuses a missing root. A test of a
        # missing one removes it first
        config.private_dir(root)
    monkeypatch.setattr(host, "long_paths", lambda: True)
    if os.name == "nt" and not request.node.get_closest_marker("path_room"):  # Windows' tmp_path alone passes 89
        monkeypatch.setattr(config, "PATH_ROOM", 0)
    monkeypatch.setattr(system_env, "TEMP", "")
    # nor a folder this computer's variables name (a child inherits them)
    for var in ("HARMONIFY_SERIAL", "JAVA_HOME", "HARMONIFY_JAVA_HOME", "HARMONIFY_SDK_HOME", "XDG_CONFIG_HOME",
                "XDG_DATA_HOME", "XDG_CACHE_HOME", "GRADLE_USER_HOME", "ANDROID_USER_HOME", "ANDROID_AVD_HOME",
                "HVIGOR_USER_HOME", "JUPYTER_RUNTIME_DIR"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.delenv("NO_COLOR", raising=False)  # nor this terminal's colour setting: a test of colours off sets it
    if signing_jdk:
        monkeypatch.setenv("JAVA_HOME", str(signing_jdk))
    monkeypatch.setattr(java, "SYSTEM", ())  # the JDK finder sees no JDK of this computer outside the home folder
    monkeypatch.setattr(java, "STUDIO_SYSTEM", ())
    monkeypatch.setattr(java, "MAC_SYSTEM", ())  # nor macOS's /Library/Java and Android Studio's own
    monkeypatch.setattr(java, "MAC_STUDIO", ())
    monkeypatch.setattr(java, "_windows_system", list)  # nor Windows' registry and Program Files ones
    # nor the HarmonyOS tools on PATH, in DevEco Studio or in the home folder: a test that needs tools makes its own,
    # so it runs the same on a computer without them. Only the tests using hap-sign-tool (`hap_tool`) see the tools
    # and the JDK it runs on
    monkeypatch.setattr(huawei, "_elsewhere", lambda: [signing_tools] if signing_tools else [])
    monkeypatch.setattr(host, "downloads_dir", lambda: tmp_path / "downloads")  # nor the user's Downloads folder
    monkeypatch.setattr(host, "mac_language", lambda: "")  # nor macOS's language: the environment alone, as on Linux
    settings.hm_serial.cache_clear()
    simulator._display.clear()  # a fake Simulator says which display it takes
    messages.language.cache_clear()
    monkeypatch.setenv("LANGUAGE", "en")  # nor the computer's language: tests read English texts; zh ones set it
    # nor a real adb for the emulator's after-boot check and waits: the tests that boot one fake its listing;
    # test_emulator checks the real functions
    monkeypatch.setattr(emulator, "check", lambda device: "")
    monkeypatch.setattr(emulator, "_lengthen_waits", lambda device, log: False)
    # nor this computer's virtualisation from a real PowerShell (15 s where CIM is denied): test_emulator gives its own
    monkeypatch.setattr(emulator, "_cim", lambda: (None, "unknown"))
    monkeypatch.setattr(network, "_os_proxy", lambda: None)  # never this desktop's proxy settings, variables or region
    for name in network.ENV_NAMES + ("NO_PROXY", "no_proxy"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(network, "region_is_china", lambda: False)
    monkeypatch.setattr(network, "connect_ms", lambda url: None)  # never a real connection to an AI tool's host
    monkeypatch.setattr(network, "probe_all", lambda hosts: {})  # nor to the download servers, before every run
    # nor to a customer's own AI service: only to a stand-in on this computer
    listed = custom_model._listed
    monkeypatch.setattr(custom_model, "_listed", lambda s, key: listed(s, key) if s.host == "127.0.0.1" else (None, True))
    monkeypatch.setattr(custom_model, "_LIMITS", {})
    network.forget()
    network._direct.clear()
    # the required setup steps would route every in-process migrate into setup (marking them instead fails: a test
    # that switches the settings folder loses the markers, and markers don't satisfy the live checks)
    monkeypatch.setattr(setup, "STEPS", [s for s in setup.STEPS if not s.required])
    # the tests written for Claude keep it as their default AI; GPT's tests set `ai` themselves. Only a stand-in
    # `codex` a test puts on PATH under its own folder is ever found, never this computer's
    monkeypatch.setitem(config.SETTINGS, "ai", replace(config.SETTINGS["ai"], find=lambda: ("claude", "default")))
    monkeypatch.setattr(codex.Codex, "program", lambda self: _standin("codex", tmp_path))
    monkeypatch.setattr(codex, "MAC_MANAGED", tmp_path / "managed-preferences")  # never this Mac's MDM profiles
    monkeypatch.setattr(macprefs, "forced", lambda app, keys: {})  # nor what they force
    monkeypatch.setattr("harmonify.ai.claude_code.MAC_MANAGED", tmp_path / "managed-preferences")
    if sys.platform != "darwin":  # a test faking macOS has no Security framework here: no trust settings, as no `security`
        monkeypatch.setattr(trust, "_mac_trust_export", lambda domain: (trust.MAC_NO_SETTINGS, b""))
    # never the customer's own Codex folder, nor this computer's managed Codex settings
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codex-home"))
    monkeypatch.setattr(codex, "ETC", tmp_path / "etc-codex")
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    # nor this computer's Claude Code login variables (a local proxy may set ANTHROPIC_BASE_URL): the login
    # rule reads them, and refuses every round. A test of the login rule sets its own
    for var in (*claude_code.PROVIDER_VARS, "ANTHROPIC_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN",
                *(n for n in os.environ if n.startswith("CLAUDE_CODE_USE_"))):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr(ClaudeCode, "program", lambda self: _standin("claude", tmp_path))  # nor ever the real claude
    # each AI tool signed in with its subscription, as worked out at a command's start; a test of the login rule
    # runs the detection itself (Backend.login, or live(fresh=True))
    monkeypatch.setattr(ai_backend, "_LIVE", {n: ai_backend.Login(True, "subscription") for n in ai_backend.NAMES})


@pytest.fixture
def child_root(monkeypatch):
    """Windows: one root for this test and every child it starts (the children's usual one is shared by all tests),
    at the top of the drive as SYSTEM_DRIVE is. Off Windows children inherit the settings folder: nothing to do."""
    if os.name != "nt":
        yield None
        return
    top = tempfile.mkdtemp(prefix="hmtest-", dir=os.path.dirname(SYSTEM_DRIVE))
    os.mkdir(os.path.join(top, "ProgramData"))
    os.makedirs(os.path.join(top, "Users", "Public", "Documents"))
    root = Path(top, "ProgramData", "Harmonify")
    monkeypatch.setattr(config, "windows_root", lambda: root)
    monkeypatch.setenv("SystemDrive", top)
    config.private_dir(root)
    yield root
    shutil.rmtree(top, ignore_errors=True)


@contextlib.contextmanager
def denied(path: Path, mode: int, rights: str):
    """`path` made unreadable or unwritable for this account, then put back: `mode` on POSIX; on Windows, where a mode
    is only the read-only attribute, a deny entry for this account with icacls `rights` (e.g. "RD"; "W" as Explorer's
    Deny Write sets it: icacls' own W also denies SYNCHRONIZE, which fails every open)."""
    if os.name != "nt":
        before = stat.S_IMODE(path.stat().st_mode)
        path.chmod(mode)
        try:
            yield
        finally:
            path.chmod(before)
        return
    from harmonify.system import win32

    who, rights = f"*{win32.user_sid()}", "WD,AD,WEA,WA" if rights == "W" else rights
    subprocess.run(["icacls", str(path), "/deny", f"{who}:({rights})"], check=True, capture_output=True)
    try:
        yield
    finally:
        subprocess.run(["icacls", str(path), "/remove:d", who], check=True, capture_output=True)


def _standin(name: str, root: Path) -> Path | None:
    dirs = [d for d in os.environ.get("PATH", "").split(os.pathsep) if d.startswith(str(root))]
    found = shutil.which(name, path=os.pathsep.join(dirs)) if dirs else None
    return Path(found) if found else None


@pytest.fixture(scope="session")
def hap_tool():
    """Runs hap-sign-tool with plain arguments (throwaway keys only); skips without the JDK or the jar."""
    try:
        java, jar = paths.java(config.java_home()), signing.jar()
    except config.ConfigError as e:
        pytest.skip(str(e))
    if not (java.is_file() and jar.is_file()):
        pytest.skip("needs the JDK and hap-sign-tool")

    def run(*args):
        subprocess.run([java, "-jar", jar, *map(str, args)], check=True, capture_output=True)

    return run


@pytest.fixture(scope="session")
def signing_chain(tmp_path_factory, hap_tool):
    """A throwaway root CA -> sub CA -> app cert and a debug profile signed with a profile cert, all in one key
    store; sign-profile wants the profile cert as a chain and the app cert's PEM in bundle-info."""
    d = tmp_path_factory.mktemp("chain")
    pw, ks = "chain-pass-1", d / "keys.p12"
    store = ("-keystoreFile", ks, "-keystorePwd", pw)
    alg = ("-keyAlg", "ECC", "-keySize", "NIST-P-256")
    sig = ("-signAlg", "SHA256withECDSA")
    root, sub = "C=CN,O=t,CN=Root", "C=CN,O=t,CN=Sub"
    hap_tool("generate-ca", "-keyAlias", "root", "-keyPwd", pw, *alg, "-subject", root, *sig, *store,
             "-outFile", d / "root.cer")
    hap_tool("generate-ca", "-keyAlias", "sub", "-keyPwd", pw, *alg, "-issuer", root, "-issuerKeyAlias", "root",
             "-issuerKeyPwd", pw, "-subject", sub, *sig, *store, "-outFile", d / "sub.cer")
    chain = ("-issuer", sub, "-issuerKeyAlias", "sub", "-issuerKeyPwd", pw, *sig, *store, "-outForm", "certChain",
             "-rootCaCertFile", d / "root.cer", "-subCaCertFile", d / "sub.cer")
    for alias in ("app", "prof"):
        hap_tool("generate-keypair", "-keyAlias", alias, "-keyPwd", pw, *alg, *store)
    hap_tool("generate-app-cert", "-keyAlias", "app", "-keyPwd", pw, "-subject", "C=CN,O=t,CN=App", *chain,
             "-outFile", d / "app.cer")
    hap_tool("generate-profile-cert", "-keyAlias", "prof", "-keyPwd", pw, "-subject", "C=CN,O=t,CN=Prof", *chain,
             "-outFile", d / "prof.cer")

    def make_profile(name, cert, *, kind="debug", not_after=2000000000, udids=("x",), bundle="com.example.check"):
        """A profile signed by the chain's profile cert, made for `cert` (its first PEM block)."""
        end = "-----END CERTIFICATE-----"
        pem = cert.read_text()
        key = "development-certificate" if kind == "debug" else "distribution-certificate"
        profile = {
            "version-name": "2.0.0", "version-code": 2, "uuid": "fe686e1b-3770-4824-a938-961b140a7c98", "type": kind,
            "bundle-info": {"developer-id": "x", "bundle-name": bundle, "apl": "normal",
                            "app-feature": "hos_normal_app", key: pem[: pem.index(end) + len(end)] + "\n"},
            "debug-info": {"device-ids": list(udids), "device-id-type": "udid"},
            "validity": {"not-before": 1, "not-after": not_after}, "issuer": "x",
        }
        (d / f"{name}.json").write_text(json.dumps(profile))
        hap_tool("sign-profile", "-mode", "localSign", "-keyAlias", "prof", "-keyPwd", pw, "-profileCertFile",
                 d / "prof.cer", "-inFile", d / f"{name}.json", *sig, *store, "-outFile", d / f"{name}.p7b")
        return d / f"{name}.p7b"

    def make_app_cert(alias):
        hap_tool("generate-keypair", "-keyAlias", alias, "-keyPwd", pw, *alg, *store)
        hap_tool("generate-app-cert", "-keyAlias", alias, "-keyPwd", pw, "-subject", f"C=CN,O=t,CN={alias}", *chain,
                 "-outFile", d / f"{alias}.cer")
        return d / f"{alias}.cer"

    return SimpleNamespace(alias="app", pwd=pw, keystore=ks, cert=d / "app.cer",
                           profile=make_profile("profile", d / "app.cer"), bundle="com.example.check",
                           make_profile=make_profile, make_app_cert=make_app_cert)


UDID = "4F1A" + "0" * 56 + "00C2"  # 64 hex, as `bm get --udid` prints
OTHER_UDID = "9B7E" + "1" * 56 + "77D0"


@pytest.fixture(scope="session")
def profiles(signing_chain):
    """From signing_chain: a second key and certificate, profiles for each certificate, a release profile, one
    expiring in 10 days and one expired. The phone UDID is in each profile, OTHER_UDID in none."""
    c, now = signing_chain, int(time.time())
    cert2 = c.make_app_cert("app2")
    return SimpleNamespace(
        alias2="app2", cert2=cert2, udid=UDID, other_udid=OTHER_UDID,
        good=c.make_profile("good", c.cert, udids=(UDID,)),
        other_cert=c.make_profile("other-cert", cert2, udids=(UDID,)),
        release=c.make_profile("release", c.cert, kind="release", udids=(UDID,)),
        soon=c.make_profile("soon", c.cert, not_after=now + 10 * 86400, udids=(UDID,)),
        expired=c.make_profile("expired", c.cert, not_after=now - 86400, udids=(UDID,)),
    )
