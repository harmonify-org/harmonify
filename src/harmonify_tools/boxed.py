"""Claude Code's prefix on Windows (CLAUDE_CODE_SHELL_PREFIX): the one command harmonify's hook wrote in Claude Code's
invocation runs in the round's box, anything else is refused; `--powershell` does the same for the hook's rewrite of a
PowerShell tool command. It starts for every command, so it stays outside the harmonify package: the command goes over
a named pipe to the round's command service, already in the box, or starts the box here when there is none."""

import base64
import binascii
import json
import os
import re
import sys

COMMAND = "harmonify-box"
# the hook's rewrite in the text Claude Code hands the prefix (quoted or not: base64 needs no quotes)
WORD = re.compile(rf"(?<![\w./\\-]){COMMAND} ([A-Za-z0-9_-]+=*)(?![\w=-])")
VAR = "HARMONIFY_BOX_POLICY"  # the round's policy file (harmonify.system.box.launcher.VAR)
REFUSED = 126  # the shell's "can't run" (launcher.REFUSED)
BUSY, GONE = 231, (2, 3)  # ERROR_PIPE_BUSY: every instance serves a command; no such pipe: the service has ended
# an error line of a refusal, as Windows, Python, node and harmonify's own tools word one (a path the box keeps out
# shows as missing, as on Linux); the network's; a Windows path in either, maybe as Python's repr writes it
DENIED = re.compile(r"Access is denied|Permission denied|Operation not permitted|No such file or directory|WinError 5\b"
                    r"|EACCES|EPERM|ENOENT|Cannot find path|Access to the path\b", re.I)  # the last two: PowerShell's
NETWORK = re.compile(r"getaddrinfo failed|No such host is known|forbidden by its access permissions|WinError 100(13|51)\b"
                     r"|Network is unreachable|Could not resolve host|ENOTFOUND|EAI_AGAIN|ENETUNREACH", re.I)
WINPATH = re.compile(r"[A-Za-z]:(?:\\\\|\\|/)[^\s'\"`,;()<>|*?]*")
POWERSHELL = "--powershell"  # the hook's rewrite of a PowerShell tool command (claude_windows.rewrite)
# what Claude Code 2.1.319's PowerShell tool puts around a command: UTF-8 for files and for what goes to a native
# program, plain text, and the exit code a native program or the last statement left. Here also the code page
# Claude Code's PowerShell reads this launcher's output in. Not before a script's own param() or begin/process blocks
PRELUDE = ("try {{ $PSDefaultParameterValues['Out-File:Encoding'] = 'utf8' }} catch {{}}; "
           "if ($ExecutionContext.SessionState.LanguageMode -eq 'FullLanguage') {{ "
           "try {{ $OutputEncoding = [System.Text.UTF8Encoding]::new() }} catch {{}}; "
           "try {{ [Console]::OutputEncoding = [System.Text.Encoding]::GetEncoding({cp}) }} catch {{}}; "
           "if ($null -ne $PSStyle) {{ try {{ $PSStyle.OutputRendering = 'PlainText' }} catch {{}} }} }}; ")
SUFFIX = "\n$_ec = if ($null -ne $LASTEXITCODE) { $LASTEXITCODE } elseif ($?) { 0 } else { 1 }\nexit $_ec"
BLOCKS = re.compile(r"(?:\s|;|#[^\n]*|<#.*?#>)*(?:param\s*\(|(?:begin|process|end|clean|dynamicparam)\s*\{)",
                    re.I | re.S)
TOO_LONG = 32000  # characters of PowerShell's command line (CreateProcessW takes 32,767), as Claude Code's own limit


class Refused(ValueError):
    pass


