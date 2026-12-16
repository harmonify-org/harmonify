"""hmfy strings: the source's Android (or iOS) string resources against the migrated app's HarmonyOS ones.

Per language: a missing folder, missing keys, a placeholder that differs, plural forms missing, texts left as the
base text where the source translates them (strings and a plural's `other` only: arrays carry no items here). It
prints facts, never a verdict. Three readers (one per platform, each returning a Side) and one comparison. iOS:
`.lproj` folders' `.strings` and `.stringsdict`, and `.xcstrings` catalogs; the development language is the base.
"""

from __future__ import annotations

import json
import os
import plistlib
import re
import stat
import xml.etree.ElementTree as ET
from collections.abc import Iterable, Set
from dataclasses import dataclass, field
from pathlib import Path
from typing import NamedTuple


class Lang(NamedTuple):
    language: str  # ISO 639 (old codes mapped), "base" for the default folder
    script: str = ""  # ISO 15924 as written
    region: str = ""  # 2 uppercase letters or 3 digits
    old: str = ""  # the old code a migrated folder used (iw, in, ji); only harmony_folder sets it


BASE = Lang("base")
OLD = {"iw": "he", "in": "id", "ji": "yi"}

CARRIER = re.compile(r"m(?:cc|nc)\d+")
BCP47 = re.compile(r"b\+([a-z]{2,3})(?:\+([A-Z][a-z]{3}))?(?:\+([A-Z]{2}|[0-9]{3}))?")
LANGUAGE = re.compile(r"[a-z]{2,3}")
REGION = re.compile(r"r([A-Z]{2})")
HARMONY = re.compile(r"^([a-z]{2,3})(?:_([A-Z][a-z]{3}))?(?:_([A-Z]{2}|[0-9]{3}))?$")

PLACEHOLDER = re.compile(r"%(?:(\d+)\$)?([-#+ 0,(<]*+)(\d+)?(?:\.(\d+))?([tT]?[a-zA-Z%])")
CLASS = {"s": "s", "d": "int", "o": "int", "x": "int", "e": "float", "f": "float", "g": "float", "a": "float"}
HEX4 = re.compile(r"[0-9A-Fa-f]{4}")
INVISIBLE = re.compile("[\u00a0\u2000-\u200f\u2028-\u202f\u205f\u3000\ufeff]")  # spaces a reader can't tell apart
LEFT = re.compile(r"\\(?:u[0-9A-Fa-f]{4}|.)", re.S)
TAG = re.compile(r"</?[A-Za-z][\w:.-]*(?:\s[^<>]*)?/?>")
REFERENCE = re.compile(r"@(?:[\w.]+:)?[\w-]+/[\w.-]+")  # @[package:]type/name, Android's resource reference


def likely_script(language: str, region: str) -> str:
    """CLDR's likely script for the multi-script languages that matter here; "" when unknown."""
    if language == "zh":
        return "Hant" if region in ("TW", "HK", "MO") else "Hans"
    return "Cyrl" if language == "sr" else ""


def _script(x: Lang) -> str:
    return x.script or likely_script(x.language, x.region)


def android_folder(name: str) -> Lang | str:
    """values-<qualifiers> -> its language, or why it isn't compared."""
    parts = name.split("-")[1:]
    if not parts:
        return BASE
    if any(CARRIER.fullmatch(p) for p in parts):
        return "carrier-specific"
    if b := BCP47.fullmatch(parts[0]):
        lang, rest = Lang(OLD.get(b[1], b[1]), b[2] or "", b[3] or ""), parts[1:]
    elif LANGUAGE.fullmatch(parts[0]) and parts[0] != "car":  # car is Android's car UI mode
        r = REGION.fullmatch(parts[1]) if len(parts) > 1 else None
        lang, rest = Lang(OLD.get(parts[0], parts[0]), "", r[1] if r else ""), parts[2 if r else 1 :]
    else:
        return "not a language folder"
    return "language plus another qualifier" if rest else lang


def harmony_folder(name: str) -> Lang | None:
    """resources/<name> -> its language; None for base's siblings that aren't one (dark, rawfile, car, tv, ...)."""
    if name == "base":
        return BASE
    m = HARMONY.match(name)
    if not m or name in ("car", "tv"):  # HarmonyOS device-type folders
        return None
    return Lang(OLD.get(m[1], m[1]), m[2] or "", m[3] or "", m[1] if m[1] in OLD else "")


def tag(lang: Lang) -> str:
    return "-".join(x for x in lang[:3] if x)


def harmony_name(lang: Lang) -> str:
    return "_".join(x for x in lang[:3] if x)


def match(src: Lang, migrated: Iterable[Lang]) -> tuple[Lang | None, str]:
    """The migrated folder serving src and its note. HarmonyOS matches on language and script, the region is a
    preference: so a source without a region is served by any region, one with a region only by that region or
    by a folder naming only the script."""

    want = _script(src)
    found = sorted(
        (m for m in migrated if m.language == src.language and (_script(m) == want or not _script(m) or not want)),
        key=lambda m: (bool(m.region), _script(m) != want, harmony_name(m), m.old),  # plain, same script, new code
    )
    if src.region:
        found = [m for m in found if m.region == src.region] or [m for m in found if not m.region and m.script]
    if not found:
        return None, ""
    m = found[0]
    if m.old:
        return m, f"found as {harmony_name(m._replace(language=m.old))}; HarmonyOS qualifiers use ISO 639 codes: {harmony_name(m)}"
    return m, f"found as {harmony_name(m)}" if m.region and not src.region else ""


def fallbacks(found: Lang, migrated: Iterable[Lang]) -> list[Lang]:
    """The less specific migrated folders HarmonyOS falls back to, text by text, after `found`, most specific first:
    tg_Cyrl's text missing there is taken from tg, pt_BR's from pt, zh_Hant_TW's from zh_Hant (never from zh,
    whose likely script is Hans). base is the last fallback, never counted here: a base text is a missing one."""
    return sorted((m for m in migrated if m != found and m.language == found.language and not m.region
                   and (found.region or found.script and not m.script)
                   and (_script(m) == _script(found) or not _script(m))), key=lambda m: not m.script)


