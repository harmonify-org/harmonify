"""Claude's command route on Linux and macOS: Claude Code's own sandbox with harmonify's rules in the
round's settings file, and a round stopped when that sandbox can't start."""

import http.server
import json
import os
import shutil
import subprocess
import sys
import threading
import uuid
from pathlib import Path

import pytest

from harmonify import config
from harmonify.ai import claude_code
from harmonify.migration import build_fix, layout
from harmonify.system import box
from harmonify.system import env as system_env
from harmonify.system.box import launcher

from test_wiring import tools_config

posix = pytest.mark.skipif(sys.platform == "win32", reason="Windows keeps harmonify's box")


def test_a_migrate_round_may_fetch_any_web_page():
    """WebFetch opens any site in a migrate round; the round's commands still reach no network."""
    allow = json.loads((claude_code.HERE / "settings.json").read_text())["permissions"]["allow"]
    assert "WebFetch" in allow and not [r for r in allow if r.startswith("WebFetch(")]


@posix
@pytest.mark.parametrize("kind", ["migrate", "build-fix", "inventory"])
def test_a_rounds_commands_run_in_claude_codes_sandbox_with_harmonifys_rules(tmp_path, monkeypatch, kind):
    tools_config(tmp_path)
    monkeypatch.setattr(build_fix, "hidden", lambda m: [])
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude-home"))  # a Claude Code folder never used yet
    m = layout.Migration(tmp_path / "A_20261110-120000")
    for name in box.HARMONIFYS:  # harmonify's own folders, Claude Code's made by the round
        if name != "claude":
            (m.data / name).mkdir(parents=True)
    cc = claude_code.ClaudeCode()
    cmd = cc.inventory_command(m, "model", "high", "p") if kind == "inventory" else cc.command(m, "model", "high", kind)
    # made before the round: Claude Code making it meanwhile failed the first command in its sandbox (bwrap)
    assert (tmp_path / "claude-home/projects").is_dir()
    settings = Path(cmd[cmd.index("--settings") + 1])
    folder = {"build-fix": m.build_copy, "inventory": m.inventory}.get(kind, m.work)
    assert not settings.is_relative_to(folder)  # its commands write there: never in its own settings
    data = json.loads(settings.read_text())
    s, rules = data["sandbox"], data["permissions"]
    assert "Bash" in rules["allow"] and not [r for r in rules["deny"] if r.startswith("Bash")]  # any command
    assert (s["enabled"], s["failIfUnavailable"], s["allowUnsandboxedCommands"], s["autoAllowBashIfSandboxed"]) == \
        (True, True, False, False)  # never a command outside it, never a round without it
    fs = s["filesystem"]
    # box.SECRETS, every migration's private folders among them but the round's own
    hidden = box.private_to_harmonify(m.folder, kind)  # and harmonify's own folders but its mailbox and values
    assert fs["denyRead"] == [str(p) for p in (*box.secrets(keep=folder), *hidden)]
    assert m.data / "claude" in hidden and m.data / "codex" in hidden  # its settings' folder too, made first
    # the project's Git history and a build's own .git folders: the builds' alone, in every round
    assert {str(m.data / "git"), str(m.data / "git-build")} <= set(fs["denyRead"])
    own = [str(m.build_copy / n) for n in ("BUILD-GOAL.md", ".harmonify")] if kind == "build-fix" else []
    assert fs["denyWrite"] == [str(m.original), str(m.work / "source"), str(m.records), *own]  # Codex's, under /tmp too
    mail = {"migrate": [str(m.data / "relay/requests")], "build-fix": [str(m.data / "relay-build/requests")]}
    assert [w for w in fs["allowWrite"] if w.endswith("requests")] == mail.get(kind, [])  # the list pass: no mailbox
    assert not [w for w in mail.get(kind, []) if Path(w).parent in hidden]  # nor ever hidden from its round
    assert "/tmp" in fs["allowWrite"]  # Codex's /tmp too
    if sys.platform == "darwin":  # mktemp's folder whatever TMPDIR says, which Codex's sandbox writes
        assert os.path.realpath(os.confstr(65537)) in fs["allowWrite"]
    else:
        assert claude_code.account_temp() == [] and not [w for w in fs["allowWrite"] if "/var/folders/" in w]
    if kind != "inventory":  # the list pass has no agent tool
        assert fs["allowRead"] == [str(system_env.agent_file(folder.parent, kind).parent)]  # hmfy's values, Read-denied
    assert s["network"]["allowedDomains"] == [] and "allowAllUnixSockets" not in s["network"]
    if sys.platform == "linux":  # Claude Code can't allow some only: all of them let DNS lookups out
        assert "allowUnixSockets" not in s["network"]
    env = cc._base_env(m, kind)
    assert "CLAUDE_CODE_SHELL_PREFIX" not in env and launcher.VAR not in env  # not harmonify's box
    # Claude Code's own short temp folder: its Linux sandbox's sockets didn't fit under harmonify's
    assert env["CLAUDE_CODE_TMPDIR"] == env["TMPDIR"] == "/tmp"
    assert "CLAUDE_CODE_SUBPROCESS_ENV_SCRUB" not in env  # it would turn dontAsk into default (2.1.319)
    assert {v["name"] for v in s["credentials"]["envVars"] if v["mode"] == "deny"} == {
        *(claude_code.ClaudeCode().login_var(k) for k in ("api_key_env", "token_env")),
        "ANTHROPIC_AUTH_TOKEN"}  # never in a command: the login variables, and a custom service's key