class Said:
    """A round command's error output as it passes (as box.command_shell's filter on Linux and macOS): a
    refused path the box keeps out (`rules`' roots, not a folder it shows) is "private"; one in a folder it shows
    read-only (ro, ro_inside_rw `fixed`), "write"; a refused name or host, "network". `line` is the agent's one line
    for them, "" when there were none. `rules`: windows.prepare's record["blocked"]."""

    def __init__(self, rules: dict) -> None:
        self.rules, self.held, self.found, self.last = rules, b"", set(), ""

    def feed(self, data: bytes) -> None:
        lines = (self.held + data).split(b"\n")
        self.held = lines.pop()
        for line in lines:
            self._judge(line.decode("utf-8", "replace"))

    def _judge(self, text: str) -> None:
        """A line, and the line before it joined to it: PowerShell wraps an error at its width (120 characters with
        its output in a pipe), at a space or within a long path (measured: Windows CI's temp folders)."""
        text = text.rstrip("\r")
        self._class(text)
        if self.last:
            self._class(self.last + text)
        self.last = text

    def _class(self, text: str) -> None:
        if NETWORK.search(text):
            self.found.add("network")
        elif DENIED.search(text) and (paths := WINPATH.findall(text)):
            p = paths[-1].replace("\\\\", "\\").replace("/", "\\").rstrip("\\.").lower()  # as Windows compares

            def under(key: str) -> bool:
                return any(p == f or p.startswith(f.rstrip("\\") + "\\") for f in self.rules[key])

            if under("fixed") or (under("ro") and not under("rw")):
                self.found.add("write")
            elif under("roots") and not under("ro") and not under("rw"):
                self.found.add("private")

    def line(self) -> str:
        if self.held:
            self._judge(self.held.decode("utf-8", "replace"))
            self.held = b""
        got = [c for c in ("private", "write", "network") if c in self.found]
        return self.rules["pre"] + "; ".join(self.rules["texts"][c] for c in got) + "\n" if got else ""


def encode(argv: list[str]) -> str:
    return base64.urlsafe_b64encode(json.dumps(argv, ensure_ascii=False).encode("utf-8")).decode("ascii")


def decode(text: str) -> list[str]:
    try:
        argv = json.loads(base64.urlsafe_b64decode(text.encode("ascii")).decode("utf-8"))
    except (ValueError, UnicodeError, binascii.Error) as e:
        raise Refused(f"not a command harmonify's hook wrote ({type(e).__name__})") from None
    if not (isinstance(argv, list) and argv and all(isinstance(a, str) for a in argv)):
        raise Refused("not a command harmonify's hook wrote")
    return argv


def refusal(why: str, tools: tuple[str, ...]) -> str:
    """What the agent reads when its command is refused (English: it is for the model, never shown to the user)."""
    names = " or ".join(f"`{t} ...`" for t in tools)
    return (f"Refused ({why}). On Windows, harmonify runs each command inside its sandbox without a shell: run one "
            f"plain {names} command with its arguments, with no |, &&, ;, >, $(...), backquotes, wildcards or cd.")


def ready(policy_file: str) -> dict:
    """The round's record (harmonify.system.box.windows.prepare), beside its policy file: <name>.windows.json."""
    with open(os.path.splitext(policy_file)[0] + ".windows.json", encoding="utf-8") as f:
        return json.load(f)


def guard(invocation: str) -> int:
    """The prefix: the one word harmonify's hook wrote in `invocation`, run in the round's box; anything else
    refused. Its exit code."""
    tools: tuple[str, ...] = ()
    try:
        policy = os.environ[VAR]
        record = ready(policy)
        tools = tuple(record["programs"])
        found = WORD.findall(invocation)
        if len(found) != 1:
            raise Refused("not a command harmonify's hook wrote" if not found else "more than one command")
        argv = decode(found[0])
        if argv[0] not in tools:
            raise Refused(f"{argv[0]} isn't one of this round's commands")
    except Refused as e:
        print(f"harmonify: {refusal(str(e), tools)}", file=sys.stderr)
        return REFUSED
    except (KeyError, OSError, ValueError, TypeError) as e:
        print(f"harmonify: refused: this round's sandbox settings can't be read ({type(e).__name__})", file=sys.stderr)
        return REFUSED
    said = Said(record["blocked"]) if record.get("blocked") else None
    code = ask(record["pipe"], argv, said) if record.get("pipe") else None
    if code is None:
        from harmonify.system.box import claude_windows

        code = claude_windows.run_here(policy, record, argv, said)
    if said is not None and (line := said.line()):
        sys.stderr.write(line)
        sys.stderr.flush()
    return code - 2**32 if code >= 2**31 else code  # sys.exit takes a signed int; Windows reads it back unsigned


def script(text: str, cp: int) -> str:
    """`text`, a PowerShell tool command, as PowerShell runs it in the box: Claude Code's own prelude and exit code
    around it (PRELUDE, SUFFIX), its output in code page `cp`."""
    return ("" if BLOCKS.match(text) else PRELUDE.format(cp=cp)) + text + SUFFIX


