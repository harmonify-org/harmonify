"""hmfy resources: the colours, images, sizes, fonts and icons the source app uses against the migrated app's.

harmonify converts what a program can before round 1 (`pack`, names kept), so "is it used?" is an exact lookup of
`$r('app.color.NAME')`, never a guess. A line is a resource the source refers to (colour constants, iOS text styles
and platform icons in code too); it stays open until `./migrated` refers to it or the AI closes it with a reason.
Every source file is untrusted: regular files only, size limits, and a vector's values are checked before they are
written as SVG.
"""

from __future__ import annotations

import collections
import json
import os
import re
import stat
import sys
import xml.etree.ElementTree as ET
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from harmonify.android import apk_resources
from harmonify.messages import printable
from harmonify.system import files
from harmonify.toolchain import json5

from . import icons

RES = "entry/src/main/resources"
KINDS = ("colour", "image", "size", "font", "icon")
REF = {"colour": "color", "image": "media", "size": "float"}  # $r('app.<this>.NAME')
MAX_XML = 5 << 20
MAX_CODE = 2 << 20
MAX_FILE = 20 << 20  # an image or font copied into the project
MAX_SHOWN = 30  # open lines of one group printed
MAX_SHOWN_KIND = 200  # when one kind is asked for
A = "{http://schemas.android.com/apk/res/android}"
PRUNE = {"build", ".gradle", ".git", ".idea", "Pods", "Carthage", "node_modules", "DerivedData", ".build", "oh_modules",
         "test", "tests", "androidTest", "testDebug", "testRelease", "buildSrc"}
DENSITY = ("xxxhdpi", "xxhdpi", "xhdpi", "hdpi", "mdpi", "ldpi", "nodpi", "anydpi")
PATH_DATA = re.compile(r"[MmLlHhVvCcSsQqTtAaZz0-9eE.,\s+-]*")
ANDROID_COLOURS = {"white": "#FFFFFFFF", "black": "#FF000000", "transparent": "#00000000"}
UNIT = {"dp": "vp", "dip": "vp", "sp": "fp", "px": "px"}
Keep = Callable[[str], bool] | None  # whether the app's own target builds a source file (iOS); None: every file
# Apple's text styles at the default size (Human Interface Guidelines, iOS Dynamic Type, Large): points and weight
TEXT_STYLES = {"largetitle": (34, "regular"), "title1": (28, "regular"), "title": (28, "regular"), "title2": (22, "regular"),
               "title3": (20, "regular"), "headline": (17, "semibold"), "body": (17, "regular"), "callout": (16, "regular"),
               "subheadline": (15, "regular"), "subhead": (15, "regular"), "footnote": (13, "regular"),
               "caption1": (12, "regular"), "caption": (12, "regular"), "caption2": (11, "regular")}
TEXT_STYLE = re.compile(r"forTextStyle:\s*\.(\w+)|\.font\(\s*\.(\w+)|UICTFontTextStyle(\w+)")
KOTLIN_COLOUR = re.compile(r"\bval\s+(\w+)\s*=\s*Color\(\s*0x([0-9A-Fa-f]{8})\s*\)")
SWIFT_COLOUR = re.compile(r"\b(?:let|var)\s+(\w+)\s*(?::\s*[\w.]+\s*)?=\s*(?:UI|NS)?Color\(\s*(?:\.sRGB\s*,\s*)?red:\s*([^,()]+),"
                          r"\s*green:\s*([^,()]+),\s*blue:\s*([^,()]+?)\s*(?:,\s*(?:alpha|opacity):\s*([^,()]+?)\s*)?\)")


@dataclass(frozen=True)
class Scope:
    """Which app is read: its platform, and what only its migration knows."""
    ios: bool = False
    keep: Keep = None  # iOS: the files the app's own Xcode target builds
    apk: Path | None = None  # Android: the built original, read once for what the app's libraries define
    variant: str = ""  # Android: the build variant migrated, whose own resources win over main's
    flavours: tuple[str, ...] = ()  # Android: the variant's flavours as its build file declares them, where it does
    module_dir: str = ""  # Android: the migrated Gradle module's folder ("app"), whose resources win over another module's
    library: tuple[tuple[str, str, str], ...] = ()  # (kind, name, note) of what the libraries define, as the record keeps it
    drawn: tuple[tuple[str, str], ...] = ()  # iOS: (SF Symbol, its picture's SHA-256) of each one harmonify drew


@dataclass
class Item:
    kind: str
    name: str  # the HarmonyOS resource name
    where: str  # the source file, relative
    value: str = ""  # a colour's #AARRGGBB, a size's "12vp"; "" when not converted
    dark: str = ""
    path: str = ""  # an image's or font's source file to copy
    dark_path: str = ""  # an iOS image's dark picture, where its set has one
    made: bytes = b""  # an image harmonify makes or takes from the built app
    made_dark: bytes = b""  # its night picture, where a colour it is painted with changes at night
    ext: str = ".svg"  # its file type
    pdf: str = ""  # an iOS image that is a PDF: drawn as PNG where a renderer is given
    dark_pdf: str = ""  # its dark picture, where its set has one
    vector: bool = False  # Xcode's "Preserve Vector Data": the app may show it larger than its own size
    note: str = ""  # why it isn't converted, or what the AI must know to use it


@dataclass
class Items:
    all: dict[tuple[str, str], Item] = field(default_factory=dict)
    used: set[tuple[str, str]] = field(default_factory=set)  # what the source itself refers to

    def add(self, item: Item) -> None:
        self.all.setdefault((item.kind, item.name), item)


def harmony_name(name: str) -> str:
    out = re.sub(r"[^A-Za-z0-9_]", "_", name)
    return "_" + out if out[:1].isdigit() else out


def _part(text: str) -> int:
    """A Swift colour's part, written 0.5 or 128 / 255, as 0-255."""
    m = re.fullmatch(r"\s*([\d.]+)\s*(?:/\s*255(?:\.0)?)?\s*", text)
    if not m:
        raise ValueError
    n = round(float(m.group(1)) * (1 if "/" in text else 255))
    if not 0 <= n <= 255:
        raise ValueError
    return n


def _code_colours(out: Items, texts: dict[str, str], root: str, swift: bool) -> None:
    """Colour constants defined in code (`val Seed = Color(0xFF102030)`, `static let brand = Color(red: ...)`), each
    used when its name stands anywhere else in the code."""
    seen = collections.Counter(w for text in texts.values() for w in re.findall(r"[A-Za-z_]\w*", text))
    for path, text in texts.items():
        for m in (SWIFT_COLOUR if swift else KOTLIN_COLOUR).finditer(text):
            try:
                value = "#%02X%02X%02X%02X" % (_part(m.group(5) or "1.0"), *(_part(m.group(i)) for i in (2, 3, 4))) \
                    if swift else "#" + m.group(2).upper()
            except (ValueError, OverflowError):
                continue
            name = harmony_name(m.group(1))
            out.add(Item("colour", name, _rel(path, root), value=value))
            if seen[m.group(1)] > 1:
                out.used.add(("colour", name))


def _regular(path: str, limit: int) -> bool:
    try:
        st = os.lstat(path)  # never a link, a pipe or a device
    except OSError:
        return False
    return stat.S_ISREG(st.st_mode) and st.st_size <= limit