def _result(text: str, error: bool = True) -> str:
    return json.dumps({"type": "user", "message": {"content": [
        {"type": "tool_result", "tool_use_id": "t1", "is_error": error, "content": text}]}})


@posix
@pytest.mark.parametrize("line", [
    _result("Sandbox is required but failed to initialize: Failed to create bridge sockets after 5 attempts. Restart "
            "to retry. Running it outside the sandbox (dangerouslyDisableSandbox) is not allowed either."),
    _result("Exit code 71\nsandbox-exec: sandbox_apply: Operation not permitted"),
    json.dumps({"type": "result", "subtype": "error_during_execution", "is_error": True, "errors": [
        "Sandbox required but unavailable: sandbox is enabled but dependencies are missing: socat not installed"]}),
], ids=["fails-at-first-command", "macos-nested", "refused-to-start"])
def test_a_round_whose_sandbox_cant_start_stops(tmp_path, line):
    """A session whose sandbox failed (Claude Code 2.1.319 goes on, refusing all commands) is stopped with its words."""
    cc = claude_code.ClaudeCode()
    m = layout.Migration(tmp_path / "A_20261110-120000")
    cc.session_started(m, tmp_path / "1.jsonl")
    assert cc.round_refusal() == ""
    cc.events(_result("ls: ./sandbox: No such file or directory\nsandbox_apply: in a file the agent read", False))
    assert cc.round_refusal() == ""  # a command's own output naming it isn't Claude Code's words
    cc.events(line)
    assert "sandbox couldn't start" in cc.round_refusal() and cc.round_failure() == cc.round_refusal()
    cc.session_started(m, tmp_path / "2.jsonl")  # the next session starts clean
    assert cc.round_refusal() == ""


