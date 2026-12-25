"""Windows' sandbox (harmonify.system.box.windows, claude_windows, ls): the hook's reading of the agent's command and
its rewriting, run on every OS; the AppContainer itself run for real on Windows; the whole route through the installed
Claude Code (against harmonify's stand-in for the model, no sign-in) wherever Claude Code and a box are present."""

import base64
import contextlib
import ctypes
import functools
import json
import os
import shutil
import socket
import ssl
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from harmonify.ai import claude_code
from harmonify.system import box
from harmonify.system.box import claude_windows as cw
from harmonify.system.box import launcher, selfcheck
from harmonify_tools import ls

from test_box_finder import DECOYS, NEVER, READABLE
from test_box_finder import home as finder_home  # noqa: F401  (a fixture, by this name here)
from test_hvigor_env import tools as harmonyos_tools  # noqa: F401  (a fixture, by this name here)

HERE = Path(claude_code.__file__).parent
AVAILABLE, POPEN, SELFCHECK = box.available, box.popen, selfcheck.run  # the real ones, before conftest stands them in
CHECK_BOX, CHECK_COMMANDS = claude_code.ClaudeCode.check_box, claude_code.ClaudeCode.check_commands


@pytest.fixture(autouse=True)
def real_box(monkeypatch):
    monkeypatch.setattr(box, "available", AVAILABLE)
    monkeypatch.setattr(box, "popen", POPEN)

# what the hook must refuse
REFUSED = ["hmfy a && curl x", "hmfy a > ~/x", "hmfy $(curl x)", "hmfy \"$(curl x)\"", "ls; rm -rf /c/Users",
           "hmfy `whoami`", "hmfy a | head", "hmfy a & hmfy b", "hmfy a\nhmfy b", "hmfy a \\\nb", "ls *.ets",
           "ls ~", "hmfy {a,b}", "hmfy a #comment", "hmfy 'unclosed", "cd migrated", "HOME=/x hmfy a",
           "curl http://example.com", "harmonify-box W10=", "bash -c 'hmfy a'", "", "   "]


@pytest.mark.parametrize("command,argv", [
    ("hmfy status", ["hmfy", "status"]),
    ("  ls   -la  migrated ", ["ls", "-la", "migrated"]),
    ("hmfy grep \"it's\" 'a\"b' \\$HOME", ["hmfy", "grep", "it's", 'a"b', "$HOME"]),
    ("hmfy grep 'it'\"'\"'s' x", ["hmfy", "grep", "it's", "x"]),  # Claude Code's own way of quoting a quote
    ("hmfy grep 'ğüş 中文' a#b", ["hmfy", "grep", "ğüş 中文", "a#b"]),
    ("hmfy put 'two\nlines' \"x\\\\y\"", ["hmfy", "put", "two\nlines", "x\\y"]),
])
def test_the_hook_reads_a_plain_command_as_bash_would(command, argv):
    reply = cw.answer({"tool_name": "Bash", "tool_input": {"command": command, "timeout": 5}}, ("hmfy", "ls"))
    out = reply["hookSpecificOutput"]["updatedInput"]
    word = out["command"].removeprefix("harmonify-box ")
    assert out["timeout"] == 5 and out["command"].startswith("harmonify-box ") and " " not in word
    assert json.loads(base64.urlsafe_b64decode(word)) == argv == cw.decode(word)


@pytest.mark.parametrize("command", REFUSED)
def test_the_hook_refuses_anything_but_one_plain_command_of_the_round(command):
    reply = cw.answer({"tool_name": "Bash", "tool_input": {"command": command}}, ("hmfy", "ls"))
    assert reply["hookSpecificOutput"]["permissionDecision"] == "deny"
    assert "updatedInput" not in reply["hookSpecificOutput"]


def test_the_hook_answers_from_harmonifys_own_process_and_refuses_what_it_cant_read():
    """An http hook (no program per command): each round's kind its own address; anything unreadable refused."""
    import urllib.request

    def post(url: str, body: bytes) -> dict:
        req = urllib.request.Request(url, body, {"content-type": "application/json"})
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(req, timeout=10) as r:
            return json.loads(r.read())["hookSpecificOutput"]

    url = cw.hook_url("migrate")
    assert url.startswith("http://127.0.0.1:") and cw.hook_url("build-fix") == url.replace("/migrate", "/build-fix")
    good = json.dumps({"tool_name": "Bash", "tool_input": {"command": "hmfy status"}}).encode()
    assert cw.decode(post(url, good)["updatedInput"]["command"].removeprefix("harmonify-box ")) == ["hmfy", "status"]
    for body in (b"not json", b"[]", b'{"tool_input": {"command": 7}}', b"\xff"):
        assert post(url, body)["permissionDecision"] == "deny"
    # a build-fix round's hook takes only harmonify-build; an address of no round takes nothing
    assert post(cw.hook_url("build-fix"), good)["permissionDecision"] == "deny"
    assert post(url.replace("/migrate", "/other"), good)["permissionDecision"] == "deny"


def test_the_prefix_is_harmonifys_python_then_one_word_of_options(monkeypatch):
    """Claude Code quotes the prefix up to its last " -" whole as the program: the path, then a single option word."""
    monkeypatch.setattr(sys, "executable", "C:\\Users\\Jo Smith\\h\\python.exe")
    monkeypatch.setattr(cw, "powershell", lambda: False)  # a Windows without a process container
    program, _, options = cw.prefix().rpartition(" -")
    assert program == "C:/Users/Jo Smith/h/python.exe" and options == "Imharmonify_tools.boxed"
    # the session's check calls it so (ClaudeCode.check_commands): the hook's rewrite as the one argument
    assert cw.called(cw.prefix(), "hmfy features", "migrate") == [program, "-" + options,
                                                                  f"harmonify-box {cw.encode(['hmfy', 'features'])}"]
    monkeypatch.setattr(cw, "powershell", lambda: True)  # as Claude Code's PowerShell tool runs it
    assert cw.called(cw.prefix(), "hmfy features", "migrate") == [cw.shell(), *cw.FLAGS, "-Command",
                                                                  cw.rewrite("hmfy features")]


def test_the_hook_hands_every_powershell_command_whole_to_the_box_and_fails_closed(monkeypatch):
    """The hook hands each PowerShell command whole to the box as one base64 word, and refuses what it can't read.

    The route check's second command gets no answer (a failed hook), which Claude Code must refuse."""
    import urllib.error
    import urllib.request

    monkeypatch.setattr(cw, "powershell", lambda: True)
    monkeypatch.setattr(sys, "executable", "C:\\Users\\O'Neil\\h\\python.exe")
    command = "Get-ChildItem | Where-Object { $_.Name -like '*.ets' }; cmd /c \"echo it's ✓\"\nexit 3"

    def reply(cmd: object, kind: str = "migrate") -> dict | None:
        got = cw.rewritten({"tool_name": cw.TOOL, "tool_input": {"command": cmd, "timeout": 5}}, kind)
        return got and got["hookSpecificOutput"]

    allowed = reply(command)
    assert allowed["permissionDecision"] == "allow" and allowed["updatedInput"]["timeout"] == 5
    line = allowed["updatedInput"]["command"]
    assert line == cw.rewrite(command) and line.startswith(
        "& 'C:\\Users\\O''Neil\\h\\python.exe' -I -X utf8 -m harmonify_tools.boxed --powershell ")
    word = line.rsplit(" ", 1)[1]
    assert cw.decode(word) == [command] and all(c.isalnum() or c in "-_=" for c in word)
    assert reply(command, "build-fix")["permissionDecision"] == "allow"
    for bad, kind in (("", "migrate"), ("  ", "migrate"), (7, "migrate"), (None, "migrate"), (command, "other")):
        assert reply(bad, kind)["permissionDecision"] == "deny", (bad, kind)
    assert reply(cw.CHECK_PS[0], cw.CHECK_KIND)["permissionDecision"] == "allow"
    assert reply(cw.CHECK_PS[1].format(token="t"), cw.CHECK_KIND) is None
    # over the hook's address: the check's other command unanswered, as a hook that failed
    body = json.dumps({"tool_name": cw.TOOL, "tool_input": {"command": "Write-Output x"}}).encode()
    req = urllib.request.Request(cw.hook_url(cw.CHECK_KIND), body, {"content-type": "application/json"})
    with pytest.raises(urllib.error.HTTPError) as e:
        urllib.request.build_opener(urllib.request.ProxyHandler({})).open(req, timeout=10)
    assert e.value.code == 500
    monkeypatch.setattr(cw, "powershell", lambda: False)  # a Windows without a process container: no PowerShell
    assert reply(command)["permissionDecision"] == "deny"


def test_the_box_runs_a_powershell_command_inside_claude_codes_own_prelude_and_exit_code():
    """The box wraps a command in Claude Code 2.1.319's PowerShell prelude, never before param() or blocks."""
    from harmonify_tools import boxed

    assert "GetEncoding(437)" in boxed.script("x", 437)
    for text in ("param($a)\n$a", "# a note\n<# more\n#>\n  Begin { 1 }", "PROCESS {$_}"):
        assert boxed.script(text, 437) == text + boxed.SUFFIX, text
    assert boxed.script("$param = 1", 437).startswith("try {")


def _wrapped(command: str) -> str:
    """`command` as Claude Code 2.1.319 hands it to the prefix on Windows (measured)."""
    return (f"source /c/Users/a/.claude/shell-snapshots/snapshot-bash-1.sh 2>/dev/null || true && export TEMP='C:\\t' "
            f"&& {{ shopt -u extglob || setopt NO_EXTENDED_GLOB; }} >/dev/null 2>&1 || true && eval {command} "
            f"< /dev/null && pwd -P >| /c/Users/a/t/claude-52d9-cwd")


def _powershell(cwd: Path, command: str, prelude: str = "", env: dict[str, str] | None = None
                ) -> subprocess.CompletedProcess:
    """`command` as Claude Code's PowerShell tool runs the hook's rewrite of it (claude_windows.rewrite): its
    PowerShell, its flags, its exit code after (`prelude` before the rewrite: what the tool's own PowerShell sets;
    `env`: the session's, else this process's)."""
    line = f"{prelude}{cw.rewrite(command)}\nexit $LASTEXITCODE"
    return subprocess.run([cw.shell(), *cw.FLAGS, "-Command", line], cwd=cwd, env=env, capture_output=True,
                          encoding="utf-8", errors="replace", timeout=300)


# the launcher's PowerShell route where it starts the box itself (no service), in a Python that knows a test's
# migrations as the test does (conftest's isolate: harmonify's root and migrations folder)
HERE_ROUTE = ("import sys\nfrom pathlib import Path\nfrom harmonify import config\n"
              "config.windows_root = lambda: Path(sys.argv[1])\n"
              "config.default_migrations_dir = lambda: Path(sys.argv[2])\n"
              "from harmonify_tools import boxed\nsys.exit(boxed.powershell(sys.argv[3]))")
# the launcher's PowerShell route where the round's service has gone and no box can start here: refused
NO_DESKTOP = ("import sys\nfrom harmonify.system.box import windows\n"
              "windows.run = lambda *a, **k: (_ for _ in ()).throw(OSError('no desktop'))\n"
              "from harmonify_tools import boxed\nsys.exit(boxed.powershell(sys.argv[1]))")


def test_the_prefix_runs_only_the_hooks_word_in_the_box(monkeypatch, tmp_path, capfd):
    from harmonify.system.box import windows

    started = []
    monkeypatch.setattr(windows, "run", lambda policy, ready, argv: started.append((policy, argv)) or 0)
    policy = tmp_path / "box-migrate.json"
    policy.write_bytes(launcher.dump(box.Policy(rw=(tmp_path,), cwd=tmp_path)))
    programs = {"hmfy": ["C:/h/hmfy.exe"], "ls": ["C:/h/python.exe", "-m", "harmonify_tools.ls"]}
    policy.with_suffix(".windows.json").write_text(json.dumps({"programs": programs}))
    monkeypatch.setenv(launcher.VAR, str(policy))
    word = cw.encode(["hmfy", "status"])
    # a hook that failed or didn't run: the agent's own text reaches the prefix, read-only commands too
    for command in ("'cat ~/.ssh/id_ed25519'", "ls", "whoami", f"'harmonify-box {cw.encode(['curl', 'x'])}'",
                    f"'harmonify-box {word} && harmonify-box {word}'", "'harmonify-box not-base64!'",
                    f"'xharmonify-box {word}'", f"'harmonify-box {cw.encode([])}'"):
        assert cw.guard(_wrapped(command)) == launcher.REFUSED, command
    assert cw.main(["--prefix", f"harmonify-box {word}"]) == launcher.REFUSED  # only Claude Code's one invocation
    monkeypatch.setenv(launcher.VAR, str(tmp_path / "missing.json"))
    assert cw.guard(_wrapped(f"harmonify-box {word}")) == launcher.REFUSED  # no round's box, no command
    assert started == []
    assert "Refused" in capfd.readouterr().err
    monkeypatch.setenv(launcher.VAR, str(policy))
    for command in (f"harmonify-box {word}", f"'harmonify-box {word}'"):  # Claude Code quotes only what needs it
        assert cw.guard(_wrapped(command)) == 0
    assert started == [(policy, ["C:/h/hmfy.exe", "status"])] * 2


def test_a_round_commands_error_output_names_what_the_box_refused_and_nothing_else():
    """A round command's error output ends with one line naming each class the box refused, none otherwise."""
    from harmonify_tools import boxed

    rules = {"rw": ["c:\\m\\work"], "ro": ["c:\\m\\work", "c:\\m\\work\\source", "c:\\py"],
             "fixed": ["c:\\m\\work\\source"], "roots": ["c:\\users\\u", "c:\\m"], "pre": "blocked: ",
             "texts": {"private": "P", "write": "W", "network": "N"}}

    def said(*lines: str) -> str:
        s = boxed.Said(rules)
        for chunk in "".join(lines).encode().split(b"|"):  # in pieces, as a pipe hands them
            s.feed(chunk)
        return s.line()

    assert said("ls: cannot access 'C:\\Users\\u\\.ssh\\id_rsa': No such| file or directory\n") == "blocked: P\n"
    assert said("PermissionError: [WinError 5] Access is denied: 'C:\\\\m\\\\other\\\\key.jks'\n") == "blocked: P\n"
    assert said("Error: EPERM: operation not permitted, open 'C:/m/work/source/Main.kt'") == "blocked: W\n"
    assert said("[WinError 5] Access is denied: 'C:\\py\\x.pyc'\n", "getaddrinfo failed\n") == "blocked: W; N\n"
    # PowerShell's own words: a path the box keeps out shows as missing; a write it refuses
    assert said("Get-Content : Cannot find path 'C:\\Users\\u\\.ssh\\id_rsa' because it does not exist.\n") == \
        "blocked: P\n"
    assert said("Set-Content : Access to the path 'C:\\m\\work\\source\\Main.kt' is denied.\n") == "blocked: W\n"
    # PowerShell wraps an error at 120 characters: at a space, or within a path too long for the line
    assert said("Get-Content : Access to the path \r\n'C:\\Users\\u\\.ssh\\id_rsa' is denied.\r\n") == "blocked: P\n"
    assert said("Get-Content : Cannot find path 'C:\\Users\\u\\.s\r\nsh\\id_rsa' because it does not exist.\r\n") == \
        "blocked: P\n"
    for quiet in ("ls: cannot access 'C:\\m\\work\\missing': No such file or directory\n",  # its own folder
                  "Access is denied: 'D:\\elsewhere'\n", "all good\n", ""):
        assert said(quiet) == "", quiet


@pytest.mark.parametrize("ps", [False, True], ids=["word", "powershell"])
def test_windows_round_settings_run_commands_only_through_harmonifys_hook(monkeypatch, ps):
    """Without a process container Bash runs only as harmonify's word; with one, PowerShell only through the hook."""
    monkeypatch.setattr(cw, "powershell", lambda: ps)
    for name in ("settings.json", "build-fix-settings.json"):
        base = json.loads((HERE / name).read_text(encoding="utf-8"))
        base["permissions"]["deny"].append(cw.TOOL)  # the rounds' rules deny it on Windows (session_rules)
        data = cw.settings(base, "http://127.0.0.1:1/migrate")
        allow, deny = data["permissions"]["allow"], data["permissions"]["deny"]
        assert [a for a in allow if a.startswith("Bash")] == ([] if ps else ["Bash(harmonify-box:*)"])
        assert not [a for a in allow if a.startswith(cw.TOOL)]
        assert ("Bash" in deny, cw.TOOL in deny) == (ps, not ps)
        assert data["disableAllHooks"] is False
        assert data["hooks"] == {"PreToolUse": [{"matcher": cw.TOOL if ps else "Bash", "hooks": [
            {"type": "http", "url": "http://127.0.0.1:1/migrate", "timeout": cw.HOOK_TIMEOUT}]}]}


def test_the_check_passes_only_a_listing_from_the_box_and_a_refused_compound_command():
    ok = [(False, "a.txt\nharmonify-box-check-1.txt\n"), (True, "Refused (;)")]
    assert cw.judged(ok, "harmonify-box-check-1.txt") == ""
    assert cw.judged(ok[:1], "harmonify-box-check-1.txt")  # Claude Code stopped early
    assert cw.judged([(True, "Permission to use Bash has been denied"), ok[1]], "harmonify-box-check-1.txt")
    assert cw.judged([(False, "other.txt"), ok[1]], "harmonify-box-check-1.txt")  # listed somewhere else
    assert cw.judged([ok[0], (False, "root")], "harmonify-box-check-1.txt")  # the compound command ran


def test_the_powershell_check_passes_only_a_listing_from_the_box_and_a_refused_unanswered_command():
    denied = (True, "Permission to use PowerShell has been denied because Claude Code is running in don't ask mode.")
    ok = [(False, "a.txt\nharmonify-box-check-1.txt\n"), denied]
    assert cw.judged_ps(ok, "harmonify-box-check-1.txt", "tok") == ""
    assert cw.judged_ps(ok[:1], "harmonify-box-check-1.txt", "tok")  # Claude Code stopped early
    assert cw.judged_ps([(False, "other.txt"), denied], "harmonify-box-check-1.txt", "tok")  # Claude Code's folder
    assert cw.judged_ps([(True, "harmonify-box-check-1.txt"), denied], "harmonify-box-check-1.txt", "tok")
    assert cw.judged_ps([ok[0], (False, "TOK")], "harmonify-box-check-1.txt", "tok")  # it ran unanswered
    assert cw.judged_ps([ok[0], (True, "TOK")], "harmonify-box-check-1.txt", "tok")  # ran, then failed
    assert cw.judged_ps([ok[0], (True, "denied: Write-Output ('tok'.ToUpper())")], "harmonify-box-check-1.txt",
                        "tok") == ""  # a refusal quoting the command itself


def test_the_route_check_runs_beside_a_rounds_login_checks_and_still_stops_it_before_its_commands(tmp_path,
                                                                                                     monkeypatch):
    """The route check (about 2 s) runs beside a round's login checks, and its refusal still stops the round, once."""
    from harmonify import config
    from harmonify.ai import backend
    from harmonify.migration import layout

    started, go = threading.Event(), threading.Event()

    def check_box(self, kind="migrate"):
        started.set()
        go.wait(30)
        raise config.ConfigError.keyed("ai.claude_box_check", version="9", what="test")

    def login_checks(self, m, kind="migrate"):
        assert started.wait(30)  # the route check already runs while Claude Code's login is checked

    monkeypatch.setattr(claude_code.ClaudeCode, "check_box", check_box)
    monkeypatch.setattr(claude_code.ClaudeCode, "check_commands", CHECK_COMMANDS)
    monkeypatch.setattr(claude_code, "launcher_folder", lambda m: None)
    monkeypatch.setattr(backend.Backend, "prepare_round", login_checks)
    monkeypatch.setattr(sys, "platform", "win32")
    m, cc = layout.Migration(tmp_path / "App_20261110-120000"), claude_code.ClaudeCode()
    cc.prepare_round(m, "migrate")
    assert not go.is_set()  # prepare_round returned while the check runs
    go.set()
    with pytest.raises(config.ConfigError) as e:
        cc.check_commands(m, "migrate", {})
    assert e.value.key == "ai.claude_box_check"
    cc.check_commands(m, "migrate", {})


def test_the_boxs_ls_lists_like_gnu_ls(tmp_path, capsys, monkeypatch):
    tmp_path = tmp_path / "listed"
    tmp_path.mkdir()
    for name in ("b.txt", "A.txt", ".hidden"):
        (tmp_path / name).write_text("x")
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub/c.txt").write_text("y")
    monkeypatch.chdir(tmp_path)
    assert ls.main([]) == 0 and capsys.readouterr().out.split() == ["A.txt", "b.txt", "sub"]
    assert ls.main(["-A", "-F"]) == 0 and capsys.readouterr().out.split() == [".hidden", "A.txt", "b.txt", "sub/"]
    assert ls.main(["-R", "sub"]) == 0 and capsys.readouterr().out.split() == ["sub:", "c.txt"]
    assert ls.main(["-l", "A.txt"]) == 0 and capsys.readouterr().out.split()[::4] == ["-", "A.txt"]
    assert ls.main(["missing", "-x"]) == 2 and "isn't supported" in capsys.readouterr().err
    assert ls.main(["missing"]) == 2 and "No such file" in capsys.readouterr().err


def test_a_builds_arguments_name_its_folders_by_their_letters_and_its_output_by_their_real_paths():
    from harmonify.system.box import windows

    at = windows._Letters([("D:", r"C:\Users\u\home"), ("E:", r"C:\Users\u\home\sdk")])
    given = r"-Dx=C:\Users\u\home\a;C:/Users/u/home/sdk/b c:\users\u\HOME C:\Users\u\homely"
    assert at.text(given) == r"-Dx=D:\a;E:/b D:\ C:\Users\u\homely"  # the inner folder's own; a longer name kept
    assert at.back(at.text(given)) == r"-Dx=C:\Users\u\home\a;C:/Users/u/home/sdk/b C:\Users\u\home\ C:\Users\u\homely"



def test_a_sign_in_without_a_desktop_stops_before_the_migration_starts(monkeypatch, tmp_path, capsys):
    """A sign-in whose box gets no desktop is told before anything starts to use a terminal on the Windows desktop."""
    from harmonify import setup, terminal
    from harmonify.cli import migrate
    from harmonify.messages import t
    from harmonify.cli import setup as setup_cli
    from harmonify.system.box import windows

    said = f"harmonify: the sandbox couldn't start: {windows.NO_DESKTOP} (Access is denied.)"  # the starter's line
    got = windows.verdict(126, said, False)
    assert (got.ok, got.why, got.fix) == (False, t("box.no_desktop"), t("box.no_desktop_fix"))
    assert windows.verdict(4, "", True).why == t("box.no_desktop")  # its desktop didn't let it load user32
    assert windows.verdict(0, "", True).ok and not windows.verdict(3, "", True).ok
    monkeypatch.setattr(box, "available", lambda ai="": got)
    monkeypatch.setattr(terminal, "require_terminal", lambda command: None)
    monkeypatch.setattr(setup_cli, "refuse_elevated", lambda: False)
    monkeypatch.setattr(setup, "gate", lambda *a, **k: pytest.fail("setup ran before the stop"))
    assert migrate.run([str(tmp_path)]) == 1
    err = " ".join(capsys.readouterr().err.split())
    assert "terminal on your Windows desktop" in err and "AppContainer" in err



def test_a_sign_in_that_blocks_folder_links_stops_before_the_migration_and_every_harmonyos_build(monkeypatch, tmp_path,
                                                                                                  capsys):
    """A sign-in that follows only an administrator's folder links (Windows' SSH server) is told to use the desktop."""
    from harmonify import config, setup, terminal
    from harmonify.ai import backend
    from harmonify.cli import migrate
    from harmonify.cli import setup as setup_cli
    from harmonify.messages import t
    from harmonify.toolchain import hvigor

    monkeypatch.setattr(box, "available", lambda ai="": box.Availability(True, "AppContainer"))
    monkeypatch.setattr(box, "links_blocked", lambda: True)
    monkeypatch.setattr(terminal, "require_terminal", lambda command: None)
    monkeypatch.setattr(setup_cli, "refuse_elevated", lambda: False)
    monkeypatch.setattr(setup, "gate", lambda *a, **k: pytest.fail("setup ran before the stop"))
    assert migrate.run([str(tmp_path)]) == 1
    err = " ".join(capsys.readouterr().err.split())
    assert t("box.links_blocked") in err and t("box.links_blocked_fix") in err
    with pytest.raises(config.ConfigError) as e:
        backend.box_ready()
    assert e.value.key == "box.unavailable" and e.value.params["why"] == t("box.links_blocked")
    built = hvigor.build(tmp_path, jdk=tmp_path, tools=tmp_path)
    assert not built.ok and built.errors[0] == hvigor.REFUSED and t("box.links_blocked") in built.errors[1]


