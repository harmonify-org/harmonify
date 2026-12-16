"""An app's own folder on the customer's iPhone over AFC: what afcclient does, in the standard library.
usbmuxd's pair record opens lockdownd's TLS session, house_arrest vends the app's container (development-signed apps
only: harmonify's), and AFC answers in it. devicectl copies files but can't delete them, and skips a copy over a file
of the same size and time, so harmonify deletes here first."""

from __future__ import annotations

import contextlib
import os
import plistlib
import socket
import ssl
import struct
import tempfile
from collections.abc import Iterator

from harmonify.devices import usbmux

LOCKDOWN = 62078
MAGIC = b"CFA6LPAA"
HEAD = 40
STATUS, REMOVE_PATH, GET_FILE_INFO, REMOVE_PATH_AND_CONTENTS = 1, 8, 0x0A, 0x22
NOT_FOUND = 8  # AFC's error for a path that isn't there


def _read(s: socket.socket, n: int) -> bytes:
    out = b""
    while len(out) < n:
        if not (part := s.recv(n - len(out))):
            raise OSError("the iPhone closed the connection")
        out += part
    return out


def _plist(s: socket.socket, msg: dict) -> dict:
    body = plistlib.dumps(msg)
    s.sendall(struct.pack(">I", len(body)) + body)
    return plistlib.loads(_read(s, struct.unpack(">I", _read(s, 4))[0]))


def _pair_record(udid: str) -> dict:
    with socket.socket(socket.AF_UNIX) as s:
        s.connect(usbmux.MUX)
        r = usbmux._ask(s, {"MessageType": "ReadPairRecord", "PairRecordID": udid})
    if "PairRecordData" not in r:
        raise OSError(f"this Mac has no pairing with the iPhone {udid}: tap Trust on the iPhone")
    return plistlib.loads(r["PairRecordData"])


def _tls(s: socket.socket, pair: dict) -> ssl.SSLSocket:
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.check_hostname, ctx.verify_mode = False, ssl.CERT_NONE  # the phone's own certificate, from the pairing
    ctx.set_ciphers("ALL:@SECLEVEL=0")
    fd, path = tempfile.mkstemp()  # load_cert_chain reads only files: this Mac's pairing key, deleted at once
    try:
        os.write(fd, pair["HostCertificate"] + b"\n" + pair["HostPrivateKey"])
        os.close(fd)
        ctx.load_cert_chain(path)
    finally:
        os.unlink(path)
    return ctx.wrap_socket(s)


class Afc:
    def __init__(self, s: socket.socket):
        self.s, self.n = s, 0

    def _op(self, op: int, path: str) -> bytes:
        self.n += 1
        data = path.encode() + b"\0"
        self.s.sendall(struct.pack("<8sQQQQ", MAGIC, HEAD + len(data), HEAD + len(data), self.n, op) + data)
        _, total, _, _, got = struct.unpack("<8sQQQQ", _read(self.s, HEAD))
        body = _read(self.s, total - HEAD)
        if got == STATUS and (code := struct.unpack("<Q", body[:8])[0]):
            raise FileNotFoundError(path) if code == NOT_FOUND else OSError(f"AFC error {code} on {path}")
        return body

    def kind(self, path: str) -> str:
        """"file", "folder", "link" or "other"; "" when nothing is there."""
        try:
            parts = self._op(GET_FILE_INFO, path).split(b"\0")
        except FileNotFoundError:
            return ""
        info = dict(zip(parts[::2], parts[1::2]))
        return {b"S_IFREG": "file", b"S_IFDIR": "folder", b"S_IFLNK": "link"}.get(info.get(b"st_ifmt", b""), "other")

    def remove(self, path: str) -> None:
        self._op(REMOVE_PATH, path)

    def remove_all(self, path: str) -> None:
        """`path` and everything in it, in one request."""
        self._op(REMOVE_PATH_AND_CONTENTS, path)


@contextlib.contextmanager
def container(udid: str, bundle: str) -> Iterator[Afc]:
    """AFC in the app `bundle`'s own folder on the iPhone `udid` (paths relative to it, e.g. Documents/x). OSError when
    the phone, its pairing or the app can't give it."""
    pair, found = _pair_record(udid), usbmux.device(udid)
    with contextlib.ExitStack() as stack:
        lock = stack.enter_context(usbmux.connect(found, LOCKDOWN))
        r = _plist(lock, {"Label": "harmonify", "Request": "StartSession", "HostID": pair["HostID"],
                          "SystemBUID": pair["SystemBUID"]})
        if "SessionID" not in r:
            raise OSError(f"the iPhone refused a session: {r.get('Error')}")
        lock = stack.enter_context(_tls(lock, pair)) if r.get("EnableSessionSSL") else lock
        r = _plist(lock, {"Label": "harmonify", "Request": "StartService", "Service": "com.apple.mobile.house_arrest"})
        if "Port" not in r:
            raise OSError(f"the iPhone's house_arrest didn't start: {r.get('Error')}")
        s = stack.enter_context(usbmux.connect(found, r["Port"]))
        s = stack.enter_context(_tls(s, pair)) if r.get("EnableServiceSSL") else s
        r = _plist(s, {"Command": "VendContainer", "Identifier": bundle})
        if r.get("Status") != "Complete":
            raise OSError(f"the iPhone didn't open {bundle}'s folder: {r.get('Error')}")
        yield Afc(s)
