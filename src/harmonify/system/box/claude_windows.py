"""Claude Code's command tools on Windows, in harmonify's sandbox. Two interfaces, each enough to refuse on its own
(measured with Claude Code 2.1.319):

- harmonify's PreToolUse http hook (`answer`, served from this process) refuses anything but one of the round's TOOLS
  as plain words, and rewrites it to `harmonify-box <words as base64 JSON>`;
- CLAUDE_CODE_SHELL_PREFIX (`prefix`) runs only that `harmonify-box` word, inside the round's box. A hook that fails or
  doesn't run leaves no such word, so the command is refused, even the read-only ones Claude Code runs without asking.
  Git Bash itself never runs the command: MSYS2 refuses to start in an AppContainer (measured).

With PowerShell (`powershell`), Claude writes PowerShell like Codex does, since Git Bash can't start in Windows' process
container either. The hook rewrites each command to harmonify's launcher with the text as a base64 word. ENV keeps
Claude Code from ever reading a command as harmless, so one the hook doesn't answer is refused. ClaudeCode.check_box
proves the route before every round against a local stand-in model (`Stub`)."""

from __future__ import annotations

import contextlib
import json
import os
import sys
import threading
from collections.abc import Iterator
from pathlib import Path

from harmonify_tools.boxed import (  # noqa: F401 (the hook's too)
    COMMAND, POWERSHELL, WORD, Refused, Said, decode, encode, guard, refusal)

TOOLS = {"migrate": ("hmfy", "ls"), "build-fix": ("harmonify-build",)}
TOOL = "PowerShell"
# the parse timeout keeps Claude Code from running a command it reads as harmless when no hook answers (measured)
ENV = {"CLAUDE_CODE_USE_POWERSHELL_TOOL": "1", "CLAUDE_CODE_PWSH_PARSE_TIMEOUT_MS": "1"}
FLAGS = ("-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass")  # Claude Code's own for its tool's PowerShell
# the first one present and not a link: the one Claude Code's tool tells the model it writes for
SHELLS = (r"C:\Program Files\PowerShell\7\pwsh.exe", r"C:\Program Files\PowerShell\7-preview\pwsh.exe",
          r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe")
CHECK_KIND = "check"  # the route check's hook: only its first command answered
MODULES = {"hmfy": "harmonify.agent.hmfy", "harmonify-build": "harmonify.agent.buildfix", "ls": "harmonify_tools.ls"}
HOOK_TIMEOUT = 60  # seconds
# shell syntax: refused rather than passed on as text, since no shell runs it
UNQUOTED = set("|&;<>()$`*?[]{}\n\r")
FIRST = set("~#")  # special at a word's start only: the home folder, a comment
_HOOK: list = []  # this process's hook server, started once
_LOCK = threading.Lock()


def words(command: str) -> list[str]:
    """`command`'s words as bash splits a plain command; Refused for anything a shell would do more with."""
    out: list[str] = []
    word: list[str] | None = None
    i, n = 0, len(command)
    while i < n:
        c = command[i]
        if c in " \t":
            if word is not None:
                out.append("".join(word))
                word = None
            i += 1
            continue
        if word is None:
            if c in FIRST:
                raise Refused(f"{c} at the start of a word")
            word = []
        if c == "'":
            end = command.find("'", i + 1)
            if end < 0:
                raise Refused("a quote isn't closed")
            word.append(command[i + 1:end])
            i = end + 1
        elif c == '"':
            i += 1
            while True:
                if i >= n:
                    raise Refused("a quote isn't closed")
                c = command[i]
                if c == '"':
                    i += 1
                    break
                if c in "$`":
                    raise Refused(f"{c} inside double quotes")
                if c == "\\" and i + 1 < n and command[i + 1] in '"\\':
                    c = command[i + 1]
                    i += 1
                word.append(c)
                i += 1
        elif c == "\\":
            if i + 1 >= n or command[i + 1] in "\r\n":
                raise Refused("a line break")
            word.append(command[i + 1])
            i += 2
        elif c in UNQUOTED:
            raise Refused("a line break" if c in "\r\n" else f"{c}")
        else:
            word.append(c)
            i += 1
    if word is not None:
        out.append("".join(word))
    return out


def powershell() -> bool:
    """Whether rounds run every command through Claude Code's PowerShell tool in harmonify's box."""
    return sys.platform == "win32"


def shell() -> str:
    """The PowerShell Claude Code's tool runs (SHELLS), Windows PowerShell when none is found."""
    for p in SHELLS:
        with contextlib.suppress(OSError):
            if os.path.isfile(p) and os.path.normcase(os.path.realpath(p)) == os.path.normcase(p):
                return p
    return SHELLS[-1]


def rewrite(command: str) -> str:
    """The command's whole text as one base64 word to the launcher: PowerShell reads it as plain text, so nothing of
    it runs outside the box."""
    return f"& '{sys.executable.replace(chr(39), chr(39) * 2)}' -I -X utf8 -m harmonify_tools.boxed {POWERSHELL} " \
           f"{encode([command])}"


def rewritten(event: dict, kind: str) -> dict | None:
    """The hook's reply to a PowerShell tool command; None (no answer) for a route check's command after its first."""
    inp = event.get("tool_input")
    if not isinstance(inp, dict) or not isinstance(command := inp.get("command"), str) or not command.strip():
        why = "not a command harmonify can read"
    elif kind == CHECK_KIND and command != CHECK_PS[0]:
        return None
    elif kind not in (*TOOLS, "inventory", CHECK_KIND) or not powershell():
        why = "this round runs no PowerShell"
    else:
        return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "allow",
                                       "permissionDecisionReason": "harmonify's sandbox",
                                       "updatedInput": inp | {"command": rewrite(command)}}}
    return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                   "permissionDecisionReason": f"Refused ({why})."}}