class _Model(http.server.BaseHTTPRequestHandler):
    """A stand-in for the model's API: in a round (Bash offered), the n-th answer asks for steps[n]: a Bash call, or
    a (tool, input) pair."""
    steps: list[str | tuple[str, dict]] = []

    def log_message(self, format, *args):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("content-length", 0))) or b"{}")
        done = sum(1 for msg in body.get("messages", []) if isinstance(msg.get("content"), list)
                   for c in msg["content"] if c.get("type") == "tool_result")
        ask = "messages" in self.path and "count_tokens" not in self.path and done < len(self.steps) and \
            "Bash" in [t.get("name") for t in body.get("tools", [])]
        tool, args = (("Bash", {"command": s}) if isinstance(s := self.steps[done], str) else s) if ask else ("", {})
        block = {"type": "tool_use", "id": f"toolu_{uuid.uuid4().hex[:20]}", "name": tool, "input": {}} if ask \
            else {"type": "text", "text": ""}
        delta = {"type": "input_json_delta", "partial_json": json.dumps(args)} if ask \
            else {"type": "text_delta", "text": "done"}
        self.send_response(200)
        self.send_header("content-type", "text/event-stream")
        self.end_headers()
        for data in ({"type": "message_start", "message": {"id": "msg_1", "type": "message", "role": "assistant",
                      "model": "m", "content": [], "stop_reason": None, "usage": {"input_tokens": 1, "output_tokens": 1}}},
                     {"type": "content_block_start", "index": 0, "content_block": block},
                     {"type": "content_block_delta", "index": 0, "delta": delta},
                     {"type": "content_block_stop", "index": 0},
                     {"type": "message_delta", "delta": {"stop_reason": "tool_use" if ask else "end_turn"},
                      "usage": {"output_tokens": 1}},
                     {"type": "message_stop"}):
            self.wfile.write(f"event: {data['type']}\ndata: {json.dumps(data)}\n\n".encode())


def _real_round(tmp_path, monkeypatch, kind, steps, check=False):
    """A real Claude Code round of `kind` exactly as harmonify prepares it (its settings, its environment), the model a
    stand-in on loopback asking for each of `steps(m, other)` (_Model): m with key-store decoys harmonify
    withholds (_decoys), beside another migration. `check`: the code check's session (Backend.checking). Returns m and
    what the commands said."""
    program = shutil.which("claude")
    if program is None or sys.platform == "linux" and not (shutil.which("bwrap") and shutil.which("socat")):
        pytest.skip("Claude Code and its sandbox's programs aren't installed here")
    tools_config(tmp_path, migrations_dir=str(tmp_path / "p"))
    monkeypatch.setattr(claude_code.ClaudeCode, "program", lambda self: Path(program))
    top = config.migrations_path()
    m, other = layout.Migration(top / "A_20261110-120000"), layout.Migration(top / "B_20261101-090000")
    for x in (m, other):  # migrations harmonify knows: each with its record
        x.records.mkdir(parents=True)
        layout.write_record(x, {"format": layout.FORMAT, "id": uuid.uuid4().hex, "app": "A",
                                "created": "2026-11-10T12:00:00Z"})
    for p in [*_decoys(m, other), other.work / "notes.txt", m.work / "source/main.kt"]:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("withheld\n")
    (m.work / "migrated").mkdir(parents=True)
    (m.work / "JOURNAL.md").write_text("journal\n")
    subprocess.run(["git", "init", "-q", str(m.work / "migrated")], check=True)
    (m.data / "relay/requests").mkdir(parents=True)
    m.inventory.mkdir(parents=True)
    _Model.steps = steps(m, other)
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Model)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        (tmp_path / "claude-home").mkdir()  # a Claude Code folder never used yet: harmonify makes its projects folder
        monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude-home"))
        cc = claude_code.ClaudeCode()
        cc.checking = check
        argv = cc.inventory_command(m, "claude-sonnet-4-5", "low", "Run the steps.") if kind == "inventory" \
            else cc.command(m, "claude-sonnet-4-5", "low", kind)
        env = cc._base_env(m, kind) | {
            "ANTHROPIC_BASE_URL": f"http://127.0.0.1:{server.server_address[1]}", "ANTHROPIC_API_KEY": "sk-ant-test",
            "CLAUDE_CONFIG_DIR": str(tmp_path / "claude-home"), "NO_PROXY": "127.0.0.1",
            "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1"}
        for k in ("HTTPS_PROXY", "HTTP_PROXY", "https_proxy", "http_proxy", "ALL_PROXY", "all_proxy"):
            env.pop(k, None)
        r = subprocess.run(argv, cwd=m.inventory if kind == "inventory" else m.work, env=env, capture_output=True,
                           text=True, timeout=300, stdin=subprocess.DEVNULL)
    finally:
        server.shutdown()
    events = [json.loads(line) for line in r.stdout.splitlines() if line.startswith("{")]
    results = [c.get("content") for e in events if isinstance(e.get("message"), dict)  # a refusal's is its text
               for c in e["message"].get("content") or [] if isinstance(c, dict) and c.get("type") == "tool_result"]
    return m, json.dumps(results) + "\n" + r.stderr[-2000:]


