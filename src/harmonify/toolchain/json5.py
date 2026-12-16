"""The JSON5 reads and edits harmonify makes in a project's files, mostly build-profile.json5's signing settings. A
small reader of JSON5's shape (strings in ' and ", their escapes, // and /* */ comments, nesting) that keeps every byte
it doesn't change: CRLF line ends, a leading BOM, comments and spacing stay as they are."""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field

SPACE = " \t\r\n﻿   "
STOP = SPACE + ",:[]{}\"'/"  # the end of a bare word (a key, a number, true, null…)
ESCAPES = {"b": "\b", "f": "\f", "n": "\n", "r": "\r", "t": "\t", "v": "\v", "0": "\0"}
HEX = re.compile(r"[0-9a-fA-F]+")


class _Bad(Exception):
    """Not readable as JSON5."""


@dataclass
class _Node:
    start: int
    end: int
    members: list[tuple[str, int, _Node]] = field(default_factory=list)  # an object's (key, key's start, value)
    items: list[_Node] = field(default_factory=list)  # an array's
    kind: str = "scalar"  # object, array, string, scalar


class _Reader:
    def __init__(self, text: str):
        self.s, self.i = text, 0

    def gap(self) -> None:
        """Skips spaces and comments."""
        s = self.s
        while self.i < len(s):
            if s[self.i] in SPACE:
                self.i += 1
            elif s.startswith("//", self.i):
                nl = re.compile(r"[\n\r  ]").search(s, self.i)
                self.i = nl.start() if nl else len(s)
            elif s.startswith("/*", self.i):
                end = s.find("*/", self.i + 2)
                if end < 0:
                    raise _Bad
                self.i = end + 2
            else:
                return

    def string(self) -> str:
        """A quoted string's value, its escapes decoded as JSON5 does (\\u and \\x, a line continuation, \\n…)."""
        s, quote = self.s, self.s[self.i]
        i, out = self.i + 1, []
        while i < len(s) and s[i] != quote:
            if s[i] == "\\":
                c = s[i + 1:i + 2]
                if c in ("\n", "\u2028", "\u2029") or c == "\r":  # a line continuation: nothing
                    i += 3 if s.startswith("\r\n", i + 1) else 2
                elif c in ("u", "x"):
                    digits = s[i + 2:i + (6 if c == "u" else 4)]
                    if len(digits) != (4 if c == "u" else 2) or not HEX.fullmatch(digits):
                        raise _Bad
                    out.append(chr(int(digits, 16)))
                    i += 2 + len(digits)
                elif not c:
                    raise _Bad
                else:
                    out.append(ESCAPES.get(c, c))
                    i += 2
            elif s[i] in "\r\n":  # a line end inside a string needs a backslash in JSON5
                raise _Bad
            else:
                out.append(s[i])
                i += 1
        if i >= len(s):
            raise _Bad
        self.i = i + 1
        return "".join(out)

    def word(self) -> str:
        """A bare word (a key, a number, true, null…), a key's \\u escapes decoded as JSON5 does."""
        start = self.i
        while self.i < len(self.s) and self.s[self.i] not in STOP:
            self.i += 1
        if self.i == start:
            raise _Bad
        return re.sub(r"\\u([0-9a-fA-F]{4})", lambda m: chr(int(m[1], 16)), self.s[start:self.i])

    def value(self) -> _Node:
        self.gap()
        if self.i >= len(self.s):
            raise _Bad
        start, c = self.i, self.s[self.i]
        if c == "{":
            node = _Node(start, 0, kind="object")
            self.i += 1
            while True:
                self.gap()
                if self.s.startswith("}", self.i):
                    break
                key_at = self.i
                key = self.string() if self.s[self.i] in "\"'" else self.word()
                self.gap()
                if not self.s.startswith(":", self.i):
                    raise _Bad
                self.i += 1
                node.members.append((key, key_at, self.value()))
                if not self._comma("}"):
                    break
            self.i += 1
        elif c == "[":
            node = _Node(start, 0, kind="array")
            self.i += 1
            while True:
                self.gap()
                if self.s.startswith("]", self.i):
                    break
                node.items.append(self.value())
                if not self._comma("]"):
                    break
            self.i += 1
        elif c in "\"'":
            self.string()
            node = _Node(start, 0, kind="string")
        else:
            self.word()
            node = _Node(start, 0)
        node.end = self.i
        return node

    def _comma(self, close: str) -> bool:
        """After a member or item: True after a comma, False before the closing bracket; anything else is broken."""
        self.gap()
        if self.s.startswith(",", self.i):
            self.i += 1
            return True
        if self.s.startswith(close, self.i):
            return False
        raise _Bad


