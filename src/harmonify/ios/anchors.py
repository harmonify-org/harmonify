"""The user-facing places ("anchors") of an iOS app's source, in the Android scanner's output (harmonify.android.
anchors): SwiftUI views and view controllers as screens; entries, handlers, settings, io, permissions,
notifications and messages in Swift, Objective-C, storyboards, Info.plist, Settings.bundle and the build settings.

Stdlib only, and the same rules as Android's: the source is data (nothing run, no link followed), comments and string
contents are blanked before matching (offsets and lines kept), and the same source gives the same bytes.

Run as `python -I -m harmonify.ios.anchors <source>`: prints `extract(source)` as JSON (harmonify.migration.anchors
runs it so in a child it kills at its time limit)."""

from __future__ import annotations

import bisect
import json
import os
import posixpath
import re
import sys
from array import array
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from harmonify.android import anchors as android
from harmonify.android.anchors import (ATTR, BRACKET, KINDS, VERSION, XML_TAG, _check, _clean, _name, _path, _read,
                                       blank_code, blank_xml)

MAX_FILES, MAX_TOTAL_CHARS = android.MAX_FILES, android.MAX_TOTAL_CHARS
MAX_KEPT_BYTES = 64 << 20  # a big app's project.pbxproj or storyboard runs past MAX_FILE_BYTES; its key lines are kept
MAX_PROJECT_BYTES = 16 << 20  # past it the whole source is scanned: parsing a huge project file can run out of memory
KEPT = {"project.pbxproj": b"INFOPLIST_KEY_", ".storyboard": b"customClass=", ".xib": b"customClass="}
SKIP_DIRS = {"Pods", "Carthage", "build", "DerivedData", ".build", ".git", ".swiftpm", "SourcePackages", "xcuserdata",
             "node_modules", "Preview Content", "Vendor", "ThirdParty", "External", "Specs", "UnitTest"}
CODE = (".swift", ".m", ".mm", ".h")
KEYWORDS = {"func", "var", "let", "subscript", "init", "case", "protocol", "where"}
SWIFT_TOKEN = re.compile(r'//|/\*|(?<!#)(#++)("""|")|"""|"')  # a # run read once, never backtracked
SWIFT_IMPORT = re.compile(r"(?m)^[ \t]*(?:@\w+[ \t]+)*import[ \t]+(?:(?:struct|class|enum|protocol|typealias|func|var|let)"
                          r"[ \t]+)?(\w+)")  # `@testable import HomeFeature`, `import struct Core.Money`: the module
IMPORT_LINE = re.compile(r"(?m)^[ \t]*import\b[^\n]*")  # never Android's package line: Swift's `package struct X`

# shortcut: regexes over blanked code, a bracket pair at a time, no types; a key through a constant, a handler named
# in a storyboard only, or a call split before its `(` is missed. A parser if that matters.
SWIFT_TYPE = re.compile(r"\b(class|struct|enum|actor|extension)[ \t]+([A-Za-z_][\w.]{0,200})")
OBJC_TYPE = re.compile(r"@(interface|implementation)[ \t]+(\w+)[ \t]*(?::[ \t]*(\w+))?")
SWIFT_FUNC = re.compile(r"\bfunc[ \t]+([^\s(<]{1,200})|(?<![\w.])(init)[?!]?(?=[ \t]*[(<])")
FUNC_BODY = re.compile(r"[^{};\n]{0,300}(?:\n[ \t]*where\b[^{};\n]{0,300})?\n?[ \t]*\{")
OBJC_METHOD = re.compile(r"(?m)^[ \t]*[-+][ \t]*\(([^()\n]{0,200})\)[ \t]*(\w+)")
VC_BASE = re.compile(r"\w*ViewController|UITabBarController|UIHostingController|QLPreviewController")  # a library's too
CREATED = re.compile(r"\b([A-Z]\w*)(?:\.init)?[ \t]*\(|\[[ \t]*([A-Z]\w*)[ \t]+(?:alloc|new)\b")  # Name(, [Name alloc]
OBJC_DECLARED = re.compile(r"@(?:interface|implementation)[ \t]+\Z")  # @interface Name (): no Name made
PROTOCOL = re.compile(r"\bprotocol[ \t]+(\w+)[ \t]*:([^{;}]{0,500})\{")
REPRESENTABLE = {"UIViewRepresentable", "UIViewControllerRepresentable"}
VIEW_BASES = {"View"} | REPRESENTABLE  # a SwiftUI view, one wrapping UIKit too
HOSTED = re.compile(r"\bUIHostingController[ \t]*<[ \t]*((?:\w+\.)*\w+)")  # its root view's type
VIEW_PARAM = re.compile(r"\b(\w+)\s*:\s*(?:[\w.]+\s*&\s*)*(?:SwiftUI\.)?View\b")  # <Content: View>, where Content: SwiftUI.View
TYPE_PARAMS = re.compile(r"\w+[ \t]+\w+[ \t]*<([^<>{]*(?:<[^<>{]*>[^<>{]*)*)>")  # class Host<Content: View>
TYPE_ARGS = r"[ \t]*<[^(){}\n]{0,200}?>[ \t]*(?=\()"  # Host<Root>(rootView:)
VIEW_TYPE_ARGS = re.compile(r"<[^(){}\n]{0,200}?>(?=[ \t]*(?:\(|\.init\b))")  # DetailView<Header>(, <Header>.init(
MAKE = re.compile(r"makeUI(?:View|ViewController)")
RETURNS = re.compile(r"->[ \t]*((?:\w+\.)*\w+)")

HANDLER = re.compile(r"\b(Button|NavigationLink|Toggle|Picker|TextField|SecureField|Menu|Link|Slider|Stepper|DatePicker|"
                     r"ColorPicker|EditButton)[ \t]*(?=[({])|"
                     r"\.(onTapGesture|onLongPressGesture|swipeActions|contextMenu|onSubmit|refreshable|onDelete|onMove|"
                     r"searchable|gesture|simultaneousGesture|highPriorityGesture)\b[ \t]*(?=[({])")
TYPE_POSITION = re.compile(r"(?:\b(?:struct|class|enum|actor|extension|protocol|typealias)|->)[ \t]*\Z")
IB_ACTION = re.compile(r"@IBAction\b(?:[ \t\n]+(?:@\w+|private|fileprivate|internal|public|open|final|override)){0,6}"
                       r"[ \t\n]+func\b")
SELECTOR = re.compile(r"\baction:[ \t]*(?:#selector|@selector)[ \t]*\([ \t]*([\w.]{1,200})")  # targets, bar items, gestures
# delegate methods the user acts through, named in the method's own header (never a call of one): a name, or the one
# function whose header has it
DELEGATE = re.compile(r"\bdidSelect(Row|Item)At(?:IndexPath)?\b|\b(textFieldShouldReturn|searchBarSearchButtonClicked)\b|"
                      r"\b(textDidChange|commit(?:EditingStyle)?)\b")
DELEGATE_OF = {"textDidChange": ("searchBar", "searchBarTextDidChange"), "commit": ("tableView", "commitForRowAt"),
               "commitEditingStyle": ("tableView", "commitForRowAt")}
UI_ACTION = re.compile(r"\b(?:UIAction|UIContextualAction)[ \t]*(?=[({])|\bUIContextualAction[ \t]+contextualActionWith|"
                       r"\baddAction[ \t]*(?=\((?![ \t\n]*UIAction\b))")
LABEL_VIEW = re.compile(r"\b(?:Text|Label)[ \t]*\([ \t\n]*\"")
LABELED_CLOSURE = re.compile(r"[ \t\n]*\w+[ \t]*:[ \t]*\{")
APP_STORAGE = re.compile(r"@AppStorage\s*(?=\()")
FUNC_BEFORE = re.compile(r"\bfunc[ \t]+\Z")
EXTENSION_BEFORE = re.compile(r"\bextension[ \t]+\Z")
FOR_KEY = re.compile(r"\b(?:for|(?:bool|integer|float|double|object|string|array|dictionary|data|URL|stringArray)For)"
                     r"Key:\s*")
DEFAULTS = re.compile(r"(?i)defaults")  # in a call's receiver: UserDefaults.standard, self.defaults, [NSUserDefaults ...]
DEFAULTS_NAME = re.compile(r"\b(\w+)[ \t]*(?::|=)[ \t]*UserDefaults\b|\bNSUserDefaults[ \t]*\*[ \t]*(\w+)")
METHOD_END = re.compile(r"\.\s*\w+\s*\Z")
CHAIN = re.compile(r"[A-Za-z_][\w.]*")  # an Objective-C receiver: self.store, _store, defaults
KEY_ARG = re.compile(r"@?\"([^\"\n]{1,200})\"|([A-Za-z_][\w.]{0,200})")
# io, notify and message are calls: a type only named (a property's, a parameter's, an extension's) is none. io is
# Android's: share, pickers, mail and message compose, a link opened, the pasteboard, print, file import and export;
# networking, files and the database are no unit on either platform
SYSTEM_CONTROLLERS = (r"UIActivityViewController|PHPickerViewController|UIImagePickerController|MFMailComposeViewController|"
                      r"MFMessageComposeViewController|UIDocumentPickerViewController|SFSafariViewController|"
                      r"CNContactPickerViewController")
# a make function's body as _wraps reads it: brackets, statement ends, func, `return X`, `let x: T = Y` (200 chars)
MAKE_TOKEN = re.compile(r"[{}();\n]|\b(?:func|case|default)\b|\breturn\s++\(?\s*+([\w.]+)|"
                        r"\b(?:let|var)[ \t]+(\w+)[ \t]*(?::[ \t]*([\w.]++)[^=\n{};]{0,200})?=[ \t]*([\w.]+)")