def powershell(word: str) -> int:
    """`--powershell <word>`, the hook's rewrite of a command of Claude Code's PowerShell tool (claude_windows.rewrite):
    the command's whole text run by PowerShell in the round's box; its exit code. Its error output comes with its
    output: Windows PowerShell would show a program's error output as an error record around each line."""
    import ctypes
    import subprocess

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.GetStdHandle.argtypes, k32.GetStdHandle.restype = (ctypes.c_ulong,), ctypes.c_void_p
    k32.SetStdHandle.argtypes = (ctypes.c_ulong, ctypes.c_void_p)
    sys.stdout.flush()
    sys.stderr.flush()
    os.dup2(1, 2)
    k32.SetStdHandle(0xFFFFFFF4, k32.GetStdHandle(0xFFFFFFF5))  # STD_ERROR_HANDLE: STD_OUTPUT_HANDLE's, for the box
    sys.stderr = sys.stdout
    try:
        policy = os.environ[VAR]
        record = ready(policy)
        found = decode(word)
        if len(found) != 1:
            raise Refused("not a command harmonify's hook wrote")
        if "powershell" not in record["programs"]:
            raise Refused("this round's sandbox runs no PowerShell")
    except Refused as e:
        print(f"harmonify: refused: {e}", flush=True)
        return REFUSED
    except (KeyError, OSError, ValueError, TypeError) as e:
        print(f"harmonify: refused: this round's sandbox settings can't be read ({type(e).__name__})", flush=True)
        return REFUSED
    argv = ["powershell", script(found[0], k32.GetConsoleOutputCP() or k32.GetOEMCP())]
    if len(subprocess.list2cmdline([*record["programs"]["powershell"], argv[1]])) > TOO_LONG:
        print("harmonify: refused: this command is too long for harmonify's sandbox on Windows; write it to a .ps1 "
              "file in the work folder and run that file", flush=True)
        return REFUSED
    said = Said(record["blocked"]) if record.get("blocked") else None
    code = ask(record["pipe"], argv, said, merged=True) if record.get("pipe") else None
    if code is None:
        from harmonify.system.box import claude_windows

        code = claude_windows.run_here(policy, record, argv, said)
    if said is not None and (line := said.line()):
        sys.stdout.write(line)
        sys.stdout.flush()
    return code - 2**32 if code >= 2**31 else code


def _exact(f, n: int) -> bytes:  # type: ignore[no-untyped-def]
    data = b""
    while len(data) < n and (chunk := f.read(n - len(data))):
        data += chunk
    return data


def ask(pipe: str, argv: list[str], said: Said | None = None, merged: bool = False) -> int | None:
    """`argv` run by the round's command service (over `pipe`), its output written here as it comes (its error output
    through `said` too; `merged`: with the output); its exit code. None when the service is gone (the box is then
    started here)."""
    import _winapi
    import msvcrt

    while True:
        try:  # (open() would say a Windows error only as its C library's errno)
            h = _winapi.CreateFile(pipe, _winapi.GENERIC_READ | _winapi.GENERIC_WRITE, 0, _winapi.NULL,
                                   _winapi.OPEN_EXISTING, 0, _winapi.NULL)
            break
        except OSError as e:
            if e.winerror in GONE:
                return None
            if e.winerror != BUSY:
                print(f"harmonify: refused: the sandbox couldn't be reached: {e}", file=sys.stderr)
                return REFUSED
            try:
                _winapi.WaitNamedPipe(pipe, 1000)
            except OSError:
                pass
    with open(msvcrt.open_osfhandle(h, 0), "r+b", buffering=0) as f:
        request = json.dumps({"argv": argv}).encode("utf-8")
        f.write(len(request).to_bytes(4, "little") + request)
        streams = {b"o": sys.stdout.buffer, b"e": (sys.stdout if merged else sys.stderr).buffer}
        while len(head := _exact(f, 5)) == 5:
            data = _exact(f, int.from_bytes(head[1:], "little"))
            if head[:1] == b"x":
                return int(data)
            if out := streams.get(head[:1]):
                out.write(data)
                out.flush()
                if said is not None and head[:1] == b"e":
                    said.feed(data)
    print("harmonify: the sandbox ended the command before it finished", file=sys.stderr)
    return REFUSED


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == POWERSHELL:
        sys.exit(powershell(sys.argv[2]))
    if len(sys.argv) != 2:  # Claude Code hands the prefix its whole invocation as one argument
        print("harmonify: refused: Claude Code didn't hand this command to harmonify's sandbox "
              "(CLAUDE_CODE_SHELL_PREFIX)", file=sys.stderr)
        sys.exit(REFUSED)
    sys.exit(guard(sys.argv[1]))