def _member(node: _Node, key: str) -> _Node | None:
    return next((v for k, _, v in node.members if k == key), None)


def _cut_member(text: str, node: _Node, index: int) -> tuple[int, int]:
    """The span that removes `node`'s member `index` with one comma: through its comma and the spaces up to the next
    member; for the last member, from the comma before it (the closing bracket keeps its own line)."""
    _, key_at, value = node.members[index]
    after = _comma(text, value.end)
    before = _comma(text, node.members[index - 1][2].end) if index else None
    if after is not None and index + 1 < len(node.members):
        end = after + 1
        while end < len(text) and text[end] in SPACE:
            end += 1
        return key_at, end
    if before is not None:  # the last member (a trailing comma after it goes too)
        return before + (1 if after is not None else 0), after + 1 if after is not None else value.end
    return key_at, after + 1 if after is not None else value.end


def _root(text: str) -> _Node | None:
    """`text`'s top-level object, or None when `text` isn't one readable as JSON5."""
    r = _Reader(text)
    try:
        root = r.value()
        r.gap()
        if r.i != len(text) or root.kind != "object":
            raise _Bad
    except (_Bad, IndexError, RecursionError):  # RecursionError: nested past the reader's limit
        return None
    return root


def strings(text: str) -> list[str] | None:
    """Every string value in `text`, at any depth, never a key; None when it isn't readable as JSON5."""
    if (root := _root(text)) is None:
        return None
    out, todo = [], [root]
    while todo:
        node = todo.pop()
        todo += [value for _, _, value in node.members] + node.items
        if (value := _string(text, node)) is not None:
            out.append(value)
    return out


def holds(text: str, key: str) -> bool | None:
    """Whether `text`'s top-level object has a member `key` holding anything: an object or array with an entry, or any
    value but null (a key written twice: either). None when `text` isn't an object readable as JSON5."""
    root = _root(text)
    if root is None:
        return None
    return any(v.members or v.items if v.kind in ("object", "array") else text[v.start:v.end] != "null"
               for k, _, v in root.members if k == key)


def _at(text: str, keys: tuple[str, ...]) -> _Node | None:
    node = _root(text)
    for key in keys:
        node = _member(node, key) if node is not None and node.kind == "object" else None
    return node


def string_at(text: str, *keys: str) -> str | None:
    """The string at `keys` from the top-level object (`"app", "bundleName"`); None when there is none there."""
    return _string(text, _at(text, keys))


def set_string(text: str, value: str, *keys: str) -> str | None:
    """`text` with the string at `keys` replaced by `value`, every other byte as it was; None when none is there."""
    node = _at(text, keys)
    if node is None or node.kind != "string":
        return None
    return text[:node.start] + json.dumps(value, ensure_ascii=False) + text[node.end:]


def strings_at(text: str, *keys: str) -> list[str] | None:
    """The names of the object at `keys` (`"dependencies"`); [] without one, None when `text` isn't JSON5."""
    if _root(text) is None:
        return None
    node = _at(text, keys)
    return [k for k, _, _ in node.members] if node is not None and node.kind == "object" else []


def ambiguous(text: str) -> bool | None:
    """Whether an object in `text` names a member twice: this reader takes the first, DevEco Studio's the last, so an
    edit here could miss the one in force. None when `text` isn't readable as JSON5."""
    def twice(node: _Node) -> bool:
        keys = [k for k, _, _ in node.members]
        return len(keys) != len(set(keys)) or any(twice(v) for _, _, v in node.members) or any(map(twice, node.items))

    root = _root(text)
    return None if root is None else twice(root)


def signing_ambiguous(text: str) -> bool | None:
    """Whether `text` (build-profile.json5) names twice a member drop_signing edits or has_signing reads: `app`,
    `app.signingConfigs`, `app.products`, a product's `signingConfig`. Those are read here as the first and by DevEco
    Studio as the last, so settings in force could stay. Any other member named twice is DevEco Studio's to read.
    None when `text` isn't readable as JSON5."""
    def twice(node: _Node | None, key: str) -> bool:
        return node is not None and node.kind == "object" and sum(k == key for k, _, _ in node.members) > 1

    root = _root(text)
    if root is None:
        return None
    app = _member(root, "app")
    return twice(root, "app") or app is not None and app.kind == "object" and (
        twice(app, "signingConfigs") or twice(app, "products") or any(twice(p, "signingConfig") for p in _products(app)))


