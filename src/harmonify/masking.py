"""One mask per process: every secret value harmonify knows, in the forms text can carry it, replaced
with ****** in every text harmonify writes (its log, run records, the saved AI streams, relay replies, the report,
the terminal). `cli/migrate` builds the mask and activates it around the live screen, the run and the end screen;
outside it the active mask is empty and every writer passes text through unchanged."""

from __future__ import annotations

import base64
import bisect
import contextlib
import dataclasses
import errno
import html
import json
import mmap
import os
import re
import stat
from collections.abc import Container, Iterator, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import IO, Any, NamedTuple
from urllib.parse import quote, quote_plus

MASK = "******"
SHORTEST = 6  # a shorter value would hide ordinary words: never masked
EXEMPT = {"android", "androiddebugkey"}  # the Android debug key's well-known password and alias
# control characters (C0, DEL, C1) and Unicode line breaks, escaped as Python writes them: how hmfy's ui and src-ui
# trees print app text, so a line break can't print lines that look like more nodes (and a form of a secret, below)
ESCAPES = {c: repr(chr(c))[1:-1] for c in (*range(32), *range(127, 160), 0x2028, 0x2029)}


@dataclass(frozen=True)
class Known:
    what: str  # a message key naming it ("secret.what.account_password")
    params: dict
    value: str = field(repr=False)
    origin: str  # signing, store, project-withheld, project-readable, ai


def joined(value: str) -> str:
    """Surrogate pairs joined into their character and a lone surrogate as U+FFFD, as Java and JSON readers print
    them (an escaped emoji in a properties file, \\ud83d\\ude00 in a JSON file); never raises."""
    return value.encode("utf-16", "surrogatepass").decode("utf-16", "replace")


def forms(value: str) -> set[str]:
    """`value` as text may carry it: as is, JSON-escaped (both ensure_ascii ways, and \\uXXXX with upper-case hex as
    Java's properties files write it), URL-encoded, HTML-escaped, and each of those as hmfy's trees print it (ESCAPES).
    A lone surrogate: printed as U+FFFD (joined) or as ?, as Java's UTF-8 encoder writes it, and escaped as itself
    (\\ud800, how a properties or JSON file spells it)."""
    shown = {(j := joined(value)), j.replace("\ufffd", "?")}
    out: set[str] = set()
    for v in shown:
        out |= {v, json.dumps(v, ensure_ascii=False)[1:-1], quote(v, safe=""), quote_plus(v), html.escape(v),
                html.escape(v, quote=False)}
    for v in shown | {value}:
        escaped = json.dumps(v)[1:-1]
        out |= {escaped, re.sub(r"\\u[0-9a-f]{4}", lambda m: "\\u" + m[0][2:].upper(), escaped)}
    return out | {f.translate(ESCAPES) for f in out}  # each as hmfy's trees print it