FLOW = re.compile(r"\s*(?:if|else|guard|switch|for|while|repeat|do|catch)\b")  # a block of the function's own code
FIRST_WORD = re.compile(r"\s*([\w.]+)")  # a one-expression body's
GUARD, BLANK, UNKNOWN, ELSE = (re.compile(r"\s*guard\b"), re.compile(r"\s*"), re.compile(r"@unknown\s+"),
                               re.compile(r"else\b"))
ELSE_BEFORE = re.compile(r"\belse\s*\Z")  # a guard's block opens after its else
# after a `}` that closed a closure in a condition: the condition goes on (its call `}(`, `}[0]`, `,`, an operator, the
# block's `{` on that line), or on the next line `,`/`.`/the block's `{` (one not called: `{ ... }()` is a statement)
CONDITION_GOES_ON, NEXT_BRACE = (re.compile(r"[ \t]*(?:[(\[,.?&|=!<>+\-*/%{]|(?:as|is)\b)|\s*[,.]"),
                                 re.compile(r"\s*\{"))
CALLED = re.compile(r"[ \t]*\(")  # a block's `}` followed by its call on that line
PLAIN_ELSE = re.compile(r"\s*else\s*\Z")  # `else {` always opens its branch
IO = re.compile(
    rf"\b(?:{SYSTEM_CONTROLLERS}|ShareLink|PhotosPicker)(?:\s*[({{]|\s*\.\s*init\b|[?!]?[ \t]*=[ \t]*\.init\b|"
    r"\s+(?:alloc|new)\b)|\.photosPicker\s*\(|"
    r"\bUIApplication\s*\.\s*shared\s*\.\s*open\s*\(|\bopenURL\s*\(|\bopenURL:|"  # a call: see _Run.a_call
    r"\bUIPasteboard\s*\.\s*general\b|"
    r"\bgeneralPasteboard\b|\bUIPrintInteractionController\s*\.\s*shared\b|\.file(?:Importer|Exporter)\s*\(")
PERMISSION = re.compile(r"\b(request\w{0,40}Authorization|requestAccess|requestRecordPermission)\b")
NOTIFY = re.compile(r"\bUNUserNotificationCenter\s*\.\s*current\b|\bcurrentNotificationCenter\b|"
                    r"\b(?:UNMutableNotificationContent|UNNotificationRequest)(?:[ \t]*\(|[ \t]+alloc\b)|"
                    r"\bUNNotificationRequest[ \t]+requestWith")
MESSAGE = re.compile(r"\.(?:alert|confirmationDialog)[ \t]*(?=\()|\bUIAlertController(?=[ \t]*\(|[ \t]+alertControllerWith)")
MAIN = re.compile(r"@(?:main|UIApplicationMain)\b|\bUIApplicationMain[ \t]*\(")
TYPE_NAME = re.compile(r"\b(?:struct|class|enum|actor)[ \t]+(\w+)")
PREVIEW = re.compile(r"#Preview\b")
NAV = re.compile(rf"\b(NavigationLink|TabView|WindowGroup|UIHostingController)(?:[ \t]*(?=[({{])|{TYPE_ARGS})|"
                 r"\.(?:navigationDestination|sheet|fullScreenCover|popover)[ \t]*(?=[({])")  # what shows a view as a screen
TITLE = re.compile(r"\.navigation(?:Bar)?Title\b")
QUAL_LEVELS = 4  # two types sharing a name 4 levels down are told apart; deeper ones merge
FIXED_ROOT = re.compile(r"[ \t]*<[ \t]*((?:\w+\.)*\w+)[ \t]*>")  # BaseHost<HomeView>: its fixed root view
QUALIFIER = re.compile(r"([A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*)\.\Z")  # the Accounts. before a name
TAB_ITEM = re.compile(r"\.tabItem[ \t]*(?=\{)")
LABEL_PART = re.compile(r"[(,}]\s*label\s*:(?!:)\s*")  # a label: argument or trailing closure, never let label:
ARG_LABEL = re.compile(r"\s*(\w+)\s*:(?!:)")
RECEIVER_REACH = 300  # how far back a call's receiver is read
LABEL_REACH = 2000  # how far into a control's last part its Text or Label is looked for

PLIST_USAGE = re.compile(r"<key>[ \t]*(NS\w{1,80}UsageDescription)[ \t]*</key>\s{0,200}<string>([^<]{0,2000})</string>")
PLIST_SCHEMES = re.compile(r"<key>[ \t]*CFBundleURLSchemes[ \t]*</key>")
PLIST_DOC = re.compile(r"<key>[ \t]*CFBundleTypeName[ \t]*</key>\s{0,200}<string>([^<]{1,200})</string>")
PLIST_STRING = re.compile(r"<string>([^<]{1,200})</string>")
PBX_TOKEN = re.compile(r'\s+|/\*.*?\*/|//[^\n]*|"((?:[^"\\]++|\\.)*+)"|((?:[\w$:.+\-]++|/(?![/*]))++)|([{}()=;,])', re.S)
PBX_ESCAPE = re.compile(r"\\(U[0-9A-Fa-f]{4}|.)", re.S)
XCCONFIG_PLIST = re.compile(r"(?m)^[ \t]*INFOPLIST_FILE[ \t]*=[ \t]*([^\r\n]*?)[ \t]*(?://[^\r\n]*)?\r?$")
LINKED = re.compile(r"com\.apple\.product-type\.(?:framework|library)")  # a target the app links: the app's own code
PBX_USAGE = re.compile(r"\bINFOPLIST_KEY_(NS\w{1,80}UsageDescription)[ \t]*=[ \t]*(\"(?:[^\"\\\n]|\\.){0,2000}\"|"
                       r"[^;\n]{0,2000});")


def _plist_value(key: str) -> re.Pattern:
    return re.compile(rf"<key>[ \t]*{key}[ \t]*</key>\s{{0,200}}<string>([^<]{{1,200}})</string>")


SETTING_KEY, SETTING_TITLE = _plist_value("Key"), _plist_value("Title")
EXTENSION_POINT = _plist_value("NSExtensionPointIdentifier")
WIDGET_POINTS = {"com.apple.widgetkit-extension", "com.apple.widget-extension"}  # WidgetKit's; a Today widget's


def _skipped(parent: PurePosixPath, name: str) -> bool:
    # XCTest targets (FooUITests), vendored SDKs and resource bundles (a library's, like Pods), playgrounds
    return name in SKIP_DIRS or name.endswith(("Tests", ".xcassets", ".xcworkspace", ".framework", ".xcframework",
                                               ".playground")) or (name.endswith(".bundle") and name != "Settings.bundle")


def _wanted(parent: PurePosixPath, name: str) -> bool:
    return name.endswith(CODE + (".storyboard", ".xib")) or name == "Info.plist" or name.endswith("-Info.plist") \
        or name == "project.pbxproj" or (parent.name == "Settings.bundle" and name.endswith(".plist"))


def _walk(source: Path, deadline: float | None = None):
    return android._walk(source, deadline, _skipped, _wanted, None)  # each read keeps to its own budget


def _bytes(path: Path) -> bytes | None:
    """The file's bytes, never through a link; None for one past MAX_KEPT_BYTES or that can't be read."""
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0))
        with os.fdopen(fd, "rb") as f:
            data = f.read(MAX_KEPT_BYTES + 1)
    except OSError:
        return None
    return data if len(data) <= MAX_KEPT_BYTES else None


def _kept_lines(path: Path, keep: bytes) -> str | None:
    """The file's lines holding `keep`, every other line blank (lines kept): a project file's INFOPLIST_KEY_ lines
    (PBX_USAGE is all it is read for), a storyboard's or XIB's customClass lines (its scenes). None for one past
    MAX_KEPT_BYTES or that can't be read; no more than that is ever read, a file with no newline too."""
    if (data := _bytes(path)) is None:
        return None
    kept, done = bytearray(), 0  # from each `keep` to its line's ends, the newlines between: never once per line
    while (i := data.find(keep, done)) >= 0:
        start = data.rfind(b"\n", done, i) + 1 or done
        end = data.find(b"\n", i) + 1 or len(data)
        kept += b"\n" * data.count(b"\n", done, start) + data[start:end]
        done = end
    kept += b"\n" * data.count(b"\n", done)
    return kept.decode("utf-8", "replace").replace("\r\n", "\n").replace("\r", "\n")


def _pbx(text: str) -> tuple[dict, dict[str, tuple[int, int]]]:
    """project.pbxproj's property list (Xcode's old-style one) and where each entry holding a dict starts and ends in
    `text`, by its key (an object's ID). ValueError for one this can't read."""
    toks, at = [], 0
    for m in PBX_TOKEN.finditer(text):
        if m.start() != at:
            raise ValueError(f"no plist token at {at}")
        at = m.end()
        if m.lastindex:
            toks.append((m.lastindex, m.group(m.lastindex), m.start()))
    if at != len(text):
        raise ValueError(f"no plist token at {at}")
    toks.append((3, "", len(text)))
    spans: dict[str, tuple[int, int]] = {}
    i = 0

    def take(punct: str) -> None:
        nonlocal i
        if toks[i][0] != 3 or toks[i][1] != punct:
            raise ValueError(f"no {punct} at {toks[i][2]}")
        i += 1

    def value() -> object:
        nonlocal i
        kind, tok, _ = toks[i]
        i += 1
        if kind == 1:
            return PBX_ESCAPE.sub(lambda m: chr(int(m.group(1)[1:], 16)) if len(m.group(1)) > 1
                                  else {"n": "\n", "t": "\t"}.get(m.group(1), m.group(1)), tok)
        if kind == 2:
            return tok
        if tok == "(":
            out = []
            while toks[i][1] != ")" or toks[i][0] != 3:
                out.append(value())
                if toks[i][1] != ")":
                    take(",")
            i += 1
            return out
        if tok != "{":
            raise ValueError(f"no plist value at {toks[i - 1][2]}")
        out = {}
        while toks[i][1] != "}" or toks[i][0] != 3:
            key = value()
            take("=")
            start = toks[i][2]
            out[key] = value()
            if isinstance(out[key], dict):
                spans[key] = start, toks[i - 1][2] + 1
            take(";")
        i += 1
        return out

    got = value()
    if not isinstance(got, dict):
        raise ValueError("no plist dict")
    return got, spans