def product_signing(text: str, product: str = "default") -> str | None:
    """The signing config `product` chooses in `text` (build-profile.json5), None when it chooses none."""
    app = _at(text, ("app",))
    for p in _products(app) if app is not None and app.kind == "object" else []:
        if p.kind == "object" and _string(text, _member(p, "name")) == product:
            return _string(text, _member(p, "signingConfig"))
    return None


def signing_paths(text: str) -> list[tuple[str, str]]:
    """(member, path) of every file the signing configs in `text` (build-profile.json5) name."""
    app = _at(text, ("app",))
    out = []
    for config in (_configs(app) or []) if app is not None and app.kind == "object" else []:
        material = _member(config, "material") if config.kind == "object" else None
        for k, _, node in material.members if material is not None and material.kind == "object" else []:
            if k in ("storeFile", "certpath", "profile") and (v := _string(text, node)):
                out.append((k, v))
    return out


def drop_signing(text: str) -> str | None:
    """`text` (build-profile.json5) with `app.signingConfigs` emptied and every `app.products[].signingConfig`
    removed; every other byte as it was. Unchanged when there is nothing to drop. None: not readable as JSON5 (then
    harmonify refuses to build rather than sign with the user's settings)."""
    root = _root(text)
    if root is None:
        return None
    app = _member(root, "app")
    if app is None or app.kind != "object":
        return text
    edits: list[tuple[int, int, str]] = []
    configs = _member(app, "signingConfigs")
    if configs is not None and not (configs.kind == "array" and not configs.items):
        edits.append((configs.start, configs.end, "[]"))
    products = _member(app, "products")
    for product in products.items if products is not None and products.kind == "array" else []:
        if product.kind != "object":
            continue
        for i in reversed(range(len(product.members))):
            if product.members[i][0] == "signingConfig":
                start, end = _cut_member(text, product, i)
                edits.append((start, end, ""))
    for start, end, new in sorted(edits, reverse=True):  # from the end: earlier spans keep their places
        text = text[:start] + new + text[end:]
    return text


def restore_signing(text: str, given: str) -> str | None:
    """`text` (a build-profile.json5 whose signing settings drop_signing took out) with `given`'s back: its
    `app.signingConfigs` as written there, and each product's `signingConfig` by the product's name, after the
    member it followed there; every other byte as it was. None, and nothing to write: one of them isn't readable
    as JSON5, `given` has none, or `text` has signing settings again (someone else's)."""
    root, old = _root(text), _root(given)
    if root is None or old is None or has_signing(text) or not has_signing(given):
        return None
    app, old_app = _member(root, "app"), _member(old, "app")
    if app is None or old_app is None or not app.members:
        return None
    nl = "\r\n" if "\r\n" in text else "\n"
    edits = []
    if (configs := _member(old_app, "signingConfigs")) is not None:
        raw = given[configs.start:configs.end]
        node = _member(app, "signingConfigs")
        edits.append(_first(text, app.members[0][1], '"signingConfigs": ' + raw, nl) if node is None
                     else (node.start, node.end, raw))
    chosen: dict[str | None, tuple[str, str | None]] = {}  # by product: the member as written, the key before it
    for p in _products(old_app):
        at = next((i for i, m in enumerate(p.members) if m[0] == "signingConfig"), None) if p.kind == "object" else None
        if at is not None:
            chosen[_string(given, _member(p, "name"))] = (given[p.members[at][1]:p.members[at][2].end],
                                                           p.members[at - 1][0] if at else None)
    for product in _products(app):
        if product.kind != "object" or not product.members or (
                found := chosen.get(_string(text, _member(product, "name")))) is None:
            continue
        raw, before = found
        after = next(((key_at, v) for k, key_at, v in product.members if k == before), None)
        if after is None:
            edits.append(_first(text, product.members[0][1], raw, nl))
        else:  # right after that member's value: its own comma, if any, then follows the one put back
            indent = _indent(text, after[0])
            edits.append((after[1].end, after[1].end, ("," + nl + indent if indent is not None else ", ") + raw))
    for start, end, new in sorted(edits, reverse=True):
        text = text[:start] + new + text[end:]
    return text


def module_folders(text: str) -> tuple[list[str], list[str]]:
    """(the module folders `text`, a build-profile.json5, names by `srcPath`, relative to its project; those that leave
    the project: an absolute path or `..`). Both the finish's clean and the agent's tools read only the first."""
    kept, left = [], []
    for _, src in re.findall(r"""["']?srcPath["']?\s*:\s*(["'])(.*?)\1""", text):
        rel = os.path.normpath(src.replace("\\", "/"))
        outside = os.path.isabs(rel) or re.match(r"[A-Za-z]:", rel) or ".." in rel.split(os.sep)
        (left if outside else kept).append(src if outside else rel)
    return kept, left