def _decoys(m, other):
    """Key stores harmonify withholds: another migration's, this one's original copy's, and the original app built with
    them in its records."""
    return [other.original / "release.jks", m.original / "app/release.jks", m.records / "original-app.apk"]


def _harmonifys(m, other):
    """A file in each of harmonify's own folders (box.HARMONIFYS) a migrate round doesn't need: the build-fix mailbox,
    Claude Code's and Codex's folders, the project's Git history (the builds' alone), and another migration's values
    and mailbox."""
    files = [m.data / "relay-build/replies/r", m.data / "codex/state", m.data / "inventory-codex/state",
             m.data / "claude/x", m.data / "git/HEAD", other.data / "agent/hmfy.json", other.data / "relay/replies/r"]
    for p in files:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("withheld\n")
    return files


def _reads(paths) -> str:
    return "".join(f"cat '{p}' >/dev/null 2>&1 && echo 'READ {p.name}'\n" for p in paths)


@posix
def test_a_rounds_command_reads_no_withheld_file_in_claude_codes_sandbox(tmp_path, monkeypatch):
    """In the real Claude Code, any round command runs sandboxed: never a withheld key store, no write outside its
    folders or into its source copy."""
    away = Path(__file__).resolve().parents[1] / f".claude-sandbox-probe-{uuid.uuid4().hex[:8]}"  # not a temp folder
    check = tmp_path / "check.sh"

    def steps(m, other):
        own = _harmonifys(m, other)
        (m.data / "agent").mkdir()
        (m.data / "agent/hmfy.json").write_text("values\n")  # its tool's values: what hmfy reads
        check.write_text(_reads([*_decoys(m, other), *own])
                         + f"cat '{m.data}/agent/hmfy.json' >/dev/null && echo VALUES-OK\n"
                         + "cat JOURNAL.md >/dev/null && echo x > migrated/out.txt && echo WORK-OK\n"
                         + f"echo x > '{m.data}/relay/requests/probe' && echo MAIL-OK\n"
                         + f"cat '{other.work}/notes.txt' >/dev/null && echo OTHER-WORK-OK\n"
                         + 'f=$(mktemp) && rm -f "$f" && echo MKTEMP-OK\n')  # macOS: the account's temp folder
        return [f"sh {check}",  # and plain commands, each its own call
                f"grep -q withheld '{m.original}/app/release.jks' && echo 'READ by grep'; "
                "grep -q journal JOURNAL.md && echo GREP-OK",
                f"python3 -c \"open('{away}', 'w')\" && echo 'WROTE outside'; "
                "python3 -c \"open('source/new.txt', 'w')\" && echo 'WROTE source'; python3 -c \"print('PY-OK')\"",
                "git -C migrated status --short && echo GIT-OK"]

    m, said = _real_round(tmp_path, monkeypatch, "migrate", steps)
    if away.exists():
        away.unlink()
    assert all(w in said for w in ("VALUES-OK", "WORK-OK", "MAIL-OK", "OTHER-WORK-OK", "MKTEMP-OK", "GREP-OK", "PY-OK",
                                   "GIT-OK")), said
    assert "READ " not in said and "WROTE " not in said, said
    assert (m.work / "migrated/out.txt").exists() and not (m.work / "source/new.txt").exists()