def _under(rel: str, paths: set[str]) -> bool:
    """Whether `rel` or a folder it is in is one of `paths` (casefolded: Xcode's on macOS's case-insensitive disk)."""
    p = rel.casefold()
    while p not in paths:
        if p == ".":
            return False
        p = posixpath.dirname(p) or "."
    return True


def _membership(source: Path, project: str, name: str) -> tuple[Callable[[str], bool], list[tuple[int, int]]]:
    """Which files of `source` the app target `name` of the Xcode project `project` (relative to `source`) builds, as
    project.pbxproj says, and the lines of the project file holding another target's build settings (first, past the
    last). A file is the app's when the app, a widget extension it embeds or a framework or library of the project
    they link builds it, or no target does (a header, a Swift package's file); never one only another target builds (a
    Watch app's, a share extension's). Read from classic build phases, Xcode 16's synchronized folders and their
    exceptions (a file of one target's folder built in another too, or not in its own) and each target's
    INFOPLIST_FILE, set in its build settings or the .xcconfig they're based on. Raises (OSError, ValueError, ...) for
    a project file this can't read, one past MAX_PROJECT_BYTES or no such target."""
    path = source / project / "project.pbxproj"
    if (data := _bytes(path)) is None or len(data) > MAX_PROJECT_BYTES:
        raise OSError(f"{path} couldn't be read or is past {MAX_PROJECT_BYTES} bytes")
    text = data.decode("utf-8", "replace")
    plist, spans = _pbx(text)
    objs: dict[str, dict] = plist["objects"]
    root = objs[plist["rootObject"]]
    parent = {c: k for k, o in objs.items() for c in o.get("children", ())}
    top = posixpath.normpath(posixpath.join(posixpath.dirname(project), root.get("projectDirPath") or ""))
    resolved: dict[str, str | None] = {}

    def where(k: str) -> str | None:  # an object's path in `source`; None for one outside it
        if k not in resolved:
            o, tree = objs[k], objs[k].get("sourceTree")
            base = (where(parent[k]) if k in parent else top) if tree == "<group>" else top if tree == "SOURCE_ROOT" \
                else None  # a product's, the SDK's, an absolute path: none in the source
            p = posixpath.normpath(posixpath.join(base, o.get("path", ""))) if base is not None else None
            resolved[k] = None if p is None or p == ".." or p.startswith("../") else p
        return resolved[k]

    def folded(paths) -> set[str]:
        return {p.casefold() for p in paths if p is not None}

    def listed(base: str, p: str) -> list[str]:  # an exception's path; /Localized/Dir/Name: each Dir/<lang>.lproj/Name
        if not p.startswith("/Localized/"):
            return [posixpath.join(base, p)]
        folder, _, name = p.removeprefix("/Localized/").rpartition("/")
        try:
            langs = [e.name for e in os.scandir(source / base / folder) if e.name.endswith(".lproj")]
        except OSError:
            langs = []
        return [posixpath.join(base, folder, lang, name) for lang in langs]

    def contents(p: str | None) -> str:  # a file of the source's; "" for one outside it or that can't be read
        return "" if p is None or p == ".." or p.startswith(("../", "/")) else \
            (_bytes(source / p) or b"").decode("utf-8", "replace")

    def plist_file(c: str) -> str | None:  # a configuration's INFOPLIST_FILE, else its .xcconfig's (no #include read)
        o = objs[c]
        if "INFOPLIST_FILE" in o.get("buildSettings", {}):
            return o["buildSettings"]["INFOPLIST_FILE"]
        if "baseConfigurationReference" in o:
            conf = where(o["baseConfigurationReference"])
        elif (anchor := o.get("baseConfigurationReferenceAnchor")) and (d := where(anchor)) is not None:  # Xcode 16's
            conf = posixpath.normpath(posixpath.join(d, o.get("baseConfigurationReferenceRelativePath", "")))
        else:
            return None
        return (XCCONFIG_PLIST.findall(contents(conf)) or [None])[-1]  # the last one set wins

    targets = {k: objs[k] for k in root["targets"]}
    built = {k: [objs[b] for phase in t.get("buildPhases", ()) for b in objs[phase].get("files", ())]
             for k, t in targets.items()}
    configs = {k: objs[t["buildConfigurationList"]]["buildConfigurations"] for k, t in targets.items()}
    files, folders, out, plists = {}, {}, {}, {}
    for k, t in targets.items():
        refs = [b["fileRef"] for b in built[k] if "fileRef" in b]
        paths = [where(r) for r in refs if "path" in objs[r]] + [  # a localized storyboard: its variant group's files
            where(c) for r in refs for c in objs[r].get("children", ())]
        plists[k] = []
        for setting in {plist_file(c) for c in configs[k]} - {None, ""}:
            p = re.sub(r"^\$[({](?:SRCROOT|PROJECT_DIR)[)}]/", "", setting.replace("$(TARGET_NAME)", t["name"]))
            plists[k].append(None if "$" in p else posixpath.normpath(posixpath.join(top, p)))
        files[k], out[k] = folded(paths + plists[k]), set()
        folders[k] = folded(where(g) for g in t.get("fileSystemSynchronizedGroups", ()))
    for g, o in objs.items():
        for e in [objs[e] for e in o.get("exceptions", ())]:
            if e.get("isa") == "PBXFileSystemSynchronizedBuildFileExceptionSet" and e.get("target") in targets \
                    and (base := where(g)) is not None:  # in the folder's own target: left out of it; else added
                own = g in targets[e["target"]].get("fileSystemSynchronizedGroups", ())
                (out if own else files)[e["target"]].update(folded(q for p in e.get("membershipExceptions", ())
                                                                   for q in listed(base, p)))
    products = {t.get("productReference"): k for k, t in targets.items()}
    [app] = [k for k, t in targets.items() if t.get("name") == name]

    def widget(k: str) -> bool:  # a target whose Info.plist names a widget's extension point
        return any((m := EXTENSION_POINT.search(contents(p))) and m.group(1).strip() in WIDGET_POINTS for p in plists[k])

    ours, todo = set(), [app]
    while todo:  # the app, the widgets it embeds, and down the frameworks and libraries they depend on or link
        if (k := todo.pop()) not in ours:
            ours.add(k)
            near = [objs[d].get("target") for d in targets[k].get("dependencies", ())] + \
                [products.get(b.get("fileRef")) for b in built[k]]
            todo += [n for n in near if n in targets and (LINKED.match(targets[n].get("productType", "")) or widget(n))]
    others = set().union(*(files[k] | folders[k] for k in targets if k not in ours))

    def kept(rel: str) -> bool:
        return any(_under(rel, files[k]) or _under(rel, folders[k]) and not _under(rel, out[k]) for k in ours) \
            or not _under(rel, others)

    lines = [(text.count("\n", 0, a), text.count("\n", 0, b) + 1) for k in targets if k not in ours
             for c in configs[k] if c in spans for a, b in [spans[c]]]
    return kept, lines


def is_ios(source: Path, deadline: float | None = None) -> bool:
    """Swift, a storyboard or XIB, or an Xcode project somewhere under the tree (outside Pods and tests): C and
    Objective-C sources alone are any C library's too. TimeoutError past `deadline`."""
    return any(rel.endswith((".swift", ".storyboard", ".xib", "project.pbxproj")) for rel, _ in _walk(source, deadline))


def _blank_swift(text: str) -> str:
    """blank_code for Swift: its comments nest, and a raw string (#"..."#, ##\"\"\"...\"\"\"##) is blanked too, up to
    its own closing quote and hashes."""
    out, last, i, n = [], 0, 0, len(text)
    while (m := SWIFT_TOKEN.search(text, i)) is not None:
        a, tok = m.start(), m.group()
        if m.group(1):  # a raw string: its text kept from the quote after the hashes
            close = m.group(2) + m.group(1)
            s = m.end()
            e = text.find(close, s)
            e = n if e < 0 else e
            i = min(n, e + len(close))
        elif tok == "//":
            e = text.find("\n", a)
            s, e = a, n if e < 0 else e
            i = e
        elif tok == "/*":
            s, e = a, android._comment_end(text, a, True)
            i = e
        elif tok == '"""':
            e = text.find('"""', a + 3)
            if e < 0:
                s, e, i = a + 3, n, n
            else:
                while text.startswith('"', e + 3):
                    e += 1
                s, i = a + 3, e + 3
        else:
            s, e = a + 1, android._string_end(text, a + 1, True)
            i = min(e + 1, n)
        out += [text[last:s], android._spaces(text[s:e])]
        last = e
    out.append(text[last:])
    return IMPORT_LINE.sub(lambda m: android._spaces(m.group()), "".join(out))