def extension_names(text: str, kind: str) -> list[str]:
    """The names of `text`'s (a module.json5) extension abilities of type `kind` ("workScheduler"), in its order; []
    when it has none or isn't readable as JSON5."""
    found = _at(text, ("module", "extensionAbilities"))
    return [name for e in (found.items if found is not None and found.kind == "array" else [])
            if e.kind == "object" and _string(text, _member(e, "type")) == kind
            and (name := _string(text, _member(e, "name")))]


def _products(app: _Node) -> list[_Node]:
    products = _member(app, "products")
    return products.items if products is not None and products.kind == "array" else []


def has_signing(text: str) -> bool | None:
    """Whether `text` (build-profile.json5) has signing settings: anything but an empty list in `app.signingConfigs`,
    or a product with a `signingConfig`. None when `text` isn't readable as JSON5."""
    root = _root(text)
    if root is None:
        return None
    app = _member(root, "app")
    if app is None or app.kind != "object":
        return False
    configs = _member(app, "signingConfigs")
    return (configs is not None and not (configs.kind == "array" and not configs.items)) or any(
        p.kind == "object" and _member(p, "signingConfig") is not None for p in _products(app))


def _indent(text: str, pos: int) -> str | None:
    """The spaces before `pos` on its line, or None when something else is there."""
    start = max(text.rfind("\n", 0, pos), text.rfind("\r", 0, pos)) + 1
    lead = text[start:pos]
    return lead if not lead.strip(" \t") else None


def _first(text: str, pos: int, member: str, nl: str) -> tuple[int, int, str]:
    """The edit that puts `member` before the member at `pos`: on a line of its own when that one has one."""
    indent = _indent(text, pos)
    return pos, pos, member + (", " if indent is None else "," + nl + indent)


def _string(text: str, node: _Node | None) -> str | None:
    """A string node's value, None for anything else."""
    if node is None or node.kind != "string":
        return None
    r = _Reader(text)
    r.i = node.start
    return r.string()


def _comma(text: str, pos: int) -> int | None:
    """Where the comma after `pos` is, past spaces and comments; None before a closing bracket."""
    r = _Reader(text)
    r.i = pos
    r.gap()
    return r.i if text.startswith(",", r.i) else None


def _cut_item(text: str, item: _Node) -> list[tuple[int, int, str]]:
    """The edits that take a list's `item` out with its comma, and its line when nothing else is on it; comments
    beside the other items stay where they are."""
    def spaces(k: int) -> int:
        while k < len(text) and text[k] in " \t":
            k += 1
        return k

    start, end, comma = item.start, item.end, _comma(text, item.end)
    if comma is not None and comma == spaces(end):  # right after it: one span
        end, comma = comma + 1, None
    rest, indent = spaces(end), _indent(text, start)
    if indent is not None and text[rest:rest + 1] in ("\r", "\n"):
        start, end = start - len(indent), rest + (2 if text.startswith("\r\n", rest) else 1)
    elif end > item.end:  # among others on its line: the spaces after its comma go with it,
        end = rest
    else:  # or, for the last one, those before it
        while text[start - 1] in " \t":
            start -= 1
    return [(start, end, "")] + ([(comma, comma + 1, "")] if comma is not None else [])


def _configs(app: _Node) -> list[_Node] | None:
    """`app.signingConfigs`' entries; None when it is there and not a list."""
    configs = _member(app, "signingConfigs")
    return [] if configs is None else configs.items if configs.kind == "array" else None


def signing_material(text: str, name: str = "default") -> dict[str, str] | None:
    """The `material` of the signing config named `name` in `text` (build-profile.json5), its string members only;
    None when there is none or `text` isn't readable as JSON5. Huawei's DevEco CLI writes it there."""
    root = _root(text)
    app = _member(root, "app") if root is not None else None
    for config in (_configs(app) or []) if app is not None and app.kind == "object" else []:
        if config.kind == "object" and _string(text, _member(config, "name")) == name:
            material = _member(config, "material")
            if material is not None and material.kind == "object":
                return {k: v for k, _, node in material.members if (v := _string(text, node)) is not None}
    return None


