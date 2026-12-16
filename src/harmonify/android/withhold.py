"""What the AI may not read of the user's project: files kept out of its copy, secret-looking values replaced with
<withheld> where the file stays, and every secret value found, for masking. Links and junctions are never followed;
code and resource files are never withheld (secrets written in the code are sent)."""

from __future__ import annotations

import json
import os
import plistlib
import re
from collections.abc import Iterator
from dataclasses import dataclass
from fnmatch import fnmatchcase  # names are lower case already: fnmatch maps case again for every pattern
from pathlib import Path

from harmonify.android.project import skip
from harmonify.masking import EXEMPT, SHORTEST, Known, joined

PLACEHOLDER = "<withheld>"
LISTING = "WITHHELD-BY-HARMONIFY.md"
MAX_READ = 1 << 20  # per probed file
MAX_PATH_TEXT = 64 * MAX_READ  # the bytes a plist's or JSON file's entry paths may take (_small)
ENTRIES_SHOWN = 40
# A .pem, .key, .crt or .cer file is withheld only when it holds a PEM private key: a public CA bundle stays, the app
# may need it
KEY_EXTENSIONS = {".jks": "keystore", ".keystore": "keystore", ".p12": "keystore", ".pfx": "keystore",
                  ".bks": "keystore", ".p8": "private_key", ".mobileprovision": "keystore"}
NAMES = (("keystore.properties", "keystore"), (".env", "env"), (".env.*", "env"), (".envrc", "env"),
         (".npmrc", "package_credentials"), (".netrc", "login_credentials"), ("credentials.json", "credentials"),
         ("client_secret*.json", "credentials"), ("*service-account*.json", "credentials"),
         ("*service_account*.json", "credentials"), ("*secrets*.plist", "credentials"), ("*keys.plist", "credentials"),
         ("*keys[-_.]*.plist", "credentials"), ("*apikey*.plist", "credentials"),
         ("*credentials*.plist", "credentials"))  # the plists iOS apps keep their keys in, whatever they're keyed by
SERVICE = {"google-services.json", "agconnect-services.json", "awsconfiguration.json", "amplifyconfiguration.json",
           "googleservice-info.plist"}
SERVICE_PATTERNS = ("*googleservice-info*.plist",)  # Firebase's per-environment copies: -Dev, .dev, _Prod, Dev-…
SETTINGS_EXT = (".properties", ".xcconfig")  # KEY = value files whose secret-looking values are replaced
REFERENCE = re.compile(r"(?:\$\([^)]*\)|\$\{[^}]*\})+")  # an Info.plist value that is a build setting: `$(FB_TOKEN)`
CODE = {".kt", ".java", ".kts", ".gradle", ".groovy", ".xml", ".c", ".cc", ".cpp", ".h", ".hpp", ".js", ".ts",
        ".swift", ".m", ".mm", ".dart", ".rs", ".go", ".py"}
SECRET_WORDS = {"key", "apikey", "secret", "token", "password", "passwd", "pwd", "pass", "auth", "credential",
                "credentials"}
INFO_WORDS = SECRET_WORDS - {"auth"}  # an Info.plist's `auth` alone names no key: `WPAuthKeychainServiceName`
NOT_VALUES = {"alias", "file", "path", "dir"}  # a key alias or `storeFile=release.jks` is no secret to mask
JSON_SECRETS = {"private_key", "client_secret"}
PEM = re.compile(rb"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----")
PEM_BLOCK = re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----(.*?)-----END [A-Z0-9 ]*PRIVATE KEY-----", re.S)
NPM_SECRETS = {"_auth", "_authtoken", "_password"}
KIND_TEXT = {"keystore": "key store", "private_key": "private key", "env": "environment settings",
             "package_credentials": "package registry login", "login_credentials": "logins",
             "credentials": "credentials", "service": "service settings",
             "unchecked": "settings too large or unreadable to check for keys"}


@dataclass(frozen=True)
class WFile:
    path: str  # relative, with /
    kind: str
    entries: tuple[str, ...] = ()  # the names in it, never a value