class _File:
    def __init__(self, rel: str, text: str):
        self.rel, self.text = rel, text
        self.is_code = rel.endswith(CODE)
        self.swift = rel.endswith(".swift")
        self.code = (_blank_swift(text) if self.swift else blank_code(text, False, IMPORT_LINE)) if self.is_code \
            else blank_xml(text)
        self.nl = array("I", [0])  # the newlines before each 4 KB block: not one entry per line (64 MB storyboards)
        for i in range(0, len(text), 4096):
            self.nl.append(self.nl[-1] + text.count("\n", i, i + 4096))
        self.pairs: dict[int, int] = {}
        self.calls: _Nest | None = None  # the calls' spans, and the names bound to UserDefaults: Run.on_defaults
        self.defaults: set[str] = set()
        self.opens: dict[int, int] = {}
        self.receivers: dict[int, bool] = {}
        if self.is_code:
            stacks, closing = {"(": [], "{": [], "[": []}, {")": "(", "}": "{", "]": "["}
            for m in BRACKET.finditer(self.code):
                c = m.group()
                if c in stacks:
                    stacks[c].append(m.start())
                elif stacks[closing[c]]:
                    self.pairs[stacks[closing[c]].pop()] = m.start()

    def line(self, pos: int) -> int:
        b = min(max(pos, 0) >> 12, len(self.nl) - 1)
        return self.nl[b] + self.text.count("\n", b << 12, pos) + 1

    def close(self, i: int) -> int:
        return self.pairs.get(i, i)

    def string(self, a: int, b: int) -> str:
        """The first string literal in code[a:b] (its text: the code has it blanked), "" for none."""
        i = self.code.find('"', a, b)
        j = self.code.find('"', i + 1, b + 1) if i >= 0 else -1
        return _clean(self.text[i + 1:j]) if j > i else ""

    def call_end(self, i: int) -> int:
        """The end of a call whose name ends at i: its arguments, then its trailing closures (`} label: {` too)."""
        return self.call_span(i)[0]

    def call_span(self, i: int) -> tuple[int, int]:
        """call_end, and where the call's last part opens: its last trailing closure, else its arguments (i for
        neither). A control's label is in it: `Button { } label: { Label }`, `Button(action:) { Text }`."""
        code, end, last = self.code, i - 1, i
        j = android._skip_ws(code, i, newlines=False)
        if code[j:j + 1] == "(" and self.close(j) != j:
            end, last = self.close(j), j
            j = end + 1
        while True:
            k = android._skip_ws(code, j, newlines=False)
            if code[k:k + 1] != "{" and (m := LABELED_CLOSURE.match(code, j)) and end >= i:
                k = m.end() - 1
            if code[k:k + 1] != "{" or self.close(k) == k:
                return max(end, i), last
            end, last = self.close(k), k
            j = end + 1

    def expr_end(self, i: int, known: dict[int, int] | None = None) -> int:
        """The end of the argument expression starting at i: the first `,` or closing bracket outside brackets. The
        end depends on the start alone, so a walk reaching a start in `known` takes its end (each character once)."""
        code, k = self.code, i
        while k < len(code) and code[k] not in ",)]};":
            if known and k != i and k in known:
                return known[k]
            k = self.close(k) + 1 if code[k] in "([{" and self.close(k) != k else k + 1
        return k

    def args(self, j: int) -> list[tuple[str, int, int]]:
        """The top-level arguments of the parenthesis at j: (label or "", start, end), nested brackets jumped over, so
        nested calls read each character once."""
        code, end, out, i = self.code, self.close(j), [], j + 1
        while i < end:
            m = ARG_LABEL.match(code, i)
            k = start = m.end() if m else i
            while k < end and code[k] != ",":
                k = self.close(k) + 1 if code[k] in "([{" else k + 1
            out.append((m.group(1) if m else "", start, k))
            i = k + 1
        return out


@dataclass(eq=False)
class Decl:
    kind: str  # class, struct, enum, actor, extension, interface, implementation, func
    name: str
    src: _File  # named as android._Spans reads it
    start: int
    end: int
    supers: tuple[str, ...] = ()
    action: bool = False  # an Objective-C method returning IBAction
    qual: str = ""  # a Swift type's name with its enclosing types' (Accounts.Screen); an extension's as written


@dataclass(eq=False)
class Site:
    kind: str
    f: _File
    pos: int
    end: int
    name: str
    label: str = ""
    key: str = ""  # sites with one key are one unit: the first, labelled by the first that has a label
    screen: str = "shared"


def _supers(header: str) -> tuple[str, ...]:
    for _ in range(8):
        cut = re.sub(r"<[^<>]*>", "", header)
        if cut == header:
            break
        header = cut
    return tuple(w.rsplit(".", 1)[-1] for w in re.findall(r"[A-Za-z_][\w.]*", header.split(" where ")[0]))


def _decls(f: _File) -> list[Decl]:
    code, out = f.code, []
    if f.swift:
        for m in SWIFT_TYPE.finditer(code):
            name = m.group(2).rsplit(".", 1)[-1]
            brace = code.find("{", m.end(), m.end() + 2000)
            if name in KEYWORDS or brace < 0 or re.search(r"[;}]", code[m.end():brace]):
                continue
            header = re.sub(r"^\s*<[^{]*?>", "", code[m.end():brace])  # its own type parameters
            header = re.split(r"\bwhere\b", header)[0]  # extension Optional where Wrapped: View is no view
            supers = _supers(header.split(":", 1)[1]) if ":" in header else ()
            out.append(Decl(m.group(1), name, f, m.start(), f.close(brace), supers, qual=m.group(2)))
        stack: list[Decl] = []
        for d in out:  # in order: a nested type's name is dotted after the type around it
            while stack and stack[-1].end < d.start:
                stack.pop()
            if d.kind != "extension":  # shortcut: the innermost QUAL_LEVELS only, so deep nesting stays small;
                d.qual = ".".join(f"{stack[-1].qual}.{d.name}".split(".")[-QUAL_LEVELS:]) if stack else d.name
            stack.append(d)
        for m in SWIFT_FUNC.finditer(code):
            paren = code.find("(", m.end(), m.end() + 200)
            body = FUNC_BODY.match(code, f.close(paren) + 1) if paren >= 0 and f.close(paren) != paren else None
            if body:
                out.append(Decl("func", m.group(1) or m.group(2), f, m.start(), f.close(body.end() - 1)))
    else:
        ends = [m.start() for m in re.finditer("@end", code)]
        for m in OBJC_TYPE.finditer(code):
            i = bisect.bisect_left(ends, m.end())
            j = android._skip_ws(code, m.end())
            kind = "extension" if code[j:j + 1] == "(" else m.group(1)  # a category, or a class extension
            out.append(Decl(kind, m.group(2), f, m.start(), ends[i] if i < len(ends) else len(code),
                            (m.group(3),) if m.group(3) else (), qual=m.group(2)))
        for m in OBJC_METHOD.finditer(code):
            k = re.compile(r"[^{};]{0,2000}[{;]").match(code, m.end())
            if k and code[k.end() - 1] == "{":
                out.append(Decl("func", m.group(2), f, m.start(), f.close(k.end() - 1),
                                action=m.group(1).strip() == "IBAction"))
    return out


class _Nest:
    """Decls by file as the innermost one at each position: a sweep turns their spans into runs, so a lookup is one
    bisect where android._Spans walks back over every sibling and every enclosing span (quadratic on a hostile file).
    The innermost is the latest-starting span holding the position; in brace-nested code, the shortest."""

    def __init__(self, decls):
        by_file: dict[str, list[Decl]] = {}
        for d in decls:
            by_file.setdefault(d.src.rel, []).append(d)
        self.runs: dict[str, tuple[list[int], list[Decl | None]]] = {}
        for rel, ds in by_file.items():
            bounds: list[int] = []
            owner: list[Decl | None] = []
            stack: list[Decl] = []

            def close(upto: int) -> None:  # the spans ended before `upto`, and any crossing one that ended inside
                while stack and stack[-1].end < upto:
                    end = stack.pop().end
                    while stack and stack[-1].end <= end:
                        stack.pop()
                    bounds.append(end + 1)
                    owner.append(stack[-1] if stack else None)

            for d in sorted(ds, key=lambda d: (d.start, -d.end)):
                close(d.start)
                bounds.append(d.start)
                owner.append(d)
                stack.append(d)
            close(sys.maxsize)
            self.runs[rel] = bounds, owner

    def at(self, f: _File, pos: int) -> Decl | None:
        bounds, owner = self.runs.get(f.rel, ([], []))
        i = bisect.bisect_right(bounds, pos) - 1
        return owner[i] if i >= 0 else None