def _text(path: str, limit: int = MAX_CODE) -> str:
    if not _regular(path, limit):
        return ""
    try:
        with open(path, "rb") as f:
            return f.read(limit).decode("utf-8", "replace")
    except OSError:
        return ""


def _xml(path: str) -> ET.Element | None:
    data = _text(path, MAX_XML)
    try:
        return ET.fromstring(data) if data else None  # expat: no external entities, expansion bounded
    except ET.ParseError:
        return None


def _walk(root: str):
    for top, dirs, names in os.walk(root):
        dirs[:] = sorted(d for d in dirs if d not in PRUNE and not d.endswith(("Tests", ".xcodeproj")))
        for n in sorted(names):
            yield top, n


def _rel(path: str, root: str) -> str:
    return os.path.relpath(path, root).replace(os.sep, "/")


def argb(v: str) -> str | None:
    """Android's '#RGB', '#ARGB', '#RRGGBB' or '#AARRGGBB' as '#AARRGGBB'."""
    v = v.strip().removeprefix("#")
    if not re.fullmatch(r"[0-9a-fA-F]{3,4}|[0-9a-fA-F]{6}|[0-9a-fA-F]{8}", v):
        return None
    if len(v) < 6:
        v = "".join(c * 2 for c in v)
    return "#" + (v if len(v) == 8 else "FF" + v).upper()


def _number(v: str | None, default: str = "") -> str:
    v = re.sub(r"(dp|dip|px|sp)$", "", (v or default).strip())
    float(v)  # ValueError: not a number
    return v


def _paint(v: str | None, colours: dict[str, str]) -> tuple[str, float] | None:
    """A vector's colour as (#RRGGBB, opacity); a theme's colour as black, which the app tints (`fillColor`)."""
    if not v:
        return None
    if v.startswith("?"):
        return "#000000", 1.0
    ref = re.fullmatch(r"@(android:)?color/(\w+)", v)
    c = argb(v) if not ref else (ANDROID_COLOURS if ref.group(1) else colours).get(ref.group(2))
    if c is None:
        raise ValueError("a colour harmonify can't resolve")
    return "#" + c[3:], int(c[1:3], 16) / 255


def vector_svg(root: ET.Element, colours: dict[str, str]) -> bytes:
    """An Android vector drawable as SVG; ValueError for what this doesn't convert (the AI gets it by name)."""
    if root.tag != "vector" or any(e.tag.startswith("{http://schemas.android.com/aapt}") for e in root.iter()):
        raise ValueError("not a plain vector")
    w, h = _number(root.get(A + "width"), "24"), _number(root.get(A + "height"), "24")
    svg = ET.Element("svg", {"xmlns": "http://www.w3.org/2000/svg", "width": w, "height": h,
                             "viewBox": f"0 0 {_number(root.get(A + 'viewportWidth'), w)} {_number(root.get(A + 'viewportHeight'), h)}"})
    if root.get(A + "alpha"):
        svg.set("opacity", _number(root.get(A + "alpha")))

    def path_data(e: ET.Element) -> str:
        d = e.get(A + "pathData") or ""
        if not PATH_DATA.fullmatch(d):
            raise ValueError("path data harmonify can't read")
        return " ".join(d.split())

    def node(e: ET.Element, parent: ET.Element) -> None:
        if e.tag == "path":
            fill, stroke = _paint(e.get(A + "fillColor"), colours), _paint(e.get(A + "strokeColor"), colours)
            if not fill and not stroke:
                return  # draws nothing: left out, since Image's fillColor would paint it
            p = ET.SubElement(parent, "path", {"d": path_data(e), "fill": fill[0] if fill else "none"})
            for paint, alpha, name in ((fill, "fillAlpha", "fill-opacity"), (stroke, "strokeAlpha", "stroke-opacity")):
                if paint and (opacity := paint[1] * float(_number(e.get(A + alpha), "1"))) < 1:
                    p.set(name, f"{opacity:.3g}")
            if (e.get(A + "fillType") or "").lower() == "evenodd":
                p.set("fill-rule", "evenodd")
            if stroke:
                p.set("stroke", stroke[0])
                p.set("stroke-width", _number(e.get(A + "strokeWidth"), "0"))
                for attr, name in (("strokeLineCap", "stroke-linecap"), ("strokeLineJoin", "stroke-linejoin")):
                    if (v := e.get(A + attr)) in ("butt", "round", "square", "miter", "bevel"):
                        p.set(name, v)
        elif e.tag == "group":
            n = {k: float(_number(e.get(A + k), d)) for k, d in (("pivotX", "0"), ("pivotY", "0"), ("translateX", "0"),
                 ("translateY", "0"), ("rotation", "0"), ("scaleX", "1"), ("scaleY", "1"))}
            if (n["rotation"], n["scaleX"], n["scaleY"]) != (0, 1, 1):
                # Image draws an SVG's rotate and scale only with supportSvg2 (API 21): left for the AI by name
                raise ValueError("a rotated or scaled group")
            g = ET.SubElement(parent, "g", {"transform": f"translate({n['translateX']:g} {n['translateY']:g})"})
            for c in e:
                if c.tag == "clip-path":
                    clip = ET.SubElement(svg, "clipPath", {"id": f"c{len(svg.findall('clipPath'))}"})
                    ET.SubElement(clip, "path", {"d": path_data(c)})
                    g.set("clip-path", f"url(#{clip.get('id')})")
                else:
                    node(c, g)
        else:
            raise ValueError("a part harmonify doesn't convert")

    for child in root:
        node(child, svg)
    return ET.tostring(svg, encoding="utf-8")


def _set_rank(top: str, variant: str, flavours: tuple[str, ...] = (), mine: bool = True) -> float | None:
    """How a res folder's source set counts for the variant migrated, the lower the stronger, in Gradle's own order
    (project.variants): the variant, its build type, its flavours' combination, each flavour (the first dimension
    first), then main; None for another variant's. Without the build file's `flavours`, and in a module that isn't
    the migrated one (not `mine`: a library names its flavours itself), a flavour is known by its own folder's name,
    found whole in the variant's (googlePlay in googlePlayDemoDebug), after one of the exact name. An unknown variant:
    main first, every other set after it."""
    parts = top.replace(os.sep, "/").split("/")
    name = parts[-3] if len(parts) >= 4 and parts[-4] == "src" else "main"
    if name == "main":
        return 9
    if not variant:
        return 10
    kind = re.search(r"[A-Z][a-z0-9]*$", variant)  # the build type ends the name: freeDebug, debug
    joined = variant[:kind.start()] if kind else ""
    if name == variant:
        return 0
    if name == (kind.group().lower() if kind else variant):
        return 1
    if name == joined:
        return 2
    if name in flavours:
        return 3 + flavours.index(name) / 1000
    if flavours and mine:
        return None
    at = joined.lower().find(name.lower())
    whole = at >= 0 and (at == 0 or joined[at].isupper()) and (at + len(name) == len(joined) or joined[at + len(name)].isupper())
    return 4 + at / 1000 if whole else None


