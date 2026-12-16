"""The only way out of a "fetch" box: an HTTPS CONNECT proxy that tunnels only to an exactly allowed host name (port
443, or the port an entry names), chained to the customer's proxy unless its bypass list sends the host direct. Plain
HTTP only to an allowed "http://name[:port]", one request per connection. Everything else gets 403. The customer's
proxy login never appears in `lines` or the log."""

from __future__ import annotations

import base64
import contextlib
import logging
import os
import socket
import subprocess
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

if TYPE_CHECKING:
    from harmonify.system.network import Proxy

LOG = logging.getLogger("harmonify.box")
HEAD = 65536  # a request or reply head, at most
TIMEOUT = 20  # seconds to reach the host or the customer's proxy
ACCEPT_TICK = 0.2  # seconds the listener waits in accept() before it looks whether the box has ended
CLOSE_WAIT = 1  # seconds close() waits, all together, for the connections' threads (Windows' shutdown wakes no recv)
# a plain-http request's fields that belong to one connection: never passed on (Connection: close is set instead)
HOP = frozenset({b"connection", b"proxy-connection", b"keep-alive", b"proxy-authorization", b"upgrade"})
DENIED = b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\nConnection: close\r\n\r\n"
FAILED = b"HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\nConnection: close\r\n\r\n"


def _pipe(a: socket.socket, b: socket.socket) -> None:
    try:
        while data := a.recv(65536):
            b.sendall(data)
    except OSError:
        pass
    finally:
        for s in (a, b):
            with contextlib.suppress(OSError):
                s.shutdown(socket.SHUT_RDWR)


def _fields(head: bytes) -> list[bytes]:
    """`head`'s lines without the per-connection fields, then Connection: close."""
    lines = head.split(b"\r\n")
    return [lines[0], *(x for x in lines[1:] if x.split(b":", 1)[0].strip().lower() not in HOP), b"Connection: close"]


def _login(p: Proxy) -> list[bytes]:
    """The customer's proxy login as its one header field (none without a login)."""
    return [f"Proxy-Authorization: Basic {base64.b64encode(f'{p.user}:{p.password}'.encode()).decode()}".encode()] \
        if p.user else []


def _single(head: bytes) -> bool:
    """Whether a plain request's head can be read only as itself, by any server: a three-part request line, no CR or
    LF but the line ends, no NUL, no folded (continued) field line and no body announced. A bare LF in a field would
    start a second request, to any host, carrying the customer's proxy login (a lenient server ends lines at LF)."""
    lines = head.split(b"\r\n")
    first = lines[0].split(b" ")
    fields = [x.split(b":", 1) for x in lines[1:]]
    return (len(first) == 3 and first[2] in (b"HTTP/1.0", b"HTTP/1.1")
            and not any(b"\r" in x or b"\n" in x or b"\0" in x for x in lines)
            and not any(x[:1] in (b" ", b"\t") for x in lines[1:])
            and not any(f[0].strip().lower() == b"transfer-encoding"
                        or f[0].strip().lower() == b"content-length" and f[-1].strip() != b"0" for f in fields))


def _head(s: socket.socket) -> tuple[bytes, bytes] | None:
    """A request's or reply's head and what came after it, or None when the peer closed first or it is too long."""
    buf = b""
    while b"\r\n\r\n" not in buf:
        if len(buf) > HEAD or not (part := s.recv(4096)):
            return None
        buf += part
    head, _, rest = buf.partition(b"\r\n\r\n")
    return head, rest


