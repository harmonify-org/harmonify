"""A round's command service inside the round's Windows box: one box for all the round's commands instead of one each.
Each inherited named pipe instance (only this account may open it) runs one command at a time as its own process,
streams its output back, then its exit code; a command whose prefix has gone is ended too. In a process container
(mxc) harmonify's own process serves the pipe and hands each command over this service's stdin."""

from __future__ import annotations

import base64
import contextlib
import ctypes
import json
import subprocess
import sys
import threading
from collections.abc import Callable

from harmonify.system.box import windows

REFUSED = 126  # the shell's "can't run" (launcher.REFUSED)
CONNECTED, GONE = 535, 232  # ERROR_PIPE_CONNECTED: the prefix came before the wait; ERROR_NO_DATA: and went
ALIVE_EVERY = 0.25  # seconds between two looks whether the prefix is still there


def _exact(h: int, n: int) -> bytes:
    data = b""
    while len(data) < n and (chunk := windows._read(h, n - len(data))):
        data += chunk
    return data


_READY: dict[str, subprocess.Popen] = {}  # per program: a worker started ahead, its module imported (worker)
_POOL = threading.Lock()


def _worker(program: list[str]) -> subprocess.Popen | None:
    """A worker for `program` (`<python> <options> -m <module>`): this file's --worker on its module, waiting."""
    if "-m" not in program[:-1]:
        return None
    at = program.index("-m")
    # this file by its own name: run as the service (python -m), its __name__ is "__main__", a module no worker finds
    return subprocess.Popen([*program[:at], "-m", __spec__.name, "--worker", program[at + 1]], stdin=subprocess.PIPE,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE)


def _started(program: list[str], args: list[str]) -> subprocess.Popen:
    """`program` with `args`, running: the worker started ahead for it when there is one (its next started now, in
    the background), else a process of its own."""
    key = json.dumps(program)
    with _POOL:
        p = _READY.pop(key, None)
    if p is not None and p.poll() is None:
        p.stdin.write(json.dumps(args).encode("utf-8") + b"\n")  # type: ignore[union-attr]
        p.stdin.close()  # type: ignore[union-attr]
    else:
        p = subprocess.Popen([*program, *args], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE)
    threading.Thread(target=_ahead, args=(program,), daemon=True).start()
    return p


def _ahead(program: list[str]) -> None:
    if (p := _worker(program)) is not None:
        with _POOL:
            old = _READY.pop(json.dumps(program), None)
            _READY[json.dumps(program)] = p
        if old is not None:
            old.kill()


def worker(module: str) -> int:
    """A program started ahead of its command: imports its module, then reads the command's arguments (one JSON line
    on stdin) and runs it as `python -m` does. The round's values may be rewritten after it starts, so it imports with
    no HARMONIFY_* variable set and drops every harmonify module before the command runs: only Python's and the
    libraries' modules stay imported."""
    import importlib
    import os
    import runpy

    started = dict(os.environ)
    for name in [k for k in os.environ if k.upper().startswith("HARMONIFY_")]:
        del os.environ[name]
    with contextlib.suppress(Exception, SystemExit):  # one that can't import without the round's values: not ahead
        if hasattr(importlib.import_module(module), "__path__"):  # a package: what its __main__ imports
            importlib.import_module(module + ".__main__")
    line = sys.stdin.buffer.readline()
    if not line:  # never given a command (the round ended)
        return 0
    os.environ.clear()
    os.environ.update(started)
    # and the module itself, whoever's: runpy runs it afresh as python -m does (one left imported, it warns)
    for name in [n for n in sys.modules if n.split(".")[0] in ("harmonify", "harmonify_tools")
                 or n in (module, module + ".__main__")]:
        del sys.modules[name]
    null = os.open(os.devnull, os.O_RDONLY)
    os.dup2(null, 0)
    sys.stdin = open(os.devnull, encoding="utf-8")  # noqa: SIM115
    sys.argv = [module, *json.loads(line)]
    runpy.run_module(module, run_name="__main__", alter_sys=True)
    return 0


def one(h: int, programs: dict[str, list[str]]) -> None:
    """The command the prefix sends on `h`, run; its output and exit code sent back on `h`."""
    lock = threading.Lock()

    def send(kind: bytes, data: bytes) -> bool:
        with lock:
            return windows._write(h, kind + len(data).to_bytes(4, "little") + data)

    size = int.from_bytes(_exact(h, 4), "little")
    argv = json.loads(_exact(h, size).decode("utf-8"))["argv"]
    run(argv, programs, send, lambda: bool(windows._k32.PeekNamedPipe(h, None, 0, None, None, None)))