class _Run:
    def __init__(self, files: list[_File], deadline: float | None):
        self.files, self.deadline = files, deadline
        self.sites: list[Site] = []
        self.decls = {f.rel: _decls(f) for f in files if f.is_code}
        every = [d for ds in self.decls.values() for d in ds]
        self.funcs = _Nest(d for d in every if d.kind == "func")
        self.types = _Nest(d for d in every if d.kind != "func")
        self.previews: dict[str, list[tuple[int, int]]] = {}
        quals: dict[str, set[str]] = {}
        for d in every:
            if d.kind not in ("func", "extension"):
                quals.setdefault(d.name, set()).add(d.qual)
        self.quals = set().union(*quals.values())
        self.colliding = {n for n, qs in quals.items() if len(qs) > 1}  # one short name, several nested types
        refined: dict[str, set[str]] = {}  # protocol Card: View, protocol BigCard: Card: the app's own view protocols
        for f in files:
            if f.swift:
                for m in PROTOCOL.finditer(f.code):
                    for s in _supers(m.group(2)):
                        refined.setdefault(s, set()).add(m.group(1))
        self.view_bases, self.representables = _down(VIEW_BASES, refined), _down(REPRESENTABLE, refined)
        self.packages = {f.rel.rpartition("/")[0] for f in files if f.rel.rpartition("/")[2] == "Package.swift"}
        viewish = {(_target(d.src.rel, self.packages), d.qual) for d in every  # its extensions' conformances too, not
                   if set(d.supers) & self.view_bases}  # another target's or a nested type's of the same name
        self.own = {(t, d.qual) for d in every  # the app's non-View types, by target and qualified name
                    if d.kind not in ("func", "extension") and (t := _target(d.src.rel, self.packages), d.qual) not in viewish}
        targets: dict[str, set[str]] = {}
        for d in every:
            if d.kind not in ("func", "extension"):
                targets.setdefault(d.qual, set()).add(self.unit(_target(d.src.rel, self.packages)))
        # one qualified name in several Swift package modules, or in one and the app (HomeFeature's and
        # CheckoutFeature's ContentView): two types, so their idents name their module. The app's own folders are one
        # unit: Xcode's multiplatform iOS/ and macOS/ ContentView, used from Shared/, stay one screen. A Watch app's or
        # share extension's same-named view isn't read at all when the project file says which target the app is (extract).
        self.split = {q: ts for q, ts in targets.items() if len(ts) > 1}
        self.split_names = {q.rpartition(".")[2] for q in self.split}
        self.imports: dict[str, set[str]] = {}

    def ident(self, d: Decl) -> str:
        """A type as screens and components are told apart: its short name, dotted only when types share it, its
        module in front when targets share its qualified name (an extension's: the one its file sees)."""
        return self.moduled(d.src, d.qual, d.qual if d.name in self.colliding else d.name)

    def seen(self, f: _File, cand: str, short: str) -> str:
        """The ident of `cand` (name_at's or resolve's name for the type `short`) seen from f, when several targets
        declare it: through f's target or imports, or the module written in front (HomeFeature.ContentView)."""
        mod, _, rest = cand.partition(".")
        if cand in self.split:
            return self.moduled(f, cand, cand if short in self.colliding else short)
        if rest in self.split and mod in {_module(t) for t in self.split[rest] if t}:
            return f"{mod}.{rest if short in self.colliding else short}"
        return cand

    @staticmethod
    def unit(target: str) -> str:
        """A _target as types are told apart by: a Swift package's module, or "" for the app's own folders (one app,
        whichever targets they build in)."""
        return target if "/" in target else ""

    def moduled(self, f: _File, qual: str, base: str) -> str:
        """`base` (the ident of the type `qual`, seen from f) with its module in front when several units declare
        `qual`: f's own unit's, else the one module f imports that does, else the app's; the app's is `base` alone."""
        if (ts := self.split.get(qual)) is None:
            return base
        if (t := self.unit(_target(f.rel, self.packages))) not in ts:
            if f.rel not in self.imports:
                self.imports[f.rel] = set(SWIFT_IMPORT.findall(f.text))  # f.code blanks import lines
            seen = [x for x in ts if x and _module(x) in self.imports[f.rel]]
            t = seen[0] if len(seen) == 1 else ""  # several imported: Swift refuses a bare one, so the app's if any
        return f"{_module(t)}.{base}" if t else base

    def refs(self, f: _File, wanted: set[str]):
        """(ident, position) of each type name in f's code that is in `wanted`: a short name one type has is that
        type; one nested types share, through its qualifier (Accounts.Screen) and the types around it (a bare Screen
        inside enum Accounts is Accounts.Screen)."""
        code = f.code
        for w in android.WORD.finditer(code):
            n = w.group()
            if n in self.split_names:  # several targets' types: a bare one through f's target or imports, or
                cand = self.seen(f, self.name_at(f, w.start(), n), n)  # its module written (HomeFeature.ContentView)
                if cand in wanted:
                    yield cand, w.start()
                continue
            if n not in self.colliding:
                if n in wanted:
                    yield n, w.start()
                continue
            cand = self.name_at(f, w.start(), n)
            if cand in wanted:
                yield cand, w.start()

    def name_at(self, f: _File, k: int, n: str) -> str:
        """The type the name n at k names: through its qualifier (Accounts.Screen) and the types around it (a bare
        Screen inside enum Accounts is Accounts.Screen); its own dotted text if no type is (SwiftUI.Menu)."""
        code = f.code
        j = k
        dots = 0  # the qualifier's parts past QUAL_LEVELS are dropped anyway (_kept)
        while j > max(0, k - 200) and (code[j - 1].isalnum() or code[j - 1] == "_" or (
                code[j - 1] == "." and (dots := dots + 1) < QUAL_LEVELS)):
            j -= 1  # back over the qualifier once (Accounts.), then one match: a search retried every start
        q = QUALIFIER.match(code, j, k) if code[k - 1:k] == "." else None
        name = f"{q.group(1)}.{n}" if q else n
        d = self.innermost(self.types, f, k)
        return self.resolve(name, d.qual if d else "")

    def resolve(self, name: str, scope: str) -> str:
        """A (dotted) type name as seen from inside the type `scope`: the innermost enclosing one declaring it."""
        while (cand := _kept(f"{scope}.{name}" if scope else name)) not in self.quals and scope:
            scope = scope.rpartition(".")[0]
        return cand

    @staticmethod
    def innermost(spans: _Nest, f: _File, pos: int) -> Decl | None:
        return spans.at(f, pos)

    def where(self, f: _File, pos: int) -> str:
        """The function around `pos`, else the type, else the file's name."""
        d = self.innermost(self.funcs, f, pos) or self.innermost(self.types, f, pos)
        return d.name if d else PurePosixPath(f.rel).stem

    def add(self, kind: str, f: _File, pos: int, end: int, name: str, label: str = "", key: str = "") -> None:
        self.sites.append(Site(kind, f, pos, end, name, label, key))

    def code_sites(self, f: _File) -> None:
        code = f.code
        for m in PREVIEW.finditer(code):
            self.previews.setdefault(f.rel, []).append((m.start(), f.call_end(m.end())))
        for d in self.decls[f.rel]:
            if "PreviewProvider" in d.supers:
                self.previews.setdefault(f.rel, []).append((d.start, d.end))
            if d.action:
                self.add("handler", f, d.start, d.end, d.name)
        for m in HANDLER.finditer(code):
            if m.group(1) and ((_target(f.rel, self.packages), self.name_at(f, m.start(), m.group(1))) in self.own
                               or TYPE_POSITION.search(code, max(0, m.start() - 40), m.start())):
                continue  # struct Menu {, -> Link {, Menu(id: 1): the app's own type (a nested one inside its
                # enclosing type, not SwiftUI.Menu), which shadows SwiftUI's
            end, last = f.call_span(m.end())
            label = ""
            if m.group(1):  # Button("Save"), else the Text or Label its last part shows (near its start: nested
                j = android._skip_ws(code, m.end(), newlines=False)  # controls are read once each)
                p = android._skip_ws(code, j + 1)
                first = code[j:j + 1] == "(" and code[p:p + 1] == '"'
                labelled = [(x, y) for name, x, y in (f.args(j) if code[j:j + 1] == "(" and f.close(j) != j else ())
                            if name == "label"]  # Picker(selection:, label: Text("Sort by")) { Text("Name") }
                la, lb = labelled[0] if labelled else (last, end)
                shown = LABEL_VIEW.search(code, la, min(lb, la + LABEL_REACH))
                label = f.string(j, f.close(j)) if first else f.string(shown.end() - 1, end) if shown else ""
            self.add("handler", f, m.start(), end, self.where(f, m.start()), label)
        funcs = {d.start: d for d in self.decls[f.rel] if d.kind == "func"}
        for m in IB_ACTION.finditer(code):
            if fn := funcs.get(m.end() - 4):  # its `func`
                self.add("handler", f, m.start(), fn.end, fn.name)
        for m in SELECTOR.finditer(code):
            self.add("handler", f, m.start(), m.end(), m.group(1).rsplit(".", 1)[-1])
        for m in DELEGATE.finditer(code):  # the delegate method itself, never a call of it
            fn = self.innermost(self.funcs, f, m.start())
            if fn is None or "{" in code[fn.start:m.start()]:
                continue
            of, name = DELEGATE_OF.get(m.group(3), (fn.name, m.group(2) or f"didSelect{m.group(1)}At"))
            if fn.name == of:
                self.add("handler", f, fn.start, fn.end, name)
        for m in UI_ACTION.finditer(code):
            end = f.call_end(m.end())
            self.add("handler", f, m.start(), end, self.where(f, m.start()), f.string(m.end(), end))
        for pattern in (APP_STORAGE, FOR_KEY):
            for m in pattern.finditer(code):
                at = m.end()
                if pattern is APP_STORAGE:  # its first unlabelled argument: @AppStorage(wrappedValue: x, "key")
                    first = [a for label, a, _ in f.args(at) if not label] if f.close(at) != at else []
                    if not first:
                        continue
                    at = android._skip_ws(code, first[0])
                elif not self.on_defaults(f, m.start()):
                    continue  # a coder's, a dictionary's or the keychain's key
                if k := KEY_ARG.match(f.text, at):
                    key = k.group(1) or k.group(2)
                    self.add("setting", f, m.start(), k.end(), key, key="set:" + key)
        for pattern, kind in ((IO, "io"), (PERMISSION, "permission"), (NOTIFY, "notify")):
            for m in pattern.finditer(code):
                if m.group().startswith("openURL") and not self.a_call(f, m.start(), m.group().endswith(":")) \
                        or pattern is IO and f.swift and EXTENSION_BEFORE.search(code, max(0, m.start() - 40), m.start()):
                    continue
                fn = self.innermost(self.funcs, f, m.start())
                self.add(kind, f, m.start(), m.end(), self.where(f, m.start()),
                         key=f"{kind}:{f.rel}:{fn.start}" if fn else "")
        for m in MESSAGE.finditer(code):
            if code[m.end():m.end() + 1] == "(":
                end = f.call_end(m.end())
            else:  # Objective-C: [UIAlertController alertControllerWithTitle:@"..." ...];
                end = min((e for e in (code.find(";", m.end(), m.end() + 2000), code.find("\n", m.end(), m.end() + 2000))
                           if e >= 0), default=m.end())
            self.add("message", f, m.start(), end, self.where(f, m.start()), f.string(m.end(), end))
        for m in MAIN.finditer(code):
            t = TYPE_NAME.search(code, m.end(), m.end() + 300) if m.group().startswith("@") else None
            self.add("entry", f, m.start(), m.end(), t.group(1) if t else self.where(f, m.start()))

    @staticmethod
    def a_call(f: _File, pos: int, labelled: bool) -> bool:
        """Whether openURL at `pos` is called: in Objective-C `openURL:` inside a message's brackets (a method's header
        or declaration is none), in Swift `openURL(` but a func's name (`openURL:` is a parameter's or property's)."""
        if f.swift:
            return not labelled and not FUNC_BEFORE.search(f.code, max(0, pos - 40), pos)
        call = _calls(f).at(f, pos)
        return call is not None and f.code[call.start] == "["

    @staticmethod
    def on_defaults(f: _File, pos: int) -> bool:
        """Whether the call holding `pos` (a Swift call's parentheses, an Objective-C message's brackets) is made on
        UserDefaults: its receiver's text says so, or it ends in a name this file binds to UserDefaults."""
        call = _calls(f).at(f, pos)
        if call is None:
            return False
        if call.start not in f.receivers:  # one call's every forKey: reads its receiver once
            f.receivers[call.start] = _Run.receiver_is_defaults(f, call.start)
        return f.receivers[call.start]

    @staticmethod
    def receiver_is_defaults(f: _File, o: int) -> bool:
        code = f.code
        if code[o] == "[":
            j = android._skip_ws(code, o + 1)
            chain = CHAIN.match(code, j)
            receiver = code[j:min(f.close(j) + 1, j + RECEIVER_REACH)] if code[j:j + 1] == "[" \
                else chain.group() if chain else ""  # a nested message's first RECEIVER_REACH chars, read once per level
        else:
            if not (m := METHOD_END.search(code, max(0, o - 300), o)):
                return False
            receiver = code[_chain_start(f, m.start()):m.start()]
        names = android.WORD.findall(receiver)
        return bool(DEFAULTS.search(receiver)) or bool(names) and names[-1].lstrip("_") in f.defaults

    def plist_sites(self, f: _File) -> None:
        code = f.code
        if f.rel.endswith("project.pbxproj"):
            for m in PBX_USAGE.finditer(f.text):
                self.add("permission", f, m.start(), m.end(), m.group(1), _clean(m.group(2)), "perm:" + m.group(1))
        elif PurePosixPath(f.rel).parent.name == "Settings.bundle":
            opened = None
            for m in re.finditer("</?dict>", code):  # each innermost dict: one preference
                if m.group() == "<dict>":
                    opened = m.end()
                    continue
                block = code[opened:m.start()] if opened is not None else ""
                if k := SETTING_KEY.search(block):
                    title = SETTING_TITLE.search(block)
                    self.add("setting", f, opened + k.start(), opened + k.end(), k.group(1),
                             _clean(title.group(1)) if title else "", "set:" + k.group(1))
                opened = None
        elif f.rel.endswith(".plist"):  # Info.plist
            for m in PLIST_USAGE.finditer(code):
                self.add("permission", f, m.start(), m.end(), m.group(1), _clean(m.group(2)), "perm:" + m.group(1))
            for m in PLIST_SCHEMES.finditer(code):
                end = code.find("</array>", m.end(), m.end() + 2000)
                for s in PLIST_STRING.finditer(code, m.end(), max(end, m.end())):
                    self.add("entry", f, s.start(), s.end(), s.group(1), key="url:" + s.group(1))
            for m in PLIST_DOC.finditer(code):
                self.add("entry", f, m.start(1), m.end(), m.group(1), key="doc:" + m.group(1))

    def shown(self, views: set[str], hosts: set[str] = frozenset(), roots: set[str] = frozenset()) -> set[str]:
        """The views shown as a screen: a navigation link's destination, a navigation destination's, a sheet's or a
        full-screen cover's content, a tab, the window's or a hosting controller's root (UIHostingController's, or a
        generic subclass's in `hosts`), and a view that sets its navigation title, but a fixed host's root (in
        `roots`: its controller is the screen). A view passed in another view's arguments is that view's part."""
        out: set[str] = set()
        titled = views - roots  # once, not once per title
        made = re.compile(r"\b(?:%s)(?:[ \t]*(?=\()|%s)" % ("|".join(sorted(re.escape(h.rpartition(".")[2]) for h in hosts)),
                                                         TYPE_ARGS))
        for f in self.files:
            if not f.swift:
                continue
            code, parts = f.code, []  # the parts that show a screen, and the labels in them: the innermost decides
            for m in NAV.finditer(code):
                if _inside(self.preview_spans.get(f.rel), m.start()):
                    continue
                a, b = m.end(), f.call_end(m.end())
                if m.group(1) == "NavigationLink":  # (destination: X()), or { X() } label: {...}; (value:) is a label
                    parts.append(Decl("label", "", f, a, b))  # all of the link but its destination
                    j = android._skip_ws(code, m.end(), newlines=False)
                    args = f.args(j) if code[j:j + 1] == "(" and f.close(j) != j else []
                    k = android._skip_ws(code, f.close(j) + 1 if args else j, newlines=False)
                    dest = [(s, e) for label, s, e in args if label == "destination"]
                    a, b = dest[0] if dest else (0, 0) if any(label == "value" for label, _, _ in args) else (
                        (k, f.close(k)) if code[k:k + 1] == "{" else (0, 0))
                if b > a:
                    parts.append(Decl("show", "", f, a, b))
            for m in made.finditer(code) if hosts else ():  # ComponentHost(rootView: X())
                if not _inside(self.preview_spans.get(f.rel), m.start()):
                    parts.append(Decl("show", "", f, m.end(), f.call_end(m.end())))
            if parts:  # one pass over the file: nested sheets and links read each word once, not once per level
                for m in TAB_ITEM.finditer(code):  # a tab's label, an iOS 18 Tab's or any control's label:
                    parts.append(Decl("label", "", f, m.end(), f.call_end(m.end())))
                known: dict[int, int] = {}  # from the last label back: an unclosed `f(label: f(label:` walks once
                for m in reversed(list(LABEL_PART.finditer(code))):
                    e = m.end()
                    if code[e:e + 1] != "{":
                        known[e] = f.expr_end(e, known)
                    parts.append(Decl("label", "", f, e, f.close(e) if code[e:e + 1] == "{" else known[e]))
                refs = list(self.refs(f, views))
                parts += _arg_spans(f, refs)  # DetailView(header: HeaderView()): the header is the detail's, no screen
                nest = _Nest(parts)
                out |= {n for n, pos in refs if (d := nest.at(f, pos)) is not None and d.kind == "show"}
            for m in TITLE.finditer(code):
                if (d := self.innermost(self.types, f, m.start())) is not None and self.ident(d) in titled:
                    out.add(self.ident(d))
        return out

    def owners(self, components: set[str], screens: set[str]) -> dict[str, str]:
        """The one screen each component is shown on, through the components using it; none for one used on several
        screens, or outside any (its units are shared, as Android's are)."""
        uses: dict[str, set[str | None]] = {}
        wanted = components | screens  # once, not once per file
        for f in self.files:
            if f.swift:
                refs = list(self.refs(f, wanted))
                args = _Nest([a for a in _arg_spans(f, refs) if a.name in screens])  # a view passed in a
                # screen's arguments, through components' too (Detail(header: Card(footer: Row()))), is that one's
                for n, pos in refs:
                    if n in components and not _inside(self.preview_spans.get(f.rel), pos):
                        a, d = args.at(f, pos), self.innermost(self.ranges, f, pos)  # passed to a screen: that one's;
                        user = a.name if a else self.ident(d) if d else None  # else where it's used
                        if user != n:
                            uses.setdefault(n, set()).add(user)
        memo: dict[str, set[str | None]] = {}  # shortcut: recursive, so a chain of ~1000 views aborts the child

        def on(c: str, path: set[str]) -> set[str | None]:
            if c not in memo:
                path.add(c)
                r = set().union(*({o} if o is None or o in screens else on(o, path) if o not in path else set()
                                  for o in uses.get(c, ())))
                memo[c] = r if len(r) < 2 else {None}  # several screens: shared, whatever they are
                path.discard(c)
            return memo[c]

        return {c: next(iter(r)) for c in sorted(components) if len(r := on(c, set())) == 1 and None not in r}

    def screens(self) -> list[dict]:
        """View controllers (through their base classes, which are screens themselves only when the app makes one,
        `Name(` or `[Name alloc]`, outside a preview); the SwiftUI views shown as screens (the rest are components, of
        the screen using them); storyboard and XIB scenes with a customClass, one screen with the class of that name."""
        decls = [d for ds in self.decls.values() for d in ds if d.kind != "func"]
        supers: dict[str, set[str]] = {}
        for d in decls:
            supers.setdefault(self.ident(d), set()).update(d.supers)
        subs: dict[str, set[str]] = {}
        for n, ss in supers.items():
            for s in ss:
                subs.setdefault(s, set()).add(n)
        vcs: set[str] = set()
        todo = [n for n, ss in supers.items() if any(VC_BASE.fullmatch(s) for s in ss)]
        while todo:  # down the subclasses: once per class, however long the chain
            if (n := todo.pop()) not in vcs:
                vcs.add(n)
                todo.extend(subs.get(n.rpartition(".")[2], ()))  # supers are short names
        created = {m.group(1) or m.group(2) for f in self.files if f.is_code for m in CREATED.finditer(f.code)
                   if not _inside(self.preview_spans.get(f.rel), m.start())
                   and not (m.group(1) and OBJC_DECLARED.search(f.code, max(0, m.start() - 40), m.start()))}
        extended = set().union(*supers.values()) - created  # a base only subclassed, never made, is no screen
        views = {n for n, ss in supers.items() if ss & self.view_bases}

        def root_of(name: str, d: Decl) -> str:  # Accounts.Screen when its short name collides (a bare Screen
            short = name.rpartition(".")[2]  # in enum Accounts too), else Screen; its module when targets share it
            if short in self.split_names:  # UIHostingController<HomeFeature.ContentView> as refs() reads it
                return self.seen(d.src, self.resolve(name, d.qual), short)
            return r if short in self.colliding and (r := self.resolve(name, d.qual)) in self.quals else short

        roots, hosts = set(), set()  # a subclass's fixed root view: the controller's, no screen; a generic one's
        for d in decls:  # (class Host<Content: View>: UIHostingController<Content>): a container, its roots screens
            if "UIHostingController" in d.supers and (
                    m := HOSTED.search(d.src.code, d.start, d.src.code.find("{", d.start))):
                root = root_of(m.group(1), d)
                if _generic_over(d, m.start() + len("UIHostingController")):
                    hosts.add(self.ident(d))  # Host<Content: View>: UIHostingController<AnyView> wraps its root too
                elif root in views:
                    roots.add(root)
        decl_of = {self.ident(d): d for d in decls if d.kind != "extension"}
        todo = list(hosts)
        while todo:  # class Themed<Content: View>: BaseHost<Content>: a generic host's generic subclass is one too
            short = todo.pop().rpartition(".")[2]
            for s in subs.get(short, ()):
                if s in hosts or not (d := decl_of.get(s)) or not (m := re.compile(rf"\b{short}\b").search(
                        d.src.code, d.start, max(d.src.code.find("{", d.start), d.start))):
                    continue
                if _generic_over(d, m.end()):
                    hosts.add(s)
                    todo.append(s)
                elif (r := FIXED_ROOT.match(d.src.code, m.end())) and root_of(r.group(1), d) in views:
                    roots.add(root_of(r.group(1), d))  # final class HomeHost: BaseHost<HomeView>
        made_by: dict[str, list[Decl]] = {}  # a type's make functions, its extensions' too
        for f in self.files:
            for fn in self.decls.get(f.rel, ()) if f.swift else ():
                if fn.kind == "func" and MAKE.fullmatch(fn.name) and (t := self.innermost(self.types, f, fn.start)):
                    made_by.setdefault(self.ident(t), []).append(fn)
        wrapping = {n for n, fns in made_by.items() if any(_wraps(fn) for fn in fns)}  # once per type, however many
        wrappers = {n for n in wrapping if supers.get(n, set()) & self.representables}  # a share sheet: its io is
        # enough (a representable through its extension too)
        coded = {self.ident(d) for s in self.sites  # its own buttons or dialogs; a setting it reads alone isn't one
                 if s.kind in ("handler", "message") and (d := self.innermost(self.types, s.f, s.pos))}
        containers = hosts - coded  # an empty generic host; one with its own buttons is a screen, its root view too
        names = {n for n in vcs - containers if n.rpartition(".")[2] not in extended} | {  # supers are short names
            n for n in self.shown(views, hosts, roots) - wrappers}
        scenes: dict[str, tuple[_File, int]] = {}
        for f in self.files:
            if f.rel.endswith((".storyboard", ".xib")):
                for m in XML_TAG.finditer(f.code):
                    cls = dict(ATTR.findall(m.group(3))).get("customClass", "")
                    if not m.group(1) and m.group(2).lower().endswith("controller") and re.fullmatch(r"\w+", cls):
                        scenes.setdefault(cls, (f, m.start()))
        names |= set(scenes)
        reps: dict[str, tuple[_File, int]] = {}
        for d in sorted(decls, key=lambda d: (d.src.rel.endswith(".h"), d.src.rel, d.start)):  # the code, not its header
            if self.ident(d) in names and d.kind != "extension":
                reps.setdefault(self.ident(d), (d.src, d.start))
        components = views - names
        ranged = names | components  # once, not once per declaration
        self.ranges = _Nest(d for d in decls if self.ident(d) in ranged)
        first: dict[str, tuple[_File, int]] = {}
        for d in decls:  # a scene without code, or code with only an extension or a category: its first declaration
            first.setdefault(self.ident(d), (d.src, d.start))
        for n in names - reps.keys():
            reps[n] = scenes.get(n) or first[n]
        order = sorted(names, key=lambda n: (reps[n][0].rel, reps[n][0].line(reps[n][1]), n))
        width = max(2, len(str(len(order))))
        self.screen_ids = {n: f"S{i:0{width}d}" for i, n in enumerate(order, 1)}
        self.screen_ids |= {c: self.screen_ids[s] for c, s in self.owners(components, names).items()}
        for n in order:
            f, pos = reps[n]
            self.sites.append(Site("screen", f, pos, pos, n, screen=self.screen_ids[n]))
        return [{"id": self.screen_ids[n], "name": _name(n), "file": _path(reps[n][0].rel)} for n in order]

    def screen_of(self, site: Site) -> str:
        d = self.innermost(self.ranges, site.f, site.pos)
        return self.screen_ids.get(self.ident(d), "shared") if d else "shared"

    def run(self) -> tuple[list[dict], list[dict], dict[str, int], bool]:
        for f in self.files:
            _check(self.deadline)
            if f.is_code:
                self.code_sites(f)
            elif f.rel.endswith(".plist") or f.rel.endswith("project.pbxproj"):
                self.plist_sites(f)
        _check(self.deadline)
        self.preview_spans = {rel: _union(spans) for rel, spans in self.previews.items()}
        screens = self.screens()
        dropped: dict[str, int] = {}
        seen: dict[str, Site] = {}
        units = []
        # shortcut: one site is one unit, but for a shared key (a setting, a permission, one function's io): a dialog
        # shown from a button's action is its own unit, where Android's merging makes them one. Merge if lists need it
        for s in sorted(self.sites, key=lambda s: (s.f.rel, s.pos, KINDS.index(s.kind))):
            if s.kind != "screen" and _inside(self.preview_spans.get(s.f.rel), s.pos):
                dropped["preview"] = dropped.get("preview", 0) + 1
                continue
            if s.key and s.key in seen:
                seen[s.key].label = seen[s.key].label or s.label
                continue
            if s.key:
                seen[s.key] = s
            if s.kind != "screen":
                s.screen = self.screen_of(s)
            units.append(s)
        out = sorted(({"kind": s.kind, "screen": s.screen, "name": _name(s.name), "label": s.label,
                       "file": _path(s.f.rel), "line": s.f.line(s.pos)} for s in units),
                     key=lambda u: (u["file"], u["line"], KINDS.index(u["kind"]), u["name"], u["label"]))
        width = max(3, len(str(len(out))))
        return screens, [{"id": f"A{i:0{width}d}", **u} for i, u in enumerate(out, 1)], dict(sorted(dropped.items()))