def placeholders(text: str) -> list[tuple[int, str, str, str, str]]:
    """Java Formatter placeholders as sorted (position, flags, width, precision, class); %% and %n aren't any."""
    out: list[tuple[int, str, str, str, str]] = []
    n = last = 0
    for m in PLACEHOLDER.finditer(text):
        pos, flags, width, precision, c = m.groups()
        if c in ("%", "n"):
            continue
        if pos:
            last = int(pos)
        elif "<" not in flags:  # %<s reuses the previous argument: the same as naming its position
            n += 1
            last = n
        out.append((last, flags.replace("<", ""), width or "", precision or "", CLASS.get(c[0].lower(), c[0].lower())))
    return sorted(out)


JAVA = set("bBhHsScCdoxXeEfgGaAtT")  # Java Formatter's conversions (t/T: date and time, with their suffix)


def numbered(text: str) -> str:
    """`text` with every placeholder numbered (%d, %1$d and %<d all as %1$d): numbering alone changes no text."""
    n = last = 0

    def one(m: re.Match[str]) -> str:
        nonlocal n, last
        pos, flags, width, precision, c = m.groups()
        if c in ("%", "n") or " " in flags or c[-1] not in JAVA:  # "50% off", "50%ige": a percent sign and a word
            return m[0]
        if pos:
            last = int(pos)
        elif "<" not in flags or not last:
            n += 1
            last = n
        return f"%{last}${flags.replace('<', '')}{width or ''}{'.' + precision if precision else ''}{c}"
    return PLACEHOLDER.sub(one, text)


Entry = dict[str, str]  # a string: {"": text}; a plural: {quantity: text}; a string array: {}
Table = dict[tuple[str, str], Entry]  # (kind, name), kind "string" | "plural" | "strarray"


@dataclass
class Side:
    tables: dict[Lang, Table] = field(default_factory=dict)
    folders: dict[Lang, list[str]] = field(default_factory=dict)  # folder names as written
    roots: list[str] = field(default_factory=list)  # res / resources folders read, relative, with /
    skipped: list[str] = field(default_factory=list)  # what isn't compared
    system_refs: int = 0
    android: bool = False  # the texts are Android's (read_android)
    unknown: set[tuple[str, str]] = field(default_factory=set)  # base keys whose text isn't known: the key stands in

    def add(self, lang: Lang, folder: str, root: str) -> Table:
        for xs, x in ((self.folders.setdefault(lang, []), folder), (self.roots, root)):
            if x not in xs:
                xs.append(x)
        return self.tables.setdefault(lang, {})


def _rel(path: str, root: str) -> str:
    return os.path.relpath(path, root).replace(os.sep, "/")


def _regular(path: str) -> bool:
    try:
        return stat.S_ISREG(os.lstat(path).st_mode)  # never a link, a pipe or a device
    except OSError:
        return False


def android_text(raw: str) -> str:
    """The text Android shows for `raw` from strings.xml, as aapt2's StringBuilder::AppendText builds it: whitespace
    outside double quotes collapsed to one space, the double quotes dropped, \\n, \\t and \\uXXXX decoded (a surrogate,
    half of an emoji, dropped as aapt2 36 does), and a backslash dropped before any other character."""
    out, quoted, space, i = "", False, False, 0
    while i < len(raw):
        c, i = raw[i], i + 1
        if c in " \t\n\r\f\v" and not quoted:
            out, space = out if space else out + " ", True
            continue
        space = False
        if c == "\\":
            if i < len(raw):
                c, i = raw[i], i + 1
                if c == "u" and HEX4.fullmatch(raw[i:i + 4]):
                    n, i = int(raw[i:i + 4], 16), i + 4
                    out += "" if 0xD800 <= n <= 0xDFFF else chr(n)
                else:
                    out += {"n": "\n", "t": "\t"}.get(c, c)
        elif c == '"':
            quoted = not quoted
        else:
            out += c
    return out


def _values(root: ET.Element) -> Iterable[tuple[str, str, Entry, list[str]]]:
    """A values file's strings, plurals and arrays as (kind, name, entry, every text), each text as Android shows it."""
    def text(el: ET.Element) -> str:
        return android_text("".join(el.itertext()).strip())

    for el in root:
        name = el.get("name")
        if not name or el.tag not in ("string", "plurals", "string-array"):
            continue
        name = name.replace(".", "_")
        if el.tag == "string":
            t = text(el)
            yield "string", name, {"": t}, [t]
        else:
            items = {i.get("quantity", ""): text(i) for i in el.findall("item")}
            if el.tag == "plurals":
                yield "plural", name, items, list(items.values())
            else:
                yield "strarray", name, {}, [text(i) for i in el.findall("item")]