def run(argv: list[str], programs: dict[str, list[str]], send: Callable[[bytes, bytes], bool],
        there: Callable[[], bool]) -> None:
    """`argv`, one of the round's `programs`, run; its output and exit code `send`. It ends when `there()` says its
    prefix has gone, or a send fails."""
    if argv[0] not in programs:  # the prefix refuses it first
        send(b"e", f"harmonify: refused: {argv[0]} isn't one of this round's commands\n".encode())
        send(b"x", str(REFUSED).encode())
        return
    try:
        p = _started(programs[argv[0]], argv[1:])
    except OSError as e:
        send(b"e", f"harmonify: refused: the sandbox couldn't start {argv[0]}: {e}\n".encode())
        send(b"x", str(REFUSED).encode())
        return

    def pump(stream: object, kind: bytes) -> None:
        while chunk := stream.read1(65536):  # type: ignore[attr-defined]
            if not send(kind, chunk):  # the prefix has gone
                p.kill()

    pumps = [threading.Thread(target=pump, args=(s, k), daemon=True) for s, k in ((p.stdout, b"o"), (p.stderr, b"e"))]
    for t in pumps:
        t.start()
    while True:
        try:
            code = p.wait(ALIVE_EVERY)
            break
        except subprocess.TimeoutExpired:
            if not there():  # the prefix has gone: so does this
                p.kill()
    for t in pumps:
        t.join()
    send(b"x", str(code & 0xFFFFFFFF).encode())


def stdio(programs: dict[str, list[str]]) -> None:
    """In a process container (mxc), where a process may serve no pipe (measured: ConnectNamedPipe fails there),
    harmonify's own process serves the round's pipe and hands each command over this service's input, as
    [b"r", its slot, length, the prefix's request] (b"k": its prefix has gone); its frames come back on the output,
    each [kind, slot, length, data] as one() sends them."""
    out, inp, lock = sys.stdout.buffer, sys.stdin.buffer, threading.Lock()
    gone: dict[int, threading.Event] = {}

    def sender(slot: int) -> Callable[[bytes, bytes], bool]:
        def send(kind: bytes, data: bytes) -> bool:
            with lock:
                try:
                    out.write(kind + bytes([slot]) + len(data).to_bytes(4, "little") + data)
                    out.flush()
                    return True
                except (OSError, ValueError):
                    return False
        return send

    while len(head := inp.read(6)) == 6:
        kind, slot, data = head[:1], head[1], inp.read(int.from_bytes(head[2:], "little"))
        if kind == b"k" and slot in gone:
            gone[slot].set()
        elif kind == b"r":
            gone[slot] = ended = threading.Event()
            try:
                argv = json.loads(data.decode("utf-8"))["argv"]
            except (ValueError, KeyError, TypeError):
                argv = [""]  # not the prefix's: refused
            threading.Thread(target=run, args=(argv, programs, sender(slot), lambda e=ended: not e.is_set()),
                             daemon=True).start()


def serve(h: int, programs: dict[str, list[str]]) -> None:
    while True:
        if not windows._k32.ConnectNamedPipe(h, None) and (err := ctypes.get_last_error()) != CONNECTED:
            if err != GONE:
                return
            windows._k32.DisconnectNamedPipe(h)  # a prefix that came and went: wait for the next
            continue
        try:
            one(h, programs)
        except (OSError, ValueError, KeyError, TypeError, IndexError):
            pass  # a request that wasn't the prefix's: nothing ran
        windows._k32.FlushFileBuffers(h)  # the prefix has read it all
        windows._k32.DisconnectNamedPipe(h)


def main(argv: list[str]) -> int:
    if argv[:1] == ["--worker"]:
        return worker(argv[1])
    programs = json.loads(base64.b64decode(argv[0]))
    for program in programs.values():  # each program's first worker, ahead of the round's first command
        threading.Thread(target=_ahead, args=(program,), daemon=True).start()
    if argv[1:] == ["--stdio"]:
        stdio(programs)
        return 0
    threads = [threading.Thread(target=serve, args=(int(a), programs), daemon=True) for a in argv[1:]]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