def _target(rel: str, packages: set[str]) -> str:
    """A stand-in for the target (module) a file builds in, where its own types shadow SwiftUI's: a Swift package's
    Sources/<Module>/ (a Sources/ beside a Package.swift; an XcodeGen app's Sources/ is one target), else the top
    folder. shortcut: the project file says which target a file is in, if folders ever don't."""
    parts = rel.split("/")[:-1]
    for i, p in enumerate(parts[:-1]):
        if p == "Sources" and "/".join(parts[:i]) in packages:
            return "/".join(parts[:i + 2])
    return parts[0] if parts else ""


def _module(target: str) -> str:
    """The module a _target builds: a package's Sources/<Module>, else the top folder's name."""
    return target.rpartition("/")[2]


def _calls(f: _File) -> _Nest:
    """f's calls' spans (Swift's parentheses, Objective-C's brackets) and the names it binds to UserDefaults, built
    once a file needs them."""
    if f.calls is None:
        f.calls = _Nest(Decl("call", "", f, o, c) for o, c in f.pairs.items() if f.code[o] in "([")
        f.defaults = {a or b for a, b in DEFAULTS_NAME.findall(f.code)}
        f.opens = {c: o for o, c in f.pairs.items()}
    return f.calls


def _down(bases: set[str], refined: dict[str, set[str]]) -> set[str]:
    """`bases` and the app's protocols refining them, through any chain: once each, however long."""
    out, todo = set(), list(bases)
    while todo:
        if (b := todo.pop()) not in out:
            out.add(b)
            todo.extend(refined.get(b, ()))
    return out