class Mask:
    """The values and their forms. The forms are an immutable tuple replaced whole on each add, so the relay's
    threads, the stream copy and logging read it without a lock."""

    def __init__(self) -> None:
        self.known: tuple[Known, ...] = ()
        self._forms: tuple[tuple[str, Known], ...] = ()  # longest first: a value inside another is never left half
        self._escaped: tuple[str, ...] = ()  # each form JSON-escaped once more: the stream's fast path

    def _add(self, k: Known, extra: tuple[str, ...] = ()) -> None:
        raw = k.value  # its escaped forms keep a lone surrogate's own spelling (forms)
        k = dataclasses.replace(k, value=joined(k.value))  # a lone surrogate would crash the URL forms
        if len(k.value) < SHORTEST or k.value in EXEMPT or any(o.value == k.value and o.what == k.what
                                                                for o in self.known):
            return
        self.known += (k,)
        new = {f: k for f in (*forms(raw), *extra)}
        merged = dict(self._forms) | {f: v for f, v in new.items() if f not in dict(self._forms)}
        self._forms = tuple(sorted(merged.items(), key=lambda fk: len(fk[0]), reverse=True))
        self._escaped = tuple({json.dumps(f, ensure_ascii=a)[1:-1] for f, _ in self._forms for a in (True, False)})

    def add(self, what: str, value: str, origin: str, **params: object) -> None:
        """Ignored under 6 characters and for the two debug defaults."""
        self._add(Known(what, params, value, origin))

    def pair(self, user: str, password: str, what: str, origin: str) -> None:
        """A user name and password (the test account): both, plus base64 of `user:password` (an HTTP Basic
        header). `what` is the pair's key stem: `<what>_user`, `<what>_password`, `<what>_basic`."""
        self.add(f"{what}_user", user, origin)
        self.add(f"{what}_password", password, origin)
        basic = base64.b64encode(f"{user}:{password}".encode()).decode()
        self._add(Known(f"{what}_basic", {}, basic, origin))

    def text(self, s: str, *, keep: Container[str] = ()) -> str:
        """`s` with every known form replaced; `keep`: origins left as they are (the build-fix relay's)."""
        for f, k in self._forms:
            if k.origin not in keep and f in s:
                s = s.replace(f, MASK)
        return s

    def needed(self, s: str) -> bool:
        """Whether `s` may hold a form, also one JSON-escaped once more (a quoted JSON file inside a JSON string)."""
        return any(f in s for f, _ in self._forms) or any(e in s for e in self._escaped)

    def line(self, b: bytes) -> bytes:
        """One line of an AI tool's stream: byte for byte when it holds no form; a JSON line with its
        string values masked (keys too, image data skipped) and written back compact; any other line as text. Never
        raises: a JSON path that fails falls back to the text rule."""
        text = b.decode("utf-8", "surrogateescape")
        if not self._forms or not self.needed(text):
            return b
        body = text.rstrip("\r\n")
        end = text[len(body):]
        try:
            obj = json.loads(body)
            if isinstance(obj, (dict, list)):
                out = json.dumps(self._json(obj), separators=(",", ":"))  # ASCII escapes: always valid UTF-8
                return (out + end).encode()
        except (ValueError, RecursionError):  # not JSON: the AI tool's stderr, a torn line
            pass
        except Exception:  # never into the writer: the text rule below
            pass
        return (self.text(body) + end).encode("utf-8", "surrogateescape")

    def _json(self, v: Any) -> Any:
        if isinstance(v, str):
            return self.text(v)
        if isinstance(v, list):
            return [self._json(x) for x in v]
        if isinstance(v, dict):
            image = v.get("type") == "base64"  # an image's data: base64, not text, and megabytes
            return {self.text(k): (x if image and k == "data" else self._json(x)) for k, x in v.items()}
        return v


_active = Mask()


@contextlib.contextmanager
def activate(mask: Mask) -> Iterator[Mask]:
    """`mask` is the process's mask for the block. An exception leaving the block leaves it active (one mask per
    process): its traceback and error text print after the block, and must be masked too."""
    global _active
    before, _active = _active, mask
    yield mask
    _active = before


def active() -> Mask:
    return _active


class Stream:
    """sys.stdout or sys.stderr with the active mask applied to everything written; the rest is the wrapped stream's.
    So every print, error and traceback is masked."""

    def __init__(self, wrapped: IO[str]):
        self.wrapped = wrapped

    def write(self, s: str) -> int:
        self.wrapped.write(_active.text(s))
        return len(s)

    def __getattr__(self, name: str) -> Any:  # fileno, isatty, flush, encoding, buffer, reconfigure, ...
        return getattr(self.wrapped, name)


class Found(NamedTuple):
    file: str  # relative to the project, or the extra file's name (JOURNAL.md)
    line: int
    what: str  # the value's message key
    params: dict
    extra: bool = False  # in one of the extra files (JOURNAL.md), outside the project