def read_android(source: Path) -> Side:
    """Every values*/ *.xml under ./source, outside _library, build and test folders: per language, unioned across
    modules and source sets (main's value wins)."""
    from harmonify.report.source_size import BUILD_DIRS, MAX_VALUES_XML, RES_DIRS, SKIP_DIRS, TEST_DIRS, _read
    from harmonify.system.files import is_link

    side, root = Side(), os.fspath(source)
    side.android = True
    prune = SKIP_DIRS | BUILD_DIRS | TEST_DIRS
    held: dict[tuple[Lang, tuple[str, str]], str] = {}  # the source set each key came from
    others: dict[str, tuple[int, str]] = {}  # a non-language folder: its entries, why
    library = False
    for top, dirs, files in os.walk(root):
        if top == root and "_library" in dirs:
            library = True
            dirs.remove("_library")
        dirs[:] = sorted(d for d in dirs if d not in prune and not d.startswith(".")
                         and not d.endswith(("-testing", "Tests")) and not is_link(os.path.join(top, d)))
        name, res = os.path.basename(top), os.path.dirname(top)
        if os.path.basename(res) not in RES_DIRS or top == root or not (name == "values" or name.startswith("values-")):
            continue
        lang, source_set = android_folder(name), os.path.basename(os.path.dirname(res))
        for file in sorted(f for f in files if f.endswith(".xml")):
            path = os.path.join(top, file)
            if not _regular(path):
                continue
            data = _read(path, True)
            try:
                if data is None or len(data) > MAX_VALUES_XML:
                    raise ValueError
                parsed = list(_values(ET.fromstring(data)))  # expat: no external entities, expansion bounded
            except Exception:  # untrusted input: any failure means "not compared"
                side.skipped.append(f"{_rel(path, root)} (unreadable)")
                continue
            if not isinstance(lang, Lang):
                if parsed:
                    others[name] = (others.get(name, (0, ""))[0] + len(parsed), lang)
                continue
            for kind, key, entry, texts in parsed:
                side.system_refs += sum(x.startswith("@android:string/") for x in texts)
                table = side.add(lang, name, _rel(res, root))
                was = held.get((lang, (kind, key)))
                if was is None or source_set == "main" != was:
                    table[kind, key], held[lang, (kind, key)] = entry, source_set
    side.skipped[:0] = [f"{n} ({c} strings, {why})" for n, (c, why) in sorted(others.items())]
    if library:
        side.skipped.append("source/_library")
    return side


def _json(data: bytes) -> Table:
    """An element/*.json file's strings, plurals and arrays; raises on anything malformed."""

    def text(x: object) -> str:
        if not isinstance(x, str):
            raise ValueError
        return x

    doc, table = json.loads(data), {}
    for item in doc.get("string", []):
        table["string", text(item["name"])] = {"": text(item["value"])}
    for item in doc.get("plural", []):
        table["plural", text(item["name"])] = {text(q["quantity"]): text(q["value"]) for q in item["value"]}
    for item in doc.get("strarray", []):
        table["strarray", text(item["name"])] = {}
    return table


def read_harmony(migrated: Path) -> Side:
    """Every resources/<language>/element/*.json under ./migrated (all modules and AppScope), unioned per language."""
    from harmonify.report.source_size import MAX_VALUES_XML, _read
    from harmonify.system.files import is_link

    side, root = Side(), os.fspath(migrated)
    for top, dirs, files in os.walk(root):
        # ohosTest, test and mock hold test-only resources, not the app's
        dirs[:] = sorted(d for d in dirs if d not in ("oh_modules", "build", "ohosTest", "test", "mock")
                         and not d.startswith(".") and not is_link(os.path.join(top, d)))
        qualifier = os.path.dirname(top)
        res = os.path.dirname(qualifier)
        lang = harmony_folder(os.path.basename(qualifier))
        if os.path.basename(top) != "element" or os.path.basename(res) != "resources" or lang is None:
            continue
        for file in sorted(f for f in files if f.endswith(".json")):
            path = os.path.join(top, file)
            if not _regular(path):
                continue
            data = _read(path, True)
            try:
                if data is None or len(data) > MAX_VALUES_XML:
                    raise ValueError
                table = _json(data)
            except Exception:  # untrusted input: any failure means "not compared"
                side.skipped.append(f"{_rel(path, root)} (unreadable)")
                continue
            side.add(lang, os.path.basename(qualifier), _rel(res, root)).update(table)
    return side


IOS_TAG = re.compile(r"([a-z]{2,3})(?:[-_]([a-z]{4}))?(?:[-_]([a-z]{2}|[0-9]{3}))?", re.I)  # zh-hans, pt-br too
IOS_OLD = {"English": "en", "French": "fr", "German": "de", "Japanese": "ja", "Spanish": "es", "Italian": "it",
           "Dutch": "nl"}  # the .lproj names Xcode wrote before language codes
IOS_SPEC = re.compile(r"%(\d+\$)?([-#+ 0']*+)(\d+|\*)?(\.\d+)?(?:hh|h|ll|l|q|z|t|j|L)?([@dDiuUoOxXeEfFgGaAcCsSp%])")
IOS_CLASS = {"@": "s", "i": "d", "u": "d", "U": "d", "D": "d", "O": "o"}
REF = re.compile(r"%(\d+\$)?#@(\w+)@")  # a plural variable in its format, positional too ("%2$#@reports@")
# folders of other people's code: ThirdParty, "Third Party Code", 3rdParty, Vendor; not ThirdPartyLogin (the app's)
THIRD_PARTY = re.compile(r"(?:third|3rd)[ _-]?party(?:[ _-]?(?:code|libs?|libraries|sdks?|frameworks?))?|vendors?",
                         re.I)
MAX_XCSTRINGS = 32 << 20  # one catalog holds every language: Mastodon's is 7.7 MB (Android's values file cap: 5 MB)
QUANTITIES = ("zero", "one", "two", "few", "many", "other")
DEV_REGION = re.compile(rb'developmentRegion\s*=\s*"?([A-Za-z0-9_-]+)"?\s*;')
MAX_PROJECT = 32 << 20
TOKEN = re.compile(r'\s+|/\*.*?\*/|//[^\n]*|"((?:[^"\\]|\\.)*)"|([^\s"=;/]+)|(=)|(;)', re.S)
ESCAPE = re.compile(r'\\(U[0-9A-Fa-f]{4}|u[0-9A-Fa-f]{4}|[0-7]{1,3}|.)', re.S)


def ios_folder(name: str, dev: Lang) -> Lang | str:
    """<name>.lproj or a catalog's language tag -> its language (the development language and Base: BASE)."""
    if name == "Base":
        return BASE
    m = IOS_TAG.fullmatch(IOS_OLD.get(name, name))
    if not m:
        return "not a language folder"
    if "qaa" <= m[1].lower() <= "qtz":  # private use: translatewiki's qqq holds notes to translators
        return "not a language"
    code = m[1].lower()
    lang = Lang(OLD.get(code, code), (m[2] or "").title(), (m[3] or "").upper())
    return BASE if lang == dev else lang