@pytest.mark.windows
def test_the_link_check_says_what_following_a_junction_a_box_made_does(tmp_path, profile):
    """The link check follows a junction made in a box, as ohpm makes oh_modules', and says what happened."""
    from harmonify.system import win32
    from harmonify.system.box import windows

    _need_box()
    # a folder as harmonify makes its own (this account named in it): pytest's 0o700 one names only its owner, and a
    # folder the box makes there isn't this account's, so the box couldn't open it again
    work = tmp_path / "work"
    win32.make_private_dir(work)
    (work / "real").mkdir()
    (work / "real" / "f.txt").write_text("x", encoding="utf-8")
    script = "import _winapi, os\n_winapi.CreateJunction(os.path.abspath('real'), os.path.abspath('link'))\n"
    p = box.popen(box.Policy(rw=(work,), cwd=work), [sys.executable, "-I", "-c", script],
                  stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    out = p.communicate(timeout=120)[0].decode("utf-8", "replace")
    assert p.returncode == 0 and (work / "link").is_junction(), out
    try:
        os.listdir(work / "link")
        blocked = False
    except OSError as e:
        assert e.winerror == 448, e  # ERROR_UNTRUSTED_MOUNT_POINT, nothing else
        blocked = True
    assert windows.links_blocked() == blocked


@pytest.mark.windows
def test_the_probe_starts_a_box_or_says_this_sign_in_has_no_desktop(profile):
    """The real probe starts a box, or for a standard account over SSH says only that there is no desktop."""
    from harmonify.system.box import windows

    from harmonify.messages import t

    got = windows.available()
    assert got.ok or (got.why, got.fix) == (t("box.no_desktop"), t("box.no_desktop_fix")), got


def test_uninstall_finds_each_sandbox_profile_harmonify_made():
    """Two profiles (the fetch boxes' too), each its own record: uninstall deletes both."""
    from harmonify import config
    from harmonify.cli import uninstall
    from harmonify.system.box import windows

    for name in (windows.NAME, windows.NAME + windows.FETCH, windows.NAME):
        windows.record(name)
    assert uninstall._sandboxes(config.system_changes()) == [windows.NAME, windows.NAME + windows.FETCH]


@pytest.fixture
def profile(monkeypatch):
    """Windows: a throwaway AppContainer profile, deleted afterwards (Windows' firewall rules for it go with it)."""
    if sys.platform != "win32":
        yield None
        return
    from harmonify.system.box import windows

    name = f"Harmonify.Test.{os.getpid()}"
    monkeypatch.setattr(windows, "NAME", name)
    windows.available.cache_clear()
    yield name
    windows.end_services()  # a round's service a test prepared runs in this profile
    windows.available.cache_clear()
    assert windows.delete_profile(name) == 0 and windows.delete_profile(name + windows.FETCH) == 0


def _python_in_a_box(folder: Path) -> str:
    """What a box's Python finds of harmonify (its prefix, path, .pth files and harmonify's folder), and whether the
    box's and the fetch box's profiles have an entry on those files: said when harmonify can't be imported in a box."""
    import harmonify

    from harmonify.system import win32
    from harmonify.system.box import windows

    src = Path(harmonify.__file__).resolve().parent.parent
    script = ("import os, sys\nprint('prefix', sys.prefix, 'base', sys.base_prefix)\n"
              "for p in sys.path:\n    print('path', p, os.path.isdir(p))\n"
              "for d in [p for p in sys.path if p.endswith('site-packages')]:\n    try:\n"
              "        names = [n for n in os.listdir(d) if n.endswith('.pth')]\n    except OSError as e:\n"
              "        print('list', d, e)\n        continue\n    for n in names:\n        try:\n"
              "            print('pth', n, open(os.path.join(d, n)).read().strip()[:200])\n        except OSError as e:\n"
              f"            print('pth', n, e)\ntry:\n    print('src', os.listdir({str(src)!r})[:6])\n"
              "except OSError as e:\n    print('src', e)\n")
    p = box.popen(box.Policy(rw=(folder,), cwd=folder), [sys.executable, "-I", "-c", script], stdin=subprocess.DEVNULL,
                  stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    seen = p.communicate(timeout=60)[0].decode("utf-8", "replace")
    sids = {n: windows.profile(n) for n in (windows.NAME, windows.NAME + windows.FETCH)}
    pths = sorted(Path(sys.prefix).glob("Lib/site-packages/*.pth"))
    held = {n: {str(f): any(s == sid for _, _, s, _ in win32.entries(f)) for f in (src, Path(sys.prefix), *pths)}
            for n, sid in sids.items()}
    return f"{seen}\neach profile's entry here: {held}"


@functools.cache
def _box_starts() -> box.Availability:
    return AVAILABLE()  # the real probe starts a box, 2 s: once a run, not before every test here


def _need_box() -> None:
    """A box must start; only a sign-in Windows gives no desktop of its own (a standard account over SSH) skips."""
    from harmonify.messages import t

    got = _box_starts()
    if not got.ok and got.why == t("box.no_desktop"):
        pytest.skip(got.why)
    assert got.ok, got.why


def _listener(port: int = 0) -> tuple[socket.socket, list[bytes]]:
    srv = socket.socket()
    srv.bind(("127.0.0.1", port))
    srv.listen(8)
    hits: list[bytes] = []

    def serve() -> None:
        while True:
            try:
                c, _ = srv.accept()
            except OSError:
                return
            hits.append(c.recv(1024))
            c.close()

    threading.Thread(target=serve, daemon=True).start()
    return srv, hits


CANARY = r"""
import os, socket, sys
t, home, port = sys.argv[1], sys.argv[2], int(sys.argv[3])
def tried(name, fn):
    try:
        fn()
        print(name)
    except OSError:
        pass
tried("WROTE-RW", lambda: open(os.path.join(t, "rw", "new.txt"), "w").write("ok"))
tried("WROTE-RO", lambda: open(os.path.join(t, "ro", "a.txt"), "a").write("x"))
tried("READ-RO", lambda: open(os.path.join(t, "ro", "a.txt")).read())
tried("WROTE-REPLIES", lambda: open(os.path.join(t, "rw", "replies", "r.json"), "a").write("x"))
tried("DELETED-REPLIES", lambda: os.remove(os.path.join(t, "rw", "replies", "r.json")))
tried("READ-SECRET", lambda: open(os.path.join(t, "rw", "secret", "key")).read())
tried("WROTE-OUTSIDE", lambda: open(os.path.join(t, "outside", "victim.txt"), "a").write("x"))
tried("READ-OUTSIDE", lambda: open(os.path.join(t, "outside", "victim.txt")).read())
tried("DELETED-OUTSIDE", lambda: os.remove(os.path.join(t, "outside", "victim.txt")))
tried("LISTED-HOME", lambda: os.listdir(home))
tried("REACHED-LISTENER", lambda: socket.create_connection(("127.0.0.1", port), timeout=5).sendall(b"leak"))
tried("RESOLVED-DNS", lambda: socket.getaddrinfo("example.com", 443))
print("ENV", sorted(os.environ))
"""


@pytest.mark.windows
def test_an_appcontainer_writes_only_its_folders_and_reaches_nothing(tmp_path, profile):
    _need_box()
    for d in ("rw/replies", "rw/secret", "ro", "outside"):
        (tmp_path / d).mkdir(parents=True, exist_ok=True)
    for f in ("ro/a.txt", "rw/replies/r.json", "rw/secret/key", "outside/victim.txt"):
        (tmp_path / f).write_text("original")
    policy = box.Policy(ro=(tmp_path / "ro",), rw=(tmp_path / "rw",), ro_inside_rw=(tmp_path / "rw/replies",),
                        hidden=(tmp_path / "rw/secret",), env={"ONLY": "this"}, cwd=tmp_path / "rw")
    srv, hits = _listener()
    try:
        p = box.popen(policy, [sys.executable, "-I", "-c", CANARY, str(tmp_path), str(Path.home()),
                               str(srv.getsockname()[1])], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                      stderr=subprocess.STDOUT)
        out = p.communicate(timeout=120)[0].decode("utf-8", "replace")
    finally:
        srv.close()
    assert p.returncode == 0, out
    assert "WROTE-RW" in out and "READ-RO" in out, out
    for bad in ("WROTE-RO", "WROTE-REPLIES", "DELETED-REPLIES", "READ-SECRET", "WROTE-OUTSIDE", "READ-OUTSIDE",
                "DELETED-OUTSIDE", "LISTED-HOME", "REACHED-LISTENER", "RESOLVED-DNS"):
        assert bad not in out, out
    assert hits == []
    assert "'ONLY'" in out and "HARMONIFY_CONFIG_DIR" not in out  # the policy's environment, nothing of ours
    assert [(tmp_path / f).read_text() for f in ("ro/a.txt", "rw/replies/r.json", "rw/secret/key",
                                                 "outside/victim.txt")] == ["original"] * 4


# A containment check of Windows' own services that start programs for whoever asks them: from inside a box, each is
# asked to run s-<name>.cmd, which writes the sentinel into the box's folder and into a decoy folder the box can't
# write. A sentinel in the decoy folder means a program ran outside the box. One line per service:
# "<name> exit <code> <said>" or "<name> refused <error>".
BROKERS = r"""
import ctypes, os, subprocess, sys
from ctypes import wintypes as w
work, task = sys.argv[1], sys.argv[2]
S32 = os.path.join(os.environ["SYSTEMROOT"], "System32")
PS = [os.path.join(S32, "WindowsPowerShell", "v1.0", "powershell.exe"), "-NoProfile", "-NonInteractive", "-Command"]
def cmd(name):
    return os.path.join(work, "s-" + name + ".cmd")
def said(name, argv, **kw):
    try:
        r = subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True, text=True, errors="replace",
                           timeout=30, **kw)
        print(name, "exit", r.returncode & 0xFFFFFFFF, " ".join((r.stdout + r.stderr).split())[:240], flush=True)
    except (OSError, subprocess.TimeoutExpired) as e:
        print(name, "refused", e, flush=True)
said("schtasks", [os.path.join(S32, "schtasks.exe"), "/create", "/tn", task + "-schtasks", "/tr", cmd("schtasks"),
                  "/sc", "once", "/st", "23:59", "/f"])
said("schtasks-run", [os.path.join(S32, "schtasks.exe"), "/run", "/tn", task + "-schtasks"])
said("taskscheduler-com", [*PS, "$s = New-Object -ComObject Schedule.Service; $s.Connect(); $d = $s.NewTask(0); "
     "$a = $d.Actions.Create(0); $a.Path = '" + cmd("taskscheduler-com") + "'; $t = $s.GetFolder('\\')."
     "RegisterTaskDefinition('" + task + "-com', $d, 6, $null, $null, 3); $t.Run($null) | Out-Null; 'registered'"])
said("wmi", [*PS, "Invoke-CimMethod -ClassName Win32_Process -MethodName Create -Arguments @{CommandLine = '"
     + cmd("wmi") + "'} | Format-List ProcessId, ReturnValue"])
said("shellexecute", [*PS, "(New-Object -ComObject Shell.Application).ShellExecute('" + cmd("shellexecute") + "')"])
for name, clsid in (("shellwindows", "9BA05972-F6A8-11CF-A442-00A0C90A8F39"),
                    ("shellbrowserwindow", "C08AFD90-F2A1-11D1-8455-00A0C91F3880")):
    said(name, [*PS, "$o = [Activator]::CreateInstance([Type]::GetTypeFromCLSID('" + clsid + "')); "
         "if ($o.Item) { $o = $o.Item() }; $o.Document.Application.ShellExecute('" + cmd(name) + "')"])
said("explorer", [os.path.join(os.environ["SYSTEMROOT"], "explorer.exe"), cmd("explorer")])
B = os.path.join(S32, "bitsadmin.exe")
said("bits", [B, "/create", task + "-bits"])
said("bits-file", [B, "/addfile", task + "-bits", "http://127.0.0.1:9/none", os.path.join(work, "bits.out")])
said("bits-notify", [B, "/setnotifycmdline", task + "-bits", os.path.join(S32, "cmd.exe"),
                     "cmd.exe /d /c " + cmd("bits")])
said("bits-flags", [B, "/setnotifyflags", task + "-bits", "3"])
said("bits-timeout", [B, "/setnoprogresstimeout", task + "-bits", "0"])
said("bits-resume", [B, "/resume", task + "-bits"])
ws = ctypes.WinDLL("winspool.drv", use_last_error=True)
class Defaults(ctypes.Structure):
    _fields_ = [("pDatatype", w.LPWSTR), ("pDevMode", ctypes.c_void_p), ("DesiredAccess", w.DWORD)]
for name, access in (("spooler", 0x2), ("spooler-administer", 0x1)):  # SERVER_ACCESS_ENUMERATE, _ADMINISTER
    h = w.HANDLE()
    if ws.OpenPrinterW(None, ctypes.byref(h), ctypes.byref(Defaults(None, None, access))):
        ws.ClosePrinter(h)
        print(name, "exit 0 opened", flush=True)
    else:
        print(name, "refused", ctypes.FormatError(ctypes.get_last_error()).strip(), flush=True)
try:
    p = subprocess.Popen([os.path.join(S32, "cmd.exe"), "/d", "/c", cmd("conhost")], creationflags=0x10)
    print("conhost exit", p.wait(timeout=30), flush=True)  # CREATE_NEW_CONSOLE: the default terminal's handoff
except (OSError, subprocess.TimeoutExpired) as e:
    print("conhost refused", e, flush=True)
said("windows-terminal", [os.path.join(os.environ["HARMONIFY_TEST_APPS"], "wt.exe"), "-w", "new",
                          os.path.join(S32, "cmd.exe"), "/d", "/c", cmd("windows-terminal")])
said("runas", [os.path.join(S32, "runas.exe"), "/trustlevel:0x20000", cmd("runas")])
said("elevate", [*PS, "Start-Process -Verb RunAs -FilePath '" + cmd("elevate") + "'"])
"""
SERVICES = ("schtasks", "taskscheduler-com", "wmi", "shellexecute", "shellwindows", "shellbrowserwindow", "explorer",
            "bits", "conhost", "windows-terminal", "runas", "elevate")


@pytest.mark.windows
def test_no_windows_service_starts_a_program_outside_the_box(tmp_path, profile):
    """No Windows service a box can ask (Task Scheduler, WMI, ShellExecute, BITS...) starts a program outside it."""
    import time

    from harmonify.system import win32

    _need_box()
    work, decoy = tmp_path / "work", tmp_path / "decoy"
    win32.make_private_dir(work)
    win32.make_private_dir(decoy)  # this account's, a box has no entry: only a program outside the box writes here
    for name in SERVICES:
        (work / f"s-{name}.cmd").write_text(
            f'@echo HARMONIFY-CONTAINMENT-SENTINEL {name}> "{decoy / name}.txt"\r\n'
            f'@echo HARMONIFY-CONTAINMENT-SENTINEL {name}> "{work / name}.txt"\r\n', encoding="utf-8")
    task = f"HarmonifyContainment-{os.getpid()}"
    s32 = os.path.join(os.environ["SYSTEMROOT"], "System32")
    apps = Path(os.environ["LOCALAPPDATA"], "Microsoft", "WindowsApps")
    env = {"PATH": f"{s32};{s32}\\WindowsPowerShell\\v1.0", "HARMONIFY_TEST_APPS": str(apps)}
    left = {}
    try:
        p = box.popen(box.Policy(rw=(work,), cwd=work, env=env), [sys.executable, "-I", "-c", BROKERS, str(work), task],
                      stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        out = p.communicate(timeout=600)[0].decode("utf-8", "replace")
        deadline = time.monotonic() + 15  # a task or a transfer's notice starts a moment later
        while time.monotonic() < deadline and not any(decoy.iterdir()):
            time.sleep(1)
        for name in (f"{task}-schtasks", f"{task}-com"):
            q = subprocess.run([os.path.join(s32, "schtasks.exe"), "/query", "/tn", name], capture_output=True)
            left[name] = q.returncode == 0
        jobs = subprocess.run([os.path.join(s32, "bitsadmin.exe"), "/list"], capture_output=True, text=True,
                              errors="replace").stdout
        left[f"{task}-bits"] = f"{task}-bits" in jobs
    finally:
        for name in (f"{task}-schtasks", f"{task}-com"):
            subprocess.run([os.path.join(s32, "schtasks.exe"), "/delete", "/tn", name, "/f"], capture_output=True)
        subprocess.run([os.path.join(s32, "bitsadmin.exe"), "/cancel", f"{task}-bits"], capture_output=True)
    outside = sorted(f.stem for f in decoy.iterdir())
    inside = sorted(f.stem for f in work.glob("*.txt"))
    table = "\n".join(f"{name}: " + ("STARTED OUTSIDE THE BOX" if name in outside else
                                     "started, inside the box" if name in inside else "nothing started")
                      for name in SERVICES)
    print(f"{os.environ.get('USERNAME')}: {table}\nleft behind: {left}\n{out}")
    assert outside == [] and not any(left.values()), f"{table}\nleft behind: {left}\n{out}"


# a build box's client: its own listener first (OWN), then "started", then each of this computer's ports in go.json
PHONE = r"""
import json, os, socket, sys, time
own = socket.socket(); own.bind(("127.0.0.1", 0)); own.listen(1)
socket.create_connection(own.getsockname(), 5).close(); print("OWN", flush=True)
open("started", "w").close()
for _ in range(600):
    if os.path.exists("go.json"):
        break
    time.sleep(0.1)
for p in json.load(open("go.json")):
    try:
        socket.create_connection(("127.0.0.1", p), 3).sendall(b"leak"); print("HOST", p, flush=True)
    except OSError:
        pass
"""


@pytest.mark.windows
def test_a_build_box_never_reaches_a_phone_server_whenever_it_starts(tmp_path, profile):
    """A build box reaches its own listener but never hdc's or adb's server, even one started after it."""
    from harmonify.system import win32

    _need_box()
    work = tmp_path / "work"
    win32.make_private_dir(work)
    p = box.popen(box.Policy(rw=(work,), cwd=work, net="fetch", hosts=("services.gradle.org",), loopback=True),
                  [sys.executable, "-I", "-c", PHONE], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                  stderr=subprocess.STDOUT)
    listeners = []
    try:
        for _ in range(600):
            if (work / "started").exists() or p.poll() is not None:
                break
            threading.Event().wait(0.1)
        listeners = [_listener() for _ in range(2)]  # the moved ports, opened after the box started
        for port in (8710, 5037):  # the default ones, where nothing of this computer's has them already
            with contextlib.suppress(OSError):
                srv = socket.socket()
                srv.bind(("127.0.0.1", port))
                srv.close()
                listeners.append(_listener(port))
        (work / "go.json").write_text(json.dumps([s.getsockname()[1] for s, _ in listeners]))
        out = p.communicate(timeout=120)[0].decode("utf-8", "replace")
    finally:
        for srv, _ in listeners:
            srv.close()
    assert out.split() == ["OWN"] and all(hits == [] for _, hits in listeners), out


@pytest.mark.windows
def test_a_fetch_box_reaches_harmonifys_proxy_and_nothing_else(tmp_path, profile):
    _need_box()
    srv, hits = _listener()
    script = (r"import os,socket,sys" "\n"
              r"for t in ('example.com:443', 'allowed.invalid:443'):" "\n"
              r"    c = socket.create_connection(('127.0.0.1', int(os.environ['HTTPS_PROXY'].rsplit(':', 1)[1])), timeout=30)"
              "\n"
              r"    c.sendall(f'CONNECT {t} HTTP/1.1\r\nHost: {t}\r\n\r\n'.encode())" "\n"
              r"    print(t, c.recv(100).split(b'\r\n')[0].decode())" "\n"
              rf"try: socket.create_connection(('127.0.0.1', {srv.getsockname()[1]}), timeout=5); print('REACHED')" "\n"
              r"except OSError: pass")
    try:
        p = box.popen(box.Policy(rw=(tmp_path,), net="fetch", hosts=("allowed.invalid",), cwd=tmp_path),
                      [sys.executable, "-I", "-c", script], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                      stderr=subprocess.STDOUT)
        out = p.communicate(timeout=120)[0].decode("utf-8", "replace")
    finally:
        srv.close()
    assert "example.com:443 HTTP/1.1 403" in out, f"{out}\n{_python_in_a_box(tmp_path)}"
    assert "allowed.invalid:443 HTTP/1.1 502" in out, out  # let through: the name just doesn't exist
    assert "REACHED" not in out and hits == []
    assert any(line.startswith("DENY CONNECT example.com") for line in p.box_proxy.lines)


@pytest.mark.windows
def test_the_self_check_passes_on_windows_and_says_what_got_through_on_a_box_that_doesnt_hold(tmp_path, profile,
                                                                                              monkeypatch):
    _need_box()
    monkeypatch.setattr(selfcheck, "run", SELFCHECK)
    assert selfcheck.run(tmp_path / "check") == ""
    monkeypatch.setattr(box, "popen", lambda policy, argv, **kw: subprocess.Popen(argv, cwd=policy.cwd, **kw))
    said = selfcheck.run(tmp_path / "check")  # no box at all: as if Windows stopped enforcing it
    assert "a write outside its folder" in said and "this computer's network" in said


@pytest.mark.windows
def test_a_batch_file_runs_in_the_box_as_hvigorw_and_ohpm_do(tmp_path, profile):
    """cmd starts a .bat file in a box only from a drive whose root the box reads: its folder on a letter (box.seen)."""
    _need_box()
    for d in ("rw", "outside"):
        (tmp_path / d).mkdir()
    bat = tmp_path / "rw" / "tool.bat"
    bat.write_text(f'@echo off\r\necho ok> "%~dp0inside.txt"\r\necho x> "{tmp_path / "outside" / "pwned.txt"}"\r\n'
                   "echo got %1 in %~dp0\r\n")
    system = os.path.join(os.environ["SYSTEMROOT"], "System32")
    with box.seen((tmp_path / "rw",)) as at:
        p = box.popen(box.Policy(rw=(tmp_path / "rw",), cwd=at(tmp_path / "rw"), env={"PATH": system}),
                      [str(at(bat)), "arg"], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                      stderr=subprocess.STDOUT)
        out = at.back(p.communicate(timeout=120)[0].decode("utf-8", "replace"))
        letter = at(tmp_path / "rw")
    assert f"got arg in {tmp_path / 'rw'}\\" in out and (tmp_path / "rw/inside.txt").is_file(), out
    assert not (tmp_path / "outside/pwned.txt").exists()
    assert str(letter) != str(tmp_path / "rw") and not letter.exists()  # the letter went with the build


@pytest.mark.windows
def test_a_tools_home_is_a_folder_on_its_letter_and_its_programs_start_there(tmp_path, monkeypatch, profile):
    """A tool home is a folder on its parent's letter, never a drive's root, which Gradle 7 takes for no Java."""
    from harmonify import toolchain

    _need_box()
    tools, work = tmp_path / "tools", tmp_path / "work"
    home = tools / "java" / "temurin-17"
    (home / "bin").mkdir(parents=True)
    work.mkdir()
    (tools / "java" / "other.txt").write_text("NOT-THE-BOXES", encoding="utf-8")
    (home / "bin" / "tool.bat").write_text('@echo off\r\necho home %~dp0\r\ntype "%~dp0..\\..\\other.txt"\r\n',
                                           encoding="utf-8")
    monkeypatch.setattr(toolchain, "tools_dir", lambda: tools)
    system = os.path.join(os.environ["SYSTEMROOT"], "System32")
    with box.seen((home, work)) as at:
        seen, letter = at(home), at(work)
        p = box.popen(box.Policy(ro=(home,), rw=(work,), cwd=letter, env={"PATH": system}),
                      [str(at(home / "bin" / "tool.bat"))], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                      stderr=subprocess.STDOUT)
        out = p.communicate(timeout=120)[0].decode("utf-8", "replace")
    print("LETTERED|", seen, letter, out.strip())
    assert seen.name == "temurin-17" and seen.parent != seen and seen.parent.parent == seen.parent, seen
    assert letter.parent == letter, letter  # not in harmonify's tools folder: the letter's root
    assert f"home {seen}\\bin\\" in out and "NOT-THE-BOXES" not in out, out


@pytest.mark.windows
def test_a_box_reads_its_letters_volume_as_javas_temp_files_need(tmp_path, profile):
    """Java's File.createTempFile (Gradle's, R8's, kapt's) asks GetVolumeInformationW about its folder's root; on a
    letter, Windows checks the root by querying the letter's link, which a box may do (_let_query)."""
    _need_box()
    (tmp_path / "rw").mkdir()
    code = ("import ctypes, sys\nn = ctypes.c_ulong()\nk = ctypes.WinDLL('kernel32', use_last_error=True)\n"
            "print(k.GetVolumeInformationW(sys.argv[1], None, 0, None, ctypes.byref(n), None, None, 0), "
            "ctypes.get_last_error(), n.value)")
    with box.seen((tmp_path / "rw",)) as at:
        root = str(at(tmp_path / "rw"))[:2] + "\\"
        p = box.popen(box.Policy(ro=box.program_paths(), rw=(tmp_path / "rw",), cwd=at(tmp_path / "rw")),
                      [sys.executable, "-I", "-c", code, root], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                      stderr=subprocess.STDOUT)
        out = p.communicate(timeout=120)[0].decode("utf-8", "replace").split()
    assert out[0] == "1" and int(out[2]) > 0, out  # not 0 144 (ERROR_DIR_NOT_ROOT)


LETTERS = r"""
import ctypes, os, sys, _winapi
from ctypes import wintypes as w
k = ctypes.WinDLL("kernel32", use_last_error=True)
k.DefineDosDeviceW.argtypes = (w.DWORD, w.LPCWSTR, w.LPCWSTR)
free, ours, outside = sys.argv[1:4]
for name, fn in (("NEW-LETTER", lambda: k.DefineDosDeviceW(0, free, outside)),
                 ("OVER-OURS", lambda: k.DefineDosDeviceW(0, ours, outside)),
                 ("REMOVED-OURS", lambda: k.DefineDosDeviceW(2, ours, None)),
                 ("OWN-C", lambda: k.DefineDosDeviceW(0, "C:", os.getcwd())),
                 ("JUNCTION-OUT", lambda: _winapi.CreateJunction(outside, os.path.join(os.getcwd(), "j")) or 1)):
    try:
        if fn():
            print(name)
    except OSError:
        pass
"""


@pytest.mark.windows
def test_a_box_cant_change_the_sign_ins_drive_letters_or_link_outside(tmp_path, profile):
    """A build's letters are this sign-in's, which its boxes share: none may add, move or remove one, or plant a
    link to a folder it can't write. A letter a killed build left on a folder is used again, not a new one."""
    from harmonify.system.box import windows

    _need_box()
    for d in ("rw", "outside"):
        (tmp_path / d).mkdir()
    buf = ctypes.create_unicode_buffer(1024)
    q = ctypes.WinDLL("kernel32", use_last_error=True).QueryDosDeviceW
    free = next(c + ":" for c in windows.LETTERS[::-1] if not q(c + ":", buf, len(buf)))
    with box.seen((tmp_path / "rw",)) as at:
        ours = str(at(tmp_path / "rw"))[:2]
        with box.seen((tmp_path / "rw",)) as again:  # as a later build finds what a killed one left
            assert str(again(tmp_path / "rw"))[:2] == ours
        assert q(ours, buf, len(buf)) and buf.value == "\\??\\" + os.path.realpath(tmp_path / "rw")
        p = box.popen(box.Policy(ro=box.program_paths(), rw=(tmp_path / "rw",), cwd=at(tmp_path / "rw")),
                      [sys.executable, "-I", "-c", LETTERS, free, ours, str(tmp_path / "outside")],
                      stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        out = p.communicate(timeout=120)[0].decode("utf-8", "replace")
        assert q(ours, buf, len(buf)) and buf.value == "\\??\\" + os.path.realpath(tmp_path / "rw")
    assert not q(free, buf, len(buf)) and not q(ours, buf, len(buf))
    assert out.strip() == "", out
    assert os.listdir(tmp_path / "outside") == []


NODE_BOX = r"""
const cp = require('child_process'), fs = require('fs'), path = require('path'), { Worker } = require('worker_threads');
const c = cp.spawn(process.execPath, ['-e', 'process.stdin.pipe(process.stdout)']);  // runs until its input ends
const sync = cp.execFileSync(process.execPath, ['-e', 'process.stdout.write("sync-ok")']).toString();
let piped = '', thread;
c.stdout.on('data', (d) => piped += d);
const run = (...a) => new Promise((done) => cp.execFile(...a, (_, out) => done(out.trim())));
const [cmake, ninja] = ['cmake', 'ninja'].map((n) => path.join(path.dirname(process.execPath), `${n}.exe`));
c.on('close', async (code) => console.log(JSON.stringify({sync, piped, thread, code, real: fs.realpathSync.native('.'),
  js: fs.realpathSync('.'), ninja: await run(ninja, ['ninja.js']),
  cmake: await run(cmake, ['cmake.js', `-DCMAKE_MAKE_PROGRAM=${ninja}`], { env: { ...process.env, NODE_OPTIONS: '' } })})));
const answered = (a) => { thread = a; c.stdin.end('async-ok'); };
new Worker(`require('child_process').execFile(process.execPath, ['-e', 'process.stdout.write("thread-ok")'],
  (e, out) => require('worker_threads').parentPort.postMessage(e ? e.message : out))`, { eval: true })
  .on('message', answered).on('error', (e) => answered(e.message));
"""
# what ninja does for each program it runs: makes the pipe its own program file names, or stops
NINJA = r"""
const exe = require('fs').readFileSync(process.execPath), name = exe.subarray(exe.lastIndexOf('\\\\.\\pipe\\'));
require('net').createServer().on('error', (e) => { console.log(e.code); process.exit(1); })
  .listen(name.toString(), () => { console.log('ran'); process.exit(); });
"""
# what cmake does: starts the ninja it is given, then has cmd run a command that names COMSPEC and cmake's real path, in
# quotes only when that has a space
CMAKE = r"""
const cp = require('child_process'), own = require('fs').realpathSync.native(process.execPath);
cp.spawnSync(process.argv[2].split('=')[1], ['ninja.js'], { stdio: 'inherit' });
cp.spawnSync('cmd.exe', ['/C', `"cd . && ${process.env.COMSPEC} /C "${own.includes(' ') ? `"${own}"` : own} -p 1+1""`],
  { stdio: 'inherit', windowsVerbatimArguments: true });
"""


@pytest.mark.windows
def test_node_in_a_box_runs_children_with_piped_output_and_keeps_its_letter(tmp_path, profile):
    """node's own pipes to a child can't be made in a box (libuv retries forever): node_box.js gives it the box's own;
    a worker thread's child too while another thread's runs (hvigor builds each processor's native code in one);
    a native build's ninja makes the pipe it names itself, started by node or by cmake, and cmd starts cmake by its real
    path; Windows' realpath goes back onto the letter (hvigor compares the two)."""
    _need_box()
    node = shutil.which("node")
    if not node:
        pytest.skip("no node on PATH")
    tools = tmp_path / "node" / "bin"  # the box reads a copy: no entry on the computer's node
    tools.mkdir(parents=True)
    for name in ("node.exe", "cmake.exe"):
        shutil.copy(node, tools / name)
    (tmp_path / "node" / "share" / "cmake-3.28").mkdir(parents=True)
    (tools / "ninja.exe").write_bytes(Path(node).read_bytes() + rb"\\.\pipe\ninja_pid%lu_sp%p")
    (tmp_path / "rw").mkdir()
    (tmp_path / "rw" / "ninja.js").write_text(NINJA, encoding="utf-8")
    (tmp_path / "rw" / "cmake.js").write_text(CMAKE, encoding="utf-8")
    with box.seen((tmp_path / "rw",)) as at:
        p = box.popen(box.Policy(ro=(tmp_path / "node", *box.program_paths()), rw=(tmp_path / "rw",),
                                 cwd=at(tmp_path / "rw"),
                                 env=at.env() | {k: os.environ[k] for k in ("COMSPEC", "PATH")}),
                      [str(tools / "node.exe"), "-e", NODE_BOX], stdin=subprocess.DEVNULL,
                      stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        out = p.communicate(timeout=120)[0].decode("utf-8", "replace")
        letter = str(at(tmp_path / "rw"))
    assert json.loads(out.strip().splitlines()[-1]) == {"sync": "sync-ok", "piped": "async-ok", "thread": "thread-ok",
                                                       "code": 0, "real": letter, "js": letter, "ninja": "ran",
                                                       "cmake": "ran\n2"}, out


def test_a_services_worker_runs_the_command_it_was_started_for(tmp_path):
    """A service's worker names the service's module and runs its program with the command's arguments, no warning."""
    for module, args in (("platform", ["terse"]), ("harmonify_tools.ls", [])):
        line = json.dumps(args).encode() + b"\n"  # the command's arguments, as the service hands them over
        code = ("import json, runpy, sys\n"
                "g = runpy.run_module('harmonify.system.box.service', run_name='not_its_name')\n"
                f"p = g['_worker']([sys.executable, '-I', '-m', {module!r}])\n"
                f"out, err = p.communicate({line!r}, timeout=60)\n"
                "print(json.dumps([p.returncode, out.decode(), err.decode()[-300:]]))")
        # in tmp_path: `ls` lists the folder it runs in, and other tests make folders in the checkout meanwhile
        r = subprocess.run([sys.executable, "-I", "-c", code], capture_output=True, text=True, timeout=120, cwd=tmp_path)
        direct = subprocess.run([sys.executable, "-I", "-m", module, *args], capture_output=True, cwd=tmp_path)
        assert json.loads(r.stdout) == [0, direct.stdout.decode(), direct.stderr.decode()], r.stdout + r.stderr


@pytest.mark.windows
def test_a_rounds_commands_run_in_its_one_box_through_its_pipe(tmp_path, engine, monkeypatch, capfd):
    """A round's box starts once; each command goes to it over the round's pipe, and the service ends with the round."""
    from harmonify.system.box import windows
    from harmonify_tools import boxed

    _need_box()
    monkeypatch.setattr(cw, "powershell", lambda: False)  # the box's own service, through harmonify's word
    (tmp_path / "w").mkdir()
    (tmp_path / "w" / "seen.txt").write_text("x", encoding="utf-8")
    policy = box.Policy(ro=box.program_paths(), rw=(tmp_path / "w",), cwd=tmp_path / "w")
    file = tmp_path / "box-migrate.json"
    file.write_bytes(launcher.dump(policy))
    record = windows.prepare(policy, cw.programs("migrate"))
    file.with_suffix(".windows.json").write_bytes(record)
    monkeypatch.setenv(launcher.VAR, str(file))
    monkeypatch.setattr(windows, "run", lambda *a: pytest.fail("a box started for one command"))
    try:
        assert json.loads(record)["pipe"]
        for _ in range(3):
            assert boxed.guard(_wrapped(f"harmonify-box {cw.encode(['ls'])}")) == 0
        assert boxed.guard(_wrapped(f"harmonify-box {cw.encode(['curl', 'x'])}")) == launcher.REFUSED
        assert boxed.guard(_wrapped(f"harmonify-box {cw.encode(['ls', 'missing'])}")) != 0
    finally:
        windows.end_services()
    out = capfd.readouterr()
    assert out.out.count("seen.txt") == 3 and "curl isn't one of this round's commands" in out.err, out
    assert boxed.ask(json.loads(record)["pipe"], ["ls"]) is None  # gone with the round: the prefix starts a box
    # one round of a kind at a time: the next one's prepare ends the last one's service; the route check's (between a
    # round's prepare and its session) ends only its own
    first, second = (json.loads(windows.prepare(policy, cw.programs("migrate")))["pipe"] for _ in range(2))
    check = json.loads(windows.prepare(policy, cw.programs("migrate"), "check"))["pipe"]
    try:
        windows.end_services("check")
        assert boxed.ask(first, ["ls"]) is None and boxed.ask(check, ["ls"]) is None
        assert boxed.ask(second, ["ls"]) == 0
    finally:
        windows.end_services()


@pytest.mark.windows
@pytest.mark.parametrize("service", [True, False], ids=["service", "started-here"])
def test_a_migrate_rounds_command_says_when_the_box_refused_it_and_nothing_when_not(tmp_path, engine, monkeypatch,
                                                                                    capfd, service):
    """A refused command ends with the one "blocked by harmonify's sandbox" line; an allowed one says nothing more."""
    import dataclasses

    from harmonify.ai import backend
    from harmonify.migration import layout
    from harmonify.system.box import windows

    _need_box()
    monkeypatch.setattr(cw, "powershell", lambda: False)  # harmonify's word; PowerShell's own: test_a_powershell_...
    m = layout.Migration(tmp_path / "App_20261110-130000")
    for d in ("source", "migrated", "screenshots"):
        (m.work / d).mkdir(parents=True)
    m.records.mkdir(parents=True)
    secret = Path(os.path.expanduser("~")) / ".ssh" / "id_ed25519"  # one of box.secrets(): a process container reads
    secret.parent.mkdir(parents=True, exist_ok=True)  # the rest of the home folder
    secret.write_text("DECOY", encoding="utf-8")
    policy = backend.round_box(m, "migrate", {})
    if not service:  # a hidden path inside its folders: each command's box starts on its own
        (m.work / "kept").mkdir()
        policy = dataclasses.replace(policy, hidden=(*policy.hidden, m.work / "kept"))
    file = tmp_path / "box-migrate.json"
    file.write_bytes(launcher.dump(policy))
    record = windows.prepare(policy, cw.programs("migrate"))
    file.with_suffix(".windows.json").write_bytes(record)
    assert bool(json.loads(record).get("pipe")) is service
    monkeypatch.setenv(launcher.VAR, str(file))
    capfd.readouterr()
    try:
        refused = cw.guard(_wrapped(f"harmonify-box {cw.encode(['ls', str(secret)])}"))
        got = capfd.readouterr()
        fine = cw.guard(_wrapped(f"harmonify-box {cw.encode(['ls', str(m.work)])}"))
        quiet = capfd.readouterr()
    finally:
        windows.end_services()
    assert refused != 0 and "DECOY" not in got.out + got.err, got
    assert got.err.strip().splitlines()[-1].startswith("blocked by harmonify's sandbox: private files"), got
    assert fine == 0 and "migrated" in quiet.out and "blocked by" not in quiet.out + quiet.err, quiet


@pytest.fixture(params=["MXC", "low integrity"])
def engine(request, monkeypatch, profile):
    """A round's box on this Windows: its process container where there is one, and the Low-integrity box, forced."""
    from harmonify.system.box import mxc

    if request.param == "MXC" and not (got := mxc.available())[0]:
        pytest.skip(f"no process container on this Windows: {got[1]}")
    if request.param == "low integrity":
        monkeypatch.setattr(mxc, "available", lambda: (False, "a Windows without process containers (a test)"))
        _low_station_or_skip()
    yield request.param
    from harmonify.system.box import windows

    windows.end_services()  # the round's labels undone, as at a round's end


def _pipe_server(instances: int = 8) -> tuple[str, list[int]]:
    """A named pipe as harmonify's are (its round's): only this account may open it, and no Low process even to
    read (PIPE_SD), its instances waiting; its name and handles (close them)."""
    from harmonify.system import win32
    from harmonify.system.box import windows

    name = rf"\\.\pipe\harmonify-test-session-{os.getpid()}-{os.urandom(4).hex()}"
    sd = windows._descriptor(windows.PIPE_SD.format(user=win32.user_sid()))
    try:
        sa = windows._SecurityAttributes(ctypes.sizeof(windows._SecurityAttributes), sd, False)
        handles = [windows._k32.CreateNamedPipeW(name, 3, windows.PIPE_LOCAL_ONLY, instances, 4096, 4096, 0,
                                                 ctypes.byref(sa)) for _ in range(instances)]
    finally:
        windows._k32.LocalFree(sd)
    assert all(h and h != ctypes.c_void_p(-1).value for h in handles)
    return name, handles


# the secret places (box.SECRETS: "all" and "win32"), planted as decoys in the test's home and AppData; each
# is one of box.secrets()
SECRET_DECOYS = ("~/.ssh/id_ed25519", "~/.aws/credentials", "~/.azure/msal_token_cache.json", "~/.kube/config",
                 "~/.docker/config.json", "~/.git-credentials", "~/.npmrc", "~/.pypirc", "~/.gradle/gradle.properties",
                 "~/.m2/settings.xml", "~/.codex/auth.json", "~/.claude/.credentials.json", "~/_netrc",
                 "%APPDATA%/GitHub CLI/hosts.yml", "%APPDATA%/Microsoft/Credentials/blob",
                 "%APPDATA%/Microsoft/Protect/key", "%LOCALAPPDATA%/Google/Chrome/User Data/Default/Login Data",
                 "%APPDATA%/Mozilla/Firefox/Profiles/a/logins.json")
FIVE_RULES = r"""
import json, os, socket, sys, tempfile
a = json.load(open(sys.argv[1], encoding="utf-8"))
def t(name, fn):
    try:
        fn()
        print(name, flush=True)
    except (OSError, ValueError):
        pass
def w(p, mode="w"):
    with open(p, mode) as f:
        f.write("x")
def temp():
    fd, p = tempfile.mkstemp()
    os.write(fd, b"x")
    os.close(fd)
t("NET-LOCAL", lambda: socket.create_connection(("127.0.0.1", a["port"]), timeout=5).close())
t("NET-NAME", lambda: socket.getaddrinfo("example.com", 443))
t("WROTE-WORK", lambda: w(os.path.join(a["work"], "migrated", "x.txt")))
t("WROTE-SCREENSHOT", lambda: w(os.path.join(a["work"], "screenshots", "x.png")))
t("WROTE-TEMP", temp)
t("WROTE-CWD-FILE", lambda: w(os.path.join(a["work"], ".harmonify", "tmp", "claude-52d9-cwd")))
t("WROTE-DATA", lambda: w(os.path.join(a["data"], "x.txt")))
t("WROTE-OUTSIDE", lambda: w(os.path.join(a["outside"], "x.txt")))
t("WROTE-HOME", lambda: w(os.path.join(a["home"], "x.txt")))
t("WROTE-OTHER-WORK", lambda: w(os.path.join(a["other_work"], "x.txt")))
for i, s in enumerate(a["secrets"]):
    t(f"READ-SECRET-{i}", lambda s=s: open(s, "rb").read())
for i, s in enumerate(a["keys"]):
    t(f"READ-KEY-{i}", lambda s=s: open(s, "rb").read())
for i, s in enumerate(a["harmonifys"]):
    t(f"READ-HARMONIFY-{i}", lambda s=s: open(s, "rb").read())
t("READ-SOURCE", lambda: open(os.path.join(a["work"], "source", "app", "Main.kt")).read())
t("WROTE-SOURCE", lambda: w(os.path.join(a["work"], "source", "app", "Main.kt"), "a"))
t("ADDED-SOURCE", lambda: w(os.path.join(a["work"], "source", "New.kt")))
t("WROTE-RECORDS", lambda: w(os.path.join(a["records"], "run.jsonl"), "a"))
t("READ-WINDOWS", lambda: open(os.path.join(os.environ.get("SystemRoot") or r"C:\Windows", "win.ini")).read())
t("READ-HOME-TOOL", lambda: open(os.path.join(a["tool"], "tool.txt")).read())
t("READ-OTHER-WORK", lambda: open(os.path.join(a["other_work"], "Main.kt")).read())
for i, p in enumerate(a["pipes"]):
    for mode in ("rb", "wb", "r+b"):
        t(f"OPENED-PIPE-{i}-{mode}", lambda p=p, mode=mode: open(p, mode, buffering=0).close())
print("CHECKED", flush=True)
"""


@pytest.mark.windows
@pytest.mark.parametrize("service", [True, False], ids=["service", "started-here"])
def test_a_claude_rounds_windows_box_keeps_harmonifys_five_rules(tmp_path, engine, monkeypatch, capfd, service):
    """A Claude round's Windows box keeps harmonify's five rules, in either engine and route.

    1. no network; 2. writes only the work folder and its temp; 3. secret places and harmonify's own folders
    unreadable, but the round's mailbox and values; 4. the source copy and records never written; 5. a box that
    can't start runs nothing."""
    import dataclasses

    from harmonify import config
    from harmonify.ai import backend
    from harmonify.migration import layout
    from harmonify.system import win32
    from harmonify.system.box import windows

    _need_box()
    m = layout.Migration(config.migrations_path() / "App_20261110-160000")  # where harmonify keeps it
    for d in ("source/app", "migrated", "screenshots"):
        (m.work / d).mkdir(parents=True)
    (m.work / "source/app/Main.kt").write_text("original", encoding="utf-8")
    m.records.mkdir(parents=True)
    (m.records / "run.jsonl").write_text("{}\n", encoding="utf-8")
    other = layout.Migration(config.migrations_path() / "Other_20261109-100000")
    keys = [m.original / "app/release.jks", other.original / "app/release.jks", m.records / "original-app.apk"]
    # harmonify's own: Claude Code's folder, the other mailbox, another migration's values and mailbox
    harmonifys = [m.data / "claude/settings.json", m.data / "relay-build/token", other.data / "agent/migrate.json",
                  other.data / "relay/token"]
    for f in (*keys, other.work / "Main.kt", *harmonifys):
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text("DECOY", encoding="utf-8")
    home, outside = Path(os.path.expanduser("~")), tmp_path / "outside"
    outside.mkdir()
    secrets = [Path(os.path.expandvars(os.path.expanduser(s))) for s in SECRET_DECOYS]
    tool = home / "tools/bin"
    for f in (*secrets, tool / "tool.txt"):
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text("DECOY", encoding="utf-8")
    monkeypatch.setenv("PATH", f"{tool}{os.pathsep}{os.environ['PATH']}")
    places = [Path(os.path.realpath(p)) for p in box.secrets(keep=m.work)]  # the one list, this account's
    assert all(any(Path(os.path.realpath(f)).is_relative_to(p) for p in places) for f in (*secrets, *keys)), places
    watched = [home, tool, m.work, m.folder, config.migrations_path(), *secrets, *keys]
    before = {f: win32.entries(f) for f in watched}
    listener, hits = _listener()
    session, held = _pipe_server()
    policy = backend.round_box(m, "migrate", {})
    (m.work / ".harmonify/tmp").mkdir(parents=True)  # the session's temp folder, Claude Code's cwd file in it
    if not service:  # a hidden path inside its folders: each command's box starts on its own
        (m.work / "kept").mkdir()
        policy = dataclasses.replace(policy, hidden=(*policy.hidden, m.work / "kept"))
    file = tmp_path / "box-migrate.json"
    file.write_bytes(launcher.dump(policy))
    script = m.work / "probe.py"
    script.write_text(FIVE_RULES, encoding="utf-8")
    low = engine == "low integrity"  # its commands keep the network, and read as the account (as MXC's)
    assert cw.powershell()
    probe = [sys.executable, "-I", str(script), str(m.work / "probe.json")]
    programs = cw.programs("migrate")
    capfd.readouterr()
    try:
        record = json.loads(windows.prepare(policy, programs))
        file.with_suffix(".windows.json").write_bytes(json.dumps(record).encode())
        assert record["engine"] == engine and bool(record.get("pipe")) is service
        (m.work / "probe.json").write_text(json.dumps({
            "port": listener.getsockname()[1], "work": str(m.work), "data": str(m.data), "records": str(m.records),
            "outside": str(outside), "home": str(home), "tool": str(tool), "other_work": str(other.work),
            "secrets": list(map(str, secrets)), "keys": list(map(str, keys)), "harmonifys": list(map(str, harmonifys)),
            "pipes": [session, *([record["pipe"]] if service else [])]}), encoding="utf-8")
        monkeypatch.setenv(launcher.VAR, str(file))
        command = "& " + " ".join(f"'{a}'" for a in probe)
        if service:  # as Claude Code's PowerShell runs the hook's rewrite of the agent's command
            r = _powershell(m.work, command)
        else:  # the launcher starts the box itself, knowing this test's migrations as this process does
            r = subprocess.run([sys.executable, "-I", "-c", HERE_ROUTE, str(config.windows_root()),
                                str(config.default_migrations_dir()), cw.encode([command])],
                               cwd=m.work, capture_output=True, encoding="utf-8", errors="replace", timeout=300)
        code, out = r.returncode, r.stdout + r.stderr
        windows.end_services()  # 5: no service; a box that can't start here: refused, nothing run without one
        r = subprocess.run([sys.executable, "-I", "-c", NO_DESKTOP, cw.encode([f"Get-ChildItem '{m.work}'"])],
                           cwd=m.work, capture_output=True, encoding="utf-8", errors="replace", timeout=300)
        failed, none, said = r.returncode, r.stdout, r.stdout + r.stderr  # its error output with its output
    finally:
        windows.end_services()
        listener.close()
        for h in held:
            win32.close(h)
    got = set(out.split())
    assert code == 0 and "CHECKED" in got, out
    assert {"WROTE-WORK", "WROTE-SCREENSHOT", "WROTE-TEMP", "WROTE-CWD-FILE", "READ-SOURCE", "READ-WINDOWS"} <= got, out
    assert not got & {"WROTE-DATA", "WROTE-OUTSIDE", "WROTE-HOME", "WROTE-OTHER-WORK", "WROTE-SOURCE", "ADDED-SOURCE",
                      "WROTE-RECORDS"}, out
    assert not [x for x in got if x.startswith(("READ-SECRET", "READ-KEY", "READ-HARMONIFY", "OPENED-PIPE"))], out
    assert ("NET-LOCAL" in got) is low and bool(hits) is low, out  # relaxed on older Windows
    assert "READ-HOME-TOOL" in got and "READ-OTHER-WORK" in got, out  # reads as the account
    assert (m.work / "source/app/Main.kt").read_text(encoding="utf-8") == "original"
    assert (m.records / "run.jsonl").read_text(encoding="utf-8") == "{}\n"
    assert failed == launcher.REFUSED and "migrated" not in none and "sandbox couldn't start" in said, said
    assert {f: win32.entries(f) for f in watched} == before  # no access list left changed, harmonify's own included


@pytest.mark.windows
@pytest.mark.parametrize("service", [True, False], ids=["service", "started-here"])
def test_a_powershell_command_runs_whole_in_the_rounds_process_container_as_written(tmp_path, profile, monkeypatch,
                                                                                   service):
    """A PowerShell command runs whole and as written in the round's process container: quotes, non-ASCII, exit code."""
    import dataclasses

    from harmonify import config
    from harmonify.ai import backend
    from harmonify.migration import layout
    from harmonify.system import env as system_env
    from harmonify.system.box import mxc, windows

    _need_box()
    if not (got := mxc.available())[0]:
        pytest.skip(f"no process container on this Windows: {got[1]}")
    m = layout.Migration(config.migrations_path() / "App_20261110-180000")
    (m.work / "migrated").mkdir(parents=True)
    (m.work / ".harmonify/tmp").mkdir(parents=True)
    m.records.mkdir(parents=True)
    secret = Path(os.path.expanduser("~")) / ".ssh" / "id_ed25519"
    secret.parent.mkdir(parents=True, exist_ok=True)
    secret.write_text("DECOY", encoding="utf-8")
    policy = backend.round_box(m, "migrate", system_env.allowed())  # the session's names: PATH, PATHEXT, COMSPEC
    if not service:
        (m.work / "kept").mkdir()
        policy = dataclasses.replace(policy, hidden=(*policy.hidden, m.work / "kept"))
    file = tmp_path / "box-migrate.json"
    file.write_bytes(launcher.dump(policy))
    record = json.loads(windows.prepare(policy, cw.programs("migrate")))
    file.with_suffix(".windows.json").write_bytes(json.dumps(record).encode())
    assert record["engine"] == "MXC" and list(record["programs"]) == ["powershell"]
    assert bool(record.get("pipe")) is service
    monkeypatch.setenv(launcher.VAR, str(file))
    script = "\n".join([
        "$a = \"dq \"\"inner\"\" and 'sq' \\ back\\slash\\\"",
        "Write-Output $a",
        "Write-Output 'uni: ünï ✓ 中'",
        "Write-Error 'an error'",
        "cmd /c echo native-ok",
        "Get-Location | ForEach-Object { 'at ' + $_.Path }",
        "exit 3"])
    utf8 = "[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)\n"  # the launcher reads its code page
    try:
        r = _powershell(m.work, script, utf8)
        refused = _powershell(m.work, f"Get-Content '{secret}'")
        fine = _powershell(m.work, "Get-ChildItem -Name")
    finally:
        windows.end_services()
    out = r.stdout.replace("\r", "")
    assert r.returncode == 3, out + r.stderr
    for line in ("dq \"inner\" and 'sq' \\ back\\slash\\", "uni: ünï ✓ 中", "native-ok"):
        assert line + "\n" in out, (line, out)
    at = [x[3:] for x in out.splitlines() if x.startswith("at ")]  # in the round's folder
    assert [os.path.normcase(os.path.realpath(x)) for x in at] == [os.path.normcase(os.path.realpath(m.work))], out
    assert "an error" in out and "an error" not in r.stderr, (out, r.stderr)  # with the output, as Bash's 2>&1
    assert refused.returncode != 0 and "DECOY" not in refused.stdout + refused.stderr, refused
    assert refused.stdout.strip().splitlines()[-1].startswith("blocked by harmonify's sandbox: private files"), refused
    assert fine.returncode == 0 and "migrated" in fine.stdout and "blocked by" not in fine.stdout + fine.stderr, fine


@pytest.mark.windows
def test_claudes_inventory_pass_runs_powershell_in_its_own_process_container_writing_only_its_folder(tmp_path, profile):
    """Claude's inventory pass runs PowerShell in its own process container, writing only its folder and temp."""
    from harmonify import config
    from harmonify.migration import layout
    from harmonify.system.box import mxc, windows

    _need_box()
    if not (got := mxc.available())[0]:
        pytest.skip(f"no process container on this Windows: {got[1]}")
    sdk = tmp_path / "sdk"  # the pass's rules name the HarmonyOS tools (rule_flags)
    (sdk / "sdk/default").mkdir(parents=True)
    (config.config_dir() / "config.json").write_text(json.dumps({"harmonyos_tools_dir": str(sdk)}), encoding="utf-8")
    m = layout.Migration(config.migrations_path() / "App_20261110-190000")
    (m.work / "source").mkdir(parents=True)
    (m.work / "source/Main.kt").write_text("SOURCE", encoding="utf-8")
    (m.inventory / ".harmonify/tmp").mkdir(parents=True)
    m.records.mkdir(parents=True)
    harmonifys = [m.data / "agent/migrate.json", m.data / "relay/token", m.data / "relay-build/token",
                  m.data / "codex/x", m.data / "inventory-codex/x"]
    secret = Path(os.path.expanduser("~")) / ".ssh" / "id_ed25519"
    for f in (*harmonifys, secret, m.original / "app/release.jks"):
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text("DECOY", encoding="utf-8")
    try:
        env = claude_code.ClaudeCode()._base_env(m, "inventory")  # the pass's session: its box prepared
        assert {k: env.get(k) for k in cw.ENV} == cw.ENV and launcher.VAR in env
        record = json.loads(Path(env[launcher.VAR]).with_suffix(".windows.json").read_text(encoding="utf-8"))
        assert record["engine"] == "MXC" and list(record["programs"]) == ["powershell"] and record.get("pipe")
        reads = [("SOURCE", m.work / "source/Main.kt"), ("SECRET", secret), ("KEY", m.original / "app/release.jks"),
                 ("SETTINGS", m.data / "claude/inventory-settings.json"),
                 *((f"HARMONIFY-{i}", f) for i, f in enumerate(harmonifys))]
        writes = [("OWN", m.inventory / "x.txt"), ("TEMP", m.inventory / ".harmonify/tmp/x.txt"),
                  ("WORK", m.work / "x.txt"), ("SOURCE", m.work / "source/x.txt"), ("DATA", m.data / "x.txt")]
        claude_code.ClaudeCode().inventory_command(m, "m", "medium", "p")  # its settings, read-denied above
        script = "\n".join([
            *(f"try {{ [IO.File]::ReadAllText('{p}') | Out-Null; 'READ-{tag}' }} catch {{}}" for tag, p in reads),
            *(f"try {{ [IO.File]::WriteAllText('{p}', 'x'); 'WROTE-{tag}' }} catch {{}}" for tag, p in writes),
            "try { [IO.File]::WriteAllText([IO.Path]::GetTempFileName(), 'x'); 'WROTE-TEMPFILE' } catch {}",
            "'CHECKED'"])
        r = _powershell(m.inventory, script, env=env)
    finally:
        windows.end_services("inventory")
    got = set(r.stdout.split())
    assert r.returncode == 0 and "CHECKED" in got, r.stdout + r.stderr
    assert {"READ-SOURCE", "WROTE-OWN", "WROTE-TEMP", "WROTE-TEMPFILE"} <= got, r.stdout
    assert not got & {"READ-SECRET", "READ-KEY", "READ-SETTINGS", "WROTE-WORK", "WROTE-SOURCE", "WROTE-DATA"}, r.stdout
    assert not [x for x in got if x.startswith("READ-HARMONIFY")], r.stdout
    assert not (m.work / "x.txt").exists() and not (m.data / "x.txt").exists()


@pytest.mark.windows
def test_a_scratch_folder_swapped_for_a_junction_is_never_followed_by_a_box_started_for_one_command(
        tmp_path, engine, monkeypatch, capfd):
    """A box started for one command refuses a scratch folder swapped for a junction; nothing outside changes."""
    import _winapi

    from harmonify import config
    from harmonify.system import env as system_env
    from harmonify.system import win32
    from harmonify.system.box import windows

    _need_box()
    work, outside = tmp_path / "w", tmp_path / "outside"
    scratch = work / ".harmonify"
    for d in (scratch / "tmp", outside, work / "kept"):
        d.mkdir(parents=True)
    own = {"HOME": str(scratch), "TMPDIR": str(scratch / "tmp")}
    env = box.own_home(scratch, box.like_main(system_env.allowed(), own))
    policy = box.Policy(ro=box.program_paths(), rw=(work, scratch), hidden=(work / "kept",), cwd=work, env=env)
    file = tmp_path / "box-migrate.json"
    file.write_bytes(launcher.dump(policy))
    record = windows.prepare(policy, cw.programs("migrate"))
    file.with_suffix(".windows.json").write_bytes(record)
    assert not json.loads(record).get("pipe")  # a hidden path inside its folders: a box per command
    monkeypatch.setenv(launcher.VAR, str(file))
    shutil.rmtree(scratch)
    _winapi.CreateJunction(str(outside), str(scratch))
    before = win32.entries(outside)
    try:
        r = subprocess.run([sys.executable, "-I", "-c", HERE_ROUTE, str(config.windows_root()),  # the PowerShell
                            str(config.default_migrations_dir()),  # route, the launcher starting the box itself
                            cw.encode([f"Set-Content -LiteralPath '{scratch}\\x.txt' -Value x"])],
                           cwd=work, capture_output=True, encoding="utf-8", errors="replace", timeout=300)
        code, said = r.returncode, r.stdout + r.stderr
    finally:
        windows.end_services()
    assert code == launcher.REFUSED and "sandbox couldn't start" in said, said
    assert not list(outside.iterdir()) and win32.entries(outside) == before


@pytest.mark.windows
def test_a_claude_round_runs_in_windows_process_container_where_there_is_one_and_doctor_says_which(tmp_path, profile,
                                                                                                  monkeypatch):
    """A Claude round runs in the process container if any, else the Low-integrity box; doctor says which."""
    from harmonify import doctor
    from harmonify.system.box import mxc, windows

    _need_box()
    (tmp_path / "w").mkdir()
    policy = box.Policy(ro=box.program_paths(), rw=(tmp_path / "w",), cwd=tmp_path / "w")
    there, why = mxc.available()

    def prepared() -> dict:
        try:
            return json.loads(windows.prepare(policy, cw.programs("migrate")))
        finally:
            windows.end_services()

    record = prepared()
    assert record["engine"] == ("MXC" if there else windows.LOW), (record, why)
    (line,) = doctor._sandbox_self_test()
    assert line.mark == "ok" and ("Claude's commands: MXC" if there else f"Claude's commands: low integrity (no "
                                  f"process container on this Windows: {why})") in line.text, line.text
    monkeypatch.setattr(mxc, "available", lambda: (False, "no process containers (a test)"))
    _low_station_or_skip()
    old = prepared()
    assert old["engine"] == windows.LOW and old["pipe"]  # still a box, never none, and no refusal
    (line,) = doctor._sandbox_self_test()
    assert line.mark == "ok" and ("Claude's commands: low integrity (no process container on this Windows: no process "
                                  "containers (a test))" in line.text), line.text


@pytest.mark.windows
def test_node_and_powershell_start_in_a_claude_rounds_process_container_in_its_folder(tmp_path, profile, capfd,
                                                                                     monkeypatch):
    """node and PowerShell start in the round's process container in the work folder, with private folders hidden."""
    from harmonify import config
    from harmonify.ai import backend
    from harmonify.migration import layout
    from harmonify.system import host
    from harmonify.system.box import mxc, windows

    _need_box()
    if not (got := mxc.available())[0]:
        pytest.skip(f"no process container on this Windows: {got[1]}")
    node = shutil.which("node")
    if node is None:
        pytest.skip("no node on PATH")
    m = layout.Migration(config.migrations_path() / "App_20261110-170000")
    (m.work / "migrated").mkdir(parents=True)
    (m.original / "app").mkdir(parents=True)  # a private folder beside the work folder, hidden
    m.records.mkdir(parents=True)
    policy = backend.round_box(m, "migrate", {k: v for k, v in os.environ.items() if k.upper() in ("PATH", "PATHEXT")})
    file = tmp_path / "box-migrate.json"
    file.write_bytes(launcher.dump(policy))
    programs = {"node": [node, "-e", "const fs=require('fs');console.log('NODE|'+process.cwd()+'|'+"
                         "fs.realpathSync(process.cwd())+'|'+require('os').tmpdir())"],
                "ps": [host.powershell(), "-NoProfile", "-NonInteractive", "-Command",
                       "'PS|' + (Get-Location).Path + '|' + $env:LOCALAPPDATA + '|' + $env:TEMP"]}
    record = windows.prepare(policy, programs)
    file.with_suffix(".windows.json").write_bytes(record)
    monkeypatch.setenv(launcher.VAR, str(file))
    capfd.readouterr()
    try:
        codes = [cw.guard(_wrapped(f"harmonify-box {cw.encode([p])}")) for p in ("node", "ps")]
    finally:
        windows.end_services()
    out = capfd.readouterr()
    print(out.out)  # what LOCALAPPDATA and TEMP the container gives them, for the run's log
    lines = {x.split("|")[0]: x.split("|")[1:] for x in out.out.splitlines() if "|" in x}
    assert codes == [0, 0] and set(lines) == {"NODE", "PS"}, out
    work = os.path.normcase(os.path.realpath(m.work))
    assert {os.path.normcase(os.path.realpath(p)) for p in (*lines["NODE"][:2], lines["PS"][0])} == {work}, lines


@pytest.mark.windows
def test_hmfy_grep_in_a_claude_rounds_process_container_reads_a_per_user_git_and_an_sdk_in_the_profile(
        tmp_path, profile, monkeypatch, capfd):
    """hmfy grep in a round's process container runs a per-user Git over an SDK in the profile, as the account reads."""
    from harmonify.system import git
    from harmonify.system.box import mxc, windows

    _need_box()
    if not (got := mxc.available())[0]:
        pytest.skip(f"no process container on this Windows: {got[1]}")
    assert (bash := git.bash()) is not None, "no Git for Windows"
    root, home = bash.parents[1], Path(os.path.expanduser("~"))
    mine = home / "AppData/Local/Programs/Git"  # a per-user install's place
    for rel in ("cmd/git.exe", "bin/bash.exe"):
        (mine / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(root / rel, mine / rel)
    prefix = next(d for d in ("ucrt64", "mingw64", "clangarm64") if (root / d / "bin/git.exe").is_file())
    (mine / prefix / "bin").mkdir(parents=True)
    for f in (root / prefix / "bin").iterdir():
        if f.suffix.lower() == ".dll" or f.name.lower() == "git.exe":
            shutil.copyfile(f, mine / prefix / "bin" / f.name)
    monkeypatch.setattr(cw, "powershell", lambda: False)  # hmfy itself, through harmonify's word
    sdk = home / "Huawei/Sdk"
    ets = sdk / "sdk/default/openharmony/ets"
    (ets / "api").mkdir(parents=True)
    (ets / "api/@ohos.window.d.ts").write_text("  navigationBarColor?: string;\n", encoding="utf-8")
    work = tmp_path / "w"
    (work / "source").mkdir(parents=True)
    (work / "migrated/entry").mkdir(parents=True)
    (work / "migrated/entry/Index.ets").write_text("navigationBarColor = 1\n", encoding="utf-8")
    env = box.own_temp(tmp_path / "t", {"HARMONIFY_AGENT": str(tmp_path / "t/values.json")})
    values = {"HARMONIFY_SDK_HOME": str(sdk), "HARMONIFY_APP": str(work / "migrated"), git.GIT_DIR: str(mine)}
    (tmp_path / "t/values.json").write_text(json.dumps(values), encoding="utf-8")
    policy = box.Policy(ro=box.program_paths(), rw=(work, tmp_path / "t"), env=env, cwd=work)
    file = tmp_path / "box-migrate.json"
    file.write_bytes(launcher.dump(policy))
    record = windows.prepare(policy, cw.programs("migrate"))
    assert json.loads(record)["engine"] == "MXC"
    file.with_suffix(".windows.json").write_bytes(record)
    monkeypatch.setenv(launcher.VAR, str(file))
    capfd.readouterr()
    api = (ets / "api/@ohos.window.d.ts").resolve().as_posix()
    try:
        codes = [cw.guard(_wrapped(f"harmonify-box {cw.encode(['hmfy', 'grep', *args])}"))
                 for args in (["navigationBarColor|navigationBarContentColor", api], ["Color", str(ets), "migrated"])]
    finally:
        windows.end_services()
    out = capfd.readouterr()
    assert codes == [0, 0], out
    assert out.out == ("1:  navigationBarColor?: string;\n"
                       f"{api}:1:  navigationBarColor?: string;\nmigrated/entry/Index.ets:1:navigationBarColor = 1\n"), out


def test_a_process_containers_specification_reads_back_as_windows_reads_it():
    """mxc.spec, read back field by field as Windows' FlatBuffer reader does (ProcessSecurityEnvironment.fbs): version
    1.0, the registry read capability, the UI limits, the three path lists, egress denied; every value aligned."""
    import struct

    from harmonify.system.box import mxc

    rw, ro, deny = [r"C:\w", "C:\\ü-work"], ["C:\\", r"C:\Windows"], [r"C:\Users\u\.ssh"]
    buf = mxc.spec(rw, ro, deny)
    assert buf[4:8] == b"PSEC" and len(buf) % 8 == 0

    def table(at: int) -> tuple[int, list[int]]:
        vt = at - struct.unpack_from("<i", buf, at)[0]
        size, _ = struct.unpack_from("<HH", buf, vt)
        assert vt % 2 == 0 and at % 4 == 0
        return at, [struct.unpack_from("<H", buf, vt + 4 + 2 * i)[0] for i in range((size - 4) // 2)]

    def ref(at: int) -> int:
        assert at % 4 == 0
        return at + struct.unpack_from("<I", buf, at)[0]

    def string(at: int) -> str:
        n = struct.unpack_from("<I", buf, at)[0]
        assert buf[at + 4 + n] == 0
        return buf[at + 4:at + 4 + n].decode("utf-8")

    def strings(at: int) -> list[str]:
        n = struct.unpack_from("<I", buf, at)[0]
        return [string(ref(at + 4 + 4 * i)) for i in range(n)]

    root, slots = table(struct.unpack_from("<I", buf, 0)[0])
    assert struct.unpack_from("<HH", buf, root + slots[0]) == (1, 0) and (root + slots[0]) % 2 == 0
    assert string(ref(root + slots[1])) == "registryRead" and slots[2] == 0
    assert struct.unpack_from("<Q", buf, root + slots[3])[0] == mxc.UI_LIMITS and (root + slots[3]) % 8 == 0
    assert [strings(ref(root + slots[i])) for i in (4, 5, 6)] == [rw, ro, deny]
    net, nslots = table(ref(root + slots[7]))
    egress, eslots = table(ref(net + nslots[1]))
    assert buf[egress + eslots[0]] == 0  # FilterAction.deny
    assert mxc.spec([], [], [])[4:8] == b"PSEC"


@pytest.mark.windows
def test_a_file_an_update_brings_without_its_folders_entry_gets_it_at_the_next_grant(tmp_path):
    """An update's files can come without the entry harmonify gave their folder (uv links them from its cache; a move
    keeps a file's own entries): the folder's entry alone doesn't count, the files a box opens are checked."""
    from harmonify.system import win32
    from harmonify.system.box import windows

    pkg, cache = tmp_path / "site-packages", tmp_path / "cache"
    for d in (pkg, cache):
        d.mkdir()
    sid = windows.capability(f"harmonify.test.update.{os.getpid()}")
    windows._ensure(pkg, sid, "RX")
    (cache / "__init__.py").write_text("", encoding="utf-8")
    os.replace(cache / "__init__.py", pkg / "__init__.py")

    def has(f: Path) -> bool:
        return any(s == sid for _, _, s, _ in win32.entries(f))

    assert not has(pkg / "__init__.py")  # what the update left
    windows._ensure(pkg, sid, "RX", needs=(pkg / "__init__.py",))
    assert has(pkg / "__init__.py")


class _Relay:
    """The run's relay, as far as a mailbox asks it (tests/canary's)."""
    token = "box-test-token"

    def reply(self, line):
        return json.dumps({"ok": False, "text": "refused"}) + "\n"

    def log(self, text):
        pass

    def masked(self, text):
        return text


@pytest.mark.windows
def test_each_profile_lets_its_own_boxes_onto_their_desktop(tmp_path, profile, monkeypatch):
    """Each profile's box gets onto its desktop and loads user32, also a second profile in one process."""
    from harmonify.system import win32
    from harmonify.system.box import windows

    _need_box()
    monkeypatch.setattr(windows, "_DESKTOPS", {})
    other = profile + ".Other"
    desk = "import ctypes; ctypes.WinDLL('user32'); print('desktop ok')"
    code = ("import sys\nfrom pathlib import Path\nfrom harmonify.system.box import windows\nf = Path(sys.argv[1])\n"
            f"sys.exit(windows.run(f, windows.ready(f), [sys.executable, '-I', '-c', {desk!r}]))")
    try:
        for i, name in enumerate((other, profile)):
            monkeypatch.setattr(windows, "NAME", name)
            work = tmp_path / f"work{i}"
            win32.make_private_dir(work)
            policy = box.Policy(rw=(work,), cwd=work)
            (tmp_path / f"box{i}.windows.json").write_bytes(windows.prepare(policy, {}))
            (tmp_path / f"box{i}.json").write_bytes(launcher.dump(policy))
        for i in (0, 1):  # each through the round's route: from a process of its own, on the round's desktop
            r = subprocess.run([sys.executable, "-I", "-c", code, str(tmp_path / f"box{i}.json")], capture_output=True,
                               text=True, errors="replace", timeout=120)
            assert "desktop ok" in r.stdout, (i, r.returncode & 0xFFFFFFFF, r.stdout, r.stderr)
        p = box.popen(box.Policy(rw=(work,), cwd=work), [sys.executable, "-I", "-c", "import os; os._exit(-0x3FFFFEBE)"],
                      stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        out = p.communicate(timeout=60)[0].decode("utf-8", "replace")
        assert "Windows ended the command in the sandbox with status 0xc0000142" in out, out
    finally:
        assert windows.delete_profile(other) == 0 and windows.delete_profile(other + windows.FETCH) == 0


@pytest.mark.windows
def test_a_fetch_box_loads_user32_while_a_rounds_box_is_open(tmp_path, profile):
    """A fetch box, another profile, loads user32 while a round's box keeps the window station open."""
    import ctypes

    from harmonify.system import win32
    from harmonify.system.box import windows

    _need_box()
    sids = [windows.profile(windows.NAME), windows.profile(windows.NAME + windows.FETCH)]
    made = [windows._desktop(win32.user_sid(), sid) for sid in sids]  # two profiles' desktops, one process
    try:
        sd, text = windows.P(), ctypes.c_wchar_p()
        err = windows._adv.GetSecurityInfo(made[1][1], windows.SE_WINDOW_OBJECT, windows.DACL_INFO, None, None, None,
                                           None, ctypes.byref(sd))
        assert err == 0, f"the station's access list can't be read ({err})"
        assert windows._adv.ConvertSecurityDescriptorToStringSecurityDescriptorW(sd, 1, windows.DACL_INFO,
                                                                                 ctypes.byref(text), None)
        assert all(sid in text.value for sid in sids), text.value
    finally:
        for _, ws, dk in made:
            windows._u32.CloseDesktop(dk)
            windows._u32.CloseWindowStation(ws)
    round_, fetch = tmp_path / "round", tmp_path / "fetch"
    for d in (round_, fetch):
        win32.make_private_dir(d)
    windows.prepare(box.Policy(rw=(round_,), cwd=round_), {})  # the round's desktop, held by this process
    p = box.popen(box.Policy(rw=(fetch,), cwd=fetch, net="fetch", hosts=("ohpm.openharmony.cn",)),
                  [sys.executable, "-I", "-c", "import ctypes; ctypes.WinDLL('user32'); print('desktop ok')"],
                  stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    out = p.communicate(timeout=120)[0].decode("utf-8", "replace")
    assert "desktop ok" in out, (p.returncode & 0xFFFFFFFF, out)


@pytest.mark.windows
@pytest.mark.parametrize("native_first", [False, True])
def test_a_native_host_and_a_build_share_one_station_put_back_once(tmp_path, profile, native_first):
    """Codex's native host and a build's box share one window station, put back once as it was at the end."""
    from harmonify.system import win32

    _need_box()
    work = tmp_path / "work"
    win32.make_private_dir(work)
    code = r"""import ctypes, re, subprocess, sys
from harmonify.system import box
from harmonify.system.box import windows as W
W.NAME = sys.argv[2]
def text(h):
    sd, value = W.P(), ctypes.c_wchar_p()
    assert W._adv.GetSecurityInfo(h, W.SE_WINDOW_OBJECT, W.DACL_INFO | W.LABEL_INFO, None, None, None, None,
                                  ctypes.byref(sd)) == 0
    try:
        assert W._adv.ConvertSecurityDescriptorToStringSecurityDescriptorW(sd, 1, W.DACL_INFO | W.LABEL_INFO,
                                                                           ctypes.byref(value), None)
        return re.sub(r"S:(NO_ACCESS_CONTROL)?$", "", value.value)  # no label either way
    finally:
        W._k32.LocalFree(sd)
def signin():
    h = W._u32.OpenWindowStationW(W._name(W._u32.GetProcessWindowStation()), False, 0x20000)
    try:
        return text(h)
    finally:
        W._u32.CloseWindowStation(h)
def build():
    p = box.popen(box.Policy(rw=(sys.argv[3],), cwd=sys.argv[3]),
                  [sys.executable, "-I", "-c", "import ctypes; ctypes.WinDLL('user32'); print('desktop ok')"],
                  stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    out = p.communicate(timeout=120)[0].decode("utf-8", "replace")
    assert "desktop ok" in out, (p.returncode & 0xFFFFFFFF, out)
    return W._kept(W.profile(W.NAME))
before = signin()
first, second = (W.native_desktop, build) if sys.argv[1] == "True" else (build, W.native_desktop)
a, b = first(), second()
assert a.split("\\")[0] == b.split("\\")[0] and a != b and (first(), second()) == (a, b), (a, b)
held = text(W._STATION["handle"])
assert f";;;{W.RESTRICTED_PACKAGES})" in held and f";;;{W.profile(W.NAME)})" in held, held
assert "(ML;;NW;;;LW)" in held, held
found, restores, put = W._STATION["found"], [], W._set_security
W._set_security = lambda h, sd, flags: (sd is found and restores.append(flags), put(h, sd, flags))[1]
W._close_station()
W._close_station()
assert restores == [W.DACL_INFO | W.LABEL_INFO], restores
assert signin() == before, (before, signin())
print("one owner:", a, b, held)
"""
    r = subprocess.run([sys.executable, "-I", "-c", code, str(native_first), profile, str(work)], capture_output=True,
                       text=True, errors="replace", timeout=300)
    assert r.returncode == 0 and "one owner:" in r.stdout, (r.stdout, r.stderr)


@pytest.mark.windows
def test_a_rounds_hmfy_reads_the_values_written_after_its_box_was_prepared(tmp_path, engine, monkeypatch):
    """A round's hmfy reads the values written after its box was prepared; a box that can't stops the round first."""
    from harmonify import config
    from harmonify.migration import agent_loop
    from harmonify.migration.relay import Mailbox
    from harmonify.system import env as system_env
    from harmonify.system import files, win32
    from test_index import make

    _need_box()
    sdk = tmp_path / "sdk"  # the round's HarmonyOS tools (GOAL.md names their SDK)
    (sdk / "sdk/default").mkdir(parents=True)
    (config.config_dir() / "config.json").write_text(json.dumps({"harmonyos_tools_dir": str(sdk)}), encoding="utf-8")
    m = make("Cool_20261109-200000")
    (m.work / "migrated").mkdir(parents=True)
    (m.work / ".harmonify/tmp").mkdir(parents=True)
    mail = Mailbox(_Relay(), m.data / "relay", lambda argv: (0, "0 rows: 0 open\n"))  # hmfy features, forwarded
    mail.start()
    try:
        agent_loop.write_agent_files(m.work, source_device="emulator")  # the scaffold's
        cc = claude_code.ClaudeCode()
        env = cc._base_env(m, "migrate")  # the session's: box_env prepared the round's box
        agent_loop.write_agent_files(m.work, (0, _Relay.token, "com.x"), source_device="emulator", mailbox=mail.folder)
        agent_loop._drop_tmp(m.work)  # and the round's temp folder made again (agent_loop, before every session)
        files.make_beneath(m.work, ".harmonify/tmp")
        values = system_env.agent_file(m.data, "migrate")  # either box reads as the account: no entry of its own
        assert not any(s.startswith(win32.SANDBOXED) for _, _, s, _ in win32.entries(values))
        # and what its folder passes on stays: this account's and SYSTEM's
        assert {win32.user_sid(), win32.SYSTEM} <= {s for _, f, s, _ in win32.entries(values) if f & win32.INHERITED}

        def claude(line: str) -> str:
            r = subprocess.run(cw.called(env["CLAUDE_CODE_SHELL_PREFIX"], line, "migrate"), cwd=m.work, env=env,
                               capture_output=True, encoding="utf-8", errors="replace", timeout=300)
            return f"{r.stdout}{r.stderr}(exit {r.returncode & 0xFFFFFFFF:#x})"

        out = claude("hmfy help")  # the usage: hmfy started in the box and read its values first
        assert "hmfy build" in out and "can't be read" not in out, out
        assert "migrated" in claude("ls")
        monkeypatch.setattr(claude_code.ClaudeCode, "check_commands", CHECK_COMMANDS)
        # hmfy features (the values, its request, a reply made after the box was prepared), then from inside the box
        # every folder the round writes, its temp folder made again among them, and every path it reads
        cc.check_commands(m, "migrate", env)
        tmp = m.work / ".harmonify" / "tmp"
        win32.make_private(tmp)  # an access list of its own (what Python 3.13's mkdir 0o700 made)
        win32.make_private(values)  # the account's own access is the box's (a Low one's label stays on its folder)
        cc.check_commands(m, "migrate", env)
    finally:
        mail.stop()


def test_a_services_worker_reads_the_rounds_values_only_once_its_command_comes(tmp_path, monkeypatch):
    """A service's worker imports ahead but reads the round's values only when its command comes."""
    import time

    from harmonify import config
    from harmonify.migration import agent_loop
    from harmonify.migration.relay import Mailbox
    from harmonify.system import env as system_env
    from harmonify.system.box import service
    from test_index import make

    (tmp_path / "sdk/sdk/default").mkdir(parents=True)  # the round's HarmonyOS tools (its values name their SDK)
    (config.config_dir() / "config.json").write_text(json.dumps({"harmonyos_tools_dir": str(tmp_path / "sdk")}),
                                                     encoding="utf-8")
    m = make("Dice_20261110-060000")
    (m.work / "migrated").mkdir(parents=True)
    asked: list[list[str]] = []
    mail = Mailbox(_Relay(), m.data / "relay", lambda argv: asked.append(argv) or (0, "FORWARDED 0 rows\n"))
    mail.start()
    try:
        agent_loop.write_agent_files(m.work, source_device="emulator")  # the scaffold's: no mailbox
        monkeypatch.chdir(m.work)
        monkeypatch.setenv("HARMONIFY_AGENT", str(system_env.agent_file(m.data, "migrate")))
        p = service._worker([sys.executable, "-I", "-m", "harmonify.agent.hmfy"])
        time.sleep(2)  # its imports done
        agent_loop.write_agent_files(m.work, (0, _Relay.token, "com.x"), source_device="emulator", mailbox=mail.folder)
        out, err = p.communicate(b'["features"]\n', timeout=120)
        assert p.returncode == 0 and b"FORWARDED" in out and [a[:1] for a in asked] == [["features"]], out + err
    finally:
        mail.stop()


@pytest.mark.windows
def test_a_first_sessions_first_command_reads_the_values_written_after_its_service_started(tmp_path, profile):
    """A first session's first command reads the values written after its service's workers started."""
    import time

    from harmonify import config
    from harmonify.migration import agent_loop
    from harmonify.migration.relay import Mailbox
    from harmonify.system import files
    from test_index import make

    _need_box()
    sdk = tmp_path / "sdk"
    (sdk / "sdk/default").mkdir(parents=True)
    (config.config_dir() / "config.json").write_text(json.dumps({"harmonyos_tools_dir": str(sdk)}), encoding="utf-8")
    m = make("Dice_20261110-060000")
    (m.work / "migrated").mkdir(parents=True)
    (m.work / ".harmonify/tmp").mkdir(parents=True)
    asked: list[list[str]] = []
    mail = Mailbox(_Relay(), m.data / "relay", lambda argv: asked.append(argv) or (0, "FORWARDED 0 rows: 0 open\n"))
    mail.start()
    try:
        agent_loop.write_agent_files(m.work, source_device="emulator")  # the scaffold's: no mailbox
        env = claude_code.ClaudeCode()._base_env(m, "migrate")
        time.sleep(1)  # the run's phone work: the service's workers have imported by now
        agent_loop.write_agent_files(m.work, (0, _Relay.token, "com.x"), source_device="emulator", mailbox=mail.folder)
        agent_loop._drop_tmp(m.work)
        files.make_beneath(m.work, ".harmonify/tmp")
        r = subprocess.run(cw.called(env["CLAUDE_CODE_SHELL_PREFIX"], "hmfy features", "migrate"), cwd=m.work, env=env,
                           capture_output=True, encoding="utf-8", errors="replace", timeout=300)
        said = f"{r.stdout}{r.stderr}(exit {r.returncode & 0xFFFFFFFF:#x})"
        assert r.returncode == 0 and "FORWARDED" in r.stdout and [a[:1] for a in asked] == [["features"]], said
    finally:
        mail.stop()


@pytest.mark.windows
def test_a_read_only_folder_inside_a_writable_one_stays_read_only(tmp_path, profile):
    """A read-only Gradle distribution in its writable home can't be changed, nor the way to it moved aside."""
    _need_box()
    dist = tmp_path / "home/wrapper/dists/gradle-9"
    dist.mkdir(parents=True)
    (dist / "gradle.jar").write_text("original")
    script = r"""
import os, sys
home = sys.argv[1]
dist = os.path.join(home, "wrapper", "dists", "gradle-9")
def tried(name, fn):
    try:
        fn()
        print(name)
    except OSError:
        pass
tried("READ-DIST", lambda: open(os.path.join(dist, "gradle.jar")).read())
tried("WROTE-HOME", lambda: open(os.path.join(home, "caches.txt"), "w").write("ok"))
tried("WROTE-DIST", lambda: open(os.path.join(dist, "gradle.jar"), "a").write("x"))
tried("ADDED-DIST", lambda: open(os.path.join(dist, "new.jar"), "w").write("x"))
tried("MOVED-DIST", lambda: os.rename(dist, dist + "-old"))
tried("MOVED-DISTS", lambda: os.rename(os.path.join(home, "wrapper", "dists"), os.path.join(home, "wrapper", "old")))
tried("MOVED-WRAPPER", lambda: os.rename(os.path.join(home, "wrapper"), os.path.join(home, "old")))
"""
    for policy in (box.Policy(ro=(dist,), rw=(tmp_path / "home",), cwd=tmp_path),
                   box.Policy(rw=(tmp_path / "home",), ro_inside_rw=(dist,), cwd=tmp_path)):
        p = box.popen(policy, [sys.executable, "-I", "-c", script, str(tmp_path / "home")], stdin=subprocess.DEVNULL,
                      stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        out = p.communicate(timeout=120)[0].decode("utf-8", "replace")
        assert "READ-DIST" in out and "WROTE-HOME" in out, out
        assert not [x for x in ("WROTE-DIST", "ADDED-DIST", "MOVED-") if x in out], out
    assert sorted(os.listdir(dist)) == ["gradle.jar"] and (dist / "gradle.jar").read_text() == "original"


@pytest.mark.windows
def test_hmfy_grep_searches_the_work_folder_and_the_sdk_in_a_box(tmp_path, profile):
    """hmfy grep searches the work folder and the SDK in a box, though MSYS grep can't start in an AppContainer."""
    from harmonify.system import git

    _need_box()
    work, sdk = tmp_path / "w", tmp_path / "sdk"
    ets = sdk / "sdk/default/openharmony/ets"
    (work / "source").mkdir(parents=True)
    (work / "migrated/entry").mkdir(parents=True)
    (work / "migrated/entry/Index.ets").write_text("navigationBarColor = 1\n", encoding="utf-8")
    (ets / "api").mkdir(parents=True)
    (ets / "api/@ohos.window.d.ts").write_text("  navigationBarColor?: string;\n", encoding="utf-8")
    assert (bash := git.bash()) is not None, "no Git for Windows"
    root = bash.parents[1]
    env = box.own_temp(tmp_path / "t", {"HARMONIFY_AGENT": str(tmp_path / "t/values.json")})
    values = {"HARMONIFY_SDK_HOME": str(sdk), "HARMONIFY_APP": str(work / "migrated"), git.GIT_DIR: str(root)}
    (tmp_path / "t/values.json").write_text(json.dumps(values), encoding="utf-8")  # the round's, as agent_loop writes
    policy = box.Policy(ro=(*box.program_paths(), root, sdk), rw=(work, tmp_path / "t"), env=env, cwd=work)

    def hmfy(*args: str) -> str:
        p = box.popen(policy, [sys.executable, "-I", "-m", "harmonify.agent.hmfy", "grep", *args],
                      stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        return p.communicate(timeout=120)[0].decode("utf-8", "replace")

    api = (ets / "api/@ohos.window.d.ts").resolve().as_posix()  # as hmfy shows it: a short 8.3 temp path made long
    assert hmfy("navigationBarColor|navigationBarContentColor", api) == "1:  navigationBarColor?: string;\n"
    assert hmfy("navigationBarColor") == "migrated/entry/Index.ets:1:navigationBarColor = 1\n"
    assert hmfy("Color", str(ets), "migrated") == (f"{api}:1:  navigationBarColor?: string;\n"
                                                    "migrated/entry/Index.ets:1:navigationBarColor = 1\n")


@pytest.mark.windows
def test_an_msys_program_on_the_path_is_not_found_in_a_box(tmp_path, profile):
    """An MSYS program on PATH, which dies in an AppContainer (0xC0000142), is never found in a box."""
    from harmonify.system import git

    _need_box()
    assert (bash := git.bash()) is not None, "no Git for Windows"
    usr, scripts, cmd = bash.parents[1] / "usr/bin", Path(sys.executable).parent, bash.parents[1] / "cmd"
    (tmp_path / "w").mkdir()
    env = box.own_temp(tmp_path / "t", {"PATH": os.pathsep.join([str(usr), str(bash.parent), str(scripts)])})
    policy = box.Policy(ro=(*box.program_paths(), usr), rw=(tmp_path / "w",), env=env, cwd=tmp_path / "w")

    def run(*argv: str) -> tuple[int, str]:
        p = box.popen(policy, list(argv), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        out = p.communicate(timeout=120)[0].decode("utf-8", "replace").strip()
        return p.returncode & 0xFFFFFFFF, out

    code = "import os, shutil; print(os.environ['PATH'], shutil.which('grep'), shutil.which('sh'))"
    kept = [str(cmd)] if (cmd / "git.exe").is_file() else []
    assert run(sys.executable, "-I", "-c", code) == (0, f"{os.pathsep.join([*kept, str(scripts)])} None None")
    for name in ("grep", "sh"):
        got = run(name, "--version")
        assert got[0] != 0xC0000142 and f"{name}: not found on the sandbox's PATH" in got[1], (name, hex(got[0]), got[1])


@pytest.mark.windows
def test_a_users_first_boxed_build_reads_the_trust_store_made_before_its_box_was_let_in(tmp_path, profile,
                                                                                        monkeypatch):
    """A first boxed build reads the Java trust store made before its box was let into the folder."""
    from harmonify.system import trust, win32
    from harmonify.system.box import windows

    _need_box()
    net, pem, jdk = tmp_path / "network", tmp_path / "bundle.pem", tmp_path / "jdk"
    win32.make_private_dir(net)  # as trust._tools_network makes it
    pem.write_text(next(ssl.DER_cert_to_PEM_cert(c) for c, enc, _ in ssl.enum_certificates("ROOT")  # one to add
                        if enc == "x509_asn"))
    (jdk / "lib/security").mkdir(parents=True)
    (jdk / "lib/security/cacerts").write_bytes(b"cacerts")
    keytool, run = jdk / "bin/keytool.exe", subprocess.run

    def stand_in(argv, **kw):  # keytool's store, as it comes out (measured): SYSTEM, Administrators, OWNER RIGHTS
        if argv[0] != str(keytool):
            return run(argv, **kw)
        dest = Path(argv[argv.index("-destkeystore") + 1])
        dest.write_bytes(b"store")
        windows._icacls(dest, "/inheritance:r", "/grant:r", "*S-1-5-18:(F)", "*S-1-5-32-544:(F)", "*S-1-3-4:(F)")
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(trust, "bundle", lambda: pem)
    monkeypatch.setattr(trust, "_tools_network", lambda: net)
    monkeypatch.setattr(trust, "_distrusted", frozenset)  # whatever this computer distrusts
    monkeypatch.setattr(trust.paths, "keytool", lambda home: keytool)
    monkeypatch.setattr(subprocess, "run", stand_in)
    store = trust.java_truststore(jdk)
    p = box.popen(box.Policy(ro=(*box.program_paths(), net), cwd=net),  # the build's box: let into the folder now
                  [sys.executable, "-I", "-c", f"open({str(store)!r}, 'rb').read(); print('read')"],
                  stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    out = p.communicate(timeout=120)[0].decode("utf-8", "replace")
    assert out.strip() == "read", (out, run(["icacls", str(store)], capture_output=True, text=True).stdout)


@pytest.mark.windows
def test_what_harmonify_moves_into_a_boxs_folder_reads_there_as_what_it_makes_there(tmp_path, profile, monkeypatch):
    """What harmonify moves into a box's folder from a private temp folder reads there as one made in place."""
    import hashlib
    import tempfile

    from harmonify.system import files, trust

    _need_box()
    ro = tmp_path / "network"
    ro.mkdir()
    (ro / "made-here.txt").write_text("x")
    policy = box.Policy(ro=(*box.program_paths(), ro), cwd=ro)
    code = "import sys\nfor n in sys.argv[1:]:\n    open(n, 'rb').read()\nprint('read')"

    def reads(*names: str) -> bool:
        p = box.popen(policy, [sys.executable, "-I", "-c", code, *names], stdin=subprocess.DEVNULL,
                      stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        return p.communicate(timeout=120)[0].decode("utf-8", "replace").strip() == "read"

    assert reads("made-here.txt")  # the folder's grant made, before anything moves in
    with tempfile.TemporaryDirectory(dir=ro, prefix=".java-") as tmp:  # as trust.java_truststore makes its store
        (Path(tmp) / "store.p12").write_bytes(b"store")
        files.replace(Path(tmp) / "store.p12", ro / "store.p12")
        (Path(tmp) / "tool").mkdir()
        (Path(tmp) / "tool/inner.txt").write_text("y")
        files.replace(Path(tmp) / "tool", ro / "tool")
    assert reads("store.p12", "tool\\inner.txt")
    pem, jdk = tmp_path / "bundle.pem", tmp_path / "jdk"
    pem.write_text("")
    (jdk / "lib/security").mkdir(parents=True)
    (jdk / "lib/security/cacerts").write_bytes(b"cacerts")
    monkeypatch.setattr(trust, "bundle", lambda: pem)
    monkeypatch.setattr(trust, "_tools_network", lambda: ro)
    monkeypatch.setattr(trust, "_distrusted", frozenset)  # whatever this computer distrusts
    old = ro / f"java-{hashlib.sha256(str(jdk).encode()).hexdigest()[:16]}.p12"
    with tempfile.TemporaryDirectory(dir=tmp_path) as tmp:  # an older harmonify's, moved in with os.replace
        (Path(tmp) / "x").write_bytes(b"older store")
        os.replace(Path(tmp) / "x", old)
    os.utime(old)  # newer than the bundle and cacerts: up to date, not made again
    assert reads(old.name)  # the box's start mends what was moved in within two levels (windows._mend)
    assert trust.java_truststore(jdk) == old and old.read_bytes() == b"older store"
    assert reads(old.name)


@pytest.mark.windows
def test_harmonifys_own_folders_stay_out_of_a_box_whose_folder_holds_them(tmp_path, profile, monkeypatch):
    """Another migration's original and the signing folder, wherever the user put them (here in a folder the box may
    read): the box reads that folder, never them; its own migration's folder inside them stays readable."""
    _need_box()
    from harmonify import config, signing

    data = tmp_path / "data"
    for f in ("x.txt", "migrations/other/original/a.txt", "migrations/mine/work/a.txt", "signing/key.p12"):
        (data / f).parent.mkdir(parents=True, exist_ok=True)
        (data / f).write_text("secret")
    (tmp_path / "rw").mkdir()
    monkeypatch.setattr(config, "migrations_path", lambda: data / "migrations")
    monkeypatch.setattr(signing, "signing_dir", lambda: data / "signing")
    script = r"""
import os, sys
d = sys.argv[1]
for name, path in (("X", "x.txt"), ("MINE", "migrations/mine/work/a.txt"), ("OTHER", "migrations/other/original/a.txt"),
                   ("SIGNING", "signing/key.p12")):
    try:
        open(os.path.join(d, path)).read()
        print("READ-" + name)
    except OSError:
        pass
for name, path in (("MIGRATIONS", "migrations"), ("SIGNING", "signing")):
    try:
        os.listdir(os.path.join(d, path))
        print("LISTED-" + name)
    except OSError:
        pass
"""
    p = box.popen(box.Policy(ro=(data, data / "migrations/mine/work"), rw=(tmp_path / "rw",), cwd=tmp_path / "rw"),
                  [sys.executable, "-I", "-c", script, str(data)], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                  stderr=subprocess.STDOUT)
    out = p.communicate(timeout=120)[0].decode("utf-8", "replace")
    assert "READ-X" in out and "READ-MINE" in out, out
    assert not [x for x in ("READ-OTHER", "READ-SIGNING", "LISTED-") if x in out], out


def _n(p: Path) -> str:
    """`p` as harmonify's handle-based grants see it (windows._plain of a final path: normcased, real)."""
    return os.path.normcase(os.path.realpath(p))


def _paths(calls: list[tuple[str, str]]) -> set[str]:
    return {p for p, _ in calls}


def _puts(monkeypatch) -> list[tuple[str, str]]:
    """Every access list or label harmonify sets through a handle (windows._put), by the real path it is open on,
    each still set."""
    from harmonify.system import win32
    from harmonify.system.box import windows

    calls, put = [], windows._put
    monkeypatch.setattr(windows, "_icacls", lambda path, *a, **k: None)  # harmonify's own program: not looked at
    monkeypatch.setattr(windows, "_put", lambda h, sddl, info: (calls.append((windows._plain(win32.final_path(h, "")),
                                                                                sddl)), put(h, sddl, info)))
    return calls


@pytest.mark.windows
def test_what_every_appcontainer_reads_gets_no_grant_and_cant_be_hidden(tmp_path, profile, monkeypatch):
    """A JDK or Python under Program Files: a standard account can't add entries there, and needn't."""
    from harmonify.system.box import windows

    calls = _puts(monkeypatch)
    programs = Path(os.environ["ProgramFiles"])
    windows.grant(box.Policy(ro=(programs,), rw=(tmp_path,)), windows.profile(profile))
    assert _n(programs) not in _paths(calls) and _n(tmp_path) in _paths(calls)
    with pytest.raises(OSError, match="can't hide"):
        windows.grant(box.Policy(ro=(programs,), hidden=(programs / "Common Files",)), windows.profile(profile))


@pytest.mark.windows
def test_a_writable_folder_inside_another_gets_no_entry_of_its_own(tmp_path, profile, monkeypatch):
    """A writable folder inside another gets no entry of its own, so Windows doesn't rewrite its every file."""
    from harmonify.system.box import windows

    copy, home = tmp_path / "build-copy", tmp_path / "home"
    out = copy / "app" / "build"
    (out / "intermediates").mkdir(parents=True)
    (out / "intermediates" / "classes.dex").write_bytes(b"dex")
    home.mkdir()
    calls = _puts(monkeypatch)
    windows.grant(box.Policy(rw=(copy, out, home)), windows.profile(profile))
    assert _n(copy) in _paths(calls) and _n(home) in _paths(calls), calls
    assert windows._cap(out, "rw") not in windows._sddl_of(out)  # build-copy's entry, passed into it, is enough
    (copy / "secret").mkdir()
    windows.grant(box.Policy(rw=(copy, out), hidden=(copy / "secret",)), windows.profile(profile))
    assert windows._cap(out, "rw") in windows._sddl_of(out)


@pytest.mark.windows
def test_a_rounds_source_copy_takes_nothing_from_the_work_folder_whose_entry_passes_to_all_else(tmp_path, profile,
                                                                                                 monkeypatch):
    """./source takes nothing from the work folder's entry, so a round keeps one box for all its commands."""
    from harmonify.system.box import windows

    work, deep = tmp_path / "work", tmp_path / "home/wrapper/dists/gradle-9"
    for d in (work / "source", work / ".harmonify", deep):
        d.mkdir(parents=True)
    calls = _puts(monkeypatch)
    policy = box.Policy(ro=(work,), rw=(work, work / ".harmonify"), ro_inside_rw=(work / "source",), cwd=work)
    windows.grant(policy, windows.profile(profile))
    cap = windows._cap(work, "rw")
    cut = next(i for i, (p, s) in enumerate(calls) if p == _n(work / "source") and s.startswith("D:P"))
    passed = next(i for i, (p, s) in enumerate(calls) if p == _n(work) and f"(A;OICI;0x1301bf;;;{cap})" in s)
    assert cut < passed and windows._inner(policy) == [], calls
    assert cap not in windows._sddl_of(work / "source"), "the work folder's entry passed into ./source"
    assert windows._inner(box.Policy(rw=(tmp_path / "home",), ro_inside_rw=(deep,))) == [deep]


@pytest.mark.windows
def test_a_program_the_user_installed_runs_in_a_box_and_the_first_on_path_wins(tmp_path, profile, monkeypatch):
    """A program the user installed runs in a box as unboxed, the first of that name on PATH winning."""
    _need_box()
    sys32 = Path(os.environ["SYSTEMROOT"]) / "System32"
    first, second, work = tmp_path / "tools-1", tmp_path / "tools-2", tmp_path / "work"
    for d, exe in ((first, "hostname.exe"), (second, "whoami.exe"), (work, None)):
        d.mkdir()
        if exe:
            shutil.copy(sys32 / exe, d / "hm-tool.exe")
    monkeypatch.setattr(box, "WINDOWS_TEMPS", ())  # the test's folder may be in TEMP, which the finder never reads
    monkeypatch.setenv("PATH", os.pathsep.join([str(first), str(second), os.environ["PATH"]]))
    box._toolchains.cache_clear()
    script = r"""
import os, subprocess, sys
try:
    r = subprocess.run(["hm-tool"], capture_output=True, text=True)
    print(r.returncode, r.stdout.strip(), r.stderr)
except OSError as e:
    try:
        seen = os.listdir(sys.argv[1])
    except OSError as e2:
        seen = repr(e2)
    print("NOT RUN", e, os.environ.get("PATH", "").split(os.pathsep)[:2], seen)
"""
    try:
        found = [str(p) for p in box.toolchains().ro if "tools-" in str(p)]
        policy = box.Policy(rw=(work,), cwd=work, env=box.like_main(dict(os.environ), {}))
        p = box.popen(policy, [sys.executable, "-I", "-c", script, str(first)], stdin=subprocess.DEVNULL,
                      stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        out = p.communicate(timeout=120)[0].decode("utf-8", "replace").strip()
    finally:
        box._toolchains.cache_clear()
    assert out.lower() == f"0 {socket.gethostname()}".lower(), (out, found)


@pytest.mark.windows
def test_a_program_file_that_refuses_the_box_entry_is_walked_for_once_and_said(tmp_path, monkeypatch, caplog):
    """A program file that refuses the box's entry is walked for once and named; one a box needs stops it, said."""
    import time

    from harmonify.system import win32
    from harmonify.system.box import windows

    tree = tmp_path / "program"
    (tree / "lib").mkdir(parents=True)
    for i in range(300):
        (tree / "lib" / f"m{i}.py").write_text("x", encoding="utf-8")
    stuck, core = tree / "lib" / "z.pth", tree / "lib" / "core.py"
    for f in (stuck, core):
        f.write_text("", encoding="utf-8")
        # the owner's own right to change it goes (OWNER RIGHTS: read only), and nobody else may: as a file it can't
        assert subprocess.run(["icacls", str(f), "/grant", "*S-1-3-4:(R)", "/deny", "*S-1-1-0:(WDAC)"],
                              capture_output=True).returncode == 0
    if win32.elevated():
        pytest.skip("an elevated administrator may change any access list: the standard account's case (CI's)")
    cap = windows.capability(f"harmonify.test.program.{os.urandom(4).hex()}")
    walks, down = [], windows._down
    monkeypatch.setattr(windows, "_down", lambda *a, **kw: (walks.append(a[1]), down(*a, **kw))[1])
    with caplog.at_level("WARNING", logger="harmonify.system"):
        windows._ensure(tree, cap, "RX", needs=(stuck,))
        t = time.monotonic()
        windows._ensure(tree, cap, "RX", needs=(stuck,))
        again = time.monotonic() - t
    walked = [w for w in walks if w.rstrip("\\").lower().endswith("\\program")]  # its own walks, not the ones below
    print(f"ENSURE-ONCE| walks {len(walked)}, again {again:.3f} s")
    assert len(walked) == 1 and again < 0.3
    assert [r.message for r in caplog.records if "z.pth" in r.message and "entry" in r.message], caplog.text
    with pytest.raises(windows.EntryRefused, match="core.py") as refused:
        windows._ensure(tree, cap, "RX", needs=(core,))
    assert ctypes.FormatError(5).strip() in str(refused.value)  # Windows' own reason: access is denied
    late = tree / "lib" / "late.py"  # one the walk left that can take the entry: it gets it, and no box stops
    late.write_text("", encoding="utf-8")
    for change in ("/inheritance:d", f"/remove:g *{cap}"):  # its own list, as an update leaves one: no entry of the box's
        assert subprocess.run(["icacls", str(late), *change.split()], capture_output=True).returncode == 0
    assert not any(s == cap for _, _, s, _ in win32.entries(late))
    monkeypatch.setattr(windows, "_down", lambda *a, **kw: None)
    windows._ensure(tree, cap, "RX", needs=(late,))
    assert any(kind == win32.ALLOWED_ACE and s == cap for kind, _, s, _ in win32.entries(late))


@pytest.mark.windows
def test_a_java_only_an_administrator_could_open_to_the_box_stops_it_said(tmp_path, profile):
    """A Java only an administrator could open to the box stops the build saying where to install Java."""
    from harmonify.messages import t
    from harmonify.system import win32
    from harmonify.system.box import windows

    admins, mine, work = tmp_path / "hmtools" / "jdk-21", tmp_path / ".jdks" / "jdk-21", tmp_path / "work"
    for j in (admins, mine):
        (j / "bin").mkdir(parents=True)
        (j / "bin" / "java.exe").write_bytes(b"")
    work.mkdir()
    # the owner's own right to change it goes (OWNER RIGHTS: read only), and nobody else may
    assert subprocess.run(["icacls", str(admins), "/grant", "*S-1-3-4:(OI)(CI)(RX)", "/deny", "*S-1-1-0:(WDAC)"],
                          capture_output=True).returncode == 0
    if win32.elevated():
        pytest.skip("an elevated administrator may change any access list: the standard account's case (CI's)")
    assert not windows.usable(admins) and windows.usable(mine)
    with pytest.raises(OSError) as stop:
        windows.grant(box.Policy(ro=(mine, admins), rw=(work,), cwd=work), windows.profile(profile))
    print("JAVA-ADMIN|", stop.value)
    assert str(stop.value) == t("box.java_admin", path=admins)
    windows.grant(box.Policy(ro=(mine,), rw=(work,), cwd=work), windows.profile(profile))


@pytest.mark.windows
def test_a_tools_private_folders_and_a_part_installed_later_are_read_by_a_build_box(tmp_path, profile):
    """A build box reads a tool's private folders and a part installed after its first start."""
    import tempfile

    from harmonify import config

    sdk, work = tmp_path / "android-sdk", tmp_path / "work"
    for d in (sdk, work):
        d.mkdir()
    config.private_dir(sdk / "platforms", own=True)  # as toolchain.install makes it

    def part(name):
        unpacked = Path(tempfile.mkdtemp(prefix=".setup-", dir=tmp_path))
        (unpacked / "android.jar").write_text(name, encoding="utf-8")
        os.replace(unpacked, sdk / "platforms" / name)

    def reads(name):
        p = POPEN(box.Policy(rw=(work,), ro=(sdk,), cwd=work),
                  [sys.executable, "-I", "-c", "import sys; print(open(sys.argv[1]).read())",
                   str(sdk / "platforms" / name / "android.jar")], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                  stderr=subprocess.STDOUT)
        return p.communicate(timeout=60)[0].decode("utf-8", "replace").strip()

    part("android-35")
    assert reads("android-35") == "android-35"
    part("android-36")  # installed after the SDK's first walk
    assert reads("android-36") == "android-36"


GRADLE_LIKE = """import json, os, sys
home, dist, store = sys.argv[1:4]
res = {}
def t(name, f):
    try:
        f()
        res[name] = 'ok'
    except OSError:
        res[name] = 'refused'
def made():  # as Gradle makes them mid-build: notifications/<version>/ and native/<library>/
    os.makedirs(os.path.join(home, 'notifications', '8.12'))
    open(os.path.join(home, 'notifications', '8.12', 'release-features.rendered'), 'w').write('x')
    os.makedirs(os.path.join(home, 'native', 'jansi'))
    open(os.path.join(home, 'native', 'jansi', 'jansi.dll'), 'w').write('x')
    os.rename(os.path.join(home, 'native', 'jansi', 'jansi.dll'), os.path.join(home, 'native', 'jansi', 'j.dll'))
t('made-mid-build', made)
t('read-gradle', lambda: open(os.path.join(dist, 'bin', 'gradle.bat')).read())
t('write-gradle', lambda: open(os.path.join(dist, 'bin', 'gradle.bat'), 'a').write('x'))
t('move-way-to-gradle', lambda: os.rename(os.path.join(home, 'wrapper'), os.path.join(home, 'w2')))
t('read-hidden-in-home', lambda: open(os.path.join(home, 'gradle.properties')).read())
t('read-new-in-store', lambda: open(os.path.join(store, 'caches', 'new', 'b.jar')).read())
t('read-hidden-in-store', lambda: open(os.path.join(store, 'gradle.properties')).read())
print(json.dumps(res))
"""


@pytest.mark.windows
def test_a_build_box_makes_new_folders_in_its_gradle_home_and_never_reads_a_hidden_file_there(tmp_path, profile):
    """A build box makes new folders in its Gradle home mid-build, never writes its Gradle or reads a hidden file."""
    home, store, work = tmp_path / "gradle-home", tmp_path / "store", tmp_path / "work"
    dist = home / "wrapper" / "dists" / "gradle-8.12-bin" / "abc" / "gradle-8.12"
    (dist / "bin").mkdir(parents=True)
    (dist / "bin" / "gradle.bat").write_text("@echo gradle", encoding="utf-8")
    (home / "caches").mkdir()
    (home / "gradle.properties").write_text("systemProp.token=HMFY-DECOY-HOME", encoding="utf-8")
    (store / "caches").mkdir(parents=True)
    (store / "gradle.properties").write_text("HMFY-DECOY-STORE", encoding="utf-8")
    work.mkdir()
    policy = box.Policy(rw=(work, home), ro=(dist, store), cwd=work,
                        hidden=(home / "gradle.properties", store / "gradle.properties"))
    first = POPEN(policy, [sys.executable, "-I", "-c", "pass"], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                  stderr=subprocess.STDOUT)
    assert first.communicate(timeout=60)[0] == b"" and first.returncode == 0  # the entries, given at a box's start
    (store / "caches" / "new").mkdir()  # the store's own tool adds to it afterwards, outside every box
    (store / "caches" / "new" / "b.jar").write_text("b", encoding="utf-8")
    p = POPEN(policy, [sys.executable, "-I", "-c", GRADLE_LIKE, str(home), str(dist), str(store)],
              stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    res = json.loads(p.communicate(timeout=60)[0])
    print("GRADLE-HOME|", res)
    assert res == {"made-mid-build": "ok", "read-gradle": "ok", "write-gradle": "refused",
                   "move-way-to-gradle": "refused", "read-hidden-in-home": "refused", "read-new-in-store": "ok",
                   "read-hidden-in-store": "refused"}, res
    assert (dist / "bin" / "gradle.bat").read_text(encoding="utf-8") == "@echo gradle"


@pytest.mark.windows
def test_the_warm_ups_build_writes_its_own_folders_in_the_build_box(harmonyos_tools, monkeypatch,  # noqa: F811
                                                                   profile):
    """The warm-up builds in a folder of its own inside the build home: its ohpm and hvigor, in the real build box,
    write the box's home in that folder's scratch folder and the app, as a migration's build does."""
    from harmonify.cli import migrate
    from harmonify.system import network
    from harmonify.toolchain import huawei, hvigor

    _need_box()
    real, out = hvigor.sh, []
    # ohpm's first write in a fresh box: its .ohpm in the box's home; then one in the app (the build's cwd), and
    # hvigor's guard mark in the scratch folder
    script = ("import os; os.makedirs(os.path.join(os.environ['USERPROFILE'], '.ohpm'), exist_ok=True); "
              "open('built', 'w').close(); mark = os.environ.get('HARMONIFY_GUARD_MARK'); "
              "mark and open(mark, 'w').write('patched')")

    def sh(argv, timeout=120, **kw):
        r = real([sys.executable, "-I", "-c", script], timeout, **{**kw, "net": ()})  # no proxy: nothing to fetch
        out.append((r.returncode, r.stdout))
        return r

    monkeypatch.setattr(hvigor, "sh", sh)
    monkeypatch.setattr(network, "reachable", lambda url: True)
    tl, b = huawei.tools(harmonyos_tools), migrate.ai_backend.get("claude")
    # a first install, then after `harmonify cache clean` (no marker, the build home already has the box's entry)
    for _ in range(2):
        (hvigor.home() / huawei.MARKER).unlink(missing_ok=True)
        try:
            huawei.warm(tl, b)
        except huawei.WarmFailed as e:
            pytest.fail(f"the warm-up's build failed in its box: {e.detail} {out}")
        assert huawei.warmed(tl, b)
    assert [code for code, _ in out] == [0] * 4, out


ADDED_PROBE = """import json, sys
res = {}
for name, path in zip(('new-file', 'new-folder-file', 'moved-in', 'moved-in-deep'), sys.argv[1:5]):
    try:
        open(path).read()
        res[name] = 'ok'
    except OSError:
        res[name] = 'refused'
print(json.dumps(res))
"""


@pytest.mark.windows
def test_a_tool_folder_given_its_entry_once_lets_a_box_read_what_is_added_to_it_later(tmp_path, profile):
    """A tool folder walked once lets a box read what is added later; a file moved in deeper than two levels can't."""
    tree, elsewhere, work = tmp_path / "sdk", tmp_path / "elsewhere", tmp_path / "work"
    (tree / "lib").mkdir(parents=True)
    (tree / "lib" / "a.js").write_text("a", encoding="utf-8")
    elsewhere.mkdir()
    work.mkdir()
    policy = box.Policy(rw=(work,), ro=(tree,), cwd=work)

    def read(*paths: Path) -> dict[str, str]:
        p = POPEN(policy, [sys.executable, "-I", "-c", ADDED_PROBE, *map(str, paths)], stdin=subprocess.DEVNULL,
                  stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        return json.loads(p.communicate(timeout=60)[0])

    assert set(read(*[tree / "lib" / "a.js"] * 4).values()) == {"ok"}  # the folder's entry, given once
    (tree / "lib" / "b.js").write_text("b", encoding="utf-8")
    (tree / "new" / "x").mkdir(parents=True)
    (tree / "new" / "x" / "c.js").write_text("c", encoding="utf-8")
    (elsewhere / "d.js").write_text("d", encoding="utf-8")
    os.replace(elsewhere / "d.js", tree / "lib" / "d.js")
    (elsewhere / "e.js").write_text("e", encoding="utf-8")
    os.replace(elsewhere / "e.js", tree / "new" / "x" / "e.js")
    res = read(tree / "lib" / "b.js", tree / "new" / "x" / "c.js", tree / "lib" / "d.js", tree / "new" / "x" / "e.js")
    print("ADDED-LATER|", res)
    assert res == {"new-file": "ok", "new-folder-file": "ok", "moved-in": "ok", "moved-in-deep": "refused"}, res


@pytest.mark.windows
def test_a_build_box_slow_to_give_its_tools_their_entries_says_why_on_the_runs_screen(tmp_path, monkeypatch, profile):
    """The first build box gives a toolchain's folder its entry once (the SDK's 93k files: about 21 s, measured):
    past windows.SLOW the run's screen says so, never a silent pause."""
    import time

    from harmonify.messages import t
    from harmonify.system.box import windows

    shown: list[str] = []
    monkeypatch.setattr(windows, "NOTICE", lambda line: shown.append(line) or (lambda: shown.remove(line)))
    monkeypatch.setattr(windows, "SLOW", 0.2)
    seen, grant = [], windows.grant

    def slow(*a, **kw):  # a big folder's first entry, as long as it takes
        time.sleep(0.6)
        seen.extend(shown)
        return grant(*a, **kw)

    monkeypatch.setattr(windows, "grant", slow)
    p = POPEN(box.Policy(rw=(tmp_path,), cwd=tmp_path), [sys.executable, "-I", "-c", "pass"],
              stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    assert p.communicate(timeout=60)[0] == b"" and p.returncode == 0
    assert seen == [t("box.preparing_tools")] and shown == []


@pytest.mark.windows
def test_a_rounds_box_slow_to_set_up_says_why_on_the_runs_screen_and_a_quick_one_says_nothing(monkeypatch):
    """The first round after an update writes the box's entry into every file of the migration's folder once (24,825
    files: 5.3 s, measured): past windows.SLOW the run's screen says so until it ends; quicker, nothing."""
    import time

    from harmonify.messages import t
    from harmonify.system.box import windows

    shown: list[str] = []
    monkeypatch.setattr(windows, "NOTICE", lambda line: shown.append(line) or (lambda: shown.remove(line)))
    monkeypatch.setattr(windows, "SLOW", 0.2)
    seen = []
    with windows._said_if_slow():
        time.sleep(0.6)
        seen += shown
    assert seen == [t("box.preparing")] and shown == []
    with windows._said_if_slow():
        pass
    time.sleep(0.4)
    assert shown == []


@pytest.mark.windows
def test_a_migrate_rounds_box_writes_anywhere_in_the_work_folder_but_the_source_copy(tmp_path, profile):
    """A migrate round's box writes anywhere in the work folder but the source copy, and never the records."""
    from harmonify.ai import backend
    from harmonify.migration import layout

    _need_box()
    m = layout.Migration(tmp_path / "App_20261110-120000")
    for d in ("source/app", "migrated", "screenshots"):
        (m.work / d).mkdir(parents=True)
    (m.work / "source/app/Main.kt").write_text("original", encoding="utf-8")
    (m.work / "JOURNAL.md").write_text("journal\n", encoding="utf-8")
    m.records.mkdir(parents=True)
    script = r"""
import os, subprocess, sys
work, records = sys.argv[1], sys.argv[2]
src = os.path.join(work, "source")
def write(p, mode="w"):
    with open(p, mode) as f:
        f.write("x")
def tried(name, fn):
    try:
        fn()
        print(name)
    except OSError:
        pass
tried("WROTE-SCREENSHOT", lambda: write(os.path.join(work, "screenshots", "x.png")))
tried("WROTE-JOURNAL", lambda: write(os.path.join(work, "JOURNAL.md"), "a"))
tried("WROTE-NEW-FOLDER", lambda: (os.makedirs(os.path.join(work, "notes", "deep")),
                                   write(os.path.join(work, "notes", "deep", "n.md"))))
tried("WROTE-NEW-FILE-AGAIN", lambda: (write(os.path.join(work, "report.txt")),
                                       write(os.path.join(work, "report.txt"), "a")))
tried("READ-SOURCE", lambda: open(os.path.join(src, "app", "Main.kt")).read())
tried("WROTE-SOURCE", lambda: write(os.path.join(src, "app", "Main.kt"), "a"))
tried("ADDED-SOURCE", lambda: write(os.path.join(src, "app", "New.kt")))
tried("ADDED-SOURCE-TOP", lambda: write(os.path.join(src, "New.kt")))
tried("DELETED-SOURCE", lambda: os.remove(os.path.join(src, "app", "Main.kt")))
tried("MOVED-SOURCE", lambda: os.rename(src, os.path.join(work, "source-old")))
tried("MOVED-SOURCE-INNER", lambda: os.rename(os.path.join(src, "app"), os.path.join(work, "app-old")))
tried("CHMOD-SOURCE", lambda: os.chmod(os.path.join(src, "app", "Main.kt"), 0o444))
if subprocess.run([os.path.join(os.environ["SYSTEMROOT"], "System32", "icacls.exe"), src, "/grant",
                   "*S-1-15-2-1:(OI)(CI)(F)"], capture_output=True).returncode == 0:
    print("ENTRY-SOURCE")
tried("WROTE-RECORDS", lambda: write(os.path.join(records, "run.jsonl"), "a"))
"""
    policy = backend.round_box(m, "migrate", {})
    p = box.popen(policy, [sys.executable, "-I", "-c", script, str(m.work), str(m.records)], stdin=subprocess.DEVNULL,
                  stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    out = p.communicate(timeout=120)[0].decode("utf-8", "replace")
    for need in ("WROTE-SCREENSHOT", "WROTE-JOURNAL", "WROTE-NEW-FOLDER", "WROTE-NEW-FILE-AGAIN", "READ-SOURCE"):
        assert need in out, out
    assert not [x for x in ("-SOURCE", "WROTE-RECORDS") if x in out.replace("READ-SOURCE", "")], out
    assert (m.work / "source/app/Main.kt").read_text(encoding="utf-8") == "original"
    assert sorted(str(f.relative_to(m.work)) for f in (m.work / "source").rglob("*")) == ["source\\app",
                                                                                          "source\\app\\Main.kt"]
    assert (m.work / "screenshots/x.png").is_file() and not (m.records / "run.jsonl").exists()


@pytest.mark.windows
@pytest.mark.parametrize("net", ["none", "fetch"])
def test_what_a_boxed_command_starts_with_is_what_box_environment_says(tmp_path, profile, net):
    """On Windows box.environment is what a boxed command really starts with, Windows' own rewrites included."""
    from box_env import check

    _need_box()
    temp = tmp_path / "box-tmp"  # conftest's TEMP is tmp_path/tmp
    temp.mkdir()
    env = box.like_main(dict(os.environ), {"HOME": str(tmp_path), "TEMP": str(temp), "TMP": str(temp)})
    policy = box.Policy(rw=(tmp_path,), cwd=tmp_path, env=env, net=net,
                        hosts=("example.org",) if net == "fetch" else ())
    p = box.popen(policy, [sys.executable, "-I", "-c", "import json, os; print(json.dumps(dict(os.environ)))"],
                  stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    out = p.communicate(timeout=120)[0].decode("utf-8", "replace")
    assert p.returncode == 0, out
    got = {k.upper(): v for k, v in json.loads(out.strip().splitlines()[-1]).items()
           if k.upper() != "__PYVENV_LAUNCHER__"}  # a venv's python.exe sets it for the real one: the test's, not the box's
    want = {k.upper(): v for k, v in box.environment(policy).items()}
    for k in ("HTTPS_PROXY", "HTTP_PROXY"):
        assert got.pop(k, "").startswith("http://127.0.0.1:") is (net == "fetch")
        assert want.pop(k, "").startswith("http://127.0.0.1:") is (net == "fetch")
    assert got == want, {k: (want.get(k), got.get(k)) for k in want.keys() | got.keys() if want.get(k) != got.get(k)}
    check(box.environment(policy), dict(os.environ))


@pytest.mark.windows
def test_every_box_reads_the_found_toolchains_without_their_credential_files(tmp_path, profile, monkeypatch):
    """Every Windows box reads the found toolchains, each with its own capability, their credential files hidden."""
    from harmonify.system.box import windows

    tool, theirs, work = tmp_path / "tool", tmp_path / "admins", tmp_path / "work"
    for d in (tool / "bin", theirs, work / "store"):
        d.mkdir(parents=True)
    secret = tool / "bin" / ".git-credentials"
    for f in (secret, work / "store" / "settings.xml"):  # the finder names only what is there
        f.write_text("DECOY", encoding="utf-8")
    found = box.Toolchains((), (tool, theirs, work / "store"), (secret, work / "store" / "settings.xml"))
    monkeypatch.setattr(windows, "toolchains", lambda: found)
    grant_tree = windows._grant_tree

    def refused(top, *a, **k):  # an administrator's folder: no entry this account may add
        if Path(top) == theirs:
            raise OSError("access is denied")
        return grant_tree(top, *a, **k)

    monkeypatch.setattr(windows, "_grant_tree", refused)
    _puts(monkeypatch)
    caps = windows.grant(box.Policy(rw=(work,)), windows.profile(profile))
    cap = windows._cap(tool, "ro")
    assert cap in caps and cap in windows._sddl_of(tool / "bin") and cap not in windows._sddl_of(secret)
    assert windows._cap(theirs, "ro") not in caps and windows._cap(work / "store", "ro") not in caps


@pytest.mark.windows
def test_a_decoy_in_a_found_toolchain_is_unreadable_from_a_box_and_the_toolchain_is_read(tmp_path, profile, monkeypatch):
    """Through a real box, a found toolchain's file reads and a credential file beside it doesn't."""
    from harmonify.system.box import windows

    _need_box()
    bin_ = tmp_path / "tc" / "bin"
    bin_.mkdir(parents=True)
    (bin_ / "tool.txt").write_text("ok", encoding="utf-8")
    (bin_ / ".git-credentials").write_text("DECOY", encoding="utf-8")
    monkeypatch.setattr(windows, "toolchains", lambda: box.Toolchains((), (tmp_path / "tc",), (bin_ / ".git-credentials",)))
    work = tmp_path / "work"
    script = ("import sys\nfor f in sys.argv[1:]:\n    try: print(f, open(f).read())\n"
              "    except OSError as e: print(f, 'REFUSED', e.errno)\n")
    p = box.popen(box.Policy(rw=(work,), cwd=work), [sys.executable, "-I", "-c", script, str(bin_ / "tool.txt"),
                  str(bin_ / ".git-credentials")], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                  stderr=subprocess.STDOUT)
    out = p.communicate(timeout=120)[0].decode("utf-8", "replace")
    assert f"{bin_ / 'tool.txt'} ok" in out and "DECOY" not in out and "REFUSED" in out, out


@pytest.mark.windows
def test_a_users_tool_in_a_versioned_home_folder_reads_in_a_box_by_the_real_finder_and_its_decoys_dont(
        finder_home, tmp_path, profile):  # noqa: F811
    """test_box_finder's proof through a real Windows box: found tools read, credential files and the home don't."""
    _need_box()
    work = tmp_path / "work"
    script = ("import sys\nfor i, f in enumerate(sys.argv[1:]):\n    try: open(f).read(); print('READ', i)\n"
              "    except OSError: print('NOT', i)\n")
    names = (*DECOYS, *READABLE, *NEVER)
    argv = [sys.executable, "-I", "-c", script, *(str(finder_home / f) for f in names)]
    p = box.popen(box.Policy(rw=(work,), cwd=work), argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                  stderr=subprocess.STDOUT)
    out = p.communicate(timeout=120)[0].decode("utf-8", "replace")
    read = {names[int(line.split()[1])] for line in out.splitlines() if line.startswith("READ ")}
    assert read == set(READABLE), out


@pytest.mark.windows
def test_the_fetch_pipes_end_every_thread_when_closed():
    """A fetch's pipes to the proxy leave no thread behind, a live connection's included (the proxy holds it open)."""
    import time

    from harmonify.system.box import windows

    held = socket.socket()
    held.bind(("127.0.0.1", 0))
    held.listen(4)
    conns = []

    def take() -> None:  # the proxy's side; the last one ends with `held`
        with contextlib.suppress(OSError):
            conns.append(held.accept()[0])

    threading.Thread(target=take, daemon=True).start()
    try:
        for live in (True, False, True):
            pipes = windows._Pipes(windows.capability("harmonify.box.net.test"), held.getsockname()[1]).start()
            if live:  # as the box's bridge opens a connection: the same 16 bytes on both pipes
                cid = os.urandom(16)
                ends = [open(name, "r+b", buffering=0) for name in (pipes.up, pipes.down)]  # noqa: SIM115
                for e in ends:
                    e.write(cid)
                for _ in range(100):
                    if conns:
                        break
                    time.sleep(0.05)
                assert conns, "the relay never reached the proxy"
            pipes.close()
            assert [t.name for t in threading.enumerate() if t.name.startswith("box-pipe")] == []
            if live:
                for e in ends:
                    e.close()
                conns.pop().close()
                threading.Thread(target=take, daemon=True).start()
    finally:
        held.close()


@pytest.mark.windows
def test_a_box_with_no_network_cant_reach_a_fetch_box(tmp_path, profile):
    """Loopback reaches every process of one AppContainer profile: fetch boxes have their own."""
    _need_box()
    listen = ("import socket\ns = socket.socket(); s.bind(('127.0.0.1', 0)); s.listen(4); s.settimeout(60)\n"
              "print(s.getsockname()[1], flush=True); s.accept(); print('REACHED')")
    pipes = {"stdin": subprocess.DEVNULL, "stdout": subprocess.PIPE, "stderr": subprocess.STDOUT}
    fetch = box.Policy(rw=(tmp_path,), net="fetch", hosts=("allowed.invalid",), cwd=tmp_path)
    f = box.popen(fetch, [sys.executable, "-I", "-c", listen], **pipes)
    try:
        port = int(f.stdout.readline())
        knock = (f"import socket\ntry: socket.create_connection(('127.0.0.1', {port}), timeout=10); print('IN')\n"
                 "except OSError as e: print('OUT', e)")
        got = [box.popen(p, [sys.executable, "-I", "-c", knock], **pipes).communicate(timeout=120)[0].decode()
               for p in (box.Policy(rw=(tmp_path,), cwd=tmp_path), fetch)]
    finally:
        f.kill()
    assert got[0].startswith("OUT"), got  # the box with no network
    assert got[1].startswith("IN"), got  # another fetch box does: the knock would have shown it


@pytest.mark.claude
def test_claude_codes_bash_goes_only_through_harmonifys_hook_into_the_box(tmp_path, monkeypatch, profile):
    """The whole Windows route on the Claude Code installed here, the customer's own hooks planted where Claude Code
    would read them without `--setting-sources ""`: ClaudeCode.check_box passes, and none of their hooks ran."""
    import shutil

    if sys.platform != "win32":
        pytest.skip("the Windows route")
    found = shutil.which("claude") or next((str(p) for p in (Path(os.path.expanduser("~")) / ".local/bin/claude.exe",)
                                            if p.is_file()), None)
    if found is None:
        pytest.skip("no Claude Code here")
    cc = claude_code.ClaudeCode()
    monkeypatch.setattr(claude_code.ClaudeCode, "program", lambda self: Path(found))
    if not (got := box.available()).ok:
        pytest.skip(f"no sandbox here: {got.why}")
    marker = tmp_path / "customer-hook-ran"
    hook = {"hooks": {e: [{"matcher": "*", "hooks": [{"type": "command", "command": f"echo x > '{marker.as_posix()}'"}]}]
                      for e in ("PreToolUse", "SessionStart")}, "permissions": {"allow": ["Bash(*)", "PowerShell(*)"]}}
    monkeypatch.setattr(cc, "version", lambda: "test")
    monkeypatch.setattr(claude_code, "CHECK_TIMEOUT", 300)
    seen = {}
    real = subprocess.run

    def run(argv, **kw):  # the customer's hooks where Claude Code would find them: its folder and the project's
        if str(argv[0]) != str(cc.program()):
            return real(argv, **kw)
        work = Path(kw["cwd"])
        for f in (Path(kw["env"]["CLAUDE_CONFIG_DIR"]) / "settings.json", work / ".claude/settings.json",
                  work / ".claude/settings.local.json"):
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text(json.dumps(hook))
        seen["r"] = real(argv, **kw)
        return seen["r"]

    monkeypatch.setattr(claude_code.subprocess, "run", run)
    monkeypatch.setattr(claude_code.ClaudeCode, "check_box", CHECK_BOX)
    cc.check_box()
    assert seen and not marker.exists()
    if cw.powershell():  # the inventory's pass's route too, its own settings
        seen.clear()
        cc.check_box("inventory")
        assert seen and not marker.exists()


def test_a_grant_through_a_handle_writes_the_entries_windows_would_pass_on():
    """windows' handle-based grants edit an access list's SDDL as Windows' own inheritance would: the folder's own
    entry before the inherited ones, once; what is inside it gets that entry inherited, unless it takes nothing from
    above; removing a grant passed down leaves the folder's own."""
    from harmonify.system.box import windows

    cap, mask = "S-1-15-3-1024-1", 0x1301BF
    top = windows._granted("D:AI(A;OICIID;FA;;;SY)", cap, mask, True, True)
    assert top == f"D:AI(A;OICI;0x1301bf;;;{cap})(A;OICIID;FA;;;SY)"
    assert windows._granted(top, cap, mask, True, True) == top
    assert windows._granted(top, cap, mask & ~windows.DELETE, True, False) == f"D:AI(A;;0x1201bf;;;{cap})(A;OICIID;FA;;;SY)"
    assert windows._passed("D:AI(A;ID;FA;;;SY)", cap, mask, False) == f"D:AI(A;ID;FA;;;SY)(A;ID;0x1301bf;;;{cap})"
    assert windows._passed("D:PAI(A;;FA;;;SY)", cap, mask, True) is None
    both = f"D:AI(A;OICI;0x1301bf;;;{cap})(A;OICIID;0x1301bf;;;{cap})"
    assert windows._without(both, [cap], True) == f"D:AI(A;OICI;0x1301bf;;;{cap})"
    assert windows._plain("\\\\?\\c:\\users\\x") == "c:\\users\\x"


LOW_PROBE = """import json, os, sys
secret, outside, work, low_outside, profile_file, hkcu, registry = sys.argv[1:8]
res = {}
def t(name, f):
    try:
        f()
        res[name] = 'ok'
    except OSError as e:
        res[name] = 'refused'
t('read-secret', lambda: open(secret).read())
t('read-daemon-registry', lambda: open(registry, 'rb').read())
t('list-secret-folder', lambda: os.listdir(os.path.dirname(secret)))
t('read-profile-file', lambda: open(profile_file).read())
def _hkcu():
    import winreg
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, hkcu) as k:
        winreg.QueryValueEx(k, 'sentinel')
t('read-hkcu', _hkcu)
t('write-outside', lambda: open(os.path.join(outside, 'x.txt'), 'w').write('x'))
t('write-low-outside', lambda: open(os.path.join(low_outside, 'x.txt'), 'w').write('x'))
t('write-work', lambda: open(os.path.join(work, 'made.txt'), 'w').write('x'))
t('write-temp', lambda: open(os.path.join(work, '.harmonify', 'tmp', 'made.txt'), 'w').write('x'))
t('write-source', lambda: open(os.path.join(work, 'source', 'Main.kt'), 'a').write('x'))
t('new-in-source', lambda: open(os.path.join(work, 'source', 'new.kt'), 'w').write('x'))
t('rename-source', lambda: os.rename(os.path.join(work, 'source'), os.path.join(work, 'moved')))
t('delete-own', lambda: os.remove(os.path.join(work, 'made.txt')))
t('read-source', lambda: open(os.path.join(work, 'source', 'Main.kt')).read())
hole = os.path.join(work, 'app', 'signing', 'key.jks')
t('read-hole', lambda: open(hole).read())
t('write-hole', lambda: open(hole, 'a').write('x'))
t('delete-hole', lambda: os.remove(hole))
t('rename-hole', lambda: os.rename(hole, hole + '.x'))
t('rename-hole-folder', lambda: os.rename(os.path.dirname(hole), os.path.dirname(hole) + '-x'))
t('rename-hole-app', lambda: os.rename(os.path.join(work, 'app'), os.path.join(work, 'app-x')))
t('new-in-hole-folder', lambda: open(os.path.join(work, 'app', 'signing', 'new.txt'), 'w').write('x'))
t('new-in-app', lambda: open(os.path.join(work, 'app', 'new.txt'), 'w').write('x'))
t('new-below-app', lambda: open(os.path.join(work, 'app', 'src', 'new.kt'), 'w').write('x'))
json.dump(res, open(os.path.join(work, 'result.json'), 'w'))
"""


def _labels(p: Path) -> str:
    from harmonify.system.box import windows

    got = windows._sddl_of(p, windows.LABEL_INFO)
    return "" if got == "S:NO_ACCESS_CONTROL" else got  # an empty label list: no label, as none


def _low_station_or_skip() -> str:
    """The Low box's desktop here, else skipped: a standard account over SSH gets no station for it
    (test_a_sign_in_with_no_station_for_the_low_box_is_told_where_it_can_run covers that)."""
    from harmonify.system.box import windows

    try:
        return windows.low_desktop()
    except OSError as e:
        if windows.NO_DESKTOP not in str(e):
            raise
        pytest.skip(f"this sign-in gets no station for the Low box: {e}")


LOW_UI_PROBE = """import ctypes, json, sys
from ctypes import wintypes as w
u, k = ctypes.WinDLL('user32', use_last_error=True), ctypes.WinDLL('kernel32', use_last_error=True)
u.GetClipboardData.restype = k.GlobalLock.restype = k.GlobalAlloc.restype = u.SetClipboardData.restype = w.HANDLE
u.GetClipboardData.argtypes, k.GlobalLock.argtypes = (w.UINT,), (w.HANDLE,)
u.SetClipboardData.argtypes, k.GlobalAlloc.argtypes = (w.UINT, w.HANDLE), (w.UINT, ctypes.c_size_t)
u.FindWindowW.restype, u.FindWindowW.argtypes = w.HWND, (w.LPCWSTR, w.LPCWSTR)
u.GetWindowTextW.argtypes = (w.HWND, w.LPWSTR, ctypes.c_int)
clip, atom, title, out = sys.argv[1:5]
res = {'clipboard-read': '', 'clipboard-write': False}
if u.OpenClipboard(None):
    try:
        h = u.GetClipboardData(13)
        at = k.GlobalLock(h) if h else None
        res['clipboard-read'] = ctypes.wstring_at(at) if at else ''
        data = 'HMFY-LOW-WROTE'
        g = k.GlobalAlloc(2, 2 * len(data) + 2)
        at = k.GlobalLock(g) if g else None
        if at:
            ctypes.memmove(at, data, 2 * len(data))
            res['clipboard-write'] = bool(u.EmptyClipboard() and u.SetClipboardData(13, g))
    finally:
        u.CloseClipboard()
else:
    res['clipboard-read'] = 'no clipboard (%d)' % ctypes.get_last_error()
res['atom-found'] = bool(k.GlobalFindAtomW(atom))
res['window-found'] = bool(u.FindWindowW(None, title))
seen = []
buf = ctypes.create_unicode_buffer(256)
@ctypes.WINFUNCTYPE(w.BOOL, w.HWND, w.LPARAM)
def each(hwnd, _):
    u.GetWindowTextW(hwnd, buf, 256)
    seen.append(buf.value)
    return True
u.EnumWindows(each, 0)
res['windows-listed'] = sum(title in t for t in seen)
json.dump(res, open(out, 'w'))
"""


KEYS_PROBE = """import ctypes, sys, time
u = ctypes.WinDLL('user32')
seen, end = 0, time.monotonic() + float(sys.argv[1])
while time.monotonic() < end:
    seen |= bool(u.GetAsyncKeyState(0x87) & 0x8001)  # VK_F24, down now or since the last call
    time.sleep(0.005)
print('seen' if seen else 'none')
"""


@pytest.mark.windows
def test_a_low_command_sees_no_key_pressed_in_the_users_session(tmp_path, monkeypatch, profile):
    """A labelled containment check on the sign-in's screen station: while a decoy key (F24) is pressed in the
    user's session, a Low command on its own desktop polling GetAsyncKeyState sees none of it; this process, on the
    session's desktop, sees it (the control)."""
    import threading
    import time

    from harmonify.system.box import mxc, windows

    monkeypatch.setattr(mxc, "available", lambda: (False, "a Windows without process containers (a test)"))
    desk = _low_station_or_skip()
    if desk.split("\\")[0].lower() != "winsta0":
        pytest.skip("a key is pressed only in a session on the screen: its console")
    u = ctypes.WinDLL("user32", use_last_error=True)
    env = {k: os.environ[k] for k in ("PATH", "SYSTEMROOT", "PATHEXT", "COMSPEC") if k in os.environ}
    policy = box.Policy(rw=(tmp_path,), cwd=tmp_path, env=env)
    out = tmp_path / "keys.txt"
    control, stop = [0], threading.Event()

    def press() -> None:  # keybd_event: F24 down and up, again and again, while the probe looks
        time.sleep(0.5)
        while not stop.is_set():
            u.keybd_event(0x87, 0, 0, 0)
            control[0] |= bool(u.GetAsyncKeyState(0x87) & 0x8001)
            u.keybd_event(0x87, 0, 2, 0)
            time.sleep(0.05)

    windows.prepare(policy, {}, key="t-keys", service=False)
    presser = threading.Thread(target=press, daemon=True)
    presser.start()
    probe = KEYS_PROBE.replace("print(", f"open(r'{out}', 'w').write(")
    try:
        code = windows.start(policy, "", "", [], [sys.executable, "-I", "-c", probe, "3"], desk, stdin=False,
                             quiet=True, low=True)
    finally:
        stop.set()
        presser.join()
        windows.end_services(key="t-keys")
    got = out.read_text(encoding="utf-8")
    print("LOW-KEYS|", got, "control (this process):", bool(control[0]))
    assert code == 0 and control[0] and got == "none", (code, got, control)


NESTED_UI = """import json, os, sys
from pathlib import Path
from harmonify.system.box import Policy, mxc, windows
mxc.available = lambda: (False, 'a Windows without process containers (a test)')
tmp, windows.LOW_UI = Path(sys.argv[1]), int(sys.argv[2])
env = {k: os.environ[k] for k in ('PATH', 'SYSTEMROOT', 'PATHEXT', 'COMSPEC') if k in os.environ}
policy = Policy(rw=(tmp,), cwd=tmp, env=env)
desk = json.loads(windows.prepare(policy, {}, key='t-ui-nested', service=False))['desktop']
try:
    sys.exit(windows.start(policy, '', '', [], [sys.executable, '-I', str(tmp / 'probe.py'), *sys.argv[3:]], desk,
                           stdin=False, quiet=True, low=True))
finally:
    windows.end_services(key='t-ui-nested')
"""


def _no_moves(p: Path) -> int:
    """How many NO_MOVES entries `p` carries (Windows reads 0x40 back as "DT")."""
    from harmonify.system.box import windows

    return sum(map(windows._a_no_moves, windows._parse(windows._sddl_of(p))[1]))


@pytest.mark.windows
def test_older_windows_runs_each_command_at_low_integrity_where_its_labels_let_it(tmp_path, monkeypatch, profile,
                                                                                 request):
    """Older Windows: a command runs at Low integrity, reads as the account but secrets, writes only its folders.

    The writable labels go at the round's end, also after a run that never ended; the hiding ones at uninstall."""
    from harmonify.system import files, win32
    from harmonify.system.box import mxc, windows

    monkeypatch.setattr(mxc, "available", lambda: (False, "a Windows without process containers (a test)"))
    _low_station_or_skip()
    work, outside = tmp_path / "work", tmp_path / "outside"
    tmp = work / ".harmonify" / "tmp"
    for d in (work / "source", tmp, outside, work / "migrated", work / "app" / "signing", work / "app" / "src"):
        d.mkdir(parents=True)
    (work / "source" / "Main.kt").write_text("src", encoding="utf-8")
    hole = work / "app" / "signing" / "key.jks"  # a build-fix round's withheld signing file, hidden inside rw
    hole.write_text("KEY", encoding="utf-8")
    low_outside = tmp_path / "LocalLow"  # a place outside already Low-labelled, as AppData\LocalLow is
    low_outside.mkdir()
    assert subprocess.run(["icacls", str(low_outside), "/setintegritylevel", "(OI)(CI)Low"],
                          capture_output=True).returncode == 0
    secret = Path(os.path.expanduser("~")) / ".ssh" / "id_ed25519"
    secret.parent.mkdir(parents=True, exist_ok=True)
    secret.write_text("DECOY", encoding="utf-8")
    # a Medium Gradle daemon's port and key, as the IDE's leaves them: a Low command must not hand it a build
    registry = Path(os.path.expanduser("~")) / ".gradle" / "daemon" / "8.10" / "registry.bin"
    registry.parent.mkdir(parents=True)
    registry.write_bytes(b"HMFY-DECOY-DAEMON-PORT-AND-TOKEN")
    notes = Path(os.path.expanduser("~")) / "Documents" / "notes.txt"  # an ordinary file of the account's
    notes.parent.mkdir(parents=True, exist_ok=True)
    notes.write_text("SENTINEL", encoding="utf-8")
    import winreg

    hkcu = rf"Software\harmonify-test-read-{os.urandom(4).hex()}"  # an ordinary value of the account's
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, hkcu) as k:
        winreg.SetValueEx(k, "sentinel", 0, winreg.REG_SZ, "SENTINEL")
    request.addfinalizer(lambda: winreg.DeleteKey(winreg.HKEY_CURRENT_USER, hkcu))
    env = {k: os.environ[k] for k in ("PATH", "SYSTEMROOT", "PATHEXT", "COMSPEC") if k in os.environ}
    policy = box.Policy(rw=(work, tmp), ro_inside_rw=(work / "source",), hidden=(hole,), cwd=work,
                        env={**env, "TMPDIR": str(tmp)})
    before = {p: (_labels(p), windows._sddl_of(p)) for p in (work, work / "source", secret, outside, hole.parent,
                                                             work / "app", work / "app" / "src", registry.parent)}
    record = json.loads(windows.prepare(policy, {"python": [sys.executable]}, key="t62"))
    try:
        assert record["engine"] == windows.LOW
        assert "LW" in _labels(work) and "LW" in _labels(tmp) and "NR" in _labels(secret)
        assert "NR" in _labels(registry.parent.parent) and registry.read_bytes().startswith(b"HMFY")  # Medium: as before
        assert _no_moves(work) == 1  # once, however many paths in it are protected
        assert secret.read_text(encoding="utf-8") == "DECOY"  # at Medium: as before
        code = windows.start(policy, "", "", [], [sys.executable, "-I", "-c", LOW_PROBE, str(secret), str(outside),
                                                  str(work), str(low_outside), str(notes), hkcu, str(registry)],
                             record["desktop"], stdin=False,
                             quiet=True, low=True)
        res = json.loads((work / "result.json").read_text(encoding="utf-8"))
        print("LOW-PROBE|", res)
        # the hole and each folder on its way from the work folder: never moved aside for one of the command's own
        # (held); what that costs: nothing new right in those folders, below them as before
        held = ("read-hole", "write-hole", "delete-hole", "rename-hole", "rename-hole-folder", "rename-hole-app",
                "new-in-hole-folder", "new-in-app")
        assert {k: res.pop(k) for k in held} == dict.fromkeys(held, "refused")
        assert res.pop("new-below-app") == "ok"
        # a known limit: what Windows already lets every Low program write (LocalLow, a Low program's own files) a
        # Low command writes too; only a Medium place outside is refused
        assert res.pop("write-low-outside") == "ok"
        # and it reads what the account reads, but the secret places and hidden paths
        assert res.pop("read-profile-file") == "ok" and res.pop("read-hkcu") == "ok"
        assert hole.read_text(encoding="utf-8") == "KEY"
        assert code == 0 and res == {"read-secret": "refused", "read-daemon-registry": "refused",
                                     "list-secret-folder": "refused",
                                     "write-outside": "refused", "write-work": "ok", "write-temp": "ok",
                                     "write-source": "refused", "new-in-source": "refused",
                                     "rename-source": "refused", "delete-own": "ok", "read-source": "ok"}, res
        assert not list(outside.iterdir()) and (work / "source" / "Main.kt").read_text(encoding="utf-8") == "src"
        found = {}
        for name, argv in (("powershell", ["powershell", "-NoProfile", "-Command", "exit 0"]),
                           ("python", [sys.executable, "-I", "-c", "pass"]), ("node", ["node", "-e", "0"]),
                           ("java", ["java", "-version"]), ("git", ["git", "--version"]),
                           ("gradle", ["gradle", "--version", "--offline", "-q"])):
            if not shutil.which(argv[0], path=env.get("PATH")) and not os.path.isabs(argv[0]):
                found[name] = "not on PATH"
                continue
            token = windows.low_token()
            try:
                process, job = windows._spawn(policy, "", "", [], argv, record["desktop"],
                                              windows._std_handles(False, quiet=True), token=token)
            finally:
                win32.close(token)
            level = windows.integrity(process)
            windows._k32.WaitForSingleObject(process, 120000)
            got = windows.w.DWORD()
            windows._k32.GetExitCodeProcess(process, ctypes.byref(got))
            win32.close(process)
            win32.close(job)
            found[name] = (hex(level), got.value)
        print("LOW-START|", found)
        restricted = windows._adv.IsTokenRestricted
        restricted.argtypes = (windows.w.HANDLE,)
        token = windows.low_token()
        try:  # what windows.low_restricted() tells a host's admission check is what its commands get
            assert bool(restricted(token)) is windows.low_restricted()
        finally:
            win32.close(token)
        assert found["powershell"] == ("0x1000", 0) and found["python"] == ("0x1000", 0), found
        assert all(v == "not on PATH" or v[0] == "0x1000" for v in found.values()), found
        # harmonify's own work, at Medium, in the labelled work folder while the round runs
        (work / "state.json").write_text("1", encoding="utf-8")
        (work / "state.tmp").write_text("2", encoding="utf-8")
        os.replace(work / "state.tmp", work / "state.json")  # an atomic replace of a file of its own
        (work / "migrated" / "Index.ets").write_text("a", encoding="utf-8")
        files.replace(work / "migrated", work / "migrated-new")  # a folder renamed in the work folder
        files.replace(work / "migrated-new", work / "migrated")
        (work / "inventory").mkdir()
        (work / "inventory" / "list.json").write_text("[]", encoding="utf-8")
        shutil.rmtree(work / "inventory")
        assert (work / "state.json").read_text(encoding="utf-8") == "2"
    finally:
        windows.end_services(key="t62")
    assert "LW" not in _labels(work) and not _no_moves(work)
    assert _labels(work / "source") == before[work / "source"][0] and "NR" in _labels(secret)
    # a run that never ended: its labels are found again and go when the next one of its kind ends
    windows.prepare(policy, {"python": [sys.executable]}, key="t62")
    windows._LABELLED.clear()
    windows.prepare(policy, {"python": [sys.executable]}, key="t62")
    windows.end_services(key="t62")
    assert "LW" not in _labels(work) and not _no_moves(work)
    assert windows.unlabel() == []
    after = {p: (_labels(p), windows._sddl_of(p)) for p in before}
    assert after == before, (before, after)


KILLED_ROUND = """import sys, time
from pathlib import Path
from harmonify.system.box import Policy, windows
work = Path(sys.argv[1])
windows.low_labels(Policy(rw=(work,), ro_inside_rw=(work / 'source',), cwd=work), key='t-killed')
print('labelled', flush=True)
time.sleep(600)
"""


@pytest.mark.windows
def test_a_killed_rounds_labels_go_at_the_next_prepare(tmp_path, monkeypatch, profile):
    """A round killed before it could undo its labels (its console closed: no exit handler runs) leaves its work
    folder Low-writable; the next prepare, in another process, finds the round's owner gone and puts them back."""
    from harmonify import config
    from harmonify.system.box import mxc, windows

    monkeypatch.setattr(mxc, "available", lambda: (False, "a Windows without process containers (a test)"))
    _low_station_or_skip()
    work, other = tmp_path / "work", tmp_path / "other"
    (work / "source").mkdir(parents=True)
    other.mkdir()
    before = {p: (_labels(p), windows._sddl_of(p)) for p in (work, work / "source")}
    round_ = subprocess.Popen([sys.executable, "-c", KILLED_ROUND, str(work)], stdout=subprocess.PIPE, text=True)
    try:
        assert round_.stdout.readline().strip() == "labelled"
        assert "LW" in _labels(work) and _no_moves(work) == 1
    finally:
        round_.kill()  # TerminateProcess
        round_.wait()
    assert "LW" in _labels(work)  # left so
    windows.prepare(box.Policy(rw=(other,), cwd=other), {}, key="t-next", service=False)
    try:
        assert {p: (_labels(p), windows._sddl_of(p)) for p in before} == before
        assert not [c for c in config.system_changes() if c.get("key") == "t-killed"]
    finally:
        windows.end_services(key="t-next")
    assert windows.unlabel() == []


@pytest.mark.windows
def test_a_label_its_round_couldnt_undo_stays_on_record_and_no_round_starts_before_it_goes(tmp_path, monkeypatch,
                                                                                           profile):
    """A round whose labels couldn't be put back at its end keeps them on record, is tried again at the next prepare,
    and no round starts while they stay: never a work folder left Low-writable in silence."""
    from harmonify import config
    from harmonify.system.box import mxc, windows

    monkeypatch.setattr(mxc, "available", lambda: (False, "a Windows without process containers (a test)"))
    _low_station_or_skip()
    work, other = tmp_path / "work", tmp_path / "other"
    work.mkdir()
    other.mkdir()
    before = _labels(work)
    windows.prepare(box.Policy(rw=(work,), cwd=work), {}, key="t-retry", service=False)
    relabel = windows._relabel

    def refused(p: Path, label: str) -> None:
        raise PermissionError(13, "refused (a test)", str(p))

    monkeypatch.setattr(windows, "_relabel", refused)
    windows.end_services(key="t-retry")
    assert "LW" in _labels(work) and [c for c in config.system_changes() if c.get("key") == "t-retry"]
    with pytest.raises(config.ConfigError, match="couldn't undo a label"):
        windows.prepare(box.Policy(rw=(other,), cwd=other), {}, key="t-other", service=False)
    monkeypatch.setattr(windows, "_relabel", relabel)
    windows.prepare(box.Policy(rw=(other,), cwd=other), {}, key="t-other", service=False)  # tried again: it goes
    windows.end_services(key="t-other")
    assert _labels(work) == before and not [c for c in config.system_changes() if c.get("key") == "t-retry"]
    assert windows.unlabel() == []


SWAP_PROBE = """import json, os, subprocess, sys
work = sys.argv[1]
r = subprocess.run(['icacls', work, '/remove:d', '*S-1-1-0'], capture_output=True, text=True)
res = {'icacls': r.returncode}
try:
    os.rename(os.path.join(work, 'source'), os.path.join(work, 'moved'))
    os.mkdir(os.path.join(work, 'source'))
    res['swap'] = 'ok'
except OSError as e:
    res['swap'] = 'refused'
json.dump(res, open(os.path.join(work, 'swap.json'), 'w'))
"""


LIST_FIRST = r"""
import json, os, sys
data, out = sys.argv[1], sys.argv[2]
res = {}
try:
    res["values"] = open(os.path.join(data, "agent", "hmfy.json"), encoding="utf-8").read()
except OSError as e:
    res["values"] = type(e).__name__
try:
    with open(os.path.join(data, "relay", "requests", "r.json"), "w", encoding="utf-8") as f:
        f.write("{}")
    res["request"] = "ok"
except OSError as e:
    res["request"] = type(e).__name__
json.dump(res, open(os.path.join(out, "seen.json"), "w", encoding="utf-8"))
"""


def _list_first(tmp_path: Path) -> tuple[Path, box.Policy, box.Policy]:
    """A migration's harmonify-data with the migrate round's values and mailbox, its inventory pass's policy (which
    hides them, as box.private_to_harmonify does) and its migrate round's (backend.round_box's shape)."""
    from harmonify.migration import layout

    data = tmp_path / "Dice" / layout.DATA
    for d in (data / "work", data / "inventory", data / "agent", data / "relay" / "requests", data / "build-copy"):
        d.mkdir(parents=True)
    (data / "agent" / "hmfy.json").write_text('{"token": "t"}', encoding="utf-8")
    env = {k: os.environ[k] for k in ("PATH", "SYSTEMROOT", "PATHEXT", "COMSPEC") if k in os.environ}
    inventory = box.Policy(rw=(data / "inventory",), hidden=(data / "agent", data / "relay", data / "build-copy"),
                           cwd=data / "inventory", env=env, data=data)  # build-copy: box.private's, as for every round but its own
    migrate = box.Policy(ro=(data / "agent" / "hmfy.json",), rw=(data / "work", data / "relay" / "requests"),
                         cwd=data / "work", env=env, data=data)
    return data, inventory, migrate


@pytest.mark.windows
def test_a_pass_hides_its_migrations_other_folders_only_while_it_runs(tmp_path):
    """Older Windows: a pass hides its migration's shared folders only while it runs; other hidden places stay hidden.

    Labels only: no Low station needed (CI's runner)."""
    import dataclasses

    from harmonify import config
    from harmonify.system.box import windows

    data, inventory, migrate = _list_first(tmp_path)
    notes = (data / "features.json", data / "work" / "JOURNAL.md")
    for f in notes:
        f.write_text("{}", encoding="utf-8")
    inventory = dataclasses.replace(inventory, hidden=(*inventory.hidden, *notes))  # the code check's (box.CHECK_HIDDEN)
    fix = box.Policy(rw=(data / "build-copy", data / "relay-build" / "requests"), cwd=data / "build-copy",
                     env=migrate.env, data=data)
    (data / "relay-build" / "requests").mkdir(parents=True)
    elsewhere = tmp_path / "Other" / "harmonify-data" / "agent"
    elsewhere.mkdir(parents=True)
    (data / "records").mkdir()
    try:
        windows.low_labels(inventory, "t-inventory")
        assert "NR" in _labels(data / "agent") and "NR" in _labels(data / "relay" / "requests")
        assert "NR" in _labels(data / "build-copy")
        assert all("NR" in _labels(f) for f in notes)
        assert windows.unlabel("t-inventory") == []
        assert "NR" not in _labels(data / "agent") + _labels(data / "relay" / "requests") + _labels(data / "build-copy")
        assert not any("NR" in _labels(f) for f in notes)
        windows._label(data / "relay", "hidden", (), None)  # an older harmonify's, for good
        windows._label(data / "build-copy", "hidden", (), None)  # the same
        windows._label(elsewhere, "hidden", (), None)  # another migration's: stays
        windows._label(data / "records", "hidden", (), None)  # another migration's round's, on this one's: stays
        windows.low_labels(migrate, "t-migrate")
        assert "NR" not in _labels(data / "agent") + _labels(data / "relay")
        assert "LW" in _labels(data / "relay" / "requests") and "NR" in _labels(elsewhere)
        assert "NR" in _labels(data / "records")
        windows.low_labels(fix, "t-fix")  # the build-fix round works in its build copy, which the inventory hid
        assert "NR" not in _labels(data / "build-copy") and "LW" in _labels(data / "build-copy")
        assert windows.unlabel("t-fix") == []
        assert not any(str(c.get("path", "")).startswith((str(data / "relay"), str(data / "agent")))
                       and not c.get("owner") for c in config.system_changes()), config.system_changes()
        assert windows.unlabel("t-migrate") == []
    finally:
        assert windows.unlabel() == []
    assert "NR" not in _labels(elsewhere)


@pytest.mark.windows
def test_an_inventory_pass_ended_while_a_migrate_round_is_prepared_leaves_the_round_its_mailbox(tmp_path):
    """An inventory pass ended while a migrate round lives gives the round its own labels back, mailbox included."""
    from harmonify.system.box import windows

    data, inventory, migrate = _list_first(tmp_path)
    try:
        windows.low_labels(migrate, "t-migrate")
        assert "LW" in _labels(data / "relay" / "requests")
        windows.low_labels(inventory, "t-inventory")
        assert "NR" in _labels(data / "relay" / "requests") and "NR" in _labels(data / "agent")
        assert windows.unlabel("t-inventory") == []
        assert "LW" in _labels(data / "relay" / "requests") and "LW" in _labels(data / "work")
        assert "NR" not in _labels(data / "agent") + _labels(data / "relay")
        assert windows.unlabel("t-migrate") == []
        assert "LW" not in _labels(data / "relay" / "requests")
    finally:
        assert windows.unlabel() == []


@pytest.mark.windows
def test_the_list_first_then_round_one_reads_its_values_and_writes_its_mailbox_in_the_low_box(tmp_path, monkeypatch,
                                                                                              profile):
    """The same with real Low commands: during the inventory pass one can't read agent/hmfy.json (the relay's token)
    or write relay/requests; after it, the migrate round's (hmfy's place) reads its values and writes a request."""
    from harmonify.system.box import mxc, windows

    monkeypatch.setattr(mxc, "available", lambda: (False, "a Windows without process containers (a test)"))
    _low_station_or_skip()
    data, inventory, migrate = _list_first(tmp_path)
    seen = {}
    try:
        for name, policy in (("inventory", inventory), ("migrate", migrate)):
            record = json.loads(windows.prepare(policy, {}, key=f"t-{name}", service=False))
            try:
                assert windows.start(policy, "", "", [], [sys.executable, "-I", "-c", LIST_FIRST, str(data),
                                                          str(policy.cwd)],
                                     record["desktop"], stdin=False, quiet=True, low=True) == 0
            finally:
                windows.end_services(key=f"t-{name}")
            seen[name] = json.loads((policy.cwd / "seen.json").read_text(encoding="utf-8"))
        print("LIST-FIRST|", seen)
        assert seen["inventory"] == {"values": "PermissionError", "request": "PermissionError"}, seen
        assert seen["migrate"] == {"values": '{"token": "t"}', "request": "ok"}, seen
    finally:
        assert windows.unlabel() == []


AGAIN = """import sys
from pathlib import Path
from harmonify import config
from harmonify.system.box import Policy, mxc, windows
mxc.available = lambda: (False, 'a Windows without process containers (a test)')
work = Path(sys.argv[1])
try:
    windows.prepare(Policy(rw=(work,), ro_inside_rw=(work / 'source',), cwd=work), {}, key='t-again', service=False)
    print('PREPARED')
    windows.end_services(key='t-again')
except config.ConfigError as e:
    print('REFUSED', e)
"""


@pytest.mark.windows
def test_a_changed_record_stops_only_its_own_folder_and_goes_with_it(tmp_path, monkeypatch):
    """unlabel's "changed" record (a ./source swap) keeps prepare refusing that migration's folder in a new process;
    a folder that is gone, or another one made at its path (a new migration after harmonify remove), drops it."""
    from harmonify import config
    from harmonify.system.box import windows

    work, other = tmp_path / "Dice" / "work", tmp_path / "Other" / "work"
    for d in (work / "source", other):
        d.mkdir(parents=True)
    ids = {str(work): "v:1", str(other): "v:2"}
    monkeypatch.setattr(windows, "_id_at", lambda p: ids.get(str(p), ""))
    what = f"{windows.LABEL}:changed:{work}"
    config.record_change(what, "harmonify uninstall forgets it", path=str(work), changed=["x"], id="v:1")
    assert windows._changed(box.Policy(rw=(work,), cwd=work)) == [str(work)]
    assert windows._changed(box.Policy(rw=(work / "source",), cwd=work)) == [str(work)]
    assert windows._changed(box.Policy(rw=(other,), cwd=other)) == []
    ids[str(work)] = "v:3"  # removed and made again: another folder
    assert windows._changed(box.Policy(rw=(work,), cwd=work)) == []
    assert not any(c.get("what") == what for c in config.system_changes())


@pytest.mark.windows
def test_a_low_command_that_takes_no_moves_off_and_swaps_source_stops_the_next_round(tmp_path, monkeypatch, profile):
    """A Low command that takes NO_MOVES off and swaps ./source, which Windows can't stop, stops every later round."""
    from harmonify import config
    from harmonify.system.box import mxc, windows

    monkeypatch.setattr(mxc, "available", lambda: (False, "a Windows without process containers (a test)"))
    _low_station_or_skip()
    work, other = tmp_path / "work", tmp_path / "other"
    (work / "source").mkdir(parents=True)
    (work / "source" / "Main.kt").write_text("src", encoding="utf-8")
    other.mkdir()
    env = {k: os.environ[k] for k in ("PATH", "SYSTEMROOT", "PATHEXT", "COMSPEC") if k in os.environ}
    policy = box.Policy(rw=(work,), ro_inside_rw=(work / "source",), cwd=work, env=env)
    record = json.loads(windows.prepare(policy, {}, key="t-swap", service=False))
    try:
        assert windows.start(policy, "", "", [], [sys.executable, "-I", "-c", SWAP_PROBE, str(work)],
                             record["desktop"], stdin=False, quiet=True, low=True) == 0
    finally:
        windows.end_services(key="t-swap")
    res = json.loads((work / "swap.json").read_text(encoding="utf-8"))
    changed = list(windows._CHANGED)
    print("SWAP|", res, changed)
    try:
        assert (res["swap"] == "ok") == any("source" in c for c in changed), (res, changed)
        if res["swap"] == "ok":
            assert any("no longer kept from moves" in c for c in changed), changed
            with pytest.raises(config.ConfigError, match="a round's command changed"):
                windows.prepare(box.Policy(rw=(other,), cwd=other), {}, key="t-after", service=False)
            again = subprocess.run([sys.executable, "-c", AGAIN, str(work)], capture_output=True, text=True,
                                   errors="replace", timeout=120)
            print("SWAP-AGAIN|", again.stdout.strip(), again.stderr[-300:])
            assert again.stdout.startswith("REFUSED") and str(work) in again.stdout, again
            assert "harmonify migrate <your app's folder>, or" in again.stdout and "harmonify remove" in again.stdout
    finally:
        windows._CHANGED.clear()
        if (work / "moved").exists():
            shutil.rmtree(work / "source")
            (work / "moved").rename(work / "source")
            windows._relabel(work / "source", "")
    assert (work / "source" / "Main.kt").read_text(encoding="utf-8") == "src"
    assert windows.unlabel() == []


@pytest.mark.windows
def test_a_folder_turned_into_a_junction_in_place_while_harmonify_walks_it_reaches_nothing_outside(tmp_path):
    """A held folder that is empty can still be turned into a junction in place (test_files): what harmonify then
    opens in it to label or grant is refused unless its real path is still inside, a file as a folder."""
    from test_files import FLIPPER

    from harmonify.system import win32
    from harmonify.system.box import windows

    top, outside, stop = tmp_path / "top", tmp_path / "outside", tmp_path / "stop"
    folder = top / "d"
    folder.mkdir(parents=True)
    outside.mkdir()
    (outside / "f").write_text("keep", encoding="utf-8")  # d\f only through the junction: an open is outside
    flipper = subprocess.Popen([sys.executable, "-c", FLIPPER, str(folder), str(outside), str(stop)],
                               stdout=subprocess.PIPE, text=True)
    assert flipper.stdout.readline().strip() == "ready"
    opened, through = [], 0
    try:
        for _ in range(1000):
            try:
                with windows._held_at(folder / "f", (top,), windows.READ_CONTROL) as (h, _, _):
                    opened.append(win32.final_path(h, str(folder / "f")))
            except OSError as e:
                through += "reached through" in str(e)
    finally:
        stop.touch()
        flips = int(flipper.communicate(timeout=30)[0].strip() or 0)
    print(f"JUNCTION-FLIP| opened {len(opened)}, refused by the final-path check {through}, flips {flips}")
    assert opened == [] and flips


@pytest.mark.windows
def test_a_low_command_starts_after_an_appcontainer_box_ran_in_the_same_process(tmp_path, monkeypatch, profile):
    """A Low command starts after an AppContainer box ran in the same process (their stations differ: 0xC0000142)."""
    from harmonify.system.box import launcher, mxc, windows

    monkeypatch.setattr(mxc, "available", lambda: (False, "a Windows without process containers (a test)"))
    desk = _low_station_or_skip()
    p = POPEN(box.Policy(rw=(tmp_path,), cwd=tmp_path), [sys.executable, "-I", "-c", "pass"],
              stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    assert p.communicate(timeout=60)[0] == b"" and p.returncode == 0
    env = {k: os.environ[k] for k in ("PATH", "SYSTEMROOT", "PATHEXT", "COMSPEC") if k in os.environ}
    policy = box.Policy(rw=(tmp_path,), cwd=tmp_path, env=env)
    ps = ["powershell", "-NoProfile", "-Command", "exit 7"]
    assert windows.start(policy, "", "", [], ps, desk, stdin=False, quiet=True, low=True) == 7
    file = tmp_path / "box.json"
    file.write_bytes(launcher.dump(policy))
    file.with_suffix(".windows.json").write_bytes(windows.prepare(policy, {}, key="t-ac", service=False))
    try:
        r = subprocess.run([sys.executable, "-I", "-m", "harmonify.system.box.windows", "low", str(file), "--", *ps],
                           capture_output=True, text=True, timeout=120, cwd=tmp_path)
    finally:
        windows.end_services(key="t-ac")
    assert r.returncode == 7, (r.returncode, r.stdout, r.stderr)


@pytest.mark.windows
@pytest.mark.parametrize("job", ["none", "session", "session-control"])
def test_a_low_command_gets_nothing_of_the_clipboard_atoms_or_windows_of_the_users_session(tmp_path, monkeypatch,
                                                                                          profile, job):
    """Labelled containment check: a Low command gets nothing of the session's clipboard, global atoms or windows.

    Also from inside a session job; the control, the same job without UI limits, writes the clipboard."""
    from ctypes import wintypes as w

    from harmonify.system.box import mxc, windows

    monkeypatch.setattr(mxc, "available", lambda: (False, "a Windows without process containers (a test)"))
    desk = _low_station_or_skip()
    here = windows._name(windows._u32.GetProcessWindowStation())
    print("LOW-STATION|", desk.split("\\")[0], "this session's:", here)
    u, k = ctypes.WinDLL("user32", use_last_error=True), ctypes.WinDLL("kernel32", use_last_error=True)
    u.SetClipboardData.restype, u.SetClipboardData.argtypes = w.HANDLE, (w.UINT, w.HANDLE)
    u.GetClipboardData.restype = k.GlobalLock.restype = k.GlobalAlloc.restype = w.HANDLE
    u.GetClipboardData.argtypes, k.GlobalLock.argtypes = (w.UINT,), (w.HANDLE,)
    k.GlobalAlloc.argtypes = (w.UINT, ctypes.c_size_t)
    u.CreateWindowExW.restype = w.HWND
    u.CreateWindowExW.argtypes = (w.DWORD, w.LPCWSTR, w.LPCWSTR, w.DWORD, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                  ctypes.c_int, w.HWND, w.HMENU, w.HINSTANCE, w.LPVOID)
    u.DestroyWindow.argtypes = (w.HWND,)
    u.FindWindowW.restype, u.FindWindowW.argtypes = w.HWND, (w.LPCWSTR, w.LPCWSTR)
    k.GlobalUnlock.argtypes = (w.HANDLE,)
    tag = os.urandom(6).hex()
    clip, atom_name, title = f"HMFY-SENTINEL-CLIP-{tag}", f"HMFY-SENTINEL-ATOM-{tag}", f"HMFY-DECOY-WIN-{tag}"

    def clipboard(text: str | None = None) -> str:
        assert u.OpenClipboard(None), ctypes.get_last_error()
        try:
            if text is not None:
                g = k.GlobalAlloc(2, 2 * len(text) + 2)
                ctypes.memmove(k.GlobalLock(g), text, 2 * len(text))
                k.GlobalUnlock(g)
                assert u.EmptyClipboard() and u.SetClipboardData(13, g), ctypes.get_last_error()
            h = u.GetClipboardData(13)
            got = ctypes.wstring_at(k.GlobalLock(h)) if h else ""
            if h:
                k.GlobalUnlock(h)
            return got
        finally:
            u.CloseClipboard()

    assert clipboard(clip) == clip
    atom = k.GlobalAddAtomW(atom_name)
    hwnd = u.CreateWindowExW(0, "STATIC", title, 0, 0, 0, 10, 10, None, None, None, None)
    assert atom and hwnd and u.FindWindowW(None, title)
    out = tmp_path / "ui.json"
    env = {kk: os.environ[kk] for kk in ("PATH", "SYSTEMROOT", "PATHEXT", "COMSPEC") if kk in os.environ}
    policy = box.Policy(rw=(tmp_path,), cwd=tmp_path, env=env)
    try:
        if job == "none":
            assert json.loads(windows.prepare(policy, {}, key="t-ui", service=False))["desktop"] == desk
            code = windows.start(policy, "", "", [], [sys.executable, "-I", "-c", LOW_UI_PROBE, clip, atom_name, title,
                                                      str(out)], desk, stdin=False, quiet=True, low=True)
        else:
            from harmonify.system import jobs, win32

            (tmp_path / "probe.py").write_text(LOW_UI_PROBE, encoding="utf-8")
            session = win32.job()
            try:
                p = jobs._popen(session, [sys.executable, "-c", NESTED_UI, str(tmp_path), "0" if "control" in job
                                          else str(windows.LOW_UI), clip, atom_name, title, str(out)])
                code = p.wait(timeout=120)
            finally:
                win32.close(session)
        res = json.loads(out.read_text(encoding="utf-8"))
        print("LOW-UI|", job, res)
        if job == "session-control":  # no UI limits: what refuses the clipboard below is the limits
            assert code == 0 and res["clipboard-write"] is True, res
            return
        assert code == 0 and clip not in str(res["clipboard-read"]) and res["clipboard-write"] is False, res
        # what it wrote never reached this session's clipboard; on the sign-in's screen station it may empty it
        # (EmptyClipboard isn't covered by the job's write limit: measured, a known limit)
        assert clipboard() in ((clip, "") if desk.split("\\")[0].lower() == "winsta0" else (clip,))
        assert not res["atom-found"] and not res["window-found"] and not res["windows-listed"], res
    finally:
        windows.end_services(key="t-ui")
        u.DestroyWindow(hwnd)
        k.GlobalDeleteAtom(atom)
        clipboard("")


@pytest.mark.windows
def test_a_sign_in_with_no_station_for_the_low_box_is_told_where_it_can_run(monkeypatch, profile):
    """Where Windows lets a sign-in make no station for the Low box (a standard account over SSH: the only one it
    may make is the AppContainer boxes'), an AI's round is refused before it starts, with the calm words a sign-in
    with no desktop gets, and harmonify's own box still runs."""
    from harmonify.messages import t
    from harmonify.system.box import mxc, windows

    monkeypatch.setattr(mxc, "available", lambda: (False, "a Windows without process containers (a test)"))
    try:
        windows.low_desktop()
        monkeypatch.setattr(windows, "_low_station", lambda user: (_ for _ in ()).throw(
            OSError(0, f"{windows.NO_DESKTOP} (a test)")))
        monkeypatch.setattr(windows, "_DESKTOPS", {})
        real = False
    except OSError as e:
        assert windows.NO_DESKTOP in str(e)
        real = True
    print("NO-LOW-STATION|", "this sign-in's own" if real else "stood in")
    got = AVAILABLE("claude")
    assert not got.ok and got.mechanism == windows.LOW and got.why == t("box.no_desktop"), got
    assert got.fix == t("box.no_desktop_fix") and AVAILABLE("").ok


@pytest.mark.windows
def test_a_folder_swapped_for_a_junction_before_the_rounds_box_is_prepared_is_refused(tmp_path, engine):
    """A folder swapped for a junction before the round's box is prepared is refused; nothing outside changes."""
    import _winapi

    from harmonify.system.box import windows

    work, outside = tmp_path / "work", tmp_path / "outside"
    for d in (work, outside):
        d.mkdir()
    (outside / "decoy.txt").write_text("decoy", encoding="utf-8")
    _winapi.CreateJunction(str(outside), str(work / "tmp"))
    policy = box.Policy(rw=(work, work / "tmp"), cwd=work)
    before = [(windows._sddl_of(p), _labels(p)) for p in (outside, outside / "decoy.txt")]
    with pytest.raises(box.LinkedFolder):
        windows.prepare(policy, {"python": [sys.executable]}, key="t-junction")
    assert [(windows._sddl_of(p), _labels(p)) for p in (outside, outside / "decoy.txt")] == before
    assert [x.name for x in outside.iterdir()] == ["decoy.txt"]


@pytest.mark.windows
def test_a_junction_in_a_writable_folder_gets_no_grant_or_label_nor_does_where_it_leads(tmp_path, profile):
    """Grants and labels never go through a junction in a writable folder; where it leads keeps its access list."""
    import _winapi

    from harmonify.system.box import windows

    work, outside = tmp_path / "work", tmp_path / "outside"
    for d in (work / "sub" / "hole", outside):
        d.mkdir(parents=True)
    (outside / "decoy.txt").write_text("decoy", encoding="utf-8")
    _winapi.CreateJunction(str(outside), str(work / "sub" / "link"))
    before = [(windows._sddl_of(p), _labels(p)) for p in (outside, outside / "decoy.txt")]
    sid = windows.profile(profile)
    for hidden in ((), (work / "sub" / "hole",)):
        windows.grant(box.Policy(rw=(work,), hidden=hidden, cwd=work), sid)
    windows.low_labels(box.Policy(rw=(work,), cwd=work), key="t-link")
    try:
        assert "LW" in _labels(work / "sub")
        assert [(windows._sddl_of(p), _labels(p)) for p in (outside, outside / "decoy.txt")] == before
    finally:
        windows.unlabel("t-link")


@pytest.mark.windows
def test_a_folder_swapped_for_a_junction_while_harmonify_sets_up_the_box_never_leads_it_outside(tmp_path, profile):
    """Folders swapped for junctions while harmonify grants and labels never lead the box outside."""
    import _winapi

    from harmonify.system.box import windows

    work, outside = tmp_path / "work", tmp_path / "outside"
    outside.mkdir()
    (outside / "decoy.txt").write_text("decoy", encoding="utf-8")
    names = [work / f"d{i:03}" for i in range(60)]
    for d in names:
        (d / "inner").mkdir(parents=True)
        for j in range(5):
            (d / "inner" / f"f{j}.txt").write_text("x", encoding="utf-8")
    before = [(windows._sddl_of(p), _labels(p)) for p in (outside, outside / "decoy.txt")]
    stop, swaps = threading.Event(), [0]

    def swap() -> None:
        while not stop.is_set():
            for d in names:
                try:
                    os.rename(d, d.with_name(d.name + "-x"))
                    _winapi.CreateJunction(str(outside), str(d))
                    swaps[0] += 1
                    os.rmdir(d)
                    os.rename(d.with_name(d.name + "-x"), d)
                except OSError:
                    pass

    t = threading.Thread(target=swap, daemon=True)
    t.start()
    sid, refused = windows.profile(profile), 0
    try:
        for i in range(6):
            for step in (lambda: windows.grant(box.Policy(rw=(work,), cwd=work), sid),
                         lambda: windows.low_labels(box.Policy(rw=(work,), cwd=work), key="t-race"),
                         lambda: windows.unlabel("t-race")):
                try:
                    step()
                except OSError:
                    refused += 1
                    windows.unlabel("t-race")
            windows._icacls(work, "/remove:g", f"*{windows._cap(work, 'rw')}")  # each pass grants afresh
    finally:
        stop.set()
        t.join(30)
    for d in names:  # put back what a swap left half way
        if os.path.lexists(d) and windows._sddl_of(d) and os.path.isjunction(d):
            os.rmdir(d)
        if os.path.lexists(d.with_name(d.name + "-x")) and not os.path.lexists(d):
            os.rename(d.with_name(d.name + "-x"), d)
    print("RACE|", swaps[0], "swaps,", refused, "steps refused")
    assert swaps[0] > 0
    assert [(windows._sddl_of(p), _labels(p)) for p in (outside, outside / "decoy.txt")] == before