@dataclass(frozen=True)
class Withheld:
    files: tuple[WFile, ...]
    replaced: tuple[tuple[str, tuple[str, ...]], ...]  # (properties file, the names whose values were replaced)
    service: tuple[str, ...]  # every service settings file found, allowed or not


def secret_name(name: str) -> bool:
    """A part of the name (split at camelCase humps, _, ., -) is a secret word: `storePass`, `MAPS_API_KEY`,
    `authToken`; not `passengerCount`, `keyboardLayout`, `author`."""
    return bool(_parts(name) & SECRET_WORDS)


def _parts(name: str) -> set[str]:
    return {p.lower() for chunk in re.split(r"[_.\-:/\s]+", name)
            for p in re.findall(r"[A-Z]+(?=[A-Z][a-z])|[A-Z]?[a-z]+|[A-Z]+|\d+", chunk)}


def _walk(root: Path, whole: bool = False) -> Iterator[tuple[str, Path]]:
    """(relative path, path) of every regular file, as the copy sees the tree (`whole`: also in the folders the copy
    leaves out, .git, .gradle, .idea and the like, for a move that takes them); never through a link or a junction."""
    for folder, dirs, names in os.walk(root):
        dropped = set() if whole else skip(folder, dirs + names)
        dirs[:] = sorted(d for d in dirs if d not in dropped and not _linked(os.path.join(folder, d)))
        for n in sorted(names):
            p = os.path.join(folder, n)
            if n not in dropped and not _linked(p) and os.path.isfile(p):
                yield Path(p).relative_to(root).as_posix(), Path(p)


def _linked(p: str) -> bool:
    return os.path.islink(p) or os.path.isjunction(p)


def _read(p: Path) -> bytes | None:
    """At most MAX_READ bytes, never through a link (a FIFO can't hang it); None when unreadable or larger."""
    try:
        fd = os.open(p, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0))
    except OSError:
        return None
    try:
        with os.fdopen(fd, "rb") as f:
            data = f.read(MAX_READ + 1)
    except OSError:
        return None
    return data if len(data) <= MAX_READ else None


def _json_paths(v: object, at: str = "") -> Iterator[tuple[str, str, str]]:
    """(path, last key, value) of every string leaf: `client[0].api_key[0].current_key`."""
    if isinstance(v, dict):
        items = [(f"{at}.{k}" if at else str(k), str(k), x) for k, x in v.items()]
    elif isinstance(v, list):
        key = re.sub(r"(\[\d+\])+$", "", at).rpartition(".")[2]  # a list's strings: named by the list's key
        items = [(f"{at}[{i}]", key, x) for i, x in enumerate(v)]
    else:
        return
    for path, key, x in items:
        if isinstance(x, str):
            yield path, key, x
        else:
            yield from _json_paths(x, path)


def _json_secret(data: object) -> bool:
    if isinstance(data, dict):
        return any(k in JSON_SECRETS or _json_secret(v) for k, v in data.items())
    if isinstance(data, list):
        return any(_json_secret(v) for v in data)
    return isinstance(data, str) and bool(PEM.search(data.encode("utf-8", "replace")))


def _service(name: str) -> bool:
    """A service settings file, by its lower-case name."""
    return name in SERVICE or any(fnmatchcase(name, p) for p in SERVICE_PATTERNS)


def _info(rel: str) -> bool:
    """An app's Info.plist (Info-Debug.plist, Shop-Info.plist): what it is built from, so it stays in the copy."""
    name = rel.rpartition("/")[2].lower()
    return name.endswith(".plist") and (name.startswith("info") or name.endswith("info.plist")) and not _service(name)


def by_name(rel: str, allow_service: bool) -> tuple[bool, str | None]:
    """Whether the name at `rel` alone decides (code, a key file's extension or name, service settings), and the kind
    it gives (None: kept); what a link is judged by, never followed."""
    name, ext = rel.rpartition("/")[2].lower(), os.path.splitext(rel)[1].lower()
    if ext in CODE:
        return True, None
    if ext in KEY_EXTENSIONS:
        return True, KEY_EXTENSIONS[ext]
    if kind := next((k for pattern, k in NAMES if fnmatchcase(name, pattern)), None):
        return True, kind
    if _service(name):
        return True, None if allow_service else "service"
    return False, None


