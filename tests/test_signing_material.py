"""Signing passwords in the form DevEco Studio's build reads beside a key store. `read` is the build tool's own reader
(hvigor-ohos-plugin's decipher-util.js) written out again, so a password that comes back through it is one DevEco
Studio can use. `tools_material` writes the folder as Huawei's tools do, where the root key's text needn't be ASCII."""

import os
import threading
from pathlib import Path

import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

from harmonify import signing_material

COMPONENT = bytes([49, 243, 9, 115, 214, 175, 91, 184, 211, 190, 177, 88, 101, 131, 192, 119])


def _only(folder: Path) -> bytes:
    (one,) = folder.iterdir()  # the tool refuses a folder with more or fewer than one file
    return one.read_bytes()


def _open(key: bytes, sealed: bytes) -> bytes:
    size = int.from_bytes(sealed[:4], "big")  # of the ciphertext with its 16-byte tag
    iv_end = len(sealed) - size
    return AESGCM(key).decrypt(sealed[4:iv_end], sealed[iv_end:], None)


def xor_of_fd(folder: Path) -> bytes:
    parts = [_only(d) for d in (folder / "material/fd").iterdir()]
    assert len(parts) == 3 and all(len(p) == 16 for p in parts)
    return bytes(a ^ b ^ c ^ d for a, b, c, d in zip(*parts, COMPONENT))


def read(folder: Path, value: str) -> str:
    text = xor_of_fd(folder).decode("utf-8", "replace").encode("utf-8")  # the tool reads the bytes as text
    root = PBKDF2HMAC(hashes.SHA256(), 16, _only(folder / "material/ac"), 10000).derive(text)
    work = _open(root, _only(folder / "material/ce"))
    return _open(work, bytes.fromhex(value)).decode("utf-8")


def tools_material(folder: Path, text: bytes, password: str) -> str:
    """A material folder whose three fd parts XOR (with the tool's own) to `text`, and `password` sealed for it."""
    first, second, salt, work = os.urandom(16), os.urandom(16), os.urandom(16), os.urandom(16)
    third = bytes(a ^ b ^ c ^ d for a, b, c, d in zip(text, first, second, COMPONENT))
    root = PBKDF2HMAC(hashes.SHA256(), 16, salt, 10000).derive(text.decode("utf-8", "replace").encode("utf-8"))

    def seal(key: bytes, plain: bytes) -> bytes:
        iv = os.urandom(12)
        sealed = AESGCM(key).encrypt(iv, plain, None)
        return len(sealed).to_bytes(4, "big") + iv + sealed

    for rel, data in {"fd/0": first, "fd/1": second, "fd/2": third, "ac": salt, "ce": seal(root, work)}.items():
        (folder / "material" / rel).mkdir(parents=True)
        (folder / "material" / rel / "data").write_bytes(data)
    return seal(work, password.encode()).hex().upper()


def _snapshot(folder: Path) -> dict[str, bytes]:
    return {p.relative_to(folder).as_posix(): p.read_bytes() for p in sorted(folder.rglob("*")) if p.is_file()}


def test_a_password_comes_back_through_the_tools_format(tmp_path):
    for i, pwd in enumerate(("Probe-Pass_123", "a", 'x y!@#$%^&*()~"quote', "long-" + "0123456789-" * 5)):
        folder = tmp_path / str(i)
        folder.mkdir()
        value = signing_material.encrypt(folder, pwd)
        assert read(folder, value) == pwd and pwd not in value
        assert xor_of_fd(folder).isascii()  # any other byte the tool would replace before it makes the key


def test_a_password_huaweis_tools_sealed_is_opened(tmp_path):
    """A password Huawei's signing tools sealed opens, even when their material isn't ASCII."""
    for i, text in enumerate((b"0123456789abcdef", bytes(range(0x78, 0x88)), b"\xff" * 16)):
        folder = tmp_path / str(i)
        folder.mkdir()
        assert signing_material.decrypt(folder, tools_material(folder, text, "Aa1-debug Key")) == "Aa1-debug Key"
        assert read(folder, signing_material.encrypt(folder, "second")) == "second"  # and seals for it as the tool reads
    with pytest.raises(ValueError):
        signing_material.decrypt(tmp_path / "0", "00")
    with pytest.raises(OSError):
        signing_material.decrypt(tmp_path / "none", "00")
    assert not (tmp_path / "none").exists()  # nothing is made for a read


def test_a_second_password_uses_the_same_material(tmp_path):
    first = signing_material.encrypt(tmp_path, "one-Pass_1")
    before = _snapshot(tmp_path / "material")
    second = signing_material.encrypt(tmp_path, "two-Pass_2")
    assert _snapshot(tmp_path / "material") == before  # the first value, in a project already, still reads
    assert (read(tmp_path, first), read(tmp_path, second)) == ("one-Pass_1", "two-Pass_2")


def test_two_writers_at_once_leave_one_usable_material(tmp_path):
    """Two migrations of one key finishing together: both values read with the material left on disk."""
    gate, out, folder = threading.Barrier(2), {}, tmp_path / "key"
    folder.mkdir()

    def write(pwd):
        gate.wait()
        out[pwd] = signing_material.encrypt(folder, pwd)

    threads = [threading.Thread(target=write, args=(p,)) for p in ("left-Pass_1", "right-Pass_2")]
    for th in threads:
        th.start()
    for th in threads:
        th.join()
    assert {p: read(folder, v) for p, v in out.items()} == {"left-Pass_1": "left-Pass_1",
                                                               "right-Pass_2": "right-Pass_2"}
    assert sorted(p.name for p in folder.iterdir()) == ["material"]  # no half-made folder left beside it


@pytest.mark.skipif(os.name == "nt", reason="POSIX modes; on Windows the signing folder's access list keeps it private")
def test_the_material_is_the_owners_alone(tmp_path):
    signing_material.encrypt(tmp_path, "p")
    assert all(p.stat().st_mode & 0o077 == 0 for p in (tmp_path / "material").rglob("*"))
    assert (tmp_path / "material").stat().st_mode & 0o077 == 0