def read_android(source: Path, scope: Scope = Scope()) -> Items:
    root, out = os.fspath(source), Items()
    module = scope.module_dir.strip("/") + "/" if scope.module_dir.strip("/.") else ""
    # each name's strongest definition: (rank of its source set, ...)
    raw: dict[bool, dict[str, tuple[float, str, str]]] = {False: {}, True: {}}  # night? -> name -> (rank, text, file)
    sizes: dict[str, tuple[float, str, str]] = {}
    drawables: dict[str, tuple[tuple[float, int], str]] = {}  # name -> ((rank, kind), path): the vector, else the densest bitmap
    nights: dict[str, tuple[tuple[float, int], str]] = {}  # the same of the night folders
    day_raw: dict[str, tuple[float, str, str]] = {}  # and of the folders that say day (-notnight)
    days: dict[str, tuple[tuple[float, int], str]] = {}
    code: list[str] = []
    for top, name in _walk(root):
        path, folder = os.path.join(top, name), os.path.basename(top)
        in_res = os.path.basename(os.path.dirname(top)) == "res"
        if name.endswith((".kt", ".java", ".xml")):
            code.append(path)
        mine = _rel(top, root).startswith(module)
        if not in_res or (rank := _set_rank(top, scope.variant, scope.flavours, mine)) is None:
            continue
        rank += 0 if mine else 100  # the migrated module's own before another module's
        stem, ext = os.path.splitext(name)
        day, folder = "-notnight" in folder, folder.replace("-notnight", "")  # drawable-notnight-xhdpi
        if folder in ("values", "values-night") and ext == ".xml" and (tree := _xml(path)) is not None:
            for e in tree:
                found = (day_raw if day else raw[folder != "values"]) if e.tag == "color" else (
                    sizes if e.tag == "dimen" and folder == "values" else None)
                key, order = e.get("name", ""), rank - (1e-6 if day and e.tag == "dimen" else 0)  # a size has one value: the day's
                if found is not None and key and (key not in found or order < found[key][0]):
                    found[key] = (order, (e.text or "").strip(), path)
        elif folder == "font" and ext in (".ttf", ".otf"):
            out.add(Item("font", name, _rel(path, root), path=path))
        elif folder.split("-")[0] == "drawable":
            marks = folder.split("-")[1:]  # a language's, a direction's or a screen size's picture is no one's default
            if any(q != "night" and q not in DENSITY and not re.fullmatch(r"v\d+", q) for q in marks):
                continue
            density = next((i for i, d in enumerate(DENSITY) if d in marks), len(DENSITY))
            found = nights if "night" in marks else days if day else drawables
            order, key = (rank, -1 if ext == ".xml" else density), stem.removesuffix(".9")
            if key not in found or order < found[key][0]:
                found[key] = (order, path)
    # a folder that says day: its value is the day's, and the plain one the night's where no night folder has its own
    for key, value in day_raw.items():
        if key in raw[False]:
            raw[True].setdefault(key, raw[False][key])
        raw[False][key] = value
    for key, picture in days.items():
        if key in drawables:
            nights.setdefault(key, drawables[key])
        drawables[key] = picture

    def colour(text: str, night: bool, depth: int = 0) -> str | None:
        ref = re.fullmatch(r"@(android:)?color/(\w+)", text)
        if not ref:
            return argb(text)
        if ref.group(1):
            return ANDROID_COLOURS.get(ref.group(2))
        nxt = (night and raw[True].get(ref.group(2))) or raw[False].get(ref.group(2))
        return colour(nxt[1], night, depth + 1) if nxt and depth < 8 else None

    colours: dict[str, str] = {}
    night: dict[str, str] = {}
    for name, (_, text, path) in raw[False].items():
        value = colour(text, False)
        dark = colour(raw[True][name][1] if name in raw[True] else text, True)  # a reference has its target's night value
        colours[name], night[name] = value or "", dark or value or ""
        out.add(Item("colour", harmony_name(name), _rel(path, root), value=value or "",
                     dark=dark if dark and dark != value else "", note="" if value else "a theme or system colour"))
    for name, (_, text, path) in sizes.items():
        m = re.fullmatch(r"(-?[\d.]+)(dp|dip|sp|px)", text)
        out.add(Item("size", harmony_name(name), _rel(path, root), value=m.group(1) + UNIT[m.group(2)] if m else "",
                     note="" if m else "not a plain size"))
    def night_picture(item: Item, day: ET.Element | None, dark: str) -> None:
        """The item's night picture: the night folder's own (a vector or a bitmap), else the day vector as the night
        colours it. One this can't convert leaves the day picture as it is."""
        other = _xml(dark) if dark.endswith(".xml") else None
        if dark and other is None and not dark.endswith(".9.png"):
            item.dark_path = dark
        elif (tree := other if other is not None else day) is not None:
            try:
                after_dark = vector_svg(tree, night)
                item.made_dark = after_dark if after_dark != item.made else b""
            except ValueError:
                pass

    for name, ((_, rank), path) in drawables.items():
        item, dark = Item("image", harmony_name(name), _rel(path, root)), nights.get(name, ((0, 0), ""))[1]
        if path.endswith(".9.png"):
            item.note = "a nine-patch image"
        elif rank >= 0:
            item.path = path
            night_picture(item, None, dark)
        elif (tree := _xml(path)) is None or tree.tag != "vector":
            item.note = _shape(tree) if tree is not None and tree.tag == "shape" else \
                f"a {tree.tag if tree is not None else 'drawable'} drawable, not a picture file"
        else:
            try:
                item.made = vector_svg(tree, colours)
                night_picture(item, tree, dark)
            except ValueError as e:
                item.note = str(e)
        out.add(item)
    kinds = {"color": "colour", "drawable": "image", "dimen": "size"}
    texts = {path: _text(path) for path in code}
    wanted: dict[str, tuple[str, str]] = {}  # the icon set's file -> (resource name, where)
    for path, text in texts.items():
        for kind, name in re.findall(r"(?:(?<!android\.)\bR\.|@)(color|drawable|dimen)[./](\w+)", text):
            out.used.add((kinds[kind], harmony_name(name)))
        fonts = set(re.findall(r"(?:\bR\.font\.|@font/)(\w+)", text))
        out.used |= {k for k in out.all if k[0] == "font" and os.path.splitext(k[1])[0] in fonts}
        for style, name in icons.MATERIAL_USE.findall(text):
            file = icons.material_file(style, name)
            wanted.setdefault(file, (harmony_name("ic_" + file[8:-4].replace("/", "_")), _rel(path, root)))
    for file, svg in icons.material_svgs(set(wanted)).items():  # one the set doesn't have is the app's own: no line
        name, where = wanted[file]
        out.add(Item("image", name, where, made=svg))
        out.used.add(("image", name))
    _code_colours(out, {p: t for p, t in texts.items() if p.endswith(".kt")}, root, swift=False)
    missing = sorted(k for k in out.used if k not in out.all)  # used by the app, defined by none of its files: a library's
    if scope.apk is not None and missing and (table := apk_resources.table(scope.apk)) is not None:
        for kind, name in missing:
            try:
                item = _library(table, kind, name)
            except (ValueError, *apk_resources.ERRORS):
                item = None
            if item is not None:
                out.add(item)
    else:  # the built app is read once: afterwards the record's list stands for it
        for kind, name, note in scope.library:
            if (kind, name) in out.used:
                out.add(Item(kind, name, LIBRARY, note=note))
    return out


def _shape(tree: ET.Element) -> str:
    """What a shape drawable draws, for the AI to rebuild with a component's own colour, corners and border: it has
    no size of its own, so it can't be a picture."""
    parts = [tree.get(A + "shape") or "rectangle"]
    for tag, keys in (("solid", ("color",)), ("corners", ("radius",)), ("stroke", ("width", "color", "dashWidth")),
                      ("gradient", ("startColor", "endColor", "angle"))):
        if (e := tree.find(tag)) is not None:
            parts.append(tag + " " + " ".join(printable(e.get(A + k, ""))[:40] for k in keys if e.get(A + k)))
    return "a shape, not a picture: " + ", ".join(parts)