def _condition_goes_on(f: _File, at: int) -> bool:
    """Whether a condition goes on at `at`, after a closure's `}` (CONDITION_GOES_ON)."""
    code = f.code
    if CONDITION_GOES_ON.match(code, at):
        return True
    if not (n := NEXT_BRACE.match(code, at)) or (close := f.close(n.end() - 1)) == n.end() - 1:
        return False
    return not CALLED.match(code, close + 1)  # spaces, or a comment (blanked), may stand before the `(`


def _wraps(fn: Decl) -> bool:
    """Whether a representable's make function returns a system controller from the io set: its declared type, else
    what its own code returns (`return X`, in an `if` or `else` too; a closure's returns and bindings are other code's,
    `UIAction { ... }`), or its one expression: X a system controller's call or a name its own code binds to one."""
    code = fn.src.code
    brace = code.find("{", fn.start, fn.end + 1)
    r = RETURNS.search(code, fn.start, brace if brace >= 0 else fn.end)
    if r and re.fullmatch(SYSTEM_CONTROLLERS, r.group(1).rpartition(".")[2]):
        return True
    if brace < 0:
        return False
    f, i = fn.src, brace + 1
    stmt = line = brace + 1  # where the statement starts (a condition over lines, or with its { on the next, is one)
    parens, funcs = 0, False  # the statement's open parentheses; whether it declares a function
    returned, pending = [], []  # what it returns (as bound where it's returned), the statement's bindings
    lead = (-1, -1)  # a statement's start and its first non-blank: read once per statement, not once per token
    visible, undo, kinds = {}, [[]], ["block"]  # each name as bound here; per open block, the names it hid; its kind

    def bind(into: list) -> None:  # the statement's bindings, made in block `into` (an `if let`'s: inside its block)
        for name, value in pending:
            into.append((name, visible.get(name)))
            visible[name] = value
        pending.clear()

    def leave() -> None:  # a block or a switch case ends: the names it bound show what they hid again
        for name, hidden in reversed(undo.pop()):
            if hidden is None:
                del visible[name]
            else:
                visible[name] = hidden
        kinds.pop()

    while (m := MAKE_TOKEN.search(code, i, fn.end)) is not None:
        i, t = m.end(), m.group()
        if t in "()":
            parens = parens + 1 if t == "(" else max(0, parens - 1)
            continue
        if t == "func":
            funcs = True
            continue
        if t == "{":
            close = f.close(m.start())
            flow = FLOW.match(code, stmt, m.start())
            # a closure in a condition (`guard let x = y.map { ... }, z else {`, `if let x = y.map { ... }, z {`)
            in_condition = flow and close != m.start() and not PLAIN_ELSE.match(code, stmt, m.start()) and (
                not ELSE_BEFORE.search(code, stmt, m.start()) if GUARD.match(code, stmt, m.start())
                else _condition_goes_on(f, close + 1))
            if (parens or funcs or not flow or in_condition) and close != m.start():
                i = close + 1  # a closure's or a nested function's: jumped over, its code is another's
                if parens or in_condition:
                    continue  # a closure in an argument or a condition: the statement goes on, its bindings pending
            else:
                held = pending[:] if GUARD.match(code, stmt, m.start()) else "block"  # guard let x = ... else {:
                if held != "block":  # x is the outer block's once the else block ends, not in it
                    pending.clear()
                undo.append([])
                kinds.append(held)
                bind(undo[-1])
        elif t == "}":
            bind(undo[-1])
            if kinds[-1] == "case" and len(undo) > 1:
                leave()
            if kinds[-1] != "case" and len(undo) > 1:
                held = kinds[-1]
                leave()
                if held != "block":
                    pending.extend(held)
                    bind(undo[-1])
        elif t in ("case", "default"):
            if lead[0] != stmt:
                at = BLANK.match(code, stmt).end()
                lead = stmt, u.end() if (u := UNKNOWN.match(code, at)) else at
            if lead[1] != m.start():
                continue  # `if case`, `.default`: no switch case (`@unknown default` is one)
            bind(undo[-1])
            if kinds[-1] == "case":
                leave()
            undo.append([])
            kinds.append("case")
            continue
        elif t == "\n":
            text, line = code[line:m.start()].strip(), i
            if not text or parens or text.endswith((",", "&&", "||", "==", "!=")) or FLOW.fullmatch(text) \
                    or code[(j := android._skip_ws(code, i)):j + 1] in ("{", ".", ",") or ELSE.match(code, j):  # past
                continue  # blank lines after text only; a blank line, or the statement goes on
        elif m.group(1):
            returned.append(visible.get(m.group(1), m.group(1)))
            continue
        elif m.group(2):  # let vc = UIActivityViewController(...), let vc: UIActivityViewController = .init(...)
            pending.append((m.group(2), m.group(3) if m.group(4).startswith(".") and m.group(3) else m.group(4)))
            continue
        bind(undo[-1])  # a statement ends: its names are its block's
        stmt = line = i
        parens, funcs = 0, False
    if not returned and (m := FIRST_WORD.match(code, brace + 1)):
        returned.append(m.group(1))
    return any(re.fullmatch(SYSTEM_CONTROLLERS, w.removesuffix(".init").rpartition(".")[2])  # UIKit.UIActivity...,
               for w in returned)  # UIActivityViewController.init(...)