def _kind(rel: str, p: Path, allow_service: bool) -> str | None:
    """The kind a file is withheld as, or None to keep it."""
    decided, kind = by_name(rel, allow_service)
    if decided:
        return kind
    ext = os.path.splitext(rel)[1].lower()
    data = _read(p)
    if data is None:  # over MAX_READ or unreadable: a properties file's values can't be checked, so it goes whole
        return "unchecked" if ext in SETTINGS_EXT else None
    if _info(rel) and _info_copy(data)[0] is None:  # its keys can't be written out of it, so it goes whole
        return "unchecked"
    if ext == ".json":
        try:
            if _json_secret(json.loads(data)):
                return "credentials"
        except (ValueError, RecursionError):
            pass
    if ext == ".plist" and not _info(rel) and "settings.bundle/" not in rel.lower() and any(
            v and secret_name(k) for _, k, v in _leaves(data, ext)):  # Secrets.plist, Keys.plist: iOS's key files
        return "credentials"  # (an app's Info.plist is what it is built from; a Settings.bundle's entries are `Key`s)
    if b"\0" not in data[:8192] and PEM.search(data):  # a text file holding a private key
        return "private_key"
    return None


def _leaves(data: bytes, ext: str) -> list[tuple[str, str, str]]:
    """_json_paths of a JSON file or a property list (XML or binary); [] for a broken one (a merge conflict, a cut
    file, a bad <date>: plistlib raises more than its documented errors, and a deep tree RecursionError)."""
    try:
        tree = plistlib.loads(data) if ext == ".plist" else json.loads(data)
        return list(_json_paths(tree)) if _small(tree) else []
    except Exception:
        return []


def _small(tree: object, left: int = MAX_PATH_TEXT) -> bool:
    """_json_paths' entries of `tree` take at most `left` bytes: a binary plist can reuse one array or dict at every
    level (2^depth paths, or long keys repeated down shared dicts) in a few hundred bytes."""
    stack: list[tuple[object, int]] = [(tree, 0)]
    while stack:
        x, n = stack.pop()
        if isinstance(x, dict):
            items = ((n + 1 + len(str(k)), v) for k, v in x.items())  # `{at}.{k}`
        elif isinstance(x, list):
            items = ((n + 2 + len(str(i)), v) for i, v in enumerate(x))  # `{at}[{i}]`
        else:
            continue
        for length, v in items:
            left -= length + 64  # + the bytes each entry's tuple takes, so a million short paths count too
            if left < 0:
                return False
            stack.append((v, length))
    return True


def _entries(p: Path) -> tuple[str, ...]:
    """The names in a withheld file (its entries, JSON paths or .netrc words), never a value; () for key files."""
    data, ext = _read(p), p.suffix.lower()
    if data is None:
        return ()
    text = data.decode("latin-1")
    if ext in (".json", ".plist"):
        return tuple(path for path, _, _ in _leaves(data, ext))
    if ext in SETTINGS_EXT:
        return tuple(dict.fromkeys(n for n, _, _ in _settings(text, ext == ".xcconfig") if n))
    if p.name.lower() == ".netrc":
        return tuple(dict.fromkeys(w for w in text.split() if w in ("machine", "login", "password", "account")))
    if ext in KEY_EXTENSIONS or PEM.search(data):
        return ()
    return tuple(dict.fromkeys(n for n, _ in _assignments(text)))


def _assignments(text: str) -> Iterator[tuple[str, str]]:
    """(name, value) of each `NAME=value` line (also `export NAME=value`): .env and .npmrc files."""
    for line in text.splitlines():
        s = line.strip()
        if not s or s[0] in "#;":
            continue
        name, eq, value = s.removeprefix("export ").partition("=")
        if eq and name.strip():
            yield name.strip(), value.strip().strip("\"'")



def _lines(text: str) -> list[str]:
    """Physical lines with their endings (only \\r\\n, \\r and \\n end a line in a properties file)."""
    return re.findall(r"[^\r\n]*(?:\r\n|\r|\n)|[^\r\n]+$", text)