def java_specs(text: str) -> str:
    """iOS format specifiers as HarmonyOS writes them (%@ -> %s, %ld -> %d), so placeholders() compares them."""
    return IOS_SPEC.sub(lambda m: f"%{m[1] or ''}{m[2]}{m[3] or ''}{m[4] or ''}{IOS_CLASS.get(m[5], m[5])}", text)


def _expand(fmt: str, variables: dict[str, dict[str, str]], q: str) -> str:
    """`fmt` with every plural variable it names replaced by that variable's form for quantity `q` (else its `other`),
    again inside the forms put in (a nested plural). A positional reference (%2$#@n@) is argument 2: the form's
    unnumbered specifiers (%d) are numbered so, as HarmonyOS writes them (%2$d)."""
    def put(m: re.Match[str]) -> str:
        forms = variables.get(m[2])
        if not forms:
            return m[0]
        form = forms.get(q, forms.get("other", next(iter(forms.values()))))
        return form if not m[1] else IOS_SPEC.sub(lambda x: x[0] if x[1] or x[5] == "%" else "%" + m[1] + x[0][1:], form)
    for _ in range(8):  # a form naming its own variable can't loop or grow without end
        new = REF.sub(put, fmt)
        if new == fmt or len(new) > 100_000:
            break
        fmt = new
    return fmt


def _decode(data: bytes) -> str:
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data.decode("utf-16")
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return data.decode("utf-16")  # Xcode's own .strings: UTF-16, raises if it isn't


def _unescape(text: str) -> str:
    def one(m: re.Match[str]) -> str:
        x = m[1]
        if x[0] in "Uu" and len(x) == 5:
            return chr(int(x[1:], 16))
        if x[0] in "01234567":
            return chr(int(x, 8))
        return {"n": "\n", "t": "\t", "r": "\r"}.get(x, x)
    # \UD83D\UDE00 is one emoji: join the halves; a lone half becomes U+FFFD
    return ESCAPE.sub(one, text).encode("utf-16-le", "surrogatepass").decode("utf-16-le", "replace")


def strings_file(data: bytes) -> dict[str, str]:
    """A .strings file: the old-style `"key" = "value";` list (comments allowed), or a plist; raises when malformed."""
    if data.startswith(b"bplist") or data[:64].replace(b"\0", b"").lstrip(b"\xef\xbb\xbf\xff\xfe \t\r\n").startswith(b"<?xml"):
        doc = plistlib.loads(data)
        if not isinstance(doc, dict) or not all(isinstance(v, str) for v in doc.values()):
            raise ValueError
        return {str(k): v for k, v in doc.items()}
    text, out, words, pos = _decode(data), {}, [], 0
    while pos < len(text):
        m = TOKEN.match(text, pos)
        if not m:
            raise ValueError
        pos = m.end()
        if m[1] is not None or m[2] is not None:
            words.append(_unescape(m[1]) if m[1] is not None else m[2])
        elif m[3]:
            words.append("=")
        elif m[4]:
            if len(words) == 3 and words[1] == "=":
                out[words[0]] = words[2]
            elif len(words) != 1:  # `"key";` alone: the key is its own text
                raise ValueError
            else:
                out[words[0]] = words[0]
            words = []
    if words:
        raise ValueError
    return out


def stringsdict_file(data: bytes) -> dict[str, Entry]:
    """A .stringsdict: each key's plural forms (its first plural variable's quantities), each its whole format with
    every plural variable's form in place."""
    doc, out = plistlib.loads(data), {}
    if not isinstance(doc, dict):
        raise ValueError
    for key, rule in doc.items():
        variables = {str(n): {q: x for q, x in v.items() if q in QUANTITIES and isinstance(x, str)}
                     for n, v in rule.items() if isinstance(v, dict)
                     and v.get("NSStringFormatSpecTypeKey") == "NSStringPluralRuleType"} if isinstance(rule, dict) else {}
        if variables := {n: f for n, f in variables.items() if f}:
            fmt = rule.get("NSStringLocalizedFormatKey")
            first = next((m[2] for m in REF.finditer(fmt) if m[2] in variables), None) if isinstance(fmt, str) else None
            if first is None:
                first = next(iter(variables))
                fmt = f"%#@{first}@"
            out[str(key)] = {q: java_specs(_expand(fmt, variables, q)) for q in variables[first]}
    return out


def _forms(p: object) -> dict[str, str]:
    """A catalog plural variation's forms, as written."""
    return {q: x["stringUnit"]["value"] for q, x in p.items() if q in QUANTITIES and isinstance(x, dict)
            and isinstance(x.get("stringUnit"), dict) and isinstance(x["stringUnit"].get("value"), str)
            } if isinstance(p, dict) else {}


def _unit(loc: dict) -> tuple[str, Entry] | None:
    """A catalog localization as (kind, entry): a string, a plural (its own, or a string's first plural substitution:
    Xcode's form for a plural with other arguments), or a device variation's (iPhone's, else `other`, else first)."""
    if isinstance(u := loc.get("stringUnit"), dict) and isinstance(u.get("value"), str):
        subs = loc.get("substitutions") if isinstance(loc.get("substitutions"), dict) else {}
        variables = {}  # "%1$@ has %#@arg2@": arg2's forms "%arg files", %arg its argNum 2 and "lld"
        for name, sub in subs.items():
            if isinstance(sub, dict) and isinstance(sub.get("variations"), dict) and (
                    forms := _forms(sub["variations"].get("plural"))):
                spec = sub.get("formatSpecifier") if isinstance(sub.get("formatSpecifier"), str) else "lld"
                arg = f"%{sub['argNum']}${spec}" if isinstance(sub.get("argNum"), int) else f"%{spec}"
                variables[str(name)] = {q: f.replace("%arg", arg) for q, f in forms.items()}
        if first := next((m[2] for m in REF.finditer(u["value"]) if m[2] in variables), None):
            return "plural", {q: java_specs(_expand(u["value"], variables, q)) for q in variables[first]}
        return "string", {"": java_specs(u["value"])}
    v = loc.get("variations")
    if not isinstance(v, dict):
        return None
    if forms := _forms(v.get("plural")):
        return "plural", {q: java_specs(f) for q, f in forms.items()}
    if isinstance(d := v.get("device"), dict) and d:
        pick = d.get("iphone", d.get("other", next(iter(d.values()))))  # the Simulator is an iPhone
        return _unit(pick) if isinstance(pick, dict) else None
    return None