class Scan(NamedTuple):
    found: list[Found]  # source files first
    generated: int  # findings inside build output: counted, not listed
    build_folders: list[str]  # those build folders, relative to the project
    unread: list[tuple[str, bool]]  # files and folders that couldn't be read, so weren't checked; in an extra file


SOURCE = (".ets", ".ts")  # listed first, with resources: where a key in the code is


def scan(root: Path, extra: Sequence[Path], mask: Mask, generated: Container[str] = ()) -> Scan:
    """The secret scan at the end of a run: every regular file under `root`, then `extra`, searched for every form of
    every known value (one mmap reader, never through a link or a junction). Findings inside a folder named in
    `generated` (build output) are counted and their folders named, not listed. A value inside a longer one found at
    the same place is one finding, the longer one's. What can't be read is listed, so nobody is told "none found"
    about it."""
    needles = [(f.encode(), k) for f, k in mask._forms]  # longest first
    result = Scan([], 0, [], [])
    if not needles:
        return result

    def unreadable(e: OSError) -> None:
        result.unread.append((Path(e.filename).relative_to(root).as_posix() if e.filename else "?", False))

    files = []
    for folder, dirs, names in os.walk(root, onerror=unreadable):
        dirs[:] = sorted(d for d in dirs if not _linked(Path(folder, d)))
        files += [(Path(folder, n), Path(folder, n).relative_to(root).as_posix(), False) for n in sorted(names)]
    found, generated_n = result.found, 0
    for path, name, outside in [*files, *((p, p.name, True) for p in extra)]:
        hits = _hits(path, needles)
        if hits is None:
            result.unread.append((name, outside))
            continue
        parts = name.split("/")[:-1]
        if not outside and (i := next((i for i, part in enumerate(parts) if part in generated), -1)) >= 0:
            generated_n += len(hits)
            if hits and (folder := "/".join(parts[:i + 1])) not in result.build_folders:
                result.build_folders.append(folder)
        else:
            found += [Found(name, line, k.what, k.params, outside) for line, k in hits]
    found.sort(key=lambda f: (f.extra, not (f.file.endswith(SOURCE) or "/resources/" in f"/{f.file}"), f.file,
                              f.line))
    return result._replace(generated=generated_n)


def _linked(p: Path) -> bool:
    return os.path.islink(p) or os.path.isjunction(p)


def _hits(path: Path, needles: list[tuple[bytes, Known]]) -> list[tuple[int, Known]] | None:
    """(line, value) of each place a value is in the file, each (line, value) once; [] when it is missing, a link,
    not a regular file or empty; None when it couldn't be read."""
    if _linked(path):
        return []
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
                     | getattr(os, "O_BINARY", 0))
    except (FileNotFoundError, NotADirectoryError):  # gone, or never there (no JOURNAL.md)
        return []
    except OSError as e:
        return [] if e.errno == errno.ELOOP else None  # a link put there after the check: never read
    try:
        if not stat.S_ISREG((st := os.fstat(fd)).st_mode) or st.st_size == 0:
            return []
        with mmap.mmap(fd, 0, access=mmap.ACCESS_READ) as data:
            spans: list[tuple[int, int, Known]] = []
            for needle, k in needles:
                at = data.find(needle)
                while at >= 0:
                    end = at + len(needle)
                    if not any(a <= at and end <= b for a, b, _ in spans):  # inside a longer value found there
                        spans.append((at, end, k))
                    at = data.find(needle, end)
            if not spans:
                return []
            newlines = [n.start() for n in re.finditer(rb"\n", data)]  # type: ignore[arg-type]
            out: list[tuple[int, Known]] = []
            for at, _, k in sorted(spans, key=lambda s: s[0]):
                if (hit := (bisect.bisect_right(newlines, at) + 1, k)) not in out:
                    out.append(hit)
            return out
    except (OSError, ValueError):  # a read error, or a file that changed size under the reader
        return None
    finally:
        os.close(fd)