def add_signing(text: str, material: dict[str, str]) -> str | None:
    """`text` (build-profile.json5) with one signing config named default, holding `material`, in
    `app.signingConfigs` (after any that are there) and chosen by every product that chose none; every other byte
    as it was. None, and nothing to write: `text` isn't readable as JSON5, has no product, or has a config named
    default already."""
    if (root := _root(text)) is None:
        return None
    app = _member(root, "app")
    if app is None or app.kind != "object" or not (products := _products(app)) or any(
            p.kind != "object" for p in products) or (configs := _configs(app)) is None or any(
            c.kind != "object" or _string(text, _member(c, "name")) == "default" for c in configs):
        return None
    nl = "\r\n" if "\r\n" in text else "\n"
    at = next((key_at for k, key_at, _ in app.members if k == "signingConfigs"), app.members[0][1])
    one = json.dumps({"name": "default", "type": "HarmonyOS", "material": material}, indent=2, ensure_ascii=False)

    def block(indent: str, value: str) -> str:
        return (nl + indent).join(value.split("\n"))

    whole = block(_indent(text, at) or "", "[\n" + "\n".join("  " + x for x in one.split("\n")) + "\n]")
    node = _member(app, "signingConfigs")
    if node is None:
        edits = [_first(text, at, '"signingConfigs": ' + whole, nl)]
    elif not configs:
        edits = [(node.start, node.end, whole)]
    else:  # the last of the list, before its closing bracket: a comment after the user's last entry stays with it
        last, close, indent = configs[-1].end, node.end - 1, _indent(text, configs[0].start)
        trailing = _comma(text, last) is not None  # the user's own after their last entry: ours gets one too
        tail = "," if trailing else ""
        if indent is not None and _indent(text, close) is not None:
            line = close - len(_indent(text, close) or "")
            edits = [(line, line, indent + block(indent, one) + tail + nl)] + ([] if trailing else [(last, last, ",")])
        else:  # a list on one line
            flat, at = " ".join(x.strip() for x in one.split("\n")), close
            while text[at - 1] in " \t":
                at -= 1
            edits = [(at, at, ", " + flat)] if at == last else \
                [(at, at, " " + flat + tail)] + ([] if trailing else [(last, last, ",")])
    for product in products:
        if _member(product, "signingConfig") is not None:
            continue
        if product.members:
            edits.append(_first(text, product.members[0][1], '"signingConfig": "default"', nl))
        else:
            edits.append((product.start + 1, product.start + 1, ' "signingConfig": "default" '))
    for start, end, new in sorted(edits, reverse=True):  # from the end: earlier spans keep their places
        text = text[:start] + new + text[end:]
    return text


def drop_signing_under(text: str, folder: str) -> str | None:
    """`text` (build-profile.json5) without the signing configs whose key store is under `folder` (a path ending in
    /, compared as the file's strings read, with either slash) and without the products' choice of them; every other
    config, choice and byte as it was. Unchanged when there is none. None: not readable as JSON5."""
    if (root := _root(text)) is None:
        return None
    app = _member(root, "app")
    configs = _configs(app) if app is not None and app.kind == "object" else None
    if not configs:
        return text

    def under(config: _Node) -> bool:
        material = _member(config, "material") if config.kind == "object" else None
        store = _string(text, _member(material, "storeFile")) if material is not None and material.kind == "object" \
            else None
        # any case: Windows and macOS name a folder in any, and DevEco Studio may write the path again
        return store is not None and store.replace("\\", "/").casefold().startswith(folder.casefold())

    gone = [c for c in configs if under(c)]
    if not gone:
        return text
    kept = [c for c in configs if c not in gone]
    names = {_string(text, _member(c, "name")) for c in gone} - {_string(text, _member(c, "name")) for c in kept}
    node = _member(app, "signingConfigs")
    if kept:
        cuts = {e for c in gone for e in _cut_item(text, c)}
        if configs[-1] in gone and _comma(text, configs[-1].end) is None and (
                comma := _comma(text, kept[-1].end)) is not None:
            cuts.add((comma, comma + 1, ""))  # the comma before the last ones, as it was before they were added
        edits = sorted(cuts)
    else:
        edits = [(node.start, node.end, "[]")]
    for product in _products(app):
        if product.kind != "object":
            continue
        for i in reversed(range(len(product.members))):
            if product.members[i][0] == "signingConfig" and _string(text, product.members[i][2]) in names:
                start, end = _cut_member(text, product, i)
                edits.append((start, end, ""))
    for start, end, new in sorted(edits, reverse=True):
        text = text[:start] + new + text[end:]
    return text