LIBRARY = "a library (read from the built app)"


def _library(table: apk_resources.Table, kind: str, name: str) -> Item | None:
    if kind == "colour":
        value = table.colour(name)
        return Item(kind, name, LIBRARY, value=value, dark=table.colour(name, night=True) or "") if value else None
    if kind == "size":
        m = re.fullmatch(r"(-?[\d.]+)(dp|sp|px)", table.size(name) or "")
        return Item(kind, name, LIBRARY, value=m.group(1) + UNIT[m.group(2)]) if m else None
    found = table.drawable(name) if kind == "image" else None
    if found is None:
        return None
    file, data = found
    if file.endswith(".9.png"):
        return Item(kind, name, LIBRARY, note="a nine-patch image")
    if not file.endswith(".xml"):
        return Item(kind, name, LIBRARY, made=data, ext=os.path.splitext(file)[1].lower())
    tree = table.element(data)
    try:
        item = Item(kind, name, LIBRARY, made=vector_svg(tree, {}))
        try:  # its night picture on its own: one this can't convert leaves the day one
            after_dark = vector_svg(table.element(data, night=True), {})
            item.made_dark = after_dark if after_dark != item.made else b""
        except (ValueError, *apk_resources.ERRORS):
            pass
        return item
    except ValueError as e:
        return Item(kind, name, LIBRARY, note=str(e) if tree.tag == "vector" else f"a {tree.tag} drawable, not a picture file")


def _component(v: object) -> int:
    s = str(v).strip()
    n = int(s, 16) if s.lower().startswith("0x") else round(float(s) * 255) if "." in s else int(s)
    if not 0 <= n <= 255:
        raise ValueError
    return n


def _set_colour(entry: dict) -> str | None:
    k = entry.get("color", {}).get("components") if isinstance(entry.get("color"), dict) else None
    try:
        if not isinstance(k, dict):
            return None
        rgb = [_component(k[c]) for c in ("red", "green", "blue")] if "red" in k else [_component(k["white"])] * 3
        return "#%02X%02X%02X%02X" % (_component(k.get("alpha", "1.0")), *rgb)
    except (KeyError, ValueError, OverflowError):  # OverflowError: a number no colour holds ("1.0e999")
        return None


def _dicts(value: object) -> list[dict]:
    return [e for e in value if isinstance(e, dict)] if isinstance(value, list) else []


# Apple's system colours a colour set may refer to, by day and by night: UIColor's own values, read in the iOS 27.2
# Simulator (resolvedColor for each look). HarmonyOS has no colour of these names.
SYSTEM_COLOURS = {name + "Color": looks for name, looks in {
    "systemRed": ("#FFFF383C", "#FFFF4245"), "systemOrange": ("#FFFF8D28", "#FFFF9230"),
    "systemYellow": ("#FFFFCC00", "#FFFFD600"), "systemGreen": ("#FF34C759", "#FF30D158"),
    "systemMint": ("#FF00C8B3", "#FF00DAC3"), "systemTeal": ("#FF00C3D0", "#FF00D2E0"),
    "systemCyan": ("#FF00C0E8", "#FF3CD3FE"), "systemBlue": ("#FF0088FF", "#FF0091FF"),
    "systemIndigo": ("#FF6155F5", "#FF6D7CFF"), "systemPurple": ("#FFCB30E0", "#FFDB34F2"),
    "systemPink": ("#FFFF2D55", "#FFFF375F"), "systemBrown": ("#FFAC7F5E", "#FFB78A66"),
    "systemGray": ("#FF8E8E93", "#FF8E8E93"), "systemGray2": ("#FFAEAEB2", "#FF636366"),
    "systemGray3": ("#FFC7C7CC", "#FF48484A"), "systemGray4": ("#FFD1D1D6", "#FF3A3A3C"),
    "systemGray5": ("#FFE5E5EA", "#FF2C2C2E"), "systemGray6": ("#FFF2F2F7", "#FF1C1C1E"),
    "label": ("#FF000000", "#FFFFFFFF"), "secondaryLabel": ("#993C3C43", "#99EBEBF5"),
    "tertiaryLabel": ("#4C3C3C43", "#4CEBEBF5"), "quaternaryLabel": ("#2D3C3C43", "#28EBEBF5"),
    "systemBackground": ("#FFFFFFFF", "#FF000000"), "secondarySystemBackground": ("#FFF2F2F7", "#FF1C1C1E"),
    "tertiarySystemBackground": ("#FFFFFFFF", "#FF2C2C2E"), "systemGroupedBackground": ("#FFF2F2F7", "#FF000000"),
    "secondarySystemGroupedBackground": ("#FFFFFFFF", "#FF1C1C1E"),
    "tertiarySystemGroupedBackground": ("#FFF2F2F7", "#FF2C2C2E"), "separator": ("#1F3C3C43", "#80545458"),
    "opaqueSeparator": ("#FFE7E7E8", "#FF2A2A2C"), "link": ("#FF007AFF", "#FF0984FF"),
    "placeholderText": ("#4C3C3C43", "#4CEBEBF5"), "systemFill": ("#33787880", "#5C787880"),
    "secondarySystemFill": ("#29787880", "#52787880"), "tertiarySystemFill": ("#1F767680", "#3D767680"),
    "quaternarySystemFill": ("#14747480", "#2E767680")}.items()}
TINT = "the app's tint: iOS colours the chosen tab, buttons, links and switches with it on its own"
ACCENT = re.compile(r'ASSETCATALOG_COMPILER_GLOBAL_ACCENT_COLOR_NAME\s*=\s*"?([^";\n]+)"?\s*;')


def _colour_set(asset: str, where: str, data: dict) -> Item:
    """A colour set's value and its dark one: its own numbers, or Apple's system colour it refers to."""
    item, named, night = Item("colour", asset, where), "", ""
    for e in _dicts(data.get("colors")):
        looks = [a.get("value") for a in _dicts(e.get("appearances"))]
        colour = e.get("color") if isinstance(e.get("color"), dict) else {}
        ref = colour["reference"] if isinstance(colour.get("reference"), str) else ""
        named, system = named or ref, SYSTEM_COLOURS.get(ref, ("", ""))
        if looks and looks != ["dark"]:
            continue  # high contrast and the like
        if looks:
            item.dark = item.dark or _set_colour(e) or system[1]
        else:
            item.value, night = item.value or _set_colour(e) or system[0], night or system[1]
    item.dark = item.dark or (night if night != item.value else "")
    item.note = "" if item.value else f"the system colour {named[:60]}: use HarmonyOS's own" if named else "no value"
    return item