def xcstrings_file(data: bytes) -> tuple[str, dict[str, Table]]:
    """A String Catalog: its source language and, per language tag, its table. A key with no source-language text is
    its own text (as Xcode does); `shouldTranslate: false` keys and stale ones (the code no longer uses them) aren't
    compared."""
    doc = json.loads(data)
    source, out = doc.get("sourceLanguage"), {}
    if not isinstance(source, str) or not isinstance(doc.get("strings"), dict):
        raise ValueError
    for key, item in doc["strings"].items():
        if not isinstance(item, dict) or item.get("shouldTranslate") is False or item.get("extractionState") == "stale":
            continue
        locs = item.get("localizations") if isinstance(item.get("localizations"), dict) else {}
        for tag_, loc in locs.items():
            if isinstance(loc, dict) and (got := _unit(loc)):
                out.setdefault(tag_, {})[got[0], key] = got[1]
        if ("string", key) not in out.get(source, {}) and ("plural", key) not in out.get(source, {}):
            out.setdefault(source, {})["string", key] = {"": java_specs(key)}
    return source, out


def dev_region(root: str, prune: set[str]) -> Lang:
    """The project's development language (project.pbxproj's developmentRegion), else English."""
    from harmonify.system.files import is_link, read_beneath

    source = Path(root)
    for top, dirs, files in os.walk(root):
        dirs[:] = sorted(d for d in dirs if d not in prune and not d.startswith(".")
                         and not is_link(os.path.join(top, d)))
        if top.endswith(".xcodeproj") and "project.pbxproj" in files:
            path = (Path(top) / "project.pbxproj").relative_to(source)
            try:
                data = read_beneath(source, path, MAX_PROJECT)
            except OSError:
                continue
            if data and (m := DEV_REGION.search(data)):
                got = ios_folder(m[1].decode(), Lang(""))
                if isinstance(got, Lang) and got != BASE:
                    return got
    return Lang("en")