def _continues(line: str) -> bool:
    body = line.rstrip("\r\n")
    return (len(body) - len(body.rstrip("\\"))) % 2 == 1  # an odd number of backslashes at the end


def _split(line: str) -> tuple[str, str, str]:
    """(the key as written, the text up to the value, the value) of a logical line's first physical line."""
    i, n = 0, len(line)
    while i < n and line[i] in " \t\f":
        i += 1
    start = i
    while i < n and line[i] not in "=: \t\f\r\n":
        i += 2 if line[i] == "\\" else 1
    key = line[start:min(i, n)]
    j = i
    while j < n and line[j] in " \t\f":
        j += 1
    if j < n and line[j] in "=:":
        j += 1
        while j < n and line[j] in " \t\f":
            j += 1
    return key, line[:j], line[j:].rstrip("\r\n")


_ESCAPES = {"t": "\t", "n": "\n", "r": "\r", "f": "\f"}


def _unescape(s: str) -> str:
    """A key or value as Java's Properties.load reads it: \\uXXXX, \\t \\n \\r \\f, and any other escaped
    character as itself (\\\\, \\=, \\:). So the mask holds the value builds print, not the file's spelling. A lone
    surrogate stays one: callers join it (_properties)."""
    return re.sub(r"\\(u[0-9a-fA-F]{4}|.)",
                  lambda m: chr(int(m[1][1:], 16)) if len(m[1]) == 5 else _ESCAPES.get(m[1], m[1]), s)


def _text(data: bytes) -> str:
    """UTF-8, as tools write .env and .npmrc files; a byte that isn't valid UTF-8 read as Latin-1."""
    return re.sub("[\udc80-\udcff]", lambda m: chr(ord(m[0]) - 0xDC00), data.decode("utf-8", "surrogateescape"))


def _properties(text: str, raw: bool = False) -> Iterator[tuple[str, str, list[str]]]:
    """(name, value with its continuations joined, the logical line's physical lines); comments and blanks come as
    ("", "", [line]). A lone surrogate is U+FFFD (joined), as Java prints it, so no reader meets one; `raw`: the
    value keeps it, for the mask (it takes the file's escaped spelling from it, then joins it itself)."""
    lines, i = _lines(text), 0
    while i < len(lines):
        first = lines[i]
        s = first.lstrip(" \t\f")
        if not s.strip() or s[0] in "#!":
            yield "", "", [first]
            i += 1
            continue
        group = [first]
        while _continues(group[-1]) and i + len(group) < len(lines):
            group.append(lines[i + len(group)])
        i += len(group)
        bodies = [g.rstrip("\r\n") for g in group]
        logical = "".join((b if k == 0 else b.lstrip(" \t\f"))[:-1 if k < len(group) - 1 else None]
                          for k, b in enumerate(bodies))  # each continued line's backslash dropped
        key, _, value = _split(logical)
        value = _unescape(value)
        yield joined(_unescape(key)), value if raw else joined(value), group


# Xcode's .xcconfig grammar, as swift-build's MacroConfigFileParser reads it: its whitespace (isASCIISpace), its line
# ends (U+2028 and U+2029 too), `KEY[sdk=iphoneos*] [arch=arm64] = value`; a commented-out `// KEY = value` too, so its
# secret is withheld
_XC_WS = " \t\v\f"
_XC_INFOPLIST = "INFOPLIST_KEY_"  # + an Info.plist key Apple names (display name, permission texts): `KEY` is no key
_XC_EOL = "\r\n  "
_XC_LINES = re.compile(r"[^\r\n  ]*(?:\r\n|[\r\n  ])|[^\r\n  ]+$")
_XC_ENTRY = re.compile(r"[ \t\v\f]*(//[ \t\v\f]*)?([A-Za-z_][A-Za-z0-9_]*)(?:[ \t\v\f]*\[[^\]\r\n]*\])*[ \t\v\f]*=[ \t\v\f]*")


