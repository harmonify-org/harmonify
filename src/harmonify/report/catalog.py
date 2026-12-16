"""Count original String Catalog lines after removing non-source localizations."""

from __future__ import annotations

import json
import re
from collections.abc import Iterator

_SPACE = re.compile(r"[ \t\r\n]*")
_DECODER = json.JSONDecoder()


class _Reader:
    """Use the JSON decoder for values and keep the offsets of object members."""

    def __init__(self, text: str):
        self.text = text
        self.pos = int(text.startswith("\ufeff"))

    def _take(self, token: str) -> bool:
        self.pos = _SPACE.match(self.text, self.pos).end()
        if not self.text.startswith(token, self.pos):
            return False
        self.pos += len(token)
        return True

    def value(self):
        value, self.pos = _DECODER.raw_decode(self.text, _SPACE.match(self.text, self.pos).end())
        return value

    def members(self) -> Iterator[tuple[str, int]]:
        if not self._take("{"):
            raise ValueError
        if self._take("}"):
            return
        while True:
            start = _SPACE.match(self.text, self.pos).end()
            key = self.value()
            if not isinstance(key, str) or not self._take(":"):
                raise ValueError
            yield key, start
            if self._take("}"):
                return
            if not self._take(","):
                raise ValueError


def _localizations(reader: _Reader) -> Iterator[tuple[str, int, int]]:
    for _key, _ in reader.members():
        for field, _ in reader.members():
            if field != "localizations":
                reader.value()
                continue
            for tag, start in reader.members():
                reader.value()
                after = _SPACE.match(reader.text, reader.pos).end()
                end = after + 1 if reader.text.startswith(",", after) else reader.pos
                yield tag, start, end


def source_lines(data: bytes) -> int | None:
    """Nonblank lines with any content outside translated members, or None for an unreadable catalog."""
    try:
        text = data.decode("utf-8")
        reader = _Reader(text)
        source = spans = None
        for key, _ in reader.members():
            if key == "strings":
                spans = list(_localizations(reader))
            elif key == "sourceLanguage":
                source = reader.value()
            else:
                reader.value()
        if not isinstance(source, str) or not source or spans is None or _SPACE.match(text, reader.pos).end() != len(text):
            return None
    except (ValueError, RecursionError):
        return None

    kept = []
    previous = 0
    for tag, start, end in spans:
        if tag != source:
            kept.append(text[previous:start])
            if text.find("\n", start, end) != -1:  # keep the two boundaries on separate lines
                kept.append("\n")
            previous = end
    kept.append(text[previous:])
    return sum(bool(line.strip(" \t\r")) for line in "".join(kept).split("\n"))
