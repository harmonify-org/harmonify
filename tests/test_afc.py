"""An app's folder on the iPhone over AFC: the packets, against a fake phone end."""

import socket
import struct
import threading

import pytest

from harmonify.devices import afc

pytestmark = pytest.mark.posix  # iOS apps migrate only on a Mac; Linux runs these too, as the quicker check


def _phone(answers):
    """The phone's end of an AFC connection: each request read and kept, each answered with the next of `answers`
    (op, body)."""
    mine, theirs = socket.socketpair()
    seen = []

    def serve():
        for op, body in answers:
            magic, total, _, n, got = struct.unpack("<8sQQQQ", theirs.recv(40, socket.MSG_WAITALL))
            seen.append((magic, got, theirs.recv(total - 40, socket.MSG_WAITALL)))
            theirs.sendall(struct.pack("<8sQQQQ", afc.MAGIC, 40 + len(body), 40 + len(body), n, op) + body)

    threading.Thread(target=serve, daemon=True).start()
    return afc.Afc(mine), seen


def ok(code=0):
    return afc.STATUS, struct.pack("<Q", code)


def test_a_folder_goes_in_one_request_and_kinds_are_read():
    a, seen = _phone([ok(), (2, b"st_size\x0096\x00st_ifmt\x00S_IFDIR\x00"), ok(8), ok(7)])
    a.remove_all("Documents/Logs")
    assert seen[0] == (b"CFA6LPAA", 0x22, b"Documents/Logs\x00")  # REMOVE_PATH_AND_CONTENTS: the folder and its files
    assert a.kind("Documents/Logs") == "folder"
    assert a.kind("Documents/gone") == ""  # AFC's not-found: nothing there
    with pytest.raises(OSError, match="AFC error 7"):
        a.remove("Documents/x")