def _xc_value(body: str, start: int) -> str:
    """`body` from `start` up to a `//` comment outside quotes. A URL's `://` is kept: Xcode cuts there too, but a
    mask holding `https:` would hide every URL in the run's logs and the AI's streams."""
    quoted = False
    for i in range(start, len(body)):
        if body[i] == '"':
            quoted = not quoted
        elif not quoted and body.startswith("//", i) and body[i - 1:i] != ":":
            return body[start:i]
    return body[start:]


def _xc_trim(value: str) -> str:
    """As Xcode trims a line's value: its whitespace, then one `;` and the whitespace before it."""
    value = value.rstrip(_XC_WS)
    return value.removesuffix(";").strip(_XC_WS)


def _xcconfig(text: str) -> Iterator[tuple[str, str, list[str]]]:
    """An .xcconfig's entries as _properties gives a properties file's; a value ending in `\\` goes on, joined by a
    space as Xcode joins it. Where an entry ends is Xcode's own reading (a `//` anywhere ends the line), so no entry
    swallows the next one's secret; the mask's value keeps a `//` inside quotes or a URL's."""
    lines, i = _XC_LINES.findall(text), 0
    while i < len(lines):
        group = [lines[i]]
        i += 1
        if not (m := _XC_ENTRY.match(group[0].rstrip(_XC_EOL))):
            yield "", "", group
            continue
        parts, start = [], m.end()
        while True:
            body = group[-1].rstrip(_XC_EOL)
            cut = body.find("//", start)
            xcode, mask = _xc_trim(body[start:] if cut < 0 else body[start:cut]), _xc_trim(_xc_value(body, start))
            if m[1] or not xcode.endswith("\\"):  # a commented-out entry never goes on
                break
            if i >= len(lines):  # the file's last line: Xcode drops the `\`
                mask = mask.removesuffix("\\").strip(_XC_WS)
                break
            parts.append(mask.removesuffix("\\").strip(_XC_WS))
            group.append(lines[i])
            i, start = i + 1, 0
        yield m[2], " ".join(p for p in [*parts, mask] if p).replace("$()", ""), group  # `https:/$()/host`: Xcode's URL


def _settings(text: str, xcconfig: bool, raw: bool = False) -> Iterator[tuple[str, str, list[str]]]:
    return _xcconfig(text) if xcconfig else _properties(text, raw)


def rewrite_properties(data: bytes, xcconfig: bool = False) -> tuple[bytes, list[str]]:
    """The file with each secret-looking entry's value replaced by <withheld> (its key and separator kept, its
    continuation lines or trailing comment dropped), every other byte unchanged; and the names replaced. Latin-1, as
    Java reads it (an .xcconfig's UTF-8 bytes stay as they were)."""
    codec = ("utf-8", "surrogateescape") if xcconfig else ("latin-1",)  # Xcode reads UTF-8 (U+2028 ends a line)
    out, names = [], []
    for name, value, group in _settings(data.decode(*codec), xcconfig):
        if name and value and secret_name(name.removeprefix(_XC_INFOPLIST) if xcconfig else name):
            first = group[0]
            end = first[len(first.rstrip(_XC_EOL)):] or group[-1][len(group[-1].rstrip(_XC_EOL)):]
            out.append((_XC_ENTRY.match(first)[0] if xcconfig else _split(first)[1]) + PLACEHOLDER + end)
            names.append(name)
        else:
            out.extend(group)
    return "".join(out).encode(*codec), names


def _client_keys(data: bytes) -> tuple[object, list[tuple[tuple[str | int, ...], str, str]]]:
    """An Info.plist's tree and (path, name, value) of the keys SDKs read from it: strings under a secret-looking
    top-level entry (`GMSApiKey`) or such an entry in a top-level dict (`bugsnag` → `apiKey`); never a name under an
    array (`NSPersistentStoreTypeKey`), an empty value or a `$(SETTING)` reference. (None, []) for a broken or too
    large one."""
    try:
        tree = plistlib.loads(data)
        if not isinstance(tree, dict) or not _small(tree):
            return None, []
        named: list[tuple[tuple[str | int, ...], str, object]] = []
        for top, x in tree.items():
            if _parts(str(top)) & INFO_WORDS:
                named.append(((top,), str(top), x))
            elif isinstance(x, dict):
                named += [((top, k), str(k), y) for k, y in x.items() if _parts(str(k)) & INFO_WORDS]
        return tree, [(path, name, v) for at, name, x in named for path, v in _strings(x, at)
                      if v and not REFERENCE.fullmatch(v)]
    except Exception:
        return None, []