def _generic_over(d: Decl, base: int) -> bool:
    """Whether generic type d is a container of the root view it's given, not a controller with a fixed root: the base
    whose name ends at `base` takes one of d's type parameters (Host<Content>: UIHostingController<Content>), or one
    constrained to View (<C: View>, where C: View) inside its type (<ModifiedContent<C, T>>) or as AnyView. A model
    parameter (OptionHost<Item>: UIHostingController<OptionList<Item>>) keeps the controller's root fixed."""
    code = d.src.code
    own = TYPE_PARAMS.match(code, d.start, base)
    if not own:
        return False
    brace = code.find("{", base)
    brace = len(code) if brace < 0 else brace
    lt = android._skip_ws(code, base)
    gt, depth = lt - 1, 0
    if code[lt:lt + 1] == "<":
        for gt in range(lt, brace):
            depth += {"<": 1, ">": -1}.get(code[gt], 0)
            if depth == 0:
                break
    params = set(re.findall(r"(?:^|,)\s*(\w+)", own.group(1)))
    views = set(VIEW_PARAM.findall(own.group(1) + " " + code[gt + 1:brace])) & params  # <C: View>, where C: View
    hosted = code[lt + 1:gt].strip()  # Content, AnyView, ModifiedContent<Content, T>, OptionList<Item>
    return hosted in params or any(re.search(rf"\b{p}\b", hosted) for p in views) or bool(views) and hosted.rpartition(".")[2] == "AnyView"


def _arg_spans(f: _File, refs: list[tuple[str, int]]) -> list[Decl]:
    """Each referenced view's call arguments but its content:, named for the view: DetailView(header: HeaderView())'s."""
    out = []
    for n, pos in refs:
        j = android.WORD.match(f.code, pos).end()
        if g := VIEW_TYPE_ARGS.match(f.code, j):  # DetailView<HeaderView>(...): its type arguments are its part too
            out.append(Decl("arg", n, f, j, g.end()))
            j = g.end()
        j = android._skip_ws(f.code, j + 5 if f.code.startswith(".init", j) else j, newlines=False)
        if f.code[j:j + 1] == "(" and f.close(j) != j:  # content: is a container's content, shown like a trailing
            out += [Decl("arg", n, f, a, b) for label, a, b in f.args(j)  # closure, and Card({ Row() }) is one
                    if label != "content" and not (not label and f.code[(c := android._skip_ws(f.code, a)):c + 1] == "{")]
    return out


def _kept(qual: str) -> str:
    """A dotted name as Decl.qual keeps it: its innermost QUAL_LEVELS parts."""
    return ".".join(qual.split(".")[-QUAL_LEVELS:])


def _chain_start(f: _File, dot: int) -> int:
    """Where the Swift expression before the `.` at `dot` starts: back over names, dots, `?`, `!` and whole bracket
    pairs, across lines (`UserDefaults(\n suiteName: ...\n)?.set`, `self.prefs.set`), within RECEIVER_REACH."""
    code, k = f.code, dot - 1
    low = max(0, dot - RECEIVER_REACH)
    for _ in range(50):  # shortcut: a chain of 50 parts at most
        while k >= low and code[k] in " \t\n?!":
            k -= 1
        if k >= low and code[k] in ")]" and f.opens.get(k, -1) >= low:
            k = f.opens[k] - 1
            continue
        w = k
        while w >= low and (code[w].isalnum() or code[w] == "_"):
            w -= 1
        if w == k:
            break
        k = w
        j = k
        while j >= low and code[j] in " \t\n":
            j -= 1
        if j < low or code[j] != ".":
            break
        k = j - 1
    return k + 1


def _union(spans: list[tuple[int, int]]) -> tuple[list[int], list[int]]:
    """Spans as disjoint ones: their starts and their ends, in order."""
    starts: list[int] = []
    ends: list[int] = []
    for a, b in sorted(spans):
        if ends and a <= ends[-1]:
            ends[-1] = max(ends[-1], b)
        else:
            starts.append(a)
            ends.append(b)
    return starts, ends


def _inside(union: tuple[list[int], list[int]] | None, pos: int) -> bool:
    i = bisect.bisect_right(union[0], pos) - 1 if union else -1
    return i >= 0 and pos <= union[1][i]


def extract(source: Path, deadline: float | None = None, target: tuple[str, str] | None = None) -> dict:
    """Android's shape (harmonify.android.anchors.extract): of the app target `target` (its Xcode project, relative to
    `source`, and name) when given, the whole source for none or one whose project file can't be read. TimeoutError
    once time.monotonic() passes `deadline`."""
    found = sorted(_walk(source, deadline))
    blank: list[tuple[int, int]] = []
    if target:
        try:
            kept, blank = _membership(source, *target)
        except (ValueError, KeyError, TypeError, AttributeError, RecursionError, OSError):  # an odd or damaged one
            kept = None
        if kept:  # a header goes with its implementation: out with an .m or .mm left out, in with a .m, .mm or .c kept
            gone = {rel.rpartition(".")[0] for rel, _ in found if rel.endswith((".m", ".mm")) and not kept(rel)}
            found = [(rel, p) for rel, p in found if kept(rel) and not (rel.endswith(".h") and rel[:-2] in gone)
                     or rel.endswith(".h") and any(kept(rel[:-1] + e) and p.with_suffix("." + e).is_file()
                                                   for e in ("m", "mm", "c"))]
        _check(deadline)
    files, total, over, unread = [], 0, len(found) > MAX_FILES, 0
    for rel, path in found[:MAX_FILES]:
        _check(deadline)
        keep = next((v for k, v in KEPT.items() if rel.endswith(k)), None)
        text = _read(path) if keep is None else _kept_lines(path, keep)
        if text is not None and blank and rel == f"{target[0]}/project.pbxproj":  # the other targets' settings
            lines = text.split("\n")
            for a, b in blank:
                lines[a:b] = [""] * len(lines[a:b])
            text = "\n".join(lines)
        if text is None and keep is not None:  # its permissions or scenes lost: said, unlike a big Swift file
            unread += 1
        elif text is not None:
            total += len(text)
            if total > MAX_TOTAL_CHARS:  # the files after it in sorted order are left out, as past MAX_FILES
                over = True
                break
            files.append(_File(rel, text))
    screens, units, dropped = _Run(files, deadline).run()
    if unread:
        dropped = dict(sorted((dropped | {"too_big": unread}).items()))
    return {"version": VERSION, "screens": screens, "units": units, "dropped": dropped, "cut": over or unread > 0}


if __name__ == "__main__":
    sys.stdout.write(json.dumps(extract(Path(sys.argv[1]), target=(sys.argv[2], sys.argv[3]) if len(sys.argv) > 3
                                        else None)))
