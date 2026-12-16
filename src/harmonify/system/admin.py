"""Admin rights through the OS's own prompt: Linux pkexec, Windows UAC (ShellExecuteExW with the runas verb).
harmonify never reads a password and never runs elevated itself: only the one program asked for does. Callers pass
every value as its own argv item; a script, when one is needed, is a constant string of the caller's."""

from __future__ import annotations

import os
import shlex
import subprocess
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

from harmonify.messages import t
from harmonify.system import host

State = Literal["ok", "refused", "unavailable", "failed"]
NO_AGENT = "No authentication agent found"  # pkexec's error with no polkit agent to ask the user


@dataclass(frozen=True)
class Result:
    """ok: the program ran and exited 0; refused: the prompt was dismissed or not authorised; unavailable: no prompt
    was possible, the command was printed for the user to run; failed: the program ran and exited non-zero."""

    state: State
    command: str  # the command as a person would type it, for the "run this" and "ask IT" lines


def shown(argv: Sequence[str]) -> str:
    """`argv` as typed in an admin terminal on this OS."""
    if sys.platform == "win32":
        return subprocess.list2cmdline(list(argv))
    return shlex.join(["sudo", *argv])


def run_admin(argv: Sequence[str], why: str) -> Result:
    """Runs `argv` (an absolute program and its arguments) with admin rights and waits for it. `why` is printed
    above the command when the user has to run it by hand."""
    if not os.path.isabs(argv[0]):  # a bare name is looked up in the current folder first on Windows
        raise ValueError(f"run_admin needs an absolute program path, got {argv[0]!r}")
    command = shown(argv)
    if sys.platform == "win32":
        state = _windows(argv)
    else:
        state = _pkexec(argv)
    if state == "unavailable":
        _manual(command, why)
    return Result(state, command)


def _pkexec(argv: Sequence[str]) -> State:
    pkexec = host.which("pkexec")
    if pkexec is None:
        return "unavailable"
    # stdin stays the terminal (pkexec's own text prompt needs it); stderr is read to tell "no agent" from a refusal,
    # the program's own errors are passed on
    r = subprocess.run([pkexec, *argv], stderr=subprocess.PIPE, encoding="utf-8", errors="replace")
    if NO_AGENT in r.stderr:
        return "unavailable"
    if r.stderr:
        sys.stderr.write(r.stderr)
    if r.returncode == 0:
        return "ok"
    return "refused" if r.returncode in (126, 127) else "failed"


def _manual(command: str, why: str) -> None:
    from harmonify import terminal

    manual = t("admin.manual.windows" if sys.platform == "win32" else "admin.manual")
    if terminal._frame is None:  # `harmonify uninstall`: the reason, what to do, the command, then Enter
        print(why, manual, f"  {command}", sep="\n", flush=True)
        terminal.text("")  # Enter once it ran; the caller checks the result itself
        return
    # a note: drawn on the question's screen (a print would be cleared away); unwrapped, so a copy of it is the
    # exact command
    terminal.note(f"  {command}", wrap=False)
    terminal.text(manual, why=[why] if why else [])


def _windows(argv: Sequence[str]) -> State:  # pragma: no cover - Windows only; the VM check runs it
    from harmonify.system import win32

    return win32.run_as_admin(list(argv))