def _strings(x: object, at: tuple[str | int, ...]) -> Iterator[tuple[tuple[str | int, ...], str]]:
    if isinstance(x, str):
        yield at, x
    elif isinstance(x, (dict, list)):
        for k, y in x.items() if isinstance(x, dict) else enumerate(x):
            yield from _strings(y, (*at, k))


def _dotted(path: tuple[str | int, ...]) -> str:
    """A path as the listing names it: `branch_key.live`, `CFBundleURLTypes[0]`."""
    return "".join(f"[{k}]" if isinstance(k, int) else f".{k}" if i else str(k) for i, k in enumerate(path))


def _replaced(x: object, at: tuple[str | int, ...], paths: set[tuple[str | int, ...]]) -> object:
    if isinstance(x, dict):
        return {k: _replaced(v, (*at, k), paths) for k, v in x.items()}
    if isinstance(x, list):
        return [_replaced(v, (*at, i), paths) for i, v in enumerate(x)]
    return PLACEHOLDER if at in paths else x


def _info_copy(data: bytes) -> tuple[bytes | None, list[str]]:
    """An Info.plist with its client keys as <withheld>, written again in its own format (XML or binary), and the
    names replaced; None when plistlib can't write it (an integer over 64 bits, a key that isn't a string)."""
    tree, keys = _client_keys(data)
    if not keys:
        return data, []
    paths = {path for path, _, _ in keys}
    fmt = plistlib.FMT_BINARY if data.startswith(b"bplist") else plistlib.FMT_XML
    try:
        return plistlib.dumps(_replaced(tree, (), paths), fmt=fmt, sort_keys=False), [_dotted(p) for p, _, _ in keys]
    except Exception:
        return None, []


def rewrite(rel: str, data: bytes) -> tuple[bytes, list[str]]:
    """The file at `rel` as the AI's copy holds it, and the names replaced: a settings file's (rewrite_properties) or
    an Info.plist's (_info_copy; one it can't write is withheld whole by _kind, never rewritten)."""
    if not _info(rel):
        return rewrite_properties(data, rel.lower().endswith(".xcconfig"))
    out, names = _info_copy(data)
    assert out is not None, rel
    return out, names



def scan(root: Path, *, allow_service: bool, whole: bool = False) -> Withheld:
    """What to keep out of the AI's copy of the project at `root` and which properties values to replace (`whole`:
    the folders a copy leaves out too, _walk)."""
    files, replaced, service = [], [], []
    for rel, p in _walk(root, whole):
        if _service(rel.rpartition("/")[2].lower()):
            service.append(rel)
        if (kind := _kind(rel, p, allow_service)) is not None:
            files.append(WFile(rel, kind, _entries(p)))
        elif (rel.lower().endswith(SETTINGS_EXT) or _info(rel)) and (data := _read(p)) is not None:
            if names := rewrite(rel, data)[1]:
                replaced.append((rel, tuple(dict.fromkeys(names))))
    return Withheld(tuple(files), tuple(replaced), tuple(service))


def listing(w: Withheld) -> str:
    """WITHHELD-BY-HARMONIFY.md for the agent (English): each file, its kind and entry names; each replaced name."""
    def names(entries: tuple[str, ...]) -> str:
        shown = ", ".join(entries[:ENTRIES_SHOWN])
        return shown + (f", and {len(entries) - ENTRIES_SHOWN} more" if len(entries) > ENTRIES_SHOWN else "")

    lines = ["# Kept from you by harmonify", "",
             "These files of the Android project hold keys, passwords or service settings, so harmonify kept them out "
             "of ./source. Where the app uses one of their values, keep the code that uses it, put a placeholder marked "
             "`harmonify: needs you` in its place, and list it under `## Needs you` in JOURNAL.md.", ""]
    if w.files:
        lines.append("Files left out:")
        for f in w.files:
            kind = "key store settings" if f.kind == "keystore" and f.entries else KIND_TEXT[f.kind]
            lines.append(f"- {f.path} ({kind})" + (f": {names(f.entries)}" if f.entries else ""))
        lines.append("")
    if w.replaced:
        lines.append(f"Values replaced with {PLACEHOLDER} in files that are in ./source:")
        lines += [f"- {path}: {names(n)}" for path, n in w.replaced]
        lines.append("")
    return "\n".join(lines)