def _image_set(asset: str, where: str, top: str, data: dict) -> Item:
    """An image set's picture and, where it has one, its dark picture: each the densest file (an SVG first), or the
    PDF. Other looks (high contrast) and other devices' files (a Mac's, a watch's) are passed over."""
    item = Item("image", asset, where)
    best: dict[tuple[bool, bool], tuple[int, str]] = {}  # (dark?, a PDF?) -> (rank, file)
    for e in _dicts(data.get("images")):
        f, looks = e.get("filename"), [a.get("value") for a in _dicts(e.get("appearances"))]
        if not isinstance(f, str) or os.path.basename(f) != f or looks not in ([], ["light"], ["dark"]) \
                or e.get("idiom") in ("mac", "watch", "tv", "car"):
            continue
        low, scale = f.lower(), str(e.get("scale", "1x"))[:1]
        if low.endswith((".png", ".jpg", ".jpeg", ".svg", ".webp", ".pdf")):
            key = (looks == ["dark"], low.endswith(".pdf"))
            best[key] = max(best.get(key, (0, "")), (9 if low.endswith(".svg") else int(scale) if scale.isdigit() else 1, f))
    file = lambda dark, pdf: os.path.join(top, best[dark, pdf][1]) if (dark, pdf) in best else ""  # noqa: E731
    item.path, item.dark_path = file(False, False), file(True, False)  # each look's own file, a PDF only without one
    item.pdf, item.dark_pdf = "" if item.path else file(False, True), "" if item.dark_path else file(True, True)
    if not item.path:
        item.note = "a PDF image" if item.pdf else "no picture file"
    props = data.get("properties")
    item.vector = isinstance(props, dict) and props.get("preserves-vector-representation") is True
    return item


ARGS = {"M": 2, "L": 2, "H": 1, "V": 1, "C": 6, "S": 4, "Q": 4, "T": 2, "A": 7, "Z": 0}  # a path command's numbers
NUMBER = re.compile(r"-?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?")


def symbol_svg(root: ET.Element) -> bytes:
    """An app's own symbol as a picture. Its file is Apple's template of every weight and size; this is the regular,
    medium shape alone, in its own bounds. ValueError for a template this doesn't read (the AI gets it by name)."""
    groups = [g for g in root.iter() if g.tag.rpartition("}")[2] == "g"]
    group = next((g for want in ("Regular-M", "Regular-S") for g in groups if g.get("id") == want), None)
    if group is None:
        raise ValueError("no regular shape")
    xs, ys, shapes = [], [], []
    for path in group.iter():
        if path.tag.rpartition("}")[2] != "path":
            continue
        d = path.get("d") or ""
        if not PATH_DATA.fullmatch(d):
            raise ValueError("path data harmonify can't read")
        for command, text in re.findall(r"([A-Za-z])([^A-Za-z]*)", d):
            numbers, step = [float(n) for n in NUMBER.findall(text)], ARGS.get(command)
            if step is None or (len(numbers) % step if step else numbers):
                raise ValueError("a path harmonify can't measure")  # a relative command, or numbers that don't fit
            for i in range(0, len(numbers), step or 1):
                x, y = {"H": (numbers[i], None), "V": (None, numbers[i]), "A": numbers[i + 5:i + 7]}.get(
                    command, (numbers[i:i + step:2], numbers[i + 1:i + step:2]))
                xs += x if isinstance(x, list) else [x] if x is not None else []
                ys += y if isinstance(y, list) else [y] if y is not None else []
        shapes.append(" ".join(d.split()))
    if not xs or not ys or max(xs) <= min(xs) or max(ys) <= min(ys):
        raise ValueError("an empty shape")
    width, height = max(xs) - min(xs), max(ys) - min(ys)
    svg = ET.Element("svg", {"xmlns": "http://www.w3.org/2000/svg", "width": f"{width:g}", "height": f"{height:g}",
                             "viewBox": f"{min(xs):g} {min(ys):g} {width:g} {height:g}"})
    for d in shapes:
        ET.SubElement(svg, "path", {"d": d, "fill": "#000000"})
    return ET.tostring(svg, encoding="utf-8")


def _symbol_set(asset: str, where: str, top: str, data: dict) -> Item:
    item = Item("image", asset, where, note="the app's own symbol: make a picture from its Regular-M shape")
    name = next((e["filename"] for e in _dicts(data.get("symbols")) if isinstance(e.get("filename"), str)
                 and os.path.basename(e["filename"]) == e["filename"] and e["filename"].lower().endswith(".svg")), "")
    tree = _xml(os.path.join(top, name)) if name else None
    if tree is not None:
        try:
            item.made, item.note = symbol_svg(tree), ""
        except ValueError:
            pass
    return item


def _tints(root: str) -> set[str]:
    """The colour sets the Xcode projects' build settings name as an app's tint: no code names them."""
    found: set[str] = set()
    for top, dirs, _ in os.walk(root):
        for d in sorted(d for d in dirs if d.endswith(".xcodeproj")):
            found |= {harmony_name(n.strip()) for n in ACCENT.findall(_text(os.path.join(top, d, "project.pbxproj"), MAX_XML))}
        dirs[:] = [d for d in dirs if d not in PRUNE and not d.endswith(".xcodeproj")]
    return found


def read_ios(source: Path, keep: Keep = None) -> Items:
    root, out, code = os.fspath(source), Items(), []
    tints = _tints(root)
    for top, name in _walk(root):
        path, folder = os.path.join(top, name), os.path.basename(top)
        if keep and not keep(_rel(path, root)):  # another target's (a Mac app in the same project)
            continue
        if name.endswith((".swift", ".m", ".storyboard", ".xib", ".plist")):
            code.append(path)
        elif name.endswith((".ttf", ".otf")):
            out.add(Item("font", name, _rel(path, root), path=path))
        if name != "Contents.json" or not folder.endswith((".colorset", ".imageset", ".symbolset")):
            continue
        try:
            data = json.loads(_text(path, MAX_XML) or "{}")
        except (ValueError, RecursionError):
            data = {}
        data = data if isinstance(data, dict) else {}
        asset, where = harmony_name(folder.rpartition(".")[0]), _rel(top, root)
        out.add(_colour_set(asset, where, data) if folder.endswith(".colorset") else
                _symbol_set(asset, where, top, data) if folder.endswith(".symbolset") else _image_set(asset, where, top, data))
    literals: set[str] = set()
    symbols: set[str] = set()
    texts = {path: _text(path) for path in code}
    for path, text in texts.items():
        literals |= {harmony_name(s) for s in re.findall(r'"([^"\\\n]{1,120})"', text)}
        symbols |= set(re.findall(r"\.([a-z]\w*)", text))  # Xcode's generated asset names: Color(.brandTint)
        for name in sorted(icons.sf_names(text)) if path.endswith(".swift") else ():
            # with its filled one, which no code names: iOS fills an icon in a tab bar on its own
            for each in (name, name + ".fill") if not name.endswith(".fill") else (name,):
                symbol = icons.harmony_symbol(each)
                out.add(Item("icon", each, _rel(path, root), value=symbol,
                             note="" if symbol else "an SF Symbol no HarmonyOS symbol is known to show: draw your own "
                             "picture of what the original shows, then map it (app.media.NAME)"))
            out.used.add(("icon", name))
        for found in TEXT_STYLE.findall(text):
            style = next(filter(None, found)).lower()
            if style in TEXT_STYLES:
                points, weight = TEXT_STYLES[style]
                out.add(Item("size", "text_" + style, _rel(path, root), value=f"{points}fp",
                             note=f"iOS's {style} text style: {points}, {weight}"))
                out.used.add(("size", "text_" + style))
    _code_colours(out, {p: t for p, t in texts.items() if p.endswith(".swift")}, root, swift=True)
    for kind, name in out.all:
        if kind == "icon":  # used as the code names it, above: its filled one is no file "bird.fill" of the name "bird"
            continue
        words = [w for w in re.split(r"[^A-Za-z0-9]+", name) if w]
        camel = "".join(w[:1].lower() + w[1:] if i == 0 else w[:1].upper() + w[1:] for i, w in enumerate(words))
        if name in literals or harmony_name(os.path.splitext(name)[0]) in literals or camel in symbols:
            out.used.add((kind, name))
        elif kind == "colour" and name in tints:
            out.used.add((kind, name))
            out.all[kind, name].note = out.all[kind, name].note or TINT
    return out