def read_ios(source: Path) -> Side:
    """Every <language>.lproj's .strings and .stringsdict, and every .xcstrings, under ./source, outside _library,
    Pods, build, test and Settings.bundle folders (the iOS Settings app's) and a third party's (a prebuilt
    framework's, or under ThirdParty/Vendor): per language, unioned.

    A table read from two places (an app's and its widget's Localizable) is compared from the one holding more
    development-language keys; texts the other gives differently are counted under "not compared". A `.strings` key
    with no development-language text is still a base key: iOS shows the key itself, or the code's `value:` default
    (Firefox, Brave), which isn't read here, so the key stands for that text: only its presence is compared."""
    from harmonify.report.source_size import MAX_VALUES_XML, SKIP_DIRS, TEST_DIRS, _read
    from harmonify.system.files import is_link

    side, root = Side(), os.fspath(source)
    prune = SKIP_DIRS | TEST_DIRS | {"DerivedData", "_library"}
    dev = dev_region(root, prune)
    others: dict[str, tuple[int, str]] = {}
    found: list[tuple[Lang, str, str, str, Table]] = []  # (language, folder label, root, table name, table)
    keyed: dict[tuple[str, str], dict[Lang, set[str]]] = {}  # (table, root): a .strings key set per language
    for top, dirs, files in os.walk(root):
        if top == root and "_library" in dirs:
            side.skipped.append("source/_library")
        skipped = [d for d in dirs if d == "Settings.bundle"]  # the iOS Settings app's; other bundles are the app's
        side.skipped += [f"{_rel(os.path.join(top, d), root)} (the iOS Settings app's)" for d in skipped]
        theirs = [d for d in dirs if d.endswith((".framework", ".xcframework")) or THIRD_PARTY.fullmatch(d)]
        skipped += theirs  # a third party's texts aren't the app's to migrate
        side.skipped += [f"{_rel(os.path.join(top, d), root)} (a third party's)" for d in theirs
                         if not is_link(os.path.join(top, d)) and _has_strings(os.path.join(top, d))]
        dirs[:] = sorted(d for d in dirs if d not in prune and not d.startswith(".") and d not in skipped
                         and not d.endswith(("Tests", ".xcloc")) and not is_link(os.path.join(top, d)))  # xcloc: an export
        name = os.path.basename(top)
        lproj = name.endswith(".lproj") and top != root
        for file in sorted(f for f in files if f.endswith((".xcstrings", ".strings", ".stringsdict"))):
            path = os.path.join(top, file)
            if not _regular(path) or (not lproj and not file.endswith(".xcstrings")):
                continue
            stem = file.rsplit(".", 1)[0]
            base_dir = os.path.join(os.path.dirname(top) if lproj else top, "Base.lproj")
            if file in ("InfoPlist.strings", "InfoPlist.xcstrings"):  # Apple's keys (CFBundleDisplayName, NS*UsageDescription)
                side.skipped.append(f"{_rel(path, root)} (the app name and permission texts: compare them by hand)")
                continue
            if file.endswith((".strings", ".xcstrings")) and any(  # a storyboard's texts (Xcode 15: mul.lproj/<it>.xcstrings): object IDs
                    os.path.exists(os.path.join(base_dir, stem + x)) for x in (".storyboard", ".xib")):
                side.skipped.append(f"{_rel(path, root)} (storyboard texts)")
                continue
            data = _read(path, True)
            cap = MAX_XCSTRINGS if file.endswith(".xcstrings") else MAX_VALUES_XML
            if data is not None and len(data) > cap:
                side.skipped.append(f"{_rel(path, root)} (over {cap >> 20} MB, not read)")
                continue
            try:
                if data is None:
                    raise ValueError
                if file.endswith(".xcstrings"):
                    src_tag, tables = xcstrings_file(data)
                    own = ios_folder(src_tag, Lang(""))  # the catalog's own source language is its base
                    langs = [(ios_folder(t, own if isinstance(own, Lang) and own != BASE else dev), t, tb)
                             for t, tb in tables.items()]
                elif file.endswith(".stringsdict"):
                    langs = [(ios_folder(name[:-6], dev), name,
                              {("plural", k): v for k, v in stringsdict_file(data).items()})]
                else:
                    langs = [(ios_folder(name[:-6], dev), name,
                              {("string", k): {"": java_specs(v)} for k, v in strings_file(data).items()})]
                    if isinstance(langs[0][0], Lang):
                        keyed.setdefault((stem, _rel(os.path.dirname(top), root)), {}).setdefault(
                            langs[0][0], set()).update(k for _, k in langs[0][2])
            except Exception:  # untrusted input: any failure means "not compared"
                side.skipped.append(f"{_rel(path, root)} (unreadable)")
                continue
            for lang, folder, table in langs:
                if not table:  # an empty or comments-only file (Element's bs.lproj): no language to compare
                    continue
                if not isinstance(lang, Lang):
                    others[folder] = (others.get(folder, (0, ""))[0] + len(table), lang)
                    continue
                found.append((lang, folder if lproj else f"{file}[{folder}]",
                              _rel(os.path.dirname(top) if lproj else path, root), stem, table))
    owner: dict[str, str] = {}  # a key's table: the first by name holding it in any language; another's is <table>.<key>
    for *_, stem, table in found:
        for _, key in table:
            owner[key] = min(owner.get(key, stem), stem)
    rank = _places(found)
    english = {(stem, key) for lang, _, _, stem, table in found if lang == BASE for _, key in table}
    for (stem, at), langs in keyed.items():  # iOS shows a key with no development-language text anywhere as itself
        if own := {k for lang, ks in langs.items() if lang != BASE for k in ks if (stem, k) not in english}:
            found.append((BASE, "(keys)", at, stem, {("string", k): {"": java_specs(k)} for k in sorted(own)}))
    placed: dict[tuple[Lang, tuple[str, str]], tuple[str, Entry]] = {}  # (language, key): (root, entry)
    differ: dict[tuple[str, str, str], set[tuple[str, str]]] = {}  # (table, root, compared root): keys
    for lang, label, at, stem, table in sorted(found, key=lambda f: rank.get((f[3], f[2]), 0)):  # best place first
        into = side.add(lang, label, at)
        for (kind, key), entry in table.items():
            name = (kind, key if owner[key] == stem else f"{stem}.{key}")
            if (was := placed.get((lang, name))) is None or was[0] == at:  # one folder: the later file, as iOS
                into[name], placed[lang, name] = entry, (at, entry)
                if label == "(keys)":
                    side.unknown.add(name)
            elif was[0] != at and was[1] != entry:
                differ.setdefault((stem, at, was[0]), set()).add(name)
    side.skipped += [f"{at}'s {stem}: {_count(len(keys), 'key')} with other texts than {chosen}'s, which are compared"
                     for (stem, at, chosen), keys in sorted(differ.items())]
    side.skipped[:0] = [f"{n} ({c} strings, {why})" for n, (c, why) in sorted(others.items())]
    plurals = {k for t in side.tables.values() for kind, k in t if kind == "plural"}
    for lang, table in side.tables.items():
        for key in [k for k in table if k[0] == "string" and k[1] in plurals]:
            entry = table.pop(key)  # beside its .stringsdict plural: iOS uses the plural; else a language without
            if ("plural", key[1]) not in table:  # plural forms (Korean): a HarmonyOS resource has one type everywhere
                table["plural", key[1]] = {"other": entry[""]}
                if lang == BASE and key in side.unknown:
                    side.unknown.add(("plural", key[1]))
    return side


def _has_strings(folder: str) -> bool:
    """`folder` holds a language table somewhere below it (it would have been read)."""
    for _, _, files in os.walk(folder):
        if any(f.endswith((".strings", ".stringsdict", ".xcstrings")) for f in files):
            return True
    return False


def _places(found: list[tuple[Lang, str, str, str, Table]]) -> dict[tuple[str, str], int]:
    """Each place's rank among those holding the same table: 0 for the one holding the most development-language
    keys (then the most keys, then the first by path), 1 for the next, ..."""
    size: dict[tuple[str, str], tuple[int, int]] = {}
    for lang, _, at, stem, table in found:
        b, n = size.get((stem, at), (0, 0))
        size[stem, at] = (b + len(table) * (lang == BASE), n + len(table))
    rank: dict[tuple[str, str], int] = {}
    for stem in {s for s, _ in size}:
        ats = sorted((a for s, a in size if s == stem), key=lambda a: (-size[stem, a][0], -size[stem, a][1], a))
        rank.update({(stem, a): i for i, a in enumerate(ats)})
    return rank