def _maskable(name: str, value: str, files: set[str]) -> bool:
    return (secret_name(name) and not _parts(name) & NOT_VALUES and len(value) >= SHORTEST and value not in EXEMPT
            and value != PLACEHOLDER and Path(value).name.lower() not in files)


def masked(rel: str, data: bytes, files: set[str]) -> list[str]:
    """The entries of the settings file or Info.plist at `rel` whose values the mask would take (as values() reads
    them): never a <withheld> placeholder, a short or exempt value, or a file name among `files` (lower case)."""
    if _info(rel):
        pairs = [(n, v) for _, n, v in _client_keys(data)[1]]
    else:
        ext = os.path.splitext(rel)[1].lower()
        text = data.decode("latin-1") if ext == ".properties" else _text(data)
        pairs = [(n.removeprefix(_XC_INFOPLIST) if ext == ".xcconfig" else n, v)
                 for n, v, _ in _settings(text, ext == ".xcconfig", raw=True)]
    return [n for n, v in pairs if _maskable(n, v, files)]


def values(root: Path, *, allow_service: bool) -> list[Known]:
    """Every secret value of the project at `root`, labelled, for the mask. "project-readable" only for a file that
    stays in the AI's copy; anything else "project-withheld" (fails closed: decided by the rules, not by the record's
    capped list)."""
    if not root.is_dir():
        return []
    found: list[Known] = []
    walked = list(_walk(root))
    files = {rel.rpartition("/")[2].lower() for rel, _ in walked}

    def add(name: str, value: str, rel: str, readable: bool, named: bool = True) -> None:
        if _maskable(name if named else "password", value, files):
            found.append(Known("secret.what.project", {"entry": name, "file": rel}, value,
                               "project-readable" if readable else "project-withheld"))

    for rel, p in walked:
        name, ext = rel.rpartition("/")[2].lower(), os.path.splitext(rel)[1].lower()
        kind = _kind(rel, p, allow_service)
        if ext in CODE or (data := _read(p)) is None:
            continue
        text = data.decode("latin-1") if ext == ".properties" else _text(data)  # properties: Latin-1, as Java reads
        readable = kind is None
        if ext in SETTINGS_EXT or kind == "env":
            pairs = (((n.removeprefix(_XC_INFOPLIST) if ext == ".xcconfig" else n, v)
                      for n, v, _ in _settings(text, ext == ".xcconfig", raw=True)) if ext in SETTINGS_EXT
                     else _assignments(text))
            for n, v in pairs:
                add(n, v, rel, readable)
        elif _info(rel):
            for _, n, v in _client_keys(data)[1]:
                add(n, v, rel, readable)
            if kind is not None:  # kept out whole: its other entries too
                for _, key, v in _leaves(data, ext):
                    add(key, v, rel, readable)
        elif ext in (".json", ".plist") and (kind is not None or _service(name)):
            leaves = _leaves(data, ext)
            for _, key, v in leaves:
                add(key, v, rel, readable)
        elif kind == "login_credentials":
            words = text.split()
            for w, v in zip(words, words[1:]):
                if w in ("login", "password"):
                    add(w, v, rel, False, named=False)  # a login is masked too
        elif kind == "package_credentials":
            for n, v in _assignments(text):
                if n.rpartition(":")[2].lower() in NPM_SECRETS:
                    add(n, v, rel, False)
        if kind is not None and PEM.search(data):
            for block in PEM_BLOCK.findall(text):
                for line in block.split():
                    if len(line) >= 16:
                        found.append(Known("secret.what.project", {"entry": "PRIVATE KEY", "file": rel}, line,
                                           "project-withheld"))
    return found
