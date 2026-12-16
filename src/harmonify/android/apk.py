"""An APK's app ID and what it needs of a device, read from its binary AndroidManifest.xml with the stdlib (aapt2
lives only in an SDK's build-tools, which a user may not have yet). The file is untrusted: every size is checked, so a
crafted one raises ValueError instead of looping or crashing."""

from __future__ import annotations

import re
import struct
import zipfile
import zlib
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

MAX_MANIFEST = 4 << 20
XML, STRING_POOL, START_ELEMENT = 0x0003, 0x0001, 0x0102
UTF8 = 0x100
TYPE_STRING, TYPE_INT, TYPE_BOOL = 0x03, 0x10, 0x12
ERRORS = (OSError, KeyError, EOFError, RuntimeError, NotImplementedError, zlib.error, zipfile.BadZipFile, struct.error,
          IndexError, UnicodeDecodeError)
# permissions only the Play Store answers: in-app purchases and the licence check
PLAY_STORE = ("com.android.vending.BILLING", "com.android.vending.CHECK_LICENSE")


@dataclass(frozen=True)
class Needs:
    """What an app needs of an Android device (devices.matching.gaps checks a device against it)."""
    min_sdk: int = 1  # uses-sdk minSdkVersion
    abis: frozenset[str] = frozenset()  # the ABIs its native code is built for (lib/<abi>/); none: no native code
    features: tuple[str, ...] = ()  # the uses-feature names it requires (android:required not false)
    play_store: bool = False  # it uses the Play Store's billing or licence check


def _manifest(z: zipfile.ZipFile) -> bytes:
    info = z.getinfo("AndroidManifest.xml")
    if info.file_size > MAX_MANIFEST:
        raise ValueError("the manifest is too large")
    return z.read(info)


def package(apk: Path) -> str:
    """The app ID (the manifest's `package`); ValueError for anything that isn't a readable APK, or whose package
    isn't a plain Android package name."""
    try:
        with zipfile.ZipFile(apk) as z:
            package = _package(_manifest(z))
    except ERRORS as e:
        raise ValueError(f"{type(e).__name__}: {e}") from None
    if not re.fullmatch(r"[A-Za-z0-9_.]+", package):  # Android allows no other; it goes into device commands
        raise ValueError(f"not a package name: {package!r}")
    return package


def needs(apk: Path) -> Needs:
    """What the APK needs of a device; ValueError for anything that isn't a readable APK."""
    min_sdk, features, play = 1, [], False
    try:
        with zipfile.ZipFile(apk) as z:
            abis = frozenset(n.split("/")[1] for n in z.namelist() if re.fullmatch(r"lib/[\w-]+/[^/]+\.so", n))
            for name, attrs in _elements(_manifest(z)):
                if name == "uses-sdk" and isinstance(attrs.get("minSdkVersion"), int):
                    min_sdk = attrs["minSdkVersion"]
                elif name == "uses-feature" and isinstance(attrs.get("name"), str) and attrs.get("required") is not False:
                    features.append(attrs["name"])
                elif name == "uses-permission" and attrs.get("name") in PLAY_STORE:
                    play = True
    except ERRORS as e:
        raise ValueError(f"{type(e).__name__}: {e}") from None
    return Needs(min_sdk, abis, tuple(features), play)


def _chunk(data: bytes, at: int) -> tuple[int, int, int]:
    """(type, header size, size) of the chunk at `at`, its sizes checked against the data."""
    kind, header, size = struct.unpack_from("<HHI", data, at)
    if header < 8 or size < header or at + size > len(data):
        raise ValueError(f"a broken chunk at {at}")
    return kind, header, size


def _string(data: bytes, pool: int, index: int) -> str:
    _, header, size = _chunk(data, pool)
    count, _, flags, start, _ = struct.unpack_from("<IIIII", data, pool + 8)
    if index >= count or header + 4 * count > size:
        raise ValueError("a string index past the pool")
    at = pool + start + struct.unpack_from("<I", data, pool + header + 4 * index)[0]
    if at >= pool + size:
        raise ValueError("a string past the pool")
    if flags & UTF8:
        for _ in range(2):  # the UTF-16 length, then the UTF-8 length; one or two bytes each
            n = data[at]
            at += 1
            if n & 0x80:
                n = (n & 0x7F) << 8 | data[at]
                at += 1
        if at + n > pool + size:
            raise ValueError("a string past the pool")
        return data[at:at + n].decode("utf-8")
    n = struct.unpack_from("<H", data, at)[0]
    at += 2
    if n & 0x8000:
        n = (n & 0x7FFF) << 16 | struct.unpack_from("<H", data, at)[0]
        at += 2
    if at + 2 * n > pool + size:
        raise ValueError("a string past the pool")
    return data[at:at + 2 * n].decode("utf-16-le")


def _package(data: bytes) -> str:
    for name, attrs in _elements(data):
        if name != "manifest":
            raise ValueError("the first element isn't manifest")
        if "package" not in attrs:
            raise ValueError("the manifest has no package")
        if not isinstance(attrs["package"], str):
            raise ValueError("the package isn't a string")
        return attrs["package"]
    raise ValueError("no manifest element")


def _elements(data: bytes) -> Iterator[tuple[str, dict[str, str | int | bool | None]]]:
    """Each start element's name and attributes (by name: a string, an integer, a boolean, else None), in order."""
    kind, header, size = _chunk(data, 0)
    if kind != XML:
        raise ValueError("not a binary XML file")
    pool, at = None, header
    while at < size:
        kind, header, chunk = _chunk(data, at)  # size >= header >= 8: every step moves forward
        if kind == STRING_POOL:
            pool = at
        elif kind == START_ELEMENT:
            if pool is None:
                raise ValueError("an element before the string pool")
            name, attr_start, attr_size, count = struct.unpack_from("<4xIHHH", data, at + header)
            if attr_size < 20:
                raise ValueError("a broken attribute size")
            attrs: dict[str, str | int | bool | None] = {}
            for i in range(count):
                a = at + header + attr_start + i * attr_size
                if a + 20 > at + chunk:
                    raise ValueError("an attribute past its element")
                ns, attr, raw, typ, value = struct.unpack_from("<III3xBI", data, a)
                attrs[_string(data, pool, attr)] = (
                    _string(data, pool, raw) if raw != 0xFFFFFFFF else _string(data, pool, value)
                    if typ == TYPE_STRING else value if typ == TYPE_INT else value != 0 if typ == TYPE_BOOL else None)
            yield _string(data, pool, name), attrs
        at += chunk
