"""Signing passwords in the form DevEco Studio's build reads: the `material` folder it expects beside a key
store, and a password sealed for it. The format is the build tool's own (hvigor-ohos-plugin's decipher-util.js): a
work key sealed with a root key made from the folder's files, and each password sealed with the work key.

Not protection: whoever reads the folder and a sealed password recovers the password, as with the material DevEco
Studio writes itself. So the folder only ever sits in harmonify's signing folder, which the AI can't read."""

from __future__ import annotations

import os
import shutil
import tempfile
from pathlib import Path

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

NAME = "material"
COMPONENT = bytes([49, 243, 9, 115, 214, 175, 91, 184, 211, 190, 177, 88, 101, 131, 192, 119])  # the tool's own
ROUNDS = 10000


def _seal(key: bytes, plain: bytes) -> bytes:
    iv = os.urandom(12)
    sealed = AESGCM(key).encrypt(iv, plain, None)  # the ciphertext, then its 16-byte tag
    return len(sealed).to_bytes(4, "big") + iv + sealed


def _open(key: bytes, sealed: bytes) -> bytes:
    iv_end = len(sealed) - int.from_bytes(sealed[:4], "big")
    return AESGCM(key).decrypt(sealed[4:iv_end], sealed[iv_end:], None)


def _xor(*parts: bytes) -> bytes:
    return bytes(a ^ b ^ c ^ d for a, b, c, d in zip(*parts, strict=True))


def _root(text: bytes, salt: bytes) -> bytes:
    return PBKDF2HMAC(hashes.SHA256(), 16, salt, ROUNDS).derive(text)


def _only(folder: Path) -> bytes:
    (one,) = (p for p in folder.iterdir() if p.name != ".DS_Store")  # the tool skips Finder's file too
    return one.read_bytes()


def _make(material: Path) -> None:
    """A new material folder at `material`, made under another name and moved in whole: a second writer at the same
    moment loses the move and uses this one."""
    # the tool reads the components' XOR as text before it makes the root key: printable ASCII, so no byte changes
    text = bytes(b % 95 + 32 for b in os.urandom(16))
    first, second = os.urandom(16), os.urandom(16)
    salt = os.urandom(16)
    parts = {"fd/0": first, "fd/1": second, "fd/2": _xor(text, first, second, COMPONENT), "ac": salt,
             "ce": _seal(_root(text, salt), os.urandom(16))}
    tmp = Path(tempfile.mkdtemp(prefix=".material-", dir=material.parent))  # mode 700 (POSIX)
    try:
        (tmp / "fd").mkdir(mode=0o700)
        for rel, data in parts.items():
            (tmp / rel).mkdir(mode=0o700)
            fd = os.open(tmp / rel / "data", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "wb") as f:
                f.write(data)
                f.flush()
                os.fsync(f.fileno())
        try:
            os.rename(tmp, material)
        except OSError:
            if not material.is_dir():  # not "another writer was first"
                raise
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _work(material: Path) -> bytes:
    """The material folder's work key. Raises OSError, or ValueError for a folder that isn't signing material."""
    try:
        text = _xor(*(_only(d) for d in sorted((material / "fd").iterdir()) if d.name != ".DS_Store"), COMPONENT)
        # the tool reads these bytes as text before it makes the root key: one made by Huawei's tools needn't be ASCII
        return _open(_root(text.decode("utf-8", "replace").encode("utf-8"), _only(material / "ac")),
                     _only(material / "ce"))
    except OSError:
        raise
    except Exception as e:  # a wrong count of files, a wrong length, a seal that doesn't open
        raise ValueError(f"{material} isn't signing material: {type(e).__name__}") from None


def encrypt(folder: Path, password: str) -> str:
    """`password` as DevEco Studio's build reads it for a key store in `folder` (build-profile.json5's storePassword
    and keyPassword). Makes `folder`/material when it is missing; one that is there is used as it is, so the values
    written earlier keep reading. Raises OSError, or ValueError for a material folder that isn't one."""
    material = folder / NAME
    if not material.is_dir():
        _make(material)
    return _seal(_work(material), password.encode("utf-8")).hex().upper()


def decrypt(folder: Path, sealed: str) -> str:
    """The password behind `sealed`, a value Huawei's tools wrote for the material in `folder`. Raises OSError or
    ValueError."""
    work = _work(folder / NAME)
    try:
        return _open(work, bytes.fromhex(sealed)).decode("utf-8")
    except Exception as e:  # not hex, a wrong length, a seal that doesn't open
        raise ValueError(f"not a password sealed for {folder / NAME}: {type(e).__name__}") from None