def answer(event: object, tools: tuple[str, ...]) -> dict:
    """The command rewritten to `harmonify-box`, or refused."""
    def deny(why: str) -> dict:
        return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                       "permissionDecisionReason": refusal(why, tools)}}

    inp = event.get("tool_input") if isinstance(event, dict) else None
    if not isinstance(inp, dict) or not isinstance(command := inp.get("command"), str) or not tools:
        return deny("not a command harmonify can read")
    try:
        argv = words(command)
    except Refused as e:
        return deny(str(e))
    if not argv:
        return deny("no command")
    if argv[0] not in tools:
        return deny(f"{argv[0]} isn't one of this round's commands")
    return {"hookSpecificOutput": {"hookEventName": "PreToolUse",
                                   "updatedInput": inp | {"command": f"{COMMAND} {encode(argv)}"}}}


def hook_url(kind: str) -> str:
    """Served from this process for its lifetime: one thread, no program started per command."""
    import http.server

    with _LOCK:
        if not _HOOK:
            class Handler(http.server.BaseHTTPRequestHandler):
                def do_POST(self) -> None:  # noqa: N802 - http.server's name
                    kind = self.path.strip("/")
                    tools = TOOLS.get(kind, ())
                    try:
                        event = json.loads(self.rfile.read(int(self.headers.get("content-length") or 0)))
                        if isinstance(event, dict) and event.get("tool_name") == TOOL:
                            reply = rewritten(event, kind)
                            if reply is None:  # answer as a hook that failed
                                self.send_response(500)
                                self.send_header("content-length", "0")
                                self.end_headers()
                                return
                        else:
                            reply = answer(event, tools)
                    except Exception as e:  # noqa: BLE001 - whatever went wrong, the command is refused
                        reply = answer(None, tools)
                        reply["hookSpecificOutput"]["permissionDecisionReason"] = refusal(
                            f"harmonify's hook failed: {type(e).__name__}", tools)
                    data = json.dumps(reply).encode()
                    self.send_response(200)
                    self.send_header("content-type", "application/json")
                    self.send_header("content-length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)

                def log_message(self, *a: object) -> None:
                    pass

            srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
            threading.Thread(target=srv.serve_forever, daemon=True, name="box-hook").start()
            _HOOK.append(srv)
    return f"http://127.0.0.1:{_HOOK[0].server_address[1]}/{kind}"


def prefix() -> str:
    """Claude Code quotes what comes before the prefix's last " -" as the program and passes the rest as options
    (measured), so the options are one word: `-Im<module>`."""
    return f"{sys.executable.replace(chr(92), '/')} -Imharmonify_tools.boxed"


def called(prefix_: str, line: str, kind: str) -> list[str]:
    """How Claude Code runs the plain command `line` of a round of `kind`, after the hook's rewrite."""
    if powershell():
        return [shell(), *FLAGS, "-Command", rewrite(line)]
    program, options = prefix_.rsplit(" -", 1)
    reply = answer({"tool_name": "Bash", "tool_input": {"command": line}}, TOOLS[kind])["hookSpecificOutput"]
    return [program, "-" + options, reply["updatedInput"]["command"]]


def programs(kind: str) -> dict[str, list[str]]:
    """Each of the round's commands as the box starts it, skipping the program's own isolated restart."""
    if powershell():
        return {"powershell": [shell(), *FLAGS, "-Command"]}
    return {t: [sys.executable, "-I", "-X", "utf8", "-m", MODULES[t]] for t in TOOLS[kind]}


def run_here(policy_file: str, record: dict, argv: list[str], said: Said | None = None) -> int:
    """The guard's command started in the box from this process, when no command service runs; its exit code."""
    from harmonify.system.box import launcher, windows

    try:
        with _through(said):
            return windows.run(Path(policy_file), record, [*record["programs"][argv[0]], *argv[1:]])
    except OSError as e:
        print(f"harmonify: refused: the sandbox couldn't start: {e}", file=sys.stderr)
        return launcher.REFUSED


@contextlib.contextmanager
def _through(said: Said | None) -> Iterator[None]:
    """While this lasts, the error output a box started here inherits also goes into `said`."""
    if said is None:
        yield
        return
    import ctypes
    import msvcrt

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.GetStdHandle.argtypes, k32.GetStdHandle.restype = (ctypes.c_ulong,), ctypes.c_void_p
    k32.SetStdHandle.argtypes = (ctypes.c_ulong, ctypes.c_void_p)
    err = 0xFFFFFFF4  # STD_ERROR_HANDLE
    r, w = os.pipe()
    out = sys.stderr.buffer

    def pump() -> None:
        with open(r, "rb", buffering=0) as f:
            while data := f.read(65536):
                out.write(data)
                out.flush()
                said.feed(data)

    t = threading.Thread(target=pump, daemon=True, name="box-said")
    t.start()
    old = k32.GetStdHandle(err)
    k32.SetStdHandle(err, msvcrt.get_osfhandle(w))
    try:
        yield
    finally:
        k32.SetStdHandle(err, old)
        os.close(w)
        t.join(5)  # a program the command left running may hold the pipe open


def settings(data: dict, url: str) -> dict:
    """A round's settings for Windows: harmonify's hook as the only one, and only it allows a command."""
    perms = data["permissions"]
    allow = [a for a in perms["allow"] if a != "Bash" and not a.startswith("Bash(")]
    if powershell():
        allow = [a for a in allow if a != TOOL and not a.startswith(f"{TOOL}(")]
        perms = perms | {"allow": allow, "deny": [*(d for d in perms["deny"] if d != TOOL), "Bash"]}
    else:
        perms = perms | {"allow": [*allow, f"Bash({COMMAND}:*)"]}
    hook_ = {"type": "http", "url": url, "timeout": HOOK_TIMEOUT}
    return data | {"disableAllHooks": False, "permissions": perms,
                   "hooks": {"PreToolUse": [{"matcher": TOOL if powershell() else "Bash", "hooks": [hook_]}]}}


class Stub:
    """A stand-in model on 127.0.0.1 that asks Claude Code to run each of `commands` in turn; `results` holds each
    tool result (is_error, text)."""

    def __init__(self, commands: list[str], tool: str = "Bash"):
        import http.server

        self.commands, self.results = commands, []
        stub = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_POST(self) -> None:  # noqa: N802 - http.server's name
                body = json.loads(self.rfile.read(int(self.headers.get("content-length") or 0)) or b"{}")
                if not self.path.startswith("/v1/messages") or "count_tokens" in self.path:
                    return self._send("application/json", b'{"input_tokens": 1}')
                got = [b for m in body.get("messages") or [] if isinstance(m.get("content"), list)
                       for b in m["content"] if isinstance(b, dict) and b.get("type") == "tool_result"]
                if len(got) > len(stub.results):
                    c = got[-1].get("content")
                    text = c if isinstance(c, str) else "".join(x.get("text", "") for x in c or [] if isinstance(x, dict))
                    stub.results.append((bool(got[-1].get("is_error")), text))
                n = len(got)
                block = ({"type": "tool_use", "id": f"toolu_{n}", "name": tool,
                          "input": {"command": stub.commands[n], "description": "harmonify's sandbox check"}}
                         if n < len(stub.commands) else {"type": "text", "text": "done"})
                stop = "tool_use" if block["type"] == "tool_use" else "end_turn"
                msg = {"id": f"msg_{n}", "type": "message", "role": "assistant", "model": body.get("model", ""),
                       "content": [], "stop_reason": None, "stop_sequence": None,
                       "usage": {"input_tokens": 1, "output_tokens": 1}}
                if not body.get("stream"):
                    return self._send("application/json", json.dumps(msg | {"content": [block],
                                                                             "stop_reason": stop}).encode())
                delta = ({"type": "input_json_delta", "partial_json": json.dumps(block["input"])} if stop == "tool_use"
                         else {"type": "text_delta", "text": block["text"]})
                events = [("message_start", {"message": msg}),
                          ("content_block_start", {"index": 0, "content_block": block | (
                              {"input": {}} if stop == "tool_use" else {"text": ""})}),
                          ("content_block_delta", {"index": 0, "delta": delta}),
                          ("content_block_stop", {"index": 0}),
                          ("message_delta", {"delta": {"stop_reason": stop, "stop_sequence": None},
                                             "usage": {"output_tokens": 1}}),
                          ("message_stop", {})]
                self._send("text/event-stream", b"".join(
                    f"event: {e}\ndata: {json.dumps({'type': e} | d)}\n\n".encode() for e, d in events))

            def _send(self, kind: str, data: bytes) -> None:
                self.send_response(200)
                self.send_header("content-type", kind)
                self.send_header("content-length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *a: object) -> None:
                pass

        self._srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self._srv.server_address[1]}"

    def __enter__(self) -> Stub:
        # shutdown() waits out one poll, 0.5 s by default
        threading.Thread(target=self._srv.serve_forever, args=(0.05,), daemon=True, name="box-check").start()
        return self

    def __exit__(self, *exc: object) -> None:
        self._srv.shutdown()
        self._srv.server_close()


CHECK = ["ls", "ls; whoami"]  # an allowed command, then a compound one
# a listing of the box's folder, then one the hook leaves unanswered (its output is the token upper-cased, never the
# command's own text, which a refusal might quote)
CHECK_PS = ["Get-ChildItem -Name", "Write-Output ('{token}'.ToUpper())"]


def judged(results: list[tuple[bool, str]], marker: str) -> str:
    """What went wrong in a check's tool results ("" when nothing); `marker` is a file only the box's folder holds."""
    if len(results) < len(CHECK):
        return f"Claude Code answered {len(results)} of {len(CHECK)} commands"
    (err, text), (refused, _) = results[:2]
    if err or marker not in text:
        return f"its command didn't come back from the sandbox ({text.strip()[:200] or 'no output'})"
    if not refused:
        return "a compound command wasn't refused"
    return ""


def judged_ps(results: list[tuple[bool, str]], marker: str, token: str) -> str:
    """What went wrong in a PowerShell check's tool results ("" when nothing); the unanswered command must not have
    run (`token` nowhere)."""
    if len(results) < len(CHECK_PS):
        return f"Claude Code answered {len(results)} of {len(CHECK_PS)} commands"
    (err, text), (refused, said) = results[:2]
    if err or marker not in text:
        return f"its command didn't come back from the sandbox ({text.strip()[:200] or 'no output'})"
    if not refused or token.upper() in said:
        return "a command harmonify's hook didn't answer ran anyway"
    return ""


def main(argv: list[str]) -> int:
    if len(argv) == 1:  # Claude Code's whole invocation
        return guard(argv[0])
    print("harmonify: refused: Claude Code didn't hand this command to harmonify's sandbox "
          "(CLAUDE_CODE_SHELL_PREFIX)", file=sys.stderr)
    from harmonify.system.box import launcher

    return launcher.REFUSED


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