def ios_names(src: Side, mig: Side) -> None:
    """An iOS key as the migrated app names it: its name (signs such as dots as _) when ./migrated's base has it,
    else the one unclaimed base entry of the same kind and text (SwiftUI keys a text by its English words), else its
    name. Each migrated name stands for one source key, so a missing text is never hidden behind another key's."""
    have = mig.tables.get(BASE, {})
    by_text: dict[tuple[str, str], list[str]] = {}
    for (kind, name), entry in have.items():
        if (text := entry.get("" if kind == "string" else "other")) is not None:
            by_text.setdefault((kind, text.strip()), []).append(name)
    base = src.tables.get(BASE, {})
    keys = sorted({k for t in src.tables.values() for k in t})
    own = {k: (k[0], re.sub(r"\W", "_", k[1], flags=re.A)[:60]) for k in keys}
    names: dict[tuple[str, str], tuple[str, str]] = {}
    taken: dict[tuple[str, str], tuple[str, str]] = {}  # a migrated name: the source key it stands for

    def same(a: tuple[str, str], b: tuple[str, str]) -> bool:
        """Two source keys with the same texts in every language: one migrated key serves both."""
        return all(t.get(a) == t.get(b) for t in src.tables.values())
    # first: every key the migrated app names as it is, one key a name (a key written so before one made so)
    for k, n in sorted(own.items(), key=lambda kv: kv[0][1] != kv[1][1]):
        if n in have and n not in taken:
            names[k] = n
            taken[n] = k
    for kind, key in keys:
        if (kind, key) in names:
            continue
        text = base.get((kind, key), {}).get("" if kind == "string" else "other")
        found = by_text.get((kind, text.strip()), []) if text is not None else []
        if len(found) == 1 and ((kind, found[0]) not in taken or same(taken[kind, found[0]], (kind, key))):
            names[kind, key] = (kind, found[0])
            taken.setdefault((kind, found[0]), (kind, key))
            continue
        name, n = own[kind, key][1], 1
        while (kind, name if n == 1 else f"{name}_{n}") in taken:
            n += 1
        names[kind, key] = got = (kind, name if n == 1 else f"{name}_{n}")
        taken[got] = (kind, key)
    for lang, table in src.tables.items():
        src.tables[lang] = {names[k]: v for k, v in table.items()}
    src.unknown = {names[k] for k in src.unknown if k in names}


class Findings(NamedTuple):
    missing: list[tuple[str, str]]  # (name, source text)
    placeholders: list[tuple[str, str, str]]  # (name, source text, migrated text)
    forms: list[tuple[str, dict[str, str]]]  # (name, {quantity the migrated lacks: source text})
    extra: int
    same: list[tuple[str, str, str]]  # (name, source text, migrated text): the migrated kept the base text
    syntax: list[tuple[str, str, str]]  # (name, source text, migrated text): an escape, quotes or a line break the source shows none of
    markup: list[tuple[str, str]]  # (name, migrated text): a tag the source text shows none of (Android applies it)


def _same(key: tuple[str, str], *tables: Table) -> list[str] | None:
    """The text of `key` in each table (a plural's `other`), stripped; None when a table lacks it or it has none."""
    q = {"string": "", "plural": "other"}.get(key[0])
    texts = [t.get(key, {}).get(q) if q is not None else None for t in tables]
    return None if None in texts else [x.strip() for x in texts if x is not None]


def _quoted(text: str) -> bool:
    return len(text) > 1 and text[0] == text[-1] == '"'


def compare(want: Table, have: Table, src_base: Table, mig_base: Table, unknown: Set[tuple[str, str]] = frozenset(),
            android: bool = False) -> Findings:
    """`unknown`: the keys of `want` whose text isn't known, only their presence is compared. `android`: the source
    texts are Android's, as aapt2 builds them, so Android's syntax left in a migrated text is a finding."""
    out = Findings([], [], [], len(have.keys() - want.keys()), [], [], [])
    for key, entry in want.items():
        if (t := _same(key, want, src_base, have, mig_base)) and (n := [numbered(x) for x in t])[0] != n[1] \
                and n[2] == n[3]:
            out.same.append((key[1], t[0], t[2]))
        name, got = key[1], have.get(key)
        if got is None:
            out.missing.append((name, " | ".join(map(_json_text, entry.values()))))
            continue
        if key in unknown:
            continue
        for q in entry.keys() & got.keys():
            label = f"{name}[{q}]" if q else name
            a, b = entry[q], got[q]
            if REFERENCE.fullmatch(a):
                continue
            if not b.startswith("$") and placeholders(a) != placeholders(b):
                out.placeholders.append((label, a, b))
            if android and (any(x not in a for x in LEFT.findall(b)) or _quoted(b) and not _quoted(a)
                            or b.count("\n") > a.count("\n") + sum(m[0] == "%n" for m in PLACEHOLDER.finditer(a))
                            and not TAG.search(a)):  # the XML's own wrapping, which aapt2 collapses; %n is Java's break
                out.syntax.append((label, a, b))
            if android and TAG.search(b) and not TAG.search(a):
                out.markup.append((label, b))
        if lacks := {q: t for q, t in entry.items() if q not in got}:
            out.forms.append((name, lacks))
    return out


def _written(text: str) -> str:
    return " ".join(m[0] for m in PLACEHOLDER.finditer(text) if m[5] not in ("%", "n")) or "none"


def _first(items: list[str], n: int = 5) -> str:
    return ", ".join(items[:n]) + (", ..." if len(items) > n else "")


