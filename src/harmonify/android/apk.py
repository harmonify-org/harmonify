"""An APK's app ID and what it needs of a device, read from its binary AndroidManifest.xml with the stdlib (aapt2
lives only in an SDK's build-tools, which a user may not have yet), and an App Bundle's app ID, from its protobuf one.
The file is untrusted: every size is checked, so a crafted one raises ValueError instead of looping or crashing."""

from __future__ import annotations

import re
import struct
import zipfile
import zlib
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import IO

MAX_MANIFEST = 4 << 20
BUNDLE_MANIFEST = "base/manifest/AndroidManifest.xml"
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
    return head(apk)[0]


def head(apk: Path | IO[bytes]) -> tuple[str, str]:
    """The app ID and the split's name: "" for a base or whole APK, the part's (config.arm64_v8a) for a part of a split
    set. ValueError as package()."""
    try:
        with zipfile.ZipFile(apk) as z:
            package, split = _head(_manifest(z))
    except ERRORS as e:
        raise ValueError(f"{type(e).__name__}: {e}") from None
    return _named(package), split


def bundle_package(aab: Path) -> str:
    """An App Bundle's app ID, from its base module's manifest in aapt2's protobuf form (an XmlNode: its element is
    field 1, the element's name 3 and attributes 4, an attribute's namespace 1, name 2 and value 3); ValueError as
    package()."""
    try:
        with zipfile.ZipFile(aab) as z:
            info = z.getinfo(BUNDLE_MANIFEST)
            if info.file_size > MAX_MANIFEST:
                raise ValueError("the manifest is too large")
            element = list(fields(dict(fields(z.read(info)))[1]))  # type: ignore[arg-type]
        if (3, b"manifest") not in element:
            raise ValueError("no manifest element")
        for k, v in element:
            if k == 4 and (attr := dict(fields(v))).get(2) == b"package" and not attr.get(1):  # type: ignore[arg-type]
                return _named(attr[3].decode())  # type: ignore[union-attr]
    except (*ERRORS, TypeError, AttributeError) as e:  # a field of another type than the form's
        raise ValueError(f"{type(e).__name__}: {e}") from None
    raise ValueError("the manifest has no package")


def _named(package: str) -> str:
    if not re.fullmatch(r"[A-Za-z0-9_.]+", package):  # Android allows no other; it goes into device commands
        raise ValueError(f"not a package name: {package!r}")
    return package


def needs(apk: Path, parts: Sequence[Path] = ()) -> Needs:
    """What the APK needs of a device, with a split set's `parts` (their native code); ValueError for anything that
    isn't a readable APK."""
    min_sdk, features, play = 1, [], False
    try:
        abis = set()
        for part in parts:
            with zipfile.ZipFile(part) as z:
                abis |= _abis(z)
        with zipfile.ZipFile(apk) as z:
            abis |= _abis(z)
            for name, attrs in _elements(_manifest(z)):
                if name == "uses-sdk" and isinstance(attrs.get("minSdkVersion"), int):
                    min_sdk = attrs["minSdkVersion"]
                elif name == "uses-feature" and isinstance(attrs.get("name"), str) and attrs.get("required") is not False:
                    features.append(attrs["name"])
                elif name == "uses-permission" and attrs.get("name") in PLAY_STORE:
                    play = True
    except ERRORS as e:
        raise ValueError(f"{type(e).__name__}: {e}") from None
    return Needs(min_sdk, frozenset(abis), tuple(features), play)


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


def fields(data: bytes) -> Iterator[tuple[int, int | bytes]]:
    """A protobuf message's fields in order: (number, value), a varint as an int, any other as its bytes."""
    at = 0
    while at < len(data):
        key, at = _varint(data, at)
        size = {0: None, 1: 8, 2: None, 5: 4}.get(key & 7, -1)
        if size == -1:
            raise ValueError("an unknown wire type")
        if key & 7 == 0:
            value, at = _varint(data, at)
            yield key >> 3, value
            continue
        if size is None:
            size, at = _varint(data, at)
        if at + size > len(data):
            raise ValueError("a field past the end")
        yield key >> 3, data[at:at + size]
        at += size


def _varint(data: bytes, at: int) -> tuple[int, int]:
    n = 0
    for shift in range(0, 64, 7):
        byte = data[at]  # IndexError past the end
        at += 1
        n |= (byte & 0x7F) << shift
        if not byte & 0x80:
            return n, at
    raise ValueError("a varint over 64 bits")


def _abis(z: zipfile.ZipFile) -> set[str]:
    """The ABIs of the native code in lib/<abi>/."""
    return {n.split("/")[1] for n in z.namelist() if re.fullmatch(r"lib/[\w-]+/[^/]+\.so", n)}


def _head(data: bytes) -> tuple[str, str]:
    for name, attrs in _elements(data):
        if name != "manifest":
            raise ValueError("the first element isn't manifest")
        if "package" not in attrs:
            raise ValueError("the manifest has no package")
        if not isinstance(attrs["package"], str) or not isinstance(attrs.get("split", ""), str):
            raise ValueError("the package or split isn't a string")
        return attrs["package"], attrs.get("split") or ""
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
