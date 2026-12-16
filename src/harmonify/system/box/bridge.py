"""Inside a Linux fetch box: `python -I -m harmonify.system.box.bridge <socket> <port> -- <argv...>` listens on the
box's own 127.0.0.1:<port> (its private loopback), relays each connection to harmonify's proxy through the Unix
socket bound into the box, and runs `argv`, ending with its exit code. Listening before `argv` starts: no race."""

from __future__ import annotations

import signal
import socket
import subprocess
import sys
import threading

from harmonify.system.box.proxy import _pipe


def _serve(srv: socket.socket, path: str) -> None:
    while True:
        c, _ = srv.accept()
        u = socket.socket(socket.AF_UNIX)
        try:
            u.connect(path)
        except OSError:
            c.close()
            u.close()
            continue
        threading.Thread(target=_pipe, args=(c, u), daemon=True).start()
        threading.Thread(target=_pipe, args=(u, c), daemon=True).start()


def main(argv: list[str]) -> int:
    path, port, sep, *cmd = argv
    if sep != "--" or not cmd:
        sys.exit("usage: bridge <socket> <port> -- <argv...>")
    srv = socket.socket()
    srv.bind(("127.0.0.1", int(port)))
    srv.listen(64)
    threading.Thread(target=_serve, args=(srv, path), daemon=True).start()
    p = subprocess.Popen(cmd)
    signal.signal(signal.SIGTERM, lambda *_: p.terminate())
    signal.signal(signal.SIGINT, lambda *_: p.send_signal(signal.SIGINT))
    return p.wait()


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