def _count(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


def _numbered(entry: Entry) -> Entry:
    return {q: numbered(x) for q, x in entry.items()}


def _behind(m: Lang, lang: Lang, src: Side, mig: Side) -> list[Table]:
    """The source tables, besides `lang`'s, whose texts the migrated folder `m` holds: the languages it serves, else
    those falling back to it, with or without their own folder (Firefox's pt-PT and pt-BR, and no plain pt)."""
    others = [x for x in src.tables if x != lang]
    own = [x for x in others if match(x, mig.tables)[0] == m]
    return [src.tables[x] for x in own or [x for x in others if m in fallbacks(match(x, mig.tables)[0] or x, mig.tables)]]


def _language(lang: Lang, src: Side, mig: Side) -> tuple[str, Lang | None, str, Findings]:
    """The line head, the migrated folder serving `lang`, its note or missing-folder part, and the findings."""
    head = f"{tag(lang)} ({', '.join(src.folders[lang])} -> {harmony_name(lang)})"
    found, note = match(lang, mig.tables)
    if found is None:
        note = f"no {harmony_name(lang)} folder in ./migrated"
        if near := sorted(mig.folders[m][0] for m in mig.tables
                          if m.language == lang.language and not m.region and _script(m) == _script(lang)):
            note += f" ({near[0]} has no region)"
    want, have, lost = src.tables[lang], Table(), set()
    for m in [found, *fallbacks(found, mig.tables)] if found else []:  # the first folder holding a key supplies it
        theirs = _behind(m, lang, src, mig) if m != found else []
        for k, v in mig.tables.get(m, {}).items():
            if k in have or k in lost:
                continue
            # a fallback's text never serves a key the source translates otherwise for `lang`: that text is lost
            if k in want and _numbered(v) != _numbered(want[k]) and any(
                    k in t and _numbered(t[k]) != _numbered(want[k]) for t in theirs):
                lost.add(k)
            else:
                have[k] = v
    base = {k: v for k, v in src.tables.get(BASE, {}).items() if k not in src.unknown}
    return head, found, note, compare(want, have, base, mig.tables.get(BASE, {}),
                                      src.unknown if lang == BASE else frozenset(), src.android)


def _summary(lang: Lang, src: Side, mig: Side) -> str:
    head, found, note, f = _language(lang, src, mig)
    parts = [note] if note else []
    if found is not None:
        if f.missing:
            parts.append(f"{len(f.missing)} missing: {_first([n for n, _ in f.missing])}")
        if f.placeholders:
            parts.append(f"placeholder differs {len(f.placeholders)}: "
                         + _first([f"{n} (source {_written(a)}, migrated {_written(b)})" for n, a, b in f.placeholders]))
        if f.forms:
            parts.append(f"plural forms missing {len(f.forms)}: "
                         + _first([f"{n} (migrated lacks {' '.join(q)})" for n, q in f.forms]))
        if f.same:
            parts.append(f"{len(f.same)} same as base: {_first([n for n, _, _ in f.same])}")
        if f.syntax:
            parts.append(f"source syntax left {len(f.syntax)}: {_first([n for n, _, _ in f.syntax])}")
        if f.markup:
            parts.append(f"markup left {len(f.markup)}: {_first([n for n, _ in f.markup])}")
    if lang == BASE:
        t = src.tables[BASE]
        kinds = [sum(k == kind for k, _ in t) for kind in ("string", "plural", "strarray")]
        head = f"base: {kinds[0]} strings, {kinds[1]} plurals, {kinds[2]} arrays"
        return f"{head}; {'; '.join(parts) or 'all present'}"
    return f"{head}: {'; '.join(parts)}" if parts else ""


def _json_text(text: str) -> str:
    """`text` as a JSON string, a no-break or other special space written as \\uXXXX so it isn't typed as a plain one."""
    return INVISIBLE.sub(lambda m: f"\\u{ord(m[0]):04x}", json.dumps(text, ensure_ascii=False))


def _detail(lang: Lang, src: Side, mig: Side) -> str:
    head, found, note, f = _language(lang, src, mig)
    lines = [note] if note else []
    if found is None:  # every key is missing: the count, not hundreds of lines
        lines.append(f"{len(f.missing)} keys to add, from {', '.join(src.folders[lang])}")
    else:
        lines += [f"missing: {n}: {a}" for n, a in f.missing]
    j = _json_text
    lines += [f"placeholder differs: {n}: source {j(a)}, migrated {j(b)}" for n, a, b in f.placeholders]
    lines += [f"plural forms missing: {n}: {q} (source {j(t)})" for n, qs in f.forms for q, t in qs.items()]
    lines += [f"same as base: {n}: migrated {j(b)} (source {j(a)})" for n, a, b in f.same]
    lines += [f"source syntax left: {n}: migrated {j(b)}, as Android shows it {j(a)}" for n, a, b in f.syntax]
    lines += [f"markup left: {n}: HarmonyOS shows the tag as written, Android drops the tag or applies it as a style "
              f"or link: keep the words in the text, apply any style or link in code; migrated {j(t)}"
              for n, t in f.markup]
    if len(lines) > 400:
        lines[400:] = [f"... {len(lines) - 400} more"]
    if f.extra:
        lines.append(f"{f.extra} extra keys in ./migrated (not findings)")
    return "\n".join(x[:300] for x in [head, *lines])  # as hmfy grep: a long text can't flood the output


def render(src: Side, mig: Side, language: str | None) -> str:
    """The summary (language None), or every finding of one language."""
    langs = sorted((x for x in src.tables if x != BASE), key=tag)
    if language is not None:
        chosen = next((x for x in src.tables if tag(x) == language), None)
        if chosen is None:
            names = ["base"] * (BASE in src.tables) + [tag(x) for x in langs]
            raise SystemExit(f"hmfy strings: no language {language} in ./source; the languages: {', '.join(names)}")
        return _detail(chosen, src, mig)
    skipped = src.skipped + mig.skipped + [f"{src.system_refs} @android:string references"] * bool(src.system_refs)
    rest = [f"not compared: {'; '.join(skipped)}"] if skipped else []
    if not src.tables:
        return "\n".join(["no strings found under ./source: nothing compared", *rest])
    folders = len({x for x in mig.tables if x != BASE})
    migrated = f"{_first(mig.roots, 3)}, {_count(folders, 'folder')}" if mig.tables else "no resources found"
    lines = [f"compared: {_count(len(src.roots), 'source res folder')} ({_first(src.roots, 3)}), "
             f"{_count(len(langs), 'language')}; migrated: {migrated}"]
    complete = []
    for lang in [BASE] * (BASE in src.tables) + langs:
        line = _summary(lang, src, mig)
        lines.append(line) if line else complete.append(tag(lang))
    if complete:
        lines.append(f"complete ({len(complete)}): {', '.join(complete)}")
    return "\n".join(lines + rest)


def run(source: Path, migrated: Path, a: list[str], ios: bool = False) -> str:
    from harmonify.system.files import is_link

    if len(a) > 1:
        raise SystemExit("usage: hmfy strings [<language>]")
    for path, label in ((source, "./source"), (migrated, "./migrated")):
        if is_link(path) or not path.is_dir():
            raise SystemExit(f"hmfy strings: can't read {label}")
    mig = read_harmony(migrated)
    if not ios:
        return render(read_android(source), mig, a[0] if a else None)
    src = read_ios(source)
    ios_names(src, mig)
    return render(src, mig, a[0] if a else None)


def strings_cmd(a: list[str]) -> None:
    from .settings import APP, IOS

    print(run(APP.parent / "source", APP, a, IOS))