@posix
@pytest.mark.parametrize("check", [True, False], ids=["code-check", "list-pass"])
def test_the_inventory_passs_commands_run_in_the_rounds_sandbox_writing_as_codexs(tmp_path, monkeypatch, check):
    """The list pass's commands write only its folder and temp, never read withheld files or the agent's values; the
    code check's session also never reads the list or the agent's notes."""
    away = Path(__file__).resolve().parents[1] / f".claude-sandbox-probe-{uuid.uuid4().hex[:8]}"  # not a temp folder
    script = tmp_path / "check.sh"

    def listed(m):
        return [m.data / "features.json", m.data / "features.before.json", m.data / "features.json.bad",
                m.work / "JOURNAL.md", m.work / "screenshots/shot.png"]

    def steps(m, other):
        values = m.data / "agent/hmfy.json"
        values.parent.mkdir(parents=True)
        values.write_text("withheld\n")
        for p in listed(m):
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text("listed\n")
        script.write_text(_reads([*_decoys(m, other), values, *_harmonifys(m, other)])
                         + "".join(f"cat '{p}' >/dev/null 2>&1 && echo 'LISTED {p.name}'\n" for p in listed(m))
                         + f"cd '{m.data}' && grep -rqs listed . --include='feat*' && echo 'LISTED by grep'; cd -\n"
                         + f"grep -q withheld '{m.work}/source/main.kt' && echo SOURCE-OK\n"
                         + "echo '{}' > answer.json && mkdir -p .harmonify/tmp && echo x > .harmonify/tmp/t && echo INV-OK\n"
                         + 'f=$(mktemp) && rm -f "$f" && echo MKTEMP-OK\n'
                         + "".join(f"echo TAMPER >> '{p}' 2>/dev/null\n" for p in (
                             m.data / "claude/inventory-settings.json", m.data / "relay/requests/probe",
                             m.work / "source/main.kt", m.work / "migrated/new.txt", m.original / "new.txt")))
        return [f"sh {script}", f"python3 -c \"open('{away}', 'w')\" && echo 'WROTE outside'; python3 -c \"print('PY-OK')\""]

    m, said = _real_round(tmp_path, monkeypatch, "inventory", steps, check)
    if away.exists():
        away.unlink()
    assert all(w in said for w in ("SOURCE-OK", "INV-OK", "MKTEMP-OK", "PY-OK")), said
    assert "READ " not in said and "WROTE " not in said, said
    if check:
        assert "LISTED" not in said, said
    else:
        assert all(f"LISTED {p.name}" in said for p in listed(m)) and "LISTED by grep" in said, said
    assert (m.inventory / "answer.json").exists()
    assert "TAMPER" not in (m.data / "claude/inventory-settings.json").read_text() + (m.work / "source/main.kt").read_text()
    assert not [p for p in (m.data / "relay/requests/probe", m.work / "migrated/new.txt", m.original / "new.txt")
                if p.exists()]


@posix
def test_a_rounds_write_rules_hold_after_its_shell_runs_cd(tmp_path, monkeypatch):
    """In the real Claude Code, its current folder follows the AI's `cd`, and a rule on ./ followed it. After a
    `cd` into a subfolder, a Write anywhere in the work folder is still allowed; after a `cd` into source/, a Write
    there is still refused."""
    def steps(m, other):
        return ["mkdir -p migrated/sub && cd migrated/sub && echo CD-OK",
                ("Write", {"file_path": str(m.work / "migrated/after-cd.txt"), "content": "x\n"}),
                ("Write", {"file_path": str(m.work / "notes.md"), "content": "x\n"}),
                f"cd '{m.work}/source' && echo CD-SOURCE-OK",
                ("Write", {"file_path": str(m.work / "source/added.kt"), "content": "x\n"})]

    m, said = _real_round(tmp_path, monkeypatch, "migrate", steps)
    assert "CD-OK" in said and "CD-SOURCE-OK" in said, said
    assert (m.work / "migrated/after-cd.txt").exists() and (m.work / "notes.md").exists(), said
    assert not (m.work / "source/added.kt").exists() and said.count("denied by your permission settings") == 1, said