def _named(text: str, kind: str) -> list[dict]:
    try:
        return [e for e in json.loads(text)[kind] if isinstance(e, dict) and isinstance(e.get("name"), str)]
    except (ValueError, KeyError, TypeError, RecursionError):  # RecursionError: nested past the reader's limit
        return []


def _put(migrated: Path, rel: str, data: bytes) -> None:
    """A file under ./migrated, never through a link: a later run's call writes where the AI has worked."""
    files.make_beneath(migrated, os.path.dirname(rel))
    files.replace_beneath(migrated, rel, data, 0o644)


def _merge(migrated: Path, rel: str, kind: str, values: dict[str, str], replace: bool) -> int:
    """`values` added to a color.json or float.json. A name the file has stays as it is, unless `replace` (a new
    project: the template's value of that name gives way to the source's). The count written."""
    have = _named((files.read_beneath(migrated, rel, MAX_XML) or b"").decode("utf-8", "replace"), kind)
    names = {e["name"] for e in have}
    new = {n: v for n, v in values.items() if replace or n not in names}
    if new:
        kept = [e for e in have if e["name"] not in new]
        both = kept + [{"name": n, "value": v} for n, v in sorted(new.items())]
        _put(migrated, rel, (json.dumps({kind: both}, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))
    return len(new)


def read(source: Path, scope: Scope) -> Items:
    return read_ios(source, scope.keep) if scope.ios else read_android(source, scope)


def library(source: Path, scope: Scope) -> list[tuple[str, str, str]]:
    """(kind, name, note) of what the app's libraries define, read from the built app: what the record keeps of it."""
    return sorted((i.kind, i.name, i.note) for i in read(source, scope).all.values() if i.where == LIBRARY)


SKIPPED = {"oh_modules", "build", ".hvigor", "ohosTest", "test", "mock", "node_modules", ".git"}
COMMENT = re.compile(r"""("(?:\\.|[^"\\\n])*"|'(?:\\.|[^'\\\n])*'|`(?:\\.|[^`\\])*`)|//[^\n]*|/\*.*?\*/""", re.S)
# a use: a $r('app.color.NAME') or $r('sys.symbol.NAME') call in code, "$color:NAME" as a whole value in a config file
# code's next token: a comment, a text, a template text's start, a $r call with a text of its own, a brace
CODE = re.compile(r"""//[^\n]*|/\*.*?\*/|"(?:\\.|[^"\\\n])*"|'(?:\\.|[^'\\\n])*'|`|(?<![\w$])\$r\((?:\s|//[^\n]*|/\*.*?\*/)*(?:'([^'\\\n]*)'|"([^"\\\n]*)")|[{}]""", re.S)
WORDS = re.compile(r"\\.|`|\$\{", re.S)  # a template text's next: an escaped sign, its end, an expression's start
NAME = re.compile(r"(?:app\.(?:color|media|float)|sys\.symbol)\.\w+")
VALUE = re.compile(r"\$(color|media|float):(\w+)")
MEDIA, FONTS, ELEMENT = f"{RES}/base/media", f"{RES}/rawfile/fonts", f"{RES}/base/element"
DARK_MEDIA = f"{RES}/dark/media"


def _calls(code: str) -> set[str]:
    """The references `code` calls $r with: the call's argument a text of its own, the call never inside a text or a
    comment, but inside a template text's ${...}, which is code (and may hold a template text of its own)."""
    found: set[str] = set()
    braces: list[int] = []  # for each template text whose ${...} is being read, the braces open in it
    at, words = 0, False  # words: inside a template text's own words
    while m := (WORDS if words else CODE).search(code, at):
        at, token = m.end(), m.group()
        if words:
            if token == "`":
                words = False
            elif token == "${":
                braces.append(1)
                words = False
        elif token == "`":
            words = True
        elif token in ("{", "}"):
            if braces:
                braces[-1] += 1 if token == "{" else -1
                if not braces[-1]:  # the expression's end: the template's words go on
                    braces.pop()
                    words = True
        elif token.startswith("$r(") and NAME.fullmatch(name := m.group(1) or m.group(2) or ""):
            found.add(name)
    return found


@dataclass
class App:
    """What ./migrated holds and refers to. The AI writes there and harmonify reads it outside the AI's sandbox, so it
    is read through the one walker that never follows a link (project.walk_beneath)."""
    refs: set[str] = field(default_factory=set)  # app.color.NAME, app.media.NAME, app.float.NAME, sys.symbol.NAME
    text: str = ""  # its code without comments: a font is named by its file
    have: dict[str, set[str]] = field(default_factory=lambda: {k: set() for k in KINDS})  # the resources it holds
    pictures: set[str] = field(default_factory=set)  # the SHA-256 of each SVG picture, wherever it is


def read_app(migrated: Path) -> App:
    import hashlib

    from harmonify.android.project import walk_beneath

    app, parts = App(), []
    if files.is_link(migrated):  # outside a run nothing pins the folder: one that is a link is not the project
        return app
    wanted = (lambda rel, size: rel.endswith((".ets", ".ts", ".json5", ".json", ".svg")) and size <= MAX_CODE)
    try:
        for e in walk_beneath(migrated, lambda rel: rel.rpartition("/")[2] not in SKIPPED, wanted, MAX_CODE):
            folder, _, name = e.rel.rpartition("/")
            if e.kind != "file":
                continue
            if folder == MEDIA:
                app.have["image"].add(os.path.splitext(name)[0])
            elif folder == FONTS:
                app.have["font"].add(name)
            if e.data is None:
                continue
            if name.endswith(".svg"):
                app.pictures.add(hashlib.sha256(e.data).hexdigest())
                continue
            text = e.data.decode("utf-8", "replace")
            if e.rel == f"{ELEMENT}/color.json":
                app.have["colour"] = {x["name"] for x in _named(text, "color")}
            elif e.rel == f"{ELEMENT}/float.json":
                app.have["size"] = {x["name"] for x in _named(text, "float")}
            if name.endswith((".json", ".json5")):  # a value that is the reference, never a key or a text's words
                values = (m for v in json5.strings(text) or [] if (m := VALUE.fullmatch(v)))
                app.refs |= {f"app.{m.group(1)}.{m.group(2)}" for m in values}
                continue
            app.refs |= _calls(text)
            parts.append(COMMENT.sub(lambda m: m.group(1) or " ", text))
    except (OSError, files.Replaced):  # ./migrated is gone: nothing of it counts
        return App()
    app.text = "\n".join(parts)
    return app


def pack(source: Path, migrated: Path, scope: Scope, pdf: Callable[[Path, Path, bool], bool] | None = None,
         library: bool = False, symbols: Callable[[set[str]], dict[str, bytes]] | None = None,
         fresh: bool = False) -> dict[str, int]:
    """The source's colours, sizes, images and fonts written into `migrated`'s resources under the source's names.
    `fresh`: a new project, where the template's resource of a name gives way to the source's; otherwise nothing that
    exists is replaced. `pdf`: draws an iOS PDF image as PNG (ios.pdf_image), on a Mac. `library`: only what the
    app's libraries define, for the run that has the built original by now. `symbols`: draws the SF Symbols an iOS
    app names that HarmonyOS has no symbol for as SVG (ios.sf_symbol), on a Mac. The counts written, per kind."""
    items = read(source, scope)
    if library:
        items.all = {k: i for k, i in items.all.items() if i.where == LIBRARY}
    values, have = list(items.all.values()), read_app(migrated).have
    done = {
        "colour": _merge(migrated, f"{ELEMENT}/color.json", "color", {i.name: i.value for i in values if i.kind == "colour" and i.value}, fresh),
        "dark": _merge(migrated, f"{RES}/dark/element/color.json", "color", {i.name: i.dark for i in values if i.kind == "colour" and i.value and i.dark}, fresh),
        "size": _merge(migrated, f"{ELEMENT}/float.json", "float", {i.name: i.value for i in values if i.kind == "size" and i.value}, fresh),
        "image": 0, "font": 0, "icon": 0}

    def free(stem: str) -> bool:
        """Whether a picture may be written under this name: none has it, or the new project's template gives way."""
        if stem not in have["image"]:
            return True
        for old in os.listdir(migrated / MEDIA) if fresh else ():
            if os.path.splitext(old)[0] == stem:
                files.unlink_beneath(migrated, f"{MEDIA}/{old}")
        return fresh

    for name, svg in sorted(symbols({i.name for i in values if i.kind == "icon" and not i.value}).items()) if symbols else ():
        if free(_picture(name)):
            _put(migrated, f"{MEDIA}/{_picture(name)}.svg", svg)
            done["icon"] += 1
    for item in values:
        if item.kind == "font":
            if item.path and item.name not in have["font"] and _regular(item.path, MAX_FILE):
                _put(migrated, f"{FONTS}/{item.name}", Path(item.path).read_bytes())
                done["font"] += 1
            continue
        if item.kind != "image" or item.path and not _regular(item.path, MAX_FILE):
            continue
        # the day picture, then its night one beside it under resources/dark: each of its own kind
        if item.made or item.path:
            if not free(item.name):
                continue
            ext = item.ext if item.made else os.path.splitext(item.path)[1].lower()
            _put(migrated, f"{MEDIA}/{item.name}{ext}", item.made or Path(item.path).read_bytes())
        elif item.pdf and pdf and _regular(item.pdf, MAX_FILE) and free(item.name):
            files.make_beneath(migrated, MEDIA)  # the helper writes the file itself: only the scaffold's new project
            if not pdf(Path(item.pdf), migrated / MEDIA / (item.name + ".png"), item.vector):
                continue
        else:
            continue
        done["image"] += 1
        if item.made_dark:
            _put(migrated, f"{DARK_MEDIA}/{item.name}.svg", item.made_dark)
        elif item.dark_path and _regular(item.dark_path, MAX_FILE):
            _put(migrated, f"{DARK_MEDIA}/{item.name}{os.path.splitext(item.dark_path)[1].lower()}", Path(item.dark_path).read_bytes())
        elif item.dark_pdf and pdf and _regular(item.dark_pdf, MAX_FILE):
            files.make_beneath(migrated, DARK_MEDIA)
            pdf(Path(item.dark_pdf), migrated / DARK_MEDIA / (item.name + ".png"), item.vector)
    return done


def _picture(sf_name: str) -> str:
    """The media name of an SF Symbol drawn on the Mac: star.fill -> sf_star_fill."""
    return "sf_" + harmony_name(sf_name)


FILLED = "in a tab bar, and where the code says .symbolVariant(.fill), iOS shows it filled: {} there"
MAPPED = re.compile(r"(?:sys\.symbol|app\.(?:media|color|float))\.\w+")
MAPPED_AS = re.compile(rf"used as ({MAPPED.pattern})")


def apple_icons(migrated: Path, scope: Scope, closed: dict[str, str]) -> list[str]:
    """The SF Symbols harmonify drew that the project still holds: what the customer must replace before publishing.
    One still counts under another name: its picture's bytes anywhere in the project, or its line mapped to a picture
    that is still there."""
    app, out = read_app(migrated), []
    for name, digest in scope.drawn:
        mapped = MAPPED_AS.match(closed.get(f"icon/{name}", ""))
        moved = mapped.group(1).removeprefix("app.media.") if mapped and mapped.group(1).startswith("app.media.") else ""
        if _picture(name) in app.have["image"] or digest in app.pictures or moved in app.have["image"]:
            out.append(name)
    return sorted(out)


@dataclass
class Line:
    kind: str
    name: str
    where: str
    ready: bool  # ./migrated has the resource; only its use is missing
    note: str
    use: str = ""  # an icon's picture or HarmonyOS symbol, as the code names it
    closed: str = ""  # why it is settled without that use: the AI's reason, or "used as <another name>"

    @property
    def key(self) -> str:
        return f"{self.kind}/{self.name}"


def lines(source: Path, migrated: Path, scope: Scope, closed: dict[str, str] | None = None) -> tuple[list[Line], int, App]:
    """(every line the app doesn't use, a settled one with its reason; how many it does use; the app as read). A line
    mapped to another name is settled only while the code still uses that name."""
    items, app, out, used = read(source, scope), read_app(migrated), [], 0
    for kind, name in sorted(items.used):
        item = items.all.get((kind, name))
        if item is None:  # Android's own, or a library's with no built app to read it from
            continue
        use, note, ready = "", item.note, name in app.have[kind]
        if kind == "font":
            hit = name in app.text
        elif kind == "icon":  # HarmonyOS's own symbol where it shows the same, else the picture the Mac drew of it
            picture = f"app.media.{_picture(name)}" if _picture(name) in app.have["image"] else ""
            use = f"sys.symbol.{item.value}" if item.value else picture
            fill = items.all.get((kind, name + ".fill"))
            filled = "" if fill is None else f"sys.symbol.{fill.value}" if fill.value else (
                f"app.media.{_picture(fill.name)}" if _picture(fill.name) in app.have["image"] else "")
            note = (FILLED.format(filled) if filled and filled != use else "") if use else note
            ready, hit = bool(use), bool({use, picture} - {""} & app.refs)
        else:
            hit = f"app.{REF[kind]}.{name}" in app.refs
        if hit:
            used += 1
            continue
        why = (closed or {}).get(f"{kind}/{name}", "")
        mapped = MAPPED_AS.match(why)
        out.append(Line(kind, name, item.where, ready, note, use, "" if mapped and mapped.group(1) not in app.refs else why))
    return out, used, app


def open_lines(source: Path, migrated: Path, scope: Scope, closed: dict[str, str]) -> list[Line]:
    return [x for x in lines(source, migrated, scope, closed)[0] if not x.closed]


def render(source: Path, migrated: Path, scope: Scope, closed: dict[str, str], kind: str | None = None) -> str:
    every, used, _ = lines(source, migrated, scope, closed)
    still = [x for x in every if not x.closed]
    left = [x for x in still if kind in (None, x.kind)]
    out = [f"the original uses {used + len(every)} colours, images, sizes, fonts and icons of its own: ./migrated uses {used}, "
           f"{len(every) - len(still)} closed with a reason, {len(still)} open"
           + "".join(f", {n} {k}" for k in KINDS if (n := sum(x.kind == k for x in still)))]
    for ready, title in ((True, f"open, ready under ./migrated/{RES}: use them, $r('app.color.NAME') for a colour, "
                                "app.media for an image, app.float for a size, rawfile/fonts/NAME for a font, what "
                                "is shown for an icon (a picture takes fillColor)"),
                         (False, "open, not converted: make it under this name from the source file, then use it")):
        group = [x for x in left if x.ready == ready]
        if group:
            out.append(title)
        shown = MAX_SHOWN_KIND if kind else MAX_SHOWN
        out += [printable(f"  {x.key}  {x.use + '  ' if x.use else ''}{x.where}{': ' + x.note if x.note else ''}")
                for x in group[:shown]]
        if len(group) > shown:
            out.append(f"  ... and {len(group) - shown} more" + ("" if kind else f": hmfy resources {'|'.join(KINDS)}"))
    if left:
        out.append("one you used under another name: hmfy resource map <kind>/<name> <what the code uses, e.g. "
                   "sys.symbol.NAME or app.media.NAME>")
        out.append('ones the HarmonyOS app can\'t keep: hmfy resource close <kind>/<name>[,<kind>/<name>...] "<why>"')
    return "\n".join(out)


def _module(source: Path, module: object, variant: str) -> tuple[str, tuple[str, ...]]:
    """The migrated Gradle module's folder under the source and its variant's flavours, as the project reader resolves
    them (a `projectDir` of its own too); the module's path as a folder when the build files can't be read."""
    if not isinstance(module, str):
        return "", ()
    from harmonify.android import project

    try:
        folder = project.app_modules(source)[module].resolve().relative_to(source.resolve()).as_posix()
        return folder, project.flavors(source, module, variant)
    except (KeyError, ValueError, OSError):
        return module.strip(":").replace(":", "/"), ()


def _texts(value: object, width: int) -> tuple[tuple[str, ...], ...]:
    """A record's list of `width` texts each, as a tuple; a damaged one as nothing."""
    rows = value if isinstance(value, list) else []
    return tuple(tuple(r) for r in rows if isinstance(r, list) and len(r) == width and all(isinstance(x, str) for x in r))


def scope(source: Path, record: dict, apk: Path | None = None) -> Scope:
    """The app a migration's record names. Android: its variant, what its libraries define as the record lists it,
    and the built original where `apk` is one to read that from. iOS: the files its own Xcode target builds (every
    file for a project this can't read or a record without the target) and the SF Symbols harmonify drew."""
    if record.get("source_platform") != "ios":
        variant = record.get("variant")
        variant = variant if isinstance(variant, str) else ""
        module_dir, flavours = _module(source, record.get("module"), variant)
        return Scope(apk=apk if apk is not None and apk.is_file() else None, variant=variant, flavours=flavours,
                     module_dir=module_dir, library=_texts(record.get("library_resources"), 3))  # type: ignore[arg-type]
    drawn, target = _texts(record.get("sf_symbols"), 2), record.get("target")
    if not (isinstance(target, list) and len(target) == 2 and all(isinstance(x, str) for x in target)):
        return Scope(ios=True, drawn=drawn)  # type: ignore[arg-type]
    from harmonify.ios import anchors

    try:
        return Scope(True, anchors._membership(source, target[0], target[1])[0], drawn=drawn)  # type: ignore[arg-type]
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError, OSError):  # an odd or damaged one
        return Scope(ios=True, drawn=drawn)  # type: ignore[arg-type]


