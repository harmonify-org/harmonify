"""The iPhone's ports reached over USB through macOS's usbmuxd, against a fake usbmuxd."""

import plistlib
import socket
import struct
import tempfile
import threading
from pathlib import Path

import pytest

from harmonify.devices import usbmux

UDID = "00000000-0000000000000001"  # made up
pytestmark = pytest.mark.skipif(not hasattr(socket, "AF_UNIX"), reason="usbmuxd's Unix socket: macOS only")


def _message(c: socket.socket) -> dict:
    head = c.recv(16, socket.MSG_WAITALL)
    size = struct.unpack("<IIII", head)[0]
    return plistlib.loads(c.recv(size - 16, socket.MSG_WAITALL))


def _reply(c: socket.socket, msg: dict) -> None:
    body = plistlib.dumps(msg)
    c.sendall(struct.pack("<IIII", 16 + len(body), 1, 8, 1) + body)


@pytest.fixture
def mux(monkeypatch):
    """usbmuxd on a Unix socket: one iPhone over USB (DeviceID 7); a Connect gets `answer` and, accepted, the phone's
    port echoes what it is sent."""
    folder = tempfile.TemporaryDirectory(prefix="mux-", dir="/tmp")  # a Unix socket's path has ~100 bytes; CI's temp is longer
    path = str(Path(folder.name) / "mux")
    server = socket.socket(socket.AF_UNIX)
    server.bind(path)
    server.listen()
    seen = {"connects": [], "answer": 0}
    monkeypatch.setattr(usbmux, "MUX", path)

    def serve(c):
        with c:
            msg = _message(c)
            if msg["MessageType"] == "ListDevices":
                _reply(c, {"DeviceList": [{"DeviceID": 7, "Properties": {"SerialNumber": UDID.replace("-", ""),
                                                                        "ConnectionType": "USB"}}]})
                return
            seen["connects"].append(msg)
            _reply(c, {"MessageType": "Result", "Number": seen["answer"]})
            while seen["answer"] == 0 and (data := c.recv(1024)):
                c.sendall(data)

    def accept():
        while True:
            try:
                c, _ = server.accept()
            except OSError:
                return
            threading.Thread(target=serve, args=(c,), daemon=True).start()

    threading.Thread(target=accept, daemon=True).start()
    yield seen
    server.close()
    folder.cleanup()


def test_forward_sends_connect_with_port_in_network_order(mux):
    """Each local connection becomes a usbmuxd Connect to the phone's port, then bytes flow both ways."""
    port, close = usbmux.forward(UDID, 8100)
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=5) as c:
            c.sendall(b"GET /status")
            assert c.recv(64) == b"GET /status"
        assert mux["connects"][0]["DeviceID"] == 7 and mux["connects"][0]["PortNumber"] == socket.htons(8100)
    finally:
        close()
    with pytest.raises(OSError):
        socket.create_connection(("127.0.0.1", port), timeout=2)


def test_forward_refused_device_raises(mux):
    """A phone not plugged in fails at once; a port nobody listens on yet closes the connection and the next retries."""
    with pytest.raises(OSError):
        usbmux.forward("00000000-0000000000000009", 8100)
    mux["answer"] = 3  # usbmuxd's "connection refused"
    port, close = usbmux.forward(UDID, 8100)
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=5) as c:
            assert c.recv(64) == b""
    finally:
        close()
