"""A built Android app's resources by name: the colours, sizes and pictures its libraries bring, which no file of
the project holds (in one real app, 31 of the 38 images it uses). Read from the APK's resources.arsc and binary XML
with the stdlib, as apk.py reads the manifest; checked against aapt2's own answer on nine real apps. The APK is
untrusted: every size is checked, so a crafted one raises ValueError instead of looping or crashing.

Only what a program can carry over is read: a value in the default configuration (and its night one), a picture
file. Styles, arrays, plurals and every other configuration are skipped."""

from __future__ import annotations

import struct
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

from harmonify.android.apk import ERRORS, START_ELEMENT, STRING_POOL, XML, _chunk, _string

TABLE, PACKAGE, TYPE = 0x0002, 0x0200, 0x0201
END_ELEMENT = 0x0103
MAX_TABLE = 96 << 20
MAX_FILE = 20 << 20
MAX_ENTRIES = 1 << 21
SPARSE, OFFSET16 = 0x01, 0x02  # a type chunk's flags
COMPLEX, COMPACT = 0x0001, 0x0008  # an entry's flags
REFERENCE, ATTRIBUTE, STRING, FLOAT, DIMENSION, DECIMAL, BOOLEAN = 0x01, 0x02, 0x03, 0x04, 0x05, 0x10, 0x12
COLOURS = range(0x1C, 0x20)
UNITS = ("px", "dp", "sp", "pt", "in", "mm")
RADIX = (1.0, 1 / (1 << 7), 1 / (1 << 15), 1 / (1 << 23))
ANDROID = {0x0106000B: 0xFFFFFFFF, 0x0106000C: 0xFF000000, 0x0106000D: 0x00000000}  # android:color white, black, transparent
# attributes Android stores as a number where the source file has a word
ENUMS = {"fillType": ("nonZero", "evenOdd"), "strokeLineCap": ("butt", "round", "square"),
         "strokeLineJoin": ("miter", "round", "bevel")}
KEPT = ("color", "dimen", "drawable")
Entry = tuple[bool, int, int, int, int]  # night, density, the lowest Android version, value type, value


