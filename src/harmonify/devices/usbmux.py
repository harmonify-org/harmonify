"""A port of the customer's iPhone reached over USB through macOS's usbmuxd: what iproxy does, in the standard
library, so harmonify needs no Homebrew tool. WebDriverAgent listens on the phone's own 127.0.0.1 only; this
forwards a port of this computer's 127.0.0.1 to it, so neither end is on the network."""

from __future__ import annotations

import contextlib
import plistlib
import socket
import struct
import threading
from collections.abc import Callable

MUX = "/var/run/usbmuxd"


def _read(s: socket.socket, n: int) -> bytes:
    out = b""
    while len(out) < n:
        if not (part := s.recv(n - len(out))):
            raise OSError("usbmuxd closed the connection")
        out += part
    return out


def _ask(s: socket.socket, msg: dict) -> dict:
    """One usbmuxd request: a plist message (version 1, type 8) and its answer."""
    body = plistlib.dumps(msg | {"ClientVersionString": "harmonify", "ProgName": "harmonify"})
    s.sendall(struct.pack("<IIII", 16 + len(body), 1, 8, 1) + body)
    size = struct.unpack("<IIII", _read(s, 16))[0]
    return plistlib.loads(_read(s, size - 16))


def device(udid: str) -> int:
    """usbmuxd's number for the iPhone `udid` plugged in over USB; OSError when it isn't."""
    with socket.socket(socket.AF_UNIX) as s:
        s.connect(MUX)
        found = _ask(s, {"MessageType": "ListDevices"})
    for d in found.get("DeviceList", []):
        p = d.get("Properties", {})
        if p.get("SerialNumber", "").replace("-", "") == udid.replace("-", "") and p.get("ConnectionType") == "USB":
            return int(d["DeviceID"])
    raise OSError(f"the iPhone {udid} isn't plugged in over USB")


def connect(device: int, port: int) -> socket.socket:
    s = socket.socket(socket.AF_UNIX)
    try:
        s.connect(MUX)
        r = _ask(s, {"MessageType": "Connect", "DeviceID": device, "PortNumber": socket.htons(port)})
        if r.get("Number") != 0:
            raise OSError(f"the iPhone refused port {port} (usbmuxd {r.get('Number')})")
    except BaseException:
        s.close()
        raise
    return s  # a plain byte stream to the phone's port from here


def _pipe(a: socket.socket, b: socket.socket) -> None:
    with contextlib.suppress(OSError):
        while data := a.recv(65536):
            b.sendall(data)
    for x in (a, b):
        with contextlib.suppress(OSError):
            x.shutdown(socket.SHUT_RDWR)


def forward(udid: str, device_port: int, local: int = 0) -> tuple[int, Callable[[], None]]:
    """127.0.0.1:`local` (a free port when 0) forwarded to `device_port` on the iPhone, each connection its own; the
    port and what closes it. A connection the phone refuses (nothing listens there yet) is closed. OSError when the
    phone isn't plugged in."""
    found = device(udid)
    server = socket.create_server(("127.0.0.1", local))

    def serve() -> None:
        while True:
            try:
                c, _ = server.accept()
            except OSError:  # closed
                return
            try:
                d = connect(found, device_port)
            except OSError:
                c.close()
                continue
            for a, b in ((c, d), (d, c)):
                threading.Thread(target=_pipe, args=(a, b), daemon=True).start()

    def close() -> None:
        with contextlib.suppress(OSError):
            server.shutdown(socket.SHUT_RDWR)  # wakes the accept
        server.close()

    threading.Thread(target=serve, daemon=True, name=f"usbmux {device_port}").start()
    return server.getsockname()[1], close