class Server:
    """One fetch box's proxy: `start()` it, give the box `address` (a Unix socket's path, or a 127.0.0.1 port),
    `close()` it when the box ends."""

    def __init__(self, hosts: tuple[str, ...], unix: Path | None = None):
        entries = [h.lower() for h in hosts]
        self.allowed = frozenset(h for h in entries if "/" not in h)  # CONNECT: "name" (port 443) or "name:port"
        self.plain = frozenset(h if ":" in h[7:] else h + ":80" for h in entries if h.startswith("http://"))
        self.lines: list[str] = []
        self._lock = threading.Lock()
        if unix is not None:
            self._srv = socket.socket(socket.AF_UNIX)
            self._srv.bind(str(unix))
            os.chmod(unix, 0o600)
            self.address: str | int = str(unix)
        else:
            self._srv = socket.socket()
            self._srv.bind(("127.0.0.1", 0))
            self.address = self._srv.getsockname()[1]
        self._srv.listen(64)
        self._srv.settimeout(ACCEPT_TICK)  # close() is seen without a connection: no thread stays in accept()
        self._closed = threading.Event()
        self._open: set[socket.socket] = set()  # every connection of a tunnel or request still going
        self._handlers: list[threading.Thread] = []  # one per connection, joined by close()
        self._thread: threading.Thread | None = None

    def start(self) -> Server:
        self._thread = threading.Thread(target=self._accept, daemon=True, name="box-proxy")
        self._thread.start()
        return self

    def close(self) -> None:
        """The listener and every open tunnel closed, the listening thread ended, every connection's thread given
        CLOSE_WAIT to end: nothing of the box's network is left once its box has ended."""
        self._closed.set()
        if self._thread is not None and self._thread is not threading.current_thread():
            self._thread.join()
        with contextlib.suppress(OSError):
            self._srv.close()
        with self._lock:
            still = list(self._open)
        for s in still:
            with contextlib.suppress(OSError):
                s.shutdown(socket.SHUT_RDWR)
        end = time.monotonic() + CLOSE_WAIT
        for t in self._handlers:  # the listening thread has ended: no handler is added any more
            t.join(max(0, end - time.monotonic()))
        if isinstance(self.address, str):
            with contextlib.suppress(OSError):
                os.unlink(self.address)

    def _held(self, s: socket.socket) -> socket.socket:
        """`s` counted as open until it closes (close() ends it with the box)."""
        with self._lock:
            if self._closed.is_set():
                s.close()
                raise OSError("the box has ended")
            self._open.add(s)
        return s

    def _say(self, line: str) -> None:
        with self._lock:
            self.lines.append(line)
        LOG.info(f"build network: {line}")

    def _accept(self) -> None:
        while not self._closed.is_set():
            try:
                c, _ = self._srv.accept()
            except TimeoutError:
                continue
            except OSError:
                return
            t = threading.Thread(target=self._handle, args=(c,), daemon=True)
            self._handlers = [h for h in self._handlers if h.is_alive()] + [t]  # a long box keeps no ended thread
            t.start()

    def _handle(self, c: socket.socket) -> None:
        try:
            self._held(c)
        except OSError:
            return
        try:
            self._serve(c)
        finally:
            with self._lock:
                self._open.discard(c)

    def _serve(self, c: socket.socket) -> None:
        with contextlib.closing(c):
            c.settimeout(TIMEOUT)  # a client that never finishes its request holds no thread
            try:
                got = _head(c)
            except OSError:
                return
            if got is None:
                return
            c.settimeout(None)
            head, rest = got
            first = head.split(b"\r\n", 1)[0].decode("latin-1")
            method, _, target = first.partition(" ")
            target = target.rpartition(" ")[0] or target
            if method != "CONNECT":
                return self._plain(c, method, target, head, rest)
            host, _, port = target.rpartition(":")
            host = host.strip("[]").lower()
            # a name alone allows its port 443; "name:port" (a private repository's own port) that port only
            if not ((port == "443" and host in self.allowed) or f"{host}:{port}" in self.allowed):
                self._say(f"DENY {method} {target[:200]}")
                c.sendall(DENIED)
                return
            try:
                up = self._held(self._connect(host, int(port)))
            except OSError as e:
                self._say(f"FAIL {host}:{port} ({e})")
                c.sendall(FAILED)
                return
            self._say(f"ALLOW {host}:{port}")
            with contextlib.closing(up), self._counted(up):
                c.sendall(b"HTTP/1.1 200 Connection established\r\n\r\n")
                if rest:
                    up.sendall(rest)
                t = threading.Thread(target=_pipe, args=(c, up), daemon=True)
                t.start()
                _pipe(up, c)
                t.join()

    def _plain(self, c: socket.socket, method: str, target: str, head: bytes, rest: bytes) -> None:
        """One plain-http GET or HEAD to an allowed "http://name:port", both ways with Connection: close, so the client
        opens a new connection for its next request. Any other method (TRACE echoes the customer's proxy login), a head
        `_single` refuses, or any byte after the head (a second request) gets 403."""
        u = urlsplit(target)
        try:
            port = u.port or 80
        except ValueError:
            port = 0
        host = (u.hostname or "").lower()
        if method not in ("GET", "HEAD") or rest or not _single(head) or u.scheme != "http" \
                or f"http://{host}:{port}" not in self.plain:
            self._say(f"DENY {method} {target[:200]}")
            c.sendall(DENIED)
            return
        p = self._route(host)
        try:
            up = self._held(socket.create_connection((p.host, p.port) if p else (host, port), timeout=TIMEOUT))
        except OSError as e:
            self._say(f"FAIL http {host}:{port} ({e})")
            c.sendall(FAILED)
            return
        self._say(f"ALLOW http {host}:{port}")
        with contextlib.closing(up), self._counted(up):
            up.settimeout(None)
            path = target if p else (u.path or "/") + (f"?{u.query}" if u.query else "")
            fields = _fields(head)
            fields[0] = f"{method} {path} {fields[0].decode('latin-1').rpartition(' ')[2]}".encode("latin-1")
            up.sendall(b"\r\n".join([*fields, *(_login(p) if p else [])]) + b"\r\n\r\n")
            try:
                answer = _head(up)
            except OSError:
                answer = None
            if answer is not None:
                with contextlib.suppress(OSError):
                    c.sendall(b"\r\n".join(_fields(answer[0])) + b"\r\n\r\n" + answer[1])
                    _pipe(up, c)
            for s in (c, up):
                with contextlib.suppress(OSError):
                    s.shutdown(socket.SHUT_RDWR)

    @contextlib.contextmanager
    def _counted(self, s: socket.socket):  # type: ignore[no-untyped-def]
        try:
            yield
        finally:
            with self._lock:
                self._open.discard(s)

    @staticmethod
    def _route(host: str) -> Proxy | None:
        """The customer's proxy for `host`, or None when there is none or its bypass list sends `host` direct."""
        from harmonify.system import network

        p = network.proxy()
        return p if isinstance(p, network.Proxy) and not network.bypassed(host, p.bypass) else None

    def _connect(self, host: str, port: int) -> socket.socket:
        """A connection to `host`:`port`, through the customer's proxy unless its bypass list sends `host` direct."""
        p = self._route(host)
        if p is None:
            s = socket.create_connection((host, port), timeout=TIMEOUT)
            s.settimeout(None)
            return s
        s = socket.create_connection((p.host, p.port), timeout=TIMEOUT)
        try:
            login = b"".join(x + b"\r\n" for x in _login(p)).decode()
            s.sendall(f"CONNECT {host}:{port} HTTP/1.1\r\nHost: {host}:{port}\r\n{login}\r\n".encode())
            got = _head(s)
            status = got[0].split(b"\r\n", 1)[0].decode("latin-1") if got else "no answer"
            if not status.split(" ")[1:2] == ["200"]:
                raise OSError(f"the proxy {p.shown()} answered {status[:100]}")
            if got and got[1]:  # a proxy never sends the tunnel's bytes before the client's
                raise OSError(f"the proxy {p.shown()} sent data before the tunnel")
            s.settimeout(None)
            return s
        except BaseException:
            s.close()
            raise


def after_exit(p: subprocess.Popen, end: Callable[[], None]) -> None:
    """`end()` once `p` has exited: a fetch box's proxy goes with its box."""
    def watch() -> None:
        try:
            p.wait()
        finally:
            end()

    threading.Thread(target=watch, daemon=True, name="box-end").start()