class Table:
    """The app's own resources (package 0x7f and its libraries' merged in): `colour`, `size`, `drawable`."""

    def __init__(self, apk: Path) -> None:
        self.apk = apk
        self.data = self._file("resources.arsc", MAX_TABLE)
        self.pool: int | None = None
        self.ids: dict[tuple[str, str], int] = {}
        self.kinds: dict[int, str] = {}
        self.entries: dict[int, list[Entry]] = {}
        self.kept = 0
        kind, header, size = _chunk(self.data, 0)
        if kind != TABLE:
            raise ValueError("not a resource table")
        at = header
        while at < size:
            kind, head, chunk = _chunk(self.data, at)
            if kind == STRING_POOL and self.pool is None:
                self.pool = at
            elif kind == PACKAGE:
                self._package(at, head, chunk)
            at += chunk
        if self.pool is None:
            raise ValueError("a resource table without strings")

    def _file(self, name: str, limit: int) -> bytes:
        with zipfile.ZipFile(self.apk) as z:  # opened per read: no handle kept on an APK the run may replace
            info = z.getinfo(name)
            if info.file_size > limit:
                raise ValueError(f"{name} is too large")
            return z.read(info)

    def _package(self, at: int, header: int, size: int) -> None:
        if header < 284:
            raise ValueError("a broken package")
        package, = struct.unpack_from("<I", self.data, at + 8)
        types, _, keys = struct.unpack_from("<III", self.data, at + 268)
        inner = at + header
        while inner < at + size:
            kind, head, chunk = _chunk(self.data, inner)
            if kind == TYPE:
                self._type(inner, head, chunk, package, at + types, at + keys)
            inner += chunk

    def _type(self, at: int, header: int, size: int, package: int, types: int, keys: int) -> None:
        d = self.data
        type_id, flags, count, start = struct.unpack_from("<BB2xII", d, at + 8)
        kind = _string(d, types, type_id - 1) if type_id else ""
        if kind not in KEPT:
            return
        config = d[at + 20:at + header] + bytes(64)
        mcc, locale, orientation, density = config[4:8], config[8:12], config[12], struct.unpack_from("<H", config, 14)[0]
        sdk, layout, mode, widths = struct.unpack_from("<H", config, 24)[0], config[28], config[29], config[30:36]
        if any(mcc) or any(locale) or orientation or layout & 0x3F or mode & 0x0F or any(widths) or any(config[36:52]):
            return  # a language, a screen size, a car or a watch: not the phone's default
        night = mode & 0x30 == 0x20
        self.kept += count  # every configuration's entries, not only each name's first
        if self.kept > MAX_ENTRIES:
            raise ValueError("too many resources")
        step = 4 if flags & SPARSE or not flags & OFFSET16 else 2
        if header + step * count > size:
            raise ValueError("entries past their chunk")
        for i in range(count):
            where = at + header + step * i
            if flags & SPARSE:
                index, offset = struct.unpack_from("<HH", d, where)
                offset *= 4
            elif flags & OFFSET16:
                index, offset = i, struct.unpack_from("<H", d, where)[0]
                if offset == 0xFFFF:
                    continue
                offset *= 4
            else:
                index, offset = i, struct.unpack_from("<I", d, where)[0]
                if offset == 0xFFFFFFFF:
                    continue
            e = at + start + offset
            if e + 8 > at + size:
                raise ValueError("an entry past its chunk")
            entry_size, entry_flags, key = struct.unpack_from("<HHI", d, e)
            if entry_flags & COMPACT:
                key, value_type, value = entry_size, entry_flags >> 8, key
            elif entry_flags & COMPLEX:
                continue  # a style, an array, a plural
            else:
                if e + entry_size + 8 > at + size:
                    raise ValueError("a value past its chunk")
                value_type, value = struct.unpack_from("<3xBI", d, e + entry_size)
            rid = package << 24 | type_id << 16 | index
            if rid not in self.kinds:
                self.kinds[rid] = kind
                self.ids.setdefault((kind, _string(d, keys, key)), rid)
            self.entries.setdefault(rid, []).append((night, density, sdk, value_type, value))

    def _pick(self, rid: int, night: bool) -> Entry | None:
        """The default configuration's entry, the one for the oldest Android version."""
        found = [e for e in self.entries.get(rid, ()) if e[0] == night and e[1] in (0, 0xFFFE, 0xFFFF)]
        return min(found, key=lambda e: e[2]) if found else None

    def _argb(self, rid: int, night: bool, depth: int = 0) -> int | None:
        if rid in ANDROID:
            return ANDROID[rid]
        entry = self._pick(rid, night) or self._pick(rid, False)
        if entry is None or depth > 8 or self.kinds.get(rid) != "color":
            return None
        if entry[3] in COLOURS:
            return entry[4]
        return self._argb(entry[4], night, depth + 1) if entry[3] == REFERENCE else None

    def colour(self, name: str, night: bool = False) -> str | None:
        """'#AARRGGBB'; the night value only where it differs (its own, or the one of the colour it refers to)."""
        rid = self.ids.get(("color", name))
        value = None if rid is None else self._argb(rid, night)
        if value is None or night and value == self._argb(rid, False):  # type: ignore[arg-type]
            return None
        return f"#{value:08X}"

    def size(self, name: str) -> str | None:
        """A dimension as the source writes it: '16dp', '14sp'."""
        entry = self._pick(self.ids.get(("dimen", name), -1), False)
        if entry is None or entry[3] != DIMENSION:
            return None
        return _dimension(entry[4])

    def drawable(self, name: str) -> tuple[str, bytes] | None:
        """(the file's name in the APK, its bytes): the newest XML one, else the densest bitmap."""
        assert self.pool is not None
        files = [(e[1], e[2], _string(self.data, self.pool, e[4])) for e in self.entries.get(self.ids.get(("drawable", name), -1), ())
                 if not e[0] and e[3] == STRING]
        xml = [f for f in files if f[2].endswith(".xml")]
        best = max(xml, key=lambda f: f[1]) if xml else max(files, key=lambda f: 0 if f[0] >= 0xFFFE else f[0]) if files else None
        if best is None:
            return None
        return best[2], self._file(best[2], MAX_FILE)

    def _text(self, name: str, value_type: int, value: int, pool: int, data: bytes, night: bool = False) -> str:
        if value_type == STRING:
            return _string(data, pool, value)
        if value_type in COLOURS:
            return f"#{value:08X}"
        if value_type == REFERENCE:
            colour = self._argb(value, night)
            return f"#{colour:08X}" if colour is not None else "@" + self.kinds.get(value, "id") + "/unknown"
        if value_type == ATTRIBUTE:
            return "?attr"
        if value_type == DIMENSION:
            return _dimension(value) or ""
        if value_type == FLOAT:
            return f"{struct.unpack('<f', struct.pack('<I', value))[0]:g}"
        if value_type == BOOLEAN:
            return "true" if value else "false"
        if name in ENUMS and value < len(ENUMS[name]):
            return ENUMS[name][value]
        return str(value - (1 << 32) if value_type == DECIMAL and value >= 1 << 31 else value)

    def element(self, data: bytes, night: bool = False) -> ET.Element:
        """A binary XML file (a vector drawable) as the tree its source file gives, attributes as their source text;
        `night`: a colour it refers to as the night shows it."""
        kind, header, size = _chunk(data, 0)
        if kind != XML:
            raise ValueError("not a binary XML file")
        pool, at, root = None, header, None
        stack: list[ET.Element] = []
        while at < size:
            kind, header, chunk = _chunk(data, at)
            if kind == STRING_POOL and pool is None:
                pool = at
            elif kind == START_ELEMENT:
                if pool is None or len(stack) > 64:
                    raise ValueError("a broken XML file")
                tag, attr_start, attr_size, count = struct.unpack_from("<4xIHHH", data, at + header)
                if attr_size < 20:
                    raise ValueError("a broken attribute size")
                e = ET.Element(_string(data, pool, tag))
                for i in range(count):
                    a = at + header + attr_start + i * attr_size
                    if a + 20 > at + chunk:
                        raise ValueError("an attribute past its element")
                    ns, attr, raw, value_type, value = struct.unpack_from("<III3xBI", data, a)
                    name = _string(data, pool, attr)
                    text = _string(data, pool, raw) if raw != 0xFFFFFFFF and value_type == STRING else \
                        self._text(name, value_type, value, pool, data, night)
                    e.set(f"{{{_string(data, pool, ns)}}}{name}" if ns != 0xFFFFFFFF else name, text)
                if stack:
                    stack[-1].append(e)
                else:
                    root = root if root is not None else e
                stack.append(e)
            elif kind == END_ELEMENT and stack:
                stack.pop()
            at += chunk
        if root is None:
            raise ValueError("an XML file without an element")
        return root


def _dimension(value: int) -> str | None:
    unit, radix, mantissa = value & 0xF, value >> 4 & 0x3, value >> 8
    if unit >= len(UNITS):
        return None
    number = (mantissa - (1 << 24) if mantissa >= 1 << 23 else mantissa) * RADIX[radix]
    return f"{number:.4f}".rstrip("0").rstrip(".") + UNITS[unit]


def table(apk: Path) -> Table | None:
    """The APK's table; None for a file this can't read (the app's library resources then stay with the AI)."""
    try:
        return Table(apk)
    except (ValueError, *ERRORS):
        return None