def _scope() -> tuple[Path, Path, Scope]:
    """The command's source, app and scope, from the migration's record (it runs in harmonify). A migration harmonify
    converted nothing for (one made before this, or the customer's own HarmonyOS project) has nothing to list."""
    from harmonify.migration import layout

    from .settings import APP, DATA

    record, source = layout.open(DATA.parent)[1], APP.parent / "source"
    if "resources" not in record:
        print("harmonify converted no resources for this migration: nothing to list or settle")
        sys.exit(0)
    return source, APP, scope(source, record)


def closed_lines(data: dict) -> dict[str, str]:
    c = data.get("resources")
    return {k: v for k, v in c.items() if isinstance(k, str) and isinstance(v, str)} if isinstance(c, dict) else {}


def blocker(source: Path, migrated: Path, scope: Scope, data: dict) -> str:
    """Why the run can't be done yet, "" when every line is used or closed."""
    n = len(open_lines(source, migrated, scope, closed_lines(data)))
    return f"{n} of the original's colours, images, sizes, fonts or icons aren't used by ./migrated yet: run hmfy resources" if n else ""


def resources_cmd(a: list[str]) -> None:
    from harmonify.migration import features

    from .settings import DATA

    if len(a) > 1 or a and a[0] not in KINDS:
        sys.exit(f"usage: hmfy resources [{'|'.join(KINDS)}]")
    source, app, which = _scope()
    print(render(source, app, which, closed_lines(features.load(DATA)), a[0] if a else None))


