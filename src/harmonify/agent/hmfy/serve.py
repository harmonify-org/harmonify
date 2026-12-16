"""The forwarder's command server (POSIX): a device command forwarded from a sandboxed AI tool runs forked from this
process, which loaded hmfy once for the round (a Python start and hmfy's imports cost ~100 ms per command, measured).
Single-threaded, so forking is safe. A message on the socket (file descriptor argv[1]) is the command's argv as JSON
with two descriptors: its output, and its status (its PID, then its exit code, a line each; negative: that signal)."""

import atexit
import contextlib
import json
import os
import signal
import socket
import sys
import threading
import traceback

from harmonify.agent.hmfy.__main__ import main


def _command(argv: list[str], out: int) -> None:
    """Ends as `python -m harmonify.agent.hmfy` would, except that the modules aren't torn down: that writes to most
    of the memory shared with the server, which the system then copies (measured: 26 of a forked command's 28 ms)."""
    null = os.open(os.devnull, os.O_RDONLY)
    os.dup2(null, 0)
    os.dup2(out, 1)
    os.dup2(out, 2)
    os.close(null)
    os.close(out)
    try:
        main(argv)
        code = 0
    except SystemExit as e:
        code = e.code if isinstance(e.code, int) else 0 if e.code is None else 1
        if not isinstance(e.code, int | None):
            print(e.code, file=sys.stderr)
    except BaseException:
        traceback.print_exc()
        code = 1
    threading._shutdown()  # type: ignore[attr-defined]  # the interpreter's own wait for non-daemon threads
    atexit._run_exitfuncs()
    for stream in (sys.stdout, sys.stderr):
        with contextlib.suppress(OSError, ValueError):
            stream.flush()
    os._exit(code & 0xFF)


def serve(sock: socket.socket) -> None:
    signal.signal(signal.SIGCHLD, signal.SIG_IGN)  # each command's watcher is reaped by the system
    while True:
        fds: list[int] = []
        try:
            msg, fds, _, _ = socket.recv_fds(sock, 1 << 16, 2)
            argv = json.loads(msg) if msg and len(fds) == 2 else None
        except (OSError, ValueError):
            argv = None
        if not isinstance(argv, list) or not all(isinstance(a, str) for a in argv):
            return
        out, status = fds
        if os.fork() == 0:  # the command's watcher: forks the command, says its PID, waits, says its exit code
            signal.signal(signal.SIGCHLD, signal.SIG_DFL)
            sock.close()
            pid = os.fork()
            if pid == 0:
                os.close(status)
                _command(argv, out)
            os.close(out)
            os.write(status, f"{pid}\n".encode())
            code = os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1])
            os.write(status, f"{code}\n".encode())
            os._exit(0)
        os.close(out)
        os.close(status)


if __name__ == "__main__":
    serve(socket.socket(fileno=int(sys.argv[1])))