def map_refusal(line: Line, target: str, why: str) -> str:
    """Why a line can't be mapped to `target` as asked, "" when it can. An icon no HarmonyOS symbol is known to show
    takes a picture of the app's own freely; another symbol only with the reason it shows the same thing."""
    if line.kind == "icon" and not line.ready and target.startswith("sys.symbol.") and len(why) < 10:
        return (f"no HarmonyOS symbol is known to show {line.name}: draw your own picture and map app.media.NAME, or, "
                f"if {target} shows the same thing, say so: hmfy resource map {line.key} {target} \"<why>\"")
    return ""


def resource_cmd(a: list[str]) -> None:
    from harmonify.migration import features

    from .settings import DATA

    usage = ('usage: hmfy resource close <kind>/<name>[,<kind>/<name>...] "<why the HarmonyOS app can\'t keep them>" | '
             "hmfy resource map <kind>/<name> <sys.symbol.NAME | app.media.NAME | app.color.NAME | app.float.NAME> "
             '["<why it shows the same thing>"]')
    if len(a) < 3 or a[0] not in ("close", "map"):
        sys.exit(usage)
    source, app, which = _scope()
    left, _, read_now = lines(source, app, which, closed_lines(features.load(DATA)))
    still = {x.key: x for x in left if not x.closed}
    keys = [k for k in a[1].split(",") if k] if a[0] == "close" else [a[1]]
    if not keys or (unknown := [k for k in keys if k not in still]):
        sys.exit(printable(f"hmfy resource: not an open line of hmfy resources: {', '.join(unknown[:5]) or a[1]}"))
    if a[0] == "map":
        if not MAPPED.fullmatch(a[2]):
            sys.exit(usage)
        if a[2] not in read_now.refs:
            sys.exit(f"hmfy resource: ./migrated doesn't use {a[2]} yet")
        said = " ".join(a[3:]).strip()
        if refusal := map_refusal(still[keys[0]], a[2], said):
            sys.exit(f"hmfy resource: {refusal}")
        why = f"used as {a[2]}" + (f": {said}" if said else "")
    elif len(why := " ".join(a[2:]).strip()) < 10:
        sys.exit(usage)
    with features.edit(DATA) as d:
        d.setdefault("resources", {}).update(dict.fromkeys(keys, why[:300]))
    print(f"closed {len(keys)}" if len(keys) > 1 else f"closed {keys[0]}")
