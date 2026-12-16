"""The user-facing places ("anchors") of an Android app's source: screens, entries, handlers, settings, messages, io,
permissions and notifications, merged into units that are one behaviour.

The source is data: nothing in it is run or imported, and no link or junction is followed. Matching is regex and
bracket pairing over the code with comments and strings blanked to the same length, so offsets and lines stay the
source's. Same source, same bytes: walks are sorted on POSIX paths, and no clock, randomness or set order reaches the
output. Stdlib only: harmonify.migration.anchors runs it in a child it kills at its time limit."""

from __future__ import annotations

import bisect
import heapq
import json
import os
import re
import sys
import time
from array import array
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass
from itertools import accumulate
from pathlib import Path, PurePath, PurePosixPath

VERSION = 1
MAX_FILE_BYTES = 1 << 20
MAX_FILES = 20_000
MAX_TOTAL_CHARS = 48 << 20  # all files read: the extracting child stays under ~3.5 GB even on bracket-only files
RETURN_TYPE = 200  # the longest Java return type walked back over
SKIP_DIRS = {"build", ".git", ".gradle", "generated", "intermediates", "testFixtures", "buildSrc", "build-logic"}
CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f\u2028\u2029]")
RES_FOLDER = re.compile(r"(?:layout|menu|xml|navigation)(?:-[\w-]+)?|values")
RES_FILE = re.compile(r"(?:^|/)res/(layout|menu|xml|navigation)(?:-[\w-]+)?/(\w+)\.xml$")
KINDS = ("screen", "entry", "handler", "setting", "io", "permission", "notify", "message")  # a unit takes the first
EFFECTS = {"message", "io", "permission", "notify"}

WORD = re.compile(r"[A-Za-z_]\w*")
BRACKET = re.compile(r"[(){}\[\]]")
NOT_NL = re.compile(r"[^\n]")
CODE_TOKEN = re.compile(r"//|/\*|\"\"\"|\"|'")
CHAR_LIT = re.compile(r"'(?:\\u[0-9a-fA-F]{4}|\\.|[^'\\\n])'")
HEADER_LINE = re.compile(r"(?m)^[ \t]*(?:import|package)\b[^\n]*")
CLASS_HEAD = re.compile(r"\b(?:class|object|interface)[ \t]+([A-Za-z_]\w*)")
KT_FUN = re.compile(r"\bfun\b")
CALLISH = re.compile(r"\b([A-Za-z_]\w*)[ \t]*\(")
THROWS = re.compile(r"\s*(?:throws\b[\w.,\s]*)?\{")
STRING_REF = re.compile(r"\bR\.string\.(\w+)")
RES_REF = re.compile(r"\bR\.(layout|menu|xml|navigation)\.(\w+)|\b([A-Z]\w*)Binding\b")
STRING_AT = re.compile(r"(?=\bR\.string\.\w)")  # every place STRING_REF matches at, one inside another's name too
# a lambda that does nothing, `{}`, `{ _ -> }`, `(v -> {})` or `() {}`, blanks anywhere; possessive, so a long span
# fails at its first character that can't be in one
EMPTY_LAMBDA = re.compile(r"\s*+(?:\(\s*+)?(?:[\w,\s]*+-\s*+>\s*+)?\{\s*+(?:[\w,\s]*+-\s*+>\s*+)?\}\s*+(?:\)\s*+)?"
                          r"|\s*+\(\s*+\)\s*+\{\s*+\}\s*+")
LAMBDA_MARK = re.compile(r"[{]|->|::|\bnew\b")  # a listener's argument that is code: a lambda, a reference, an object
CALL_NAME = re.compile(r"\b([a-z_]\w*)[ \t]*\(")
FUN_REF = re.compile(r"::(\w+)")
UPPER_CALL = re.compile(r"\b([A-Z]\w*)[ \t]*[({]")
XML_RES_REF = re.compile(r"@(layout|menu|xml|navigation)/(\w+)")
# possessive name: a tag with no ">" fails in one pass, not in the square of its length (40,000 letters took 39 s);
# [^<>]* takes every letter the name does, so giving letters back never matches anyway
XML_TAG = re.compile(r"<([/!?]?)([\w.:-]++)([^<>]*)>")
ATTR = re.compile(r"(?<![\w:.-])([\w:.-]{1,200})\s{0,40}=\s{0,40}\"([^\"]*)\"")  # a name tried once per run
STRING_OPEN = re.compile(r"<string\b([^<>]*)>")

JAVA_KW = {"if", "for", "while", "switch", "catch", "synchronized", "try", "return", "new", "else", "throw", "do",
           "super", "this", "case", "assert", "yield"}
MODIFIERS = {"private", "public", "internal", "protected", "override", "open", "final", "abstract", "suspend",
             "inline", "operator", "infix", "tailrec", "external", "data", "sealed", "inner", "enum", "annotation",
             "value", "companion", "const", "static", "synchronized", "native", "default", "transient", "strictfp"}
SCREEN_BASE = re.compile(r"\w*(?:Activity|Fragment)|(?:RestoreViewOnCreate)?Controller")  # Controller: Conductor
COMPOSE_SCREEN = re.compile(r"\w+(?:Screen|Route|Page)")
CLASSIC_BASE = re.compile(r"\w*(?:Activity|Fragment)")  # the classic styles: the design-system count sees only these
CONTAINER_BASE = re.compile(r"\w*(?:ComposeView|ParentNode|FlowNode|ViewHolder)")  # a Content()/View() that is no screen
SCREEN_MEMBERS = frozenset({"Content", "View", "Render"})  # Voyager, Decompose, Appyx (Render: Flipper's components)
GENERATED = frozenset({"CircuitInject", "Destination"})  # screens reached through generated code only
CHILD_BRANCH = re.compile(r"\bis[ \t]+([\w.]{1,200})[ \t]*->[ \t]*")  # a Decompose Children { when } branch
ONE_CALL = re.compile(r"[\s{]*([A-Z]\w*)[ \t]*\(")  # a body's first call
MODIFIER_ONLY = re.compile(r"\w+\s*:\s*Modifier(?:\s*=\s*Modifier)?")
NAV_FILE = re.compile(r"\b(?:NavHost|NavGraphBuilder|entryProvider|NavDisplay|Ui\.Factory)\b")  # Ui.Factory: Circuit
NAV_DEST = re.compile(r"\b(composable|dialog|bottomSheet|entry|ui)[ \t]*(?:<[ \t]*([\w.]{1,200})[ \t]*>)?[ \t]*(?=[({])")
CONTENT_ARG = re.compile(r"\bcontent\s*=\s*\{")

# handlers: calls whose argument or trailing lambda is the reaction to a user's input
CALL_HANDLER = re.compile(
    r"\b(set[A-Z]\w*Listener|addTextChangedListener|doAfterTextChanged|doOnTextChanged|addOnTabSelectedListener|"
    r"addOnPageChangeListener|registerOnPageChangeCallback|addOnItemTouchListener|addCallback|setPositiveButton|"
    r"setNegativeButton|setNeutralButton|setItems|setSingleChoiceItems|setMultiChoiceItems|ItemTouchHelper|"
    r"OnBackPressedCallback|GestureDetector|GestureDetectorCompat|ScaleGestureDetector|clickable|combinedClickable|"
    r"toggleable|triStateToggleable|selectable|pointerInput|draggable|draggable2D|anchoredDraggable|swipeable|"
    r"SwipeToDismissBox|SwipeToDismiss|BackHandler|PredictiveBackHandler|KeyboardActions|onKeyEvent|"
    r"onPreviewKeyEvent)[ \t]*(?=[({])")
INPUT_LISTENER = ("Click", "Select", "Change", "Check", "Refresh", "Query", "Action", "Swipe", "Tap", "Seek", "Touch",
                  "Drag", "Key", "Scroll", "Item", "Navigation", "Rating")
NON_INPUT_LISTENER = re.compile(
    r"setOn(?:Prepared|Completion|Error|Info|SeekComplete|BufferingUpdate|VideoSizeChanged|ApplyWindowInsets|"
    r"SystemUiVisibilityChange|Show|LayoutChange|HierarchyChange|Dismiss|Cancel|FocusChange|AttachStateChange|"
    r"Timeout|Draw|PreDraw|GlobalLayout|Load\w*|Complete\w*)Listener")
NAMED_ARG = re.compile(r"\b(on[A-Z]\w*)[ \t]*=(?!=)[ \t\n]*")
NON_INPUT_ARG = re.compile(
    r"on(?:Dispose|Draw\w*|SizeChanged|GloballyPositioned|Placed|TextLayout|Result|Success|Error|Failure|Loading|"
    r"Loaded|Complete\w*|Create\w*|Start|Stop|Pause|Resume|Destroy|Attach\w*|Detach\w*|Bind\w*|Update|Release|Reset|"
    r"Remembered|Forgotten|Abandoned|Measure\w*|Layout\w*|State\w*|Each|Next|Subscribe|Response|Commit|Active|"
    r"Changed|Timeout|FocusChanged|Focus\w*)")
HANDLER_FUNS = {
    "onBackPressed", "onKeyDown", "onKeyUp", "onKeyLongPress", "onKeyShortcut", "onTouchEvent", "onTouch", "onFling",
    "onDoubleTap", "onSingleTapConfirmed", "onSingleTapUp", "onLongPress", "onScale", "onScaleBegin",
    "onOptionsItemSelected", "onContextItemSelected", "onMenuItemClick", "onMenuItemSelected",
    "onNavigationItemSelected", "onActionItemClicked", "onClick", "onLongClick", "onItemClick", "onItemLongClick",
    "onItemSelected", "onQueryTextSubmit", "onQueryTextChange", "onCheckedChanged", "onProgressChanged",
    "onStopTrackingTouch", "onEditorAction", "onPreferenceClick", "onPreferenceChange", "onPreferenceTreeClick",
    "onSwiped", "onMove", "onSupportNavigateUp", "onSearchRequested"}
JAVA_CASE = re.compile(r"\bcase[ \t]+(?:android\.)?R\.id\.(\w+)[ \t]*(:|->)")
KT_BRANCH = re.compile(r"\bR\.id\.(\w+)(?:[ \t]*,[ \t\n]*(?:android\.)?R\.id\.\w+)*")  # a branch if -> follows
ID_TEST = re.compile(r"\b(?:itemId|id|getItemId\(\)|getId\(\))[ \t]*==[ \t]*(?:android\.)?R\.id\.(\w+)")
CASE_TOKEN = re.compile(r"[{}]|\bcase\b|\bdefault\b")
BRANCH_IDS = re.compile(r"R\.id\.(\w+)")
CATCH = re.compile(r"\b(?:catch[ \t]*(?:\([^()]*\)[ \t]*)?|onFailure[ \t]*)\{")

# a toast or snackbar, also through a helper, the app's own or a library's: toast(R.string.x), showErrorToast(e),
# ToastUtils.showSuccess(...) (never a style class's constructor, nor a helper's setup)
MESSAGE = re.compile(r"\b(Toast\.makeText|Snackbar\.make|[a-z]\w{0,60}(?:Toast|Snackbar)\w{0,60}|toast\w{0,60}|"
                     r"snackbar\w{0,60}|\w{0,60}(?:Toast|Snackbar)\w{0,60}\.(?!init\b|setup\b|install\b|cancel\b|"
                     r"set[A-Z])[a-z]\w{0,60}|setMessage|AlertDialog)[ \t]*(?=\()")  # runs bounded: no quadratic retries
IO = re.compile(
    r"\b(ACTION_SEND(?:TO|_MULTIPLE)?|ACTION_VIEW|ACTION_CREATE_DOCUMENT|ACTION_OPEN_DOCUMENT(?:_TREE)?|"
    r"ACTION_GET_CONTENT|ACTION_PICK|ACTION_DIAL|ACTION_EDIT|ACTION_INSERT|ACTION_IMAGE_CAPTURE|ACTION_VIDEO_CAPTURE|"
    r"createChooser|setPrimaryClip|PrintManager|ActivityResultContracts\.(?:GetContent|GetMultipleContents|"
    r"OpenDocument|OpenMultipleDocuments|OpenDocumentTree|CreateDocument|TakePicture|TakePicturePreview|CaptureVideo|"
    r"PickVisualMedia|PickMultipleVisualMedia|PickContact))\b")
PERMISSION = re.compile(r"\b(requestPermissions|RequestPermission|RequestMultiplePermissions|rememberPermissionState|"
                        r"rememberMultiplePermissionsState|launchPermissionRequest|launchMultiplePermissionRequest)\b")
NOTIFY = re.compile(r"\b(NotificationCompat\.Builder|Notification\.Builder)\b")
WRAPPER_NAME = re.compile(r"\w*(?:[Tt]oast|[Ss]nackbar)\w*")

PREF_DECL = re.compile(r"\b(?:boolean|int|string|long|float|double|stringSet)PreferencesKey[ \t]*\([ \t]*(?:name[ \t]*="
                       r"[ \t]*)?")
PREF_ACCESS = re.compile(r"\.[ \t]*(?:get|put)(?:Boolean|Int|String|Long|Float|StringSet)[ \t]*\([ \t]*")
FIND_PREF = re.compile(r"\bfindPreference(?:<[\w.?]{1,200}>)?[ \t]*\([ \t]*")
PREF_RECEIVER = re.compile(r"(?i)pref|setting|edit|\bsp\b|storage")
CONST = re.compile(r"\b(?:const[ \t]+val|val|static[ \t]+final[ \t]+String|final[ \t]+static[ \t]+String)[ \t]+(\w+)"
                   r"[ \t]*(?::[ \t]*String[ \t]*)?=[ \t]*\"")
KEY_ARG = re.compile(r"\"([^\"\n]*)\"|(?:getString[ \t]*\([ \t]*)?R\.string\.(\w+)|([A-Za-z_][\w.]*)")

SYSTEM_ACTION = re.compile(r"BOOT_COMPLETED|QUICKBOOT|PACKAGE_|MY_PACKAGE|TIME_SET|TIMEZONE|TIME_CHANGED|"
                           r"LOCALE_CHANGED|MESSAGING_EVENT|INSTANCE_ID|CONNECTIVITY|BATTERY|POWER_|SCREEN_O|"
                           r"USER_PRESENT|DATE_CHANGED|MEDIA_MOUNTED|LOCKED_BOOT")
GENERIC_RECEIVER = {"it", "this", "view", "v", "builder", "dialog", "binding", "root", "itemView", "holder", "context",
                    "requireView", "getView", "requireActivity", "activity", "Modifier", "modifier", "super"}
RECEIVER_ID = re.compile(r"R\.id\.(\w+)[ \t]*\)[ \t]*(?:!!|\?)?[ \t\n]*\.[ \t]*$")
RECEIVER = re.compile(r"([A-Za-z_]\w*)[ \t]*(?:!!|\?)?[ \t\n]*\.[ \t]*$")


def posix_key(rel: PurePath) -> str:
    """The one key for every ordering and every stored path: the POSIX form, case kept (Windows and Linux agree)."""
    return rel.as_posix()


def _close(code: str, start: int, opening: str, closing: str) -> tuple[int, bool]:
    """Where the element opened just before `start` ends: its `closing` tag's index, else (never closed) the next
    `opening`'s or the text's end, and whether it closed. Never searched past the next `opening`, so many unclosed
    ones read the text once, not to its end each."""
    stop = code.find(opening, start)
    stop = len(code) if stop < 0 else stop
    end = code.find(closing, start, stop)
    return (end, True) if end >= 0 else (stop, False)


def _check(deadline: float | None) -> None:
    if deadline is not None and time.monotonic() > deadline:
        raise TimeoutError("anchor extraction ran past its deadline")


def _spaces(s: str) -> str:
    return NOT_NL.sub(" ", s)


def _norm_id(name: str) -> str:
    """A view id as code and XML both name it: save_button, saveButton -> savebutton."""
    return name.replace("_", "").lower()


def _skipped(parent: PurePosixPath, name: str) -> bool:
    return name in SKIP_DIRS or (parent.name == "src" and name.startswith(("test", "androidTest")))


def _wanted(parent: PurePosixPath, name: str) -> bool:
    if name.endswith((".kt", ".java")) or name == "AndroidManifest.xml":
        return True
    return name.endswith(".xml") and parent.parent.name == "res" and RES_FOLDER.fullmatch(parent.name) is not None


def _walk(root: Path, deadline: float | None = None, skipped=_skipped, wanted=_wanted,
          limit: int | None = MAX_FILE_BYTES):
    """(POSIX relative path, path) of every file worth reading (`wanted`, at most `limit` bytes), in no order; links,
    junctions and `skipped` folders are never entered, unreadable folders are passed over."""
    stack = [(root, PurePosixPath())]
    while stack:
        _check(deadline)
        folder, rel = stack.pop()
        try:
            with os.scandir(folder) as it:
                entries = list(it)
        except OSError:
            continue
        for e in entries:
            try:
                if e.is_symlink() or e.is_junction():
                    continue
                if e.is_dir(follow_symlinks=False):
                    if not skipped(rel, e.name):
                        stack.append((Path(e.path), rel / e.name))
                elif e.is_file(follow_symlinks=False) and wanted(rel, e.name):
                    if limit is None or e.stat(follow_symlinks=False).st_size <= limit:
                        yield posix_key(rel / e.name), Path(e.path)
            except OSError:
                continue


def is_android(source: Path, deadline: float | None = None) -> bool:
    """An AndroidManifest.xml somewhere under the tree (outside build output and tests). TimeoutError past
    `deadline`."""
    return any(rel.endswith("AndroidManifest.xml") for rel, _ in _walk(source, deadline))


def _read(path: Path) -> str | None:
    """The text, or None for a file that can't be read, is binary or grew past the budget. Undecodable bytes become
    U+FFFD; a BOM is dropped; CRLF and CR become LF (lines stay the editor's)."""
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0))
        with os.fdopen(fd, "rb") as f:
            data = f.read(MAX_FILE_BYTES + 1)
    except OSError:
        return None
    if len(data) > MAX_FILE_BYTES or b"\0" in data:
        return None
    return data.decode("utf-8", "replace").removeprefix("﻿").replace("\r\n", "\n").replace("\r", "\n")


def _string_end(text: str, j: int, kotlin: bool) -> int:
    n = len(text)
    while j < n:
        c = text[j]
        if c == '"' or c == "\n":
            return j
        if c == "\\":
            j += 2
            continue
        if kotlin and c == "$" and text.startswith("{", j + 1):
            depth = 0
            while j < n and text[j] != "\n":
                if text[j] == "{":
                    depth += 1
                elif text[j] == "}":
                    depth -= 1
                    if depth == 0:
                        break
                j += 1
        j += 1
    return n


def _comment_end(text: str, i: int, kotlin: bool) -> int:
    if not kotlin:
        e = text.find("*/", i + 2)
        return len(text) if e < 0 else e + 2
    depth, j, n = 0, i, len(text)  # Kotlin's block comments nest
    while j < n:
        if text.startswith("/*", j):
            depth, j = depth + 1, j + 2
        elif text.startswith("*/", j):
            depth, j = depth - 1, j + 2
            if depth == 0:
                return j
        else:
            j += 1
    return n


def blank_code(text: str, kotlin: bool, headers: re.Pattern = HEADER_LINE) -> str:
    """Comments, string and char contents, `headers` (import and package lines) as spaces; quotes, offsets and
    newlines kept."""
    out, last, i, n = [], 0, 0, len(text)
    while (m := CODE_TOKEN.search(text, i)) is not None:
        a, tok = m.start(), m.group()
        if tok == "'":
            c = CHAR_LIT.match(text, a)
            if c is None:
                i = a + 1
                continue
            s, e, i = a + 1, c.end() - 1, c.end()
        elif tok == "//":
            e = text.find("\n", a)
            s, e = a, n if e < 0 else e
            i = e
        elif tok == "/*":
            s, e = a, _comment_end(text, a, kotlin)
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
            s, e = a + 1, _string_end(text, a + 1, kotlin)
            i = min(e + 1, n)
        out.append(text[last:s])
        out.append(_spaces(text[s:e]))
        last = e
    out.append(text[last:])
    return headers.sub(lambda m: _spaces(m.group()), "".join(out))


def blank_xml(text: str) -> str:
    out, last = [], 0
    while (a := text.find("<!--", last)) >= 0:
        e = text.find("-->", a + 4)
        e = len(text) if e < 0 else e + 3
        out += [text[last:a], _spaces(text[a:e])]
        last = e
    out.append(text[last:])
    return "".join(out)


class Src:
    def __init__(self, rel: str, text: str):
        self.rel, self.text = rel, text
        self.kotlin = rel.endswith(".kt")
        self.is_code = self.kotlin or rel.endswith(".java")
        self.code = blank_code(text, self.kotlin) if self.is_code else blank_xml(text)
        self.ref = self.code  # the code with preview bodies blanked too: what counts as a reference
        self.nl = array("I", (m.start() for m in re.finditer("\n", text)))  # compact: a 1 MB file of newlines
        self.res = RES_FILE.search(rel)
        self._pairs: dict[int, int] | None = None
        self._openers: dict[int, int] | None = None
        self._ends: _Stops | None = None

    def line(self, pos: int) -> int:
        return bisect.bisect_left(self.nl, pos) + 1

    @property
    def pairs(self) -> dict[int, int]:
        if self._pairs is None:
            self._pairs, stacks = {}, {"(": [], "{": [], "[": []}
            closing = {")": "(", "}": "{", "]": "["}
            for m in BRACKET.finditer(self.code):
                c = m.group()
                if c in stacks:
                    stacks[c].append(m.start())
                elif stacks[closing[c]]:
                    self._pairs[stacks[closing[c]].pop()] = m.start()
        return self._pairs

    def close(self, i: int) -> int:
        return self.pairs.get(i, i)

    def opener(self, j: int) -> int | None:
        if self._openers is None:
            self._openers = {v: k for k, v in self.pairs.items()}
        return self._openers.get(j)

    def expr_end(self, i: int) -> int:
        """The end of the expression starting at i, a non-blank character: a depth-0 newline the next line doesn't
        continue, `;`, `,`, or the bracket closing an outer one."""
        if self._ends is None:
            self._ends = _Stops(self.code, r"[()[\]{};,\n]", "([{", ")]}",
                                lambda c, j: c in ")]};," or c == "\n" and _line_ends(self.code, j))
        end = self._ends.first(i)
        return len(self.code) if end is None else end


def _skip_ws(code: str, i: int, newlines: bool = True) -> int:
    ws = " \t\n" if newlines else " \t"
    while i < len(code) and code[i] in ws:
        i += 1
    return i


def _returns(d) -> bool:
    """A function declared to return a value (`): State`, not Unit): a presenter or a label, never a screen."""
    return bool(d.params and re.match(r"\s*:\s*(?!Unit\b)\w", d.src.code[d.params[1] + 1:d.body[0]]))


def _back_ws(code: str, j: int) -> int:
    while j >= 0 and code[j] in " \t\n":
        j -= 1
    return j


def _word_back(code: str, j: int) -> int | None:
    """The start of the [\\w.] run ending at j, None when code[j] isn't in one."""
    if j < 0 or not (code[j].isalnum() or code[j] in "_."):
        return None
    while j > 0 and (code[j - 1].isalnum() or code[j - 1] in "_."):
        j -= 1
    return j


def _prefix(src: Src, pos: int) -> tuple[int, frozenset[str]]:
    """The annotations and modifiers right before `pos`: (where they start, their names)."""
    code, start, names = src.code, pos, set()

    def generic(k: int) -> int:  # @Destination<RootGraph>: the end of the name before its type argument
        return _back_ws(code, lt - 1) if k >= 0 and code[k] == ">" and (lt := code.rfind("<", 0, k)) > 0 else k

    while True:
        j = _back_ws(code, start - 1)
        if j >= 0 and code[j] == ")":
            o = src.opener(j)
            k = generic(_back_ws(code, o - 1)) if o is not None else -1
            w = _word_back(code, k) if o is not None else None
            if not w or code[w - 1] != "@":
                break
            names.add(code[w:k + 1].rsplit(".", 1)[-1])
            start = w - 1
            continue
        if j >= 0 and code[j] == ">":
            w = _word_back(code, k := generic(j))
            if not w or code[w - 1] != "@":
                break
            names.add(code[w:k + 1].rsplit(".", 1)[-1])
            start = w - 1
            continue
        w = _word_back(code, j)
        if w is None:
            break
        word = code[w:j + 1]
        if w > 0 and code[w - 1] == "@":
            names.add(word.rsplit(".", 1)[-1])
            start = w - 1
        elif word in MODIFIERS:
            names.add(word)
            start = w
        else:
            break
    return start, frozenset(names)


class _Stops:
    """Walks that end at the first stop at their own bracket depth, the stops being a fixed set of the text's
    characters. A walk reads the text from its start until the walks have read as much as the text holds; then the
    text is indexed once (its stops by depth, then place), so a walk is a few bisects and many walks never read the
    text squared. Most files never get that far, so they don't pay for the index."""

    def __init__(self, code: str, events: str, opening: str, closing: str, stop):
        self.code, self.events, self.opening, self.closing, self.stop = code, re.compile(events), opening, closing, stop
        self.credit, self.opens, self.closes, self.stops = len(code), array("I"), array("I"), None

    def first(self, i: int, end: int | None = None) -> int | None:
        """The first stop at or after i, and before end, at the depth before i; None when there is none."""
        end = len(self.code) if end is None else end
        if self.stops is None:
            reach, depth = min(end, i + self.credit), 0
            for m in self.events.finditer(self.code, i, reach):
                c = m.group()
                if depth == 0 and self.stop(c, m.start()):
                    self.credit -= m.start() - i
                    return m.start()
                depth += (c in self.opening) - (c in self.closing)
            self.credit -= reach - i
            if reach == end:
                return None
            self.index()
        d = bisect.bisect_left(self.opens, i) - bisect.bisect_left(self.closes, i) - self.low  # the depth before i
        lo, hi = self.starts[d:d + 2] if 0 <= d < len(self.starts) - 1 else (0, 0)
        k = bisect.bisect_left(self.stops, i, lo, hi)
        return self.stops[k] if k < hi and self.stops[k] < end else None

    def index(self) -> None:
        places, depths, depth = array("I"), array("i"), 0
        for m in self.events.finditer(self.code):
            c = m.group()
            if self.stop(c, m.start()):  # at the depth before it: a closer stops the walk it ends
                places.append(m.start())
                depths.append(depth)
            if c in self.opening:
                depth += 1
                self.opens.append(m.start())
            elif c in self.closing:
                depth -= 1
                self.closes.append(m.start())
        # all stops in one array, by depth, then place (a counting sort): a list per depth is too big when brackets
        # nest deep. Depth d's stops are stops[starts[d - low]:starts[d - low + 1]]
        self.low = min(depths, default=0)
        counts = array("I", bytes(4 * (max(depths, default=0) - self.low + 2)))
        for d in depths:
            counts[d - self.low + 1] += 1
        self.starts = array("I", accumulate(counts))
        self.stops, fill = array("I", places), array("I", self.starts)
        for p, d in zip(places, depths):
            self.stops[fill[d - self.low]] = p
            fill[d - self.low] += 1


def _line_ends(code: str, j: int) -> bool:
    """An expression's walk stops at the newline at j: the first of its blank run (a walk going on jumps the rest),
    where neither this line's last character nor the next line's first goes on."""
    p = j - 1
    while p >= 0 and code[p] in " \t":
        p -= 1
    if p < 0 or code[p] in "\n=+-*/|&.(:,{":
        return False
    k = re.compile(r"[ \t\n]*").match(code, j).end()  # _skip_ws at C speed: no walk is charged for the run
    return not (k < len(code) and code[k] in ".?:+-*/|&=")


def _continues(code: str, i: int) -> bool:
    """A class header goes on past the newline at i."""
    p = _back_ws(code, i - 1)
    if p >= 0 and code[p] in ",:(<&":
        return True
    k = re.compile(r"[ \t\n]*").match(code, i).end()  # as in _line_ends
    return k < len(code) and (code[k] in ":,({<@" or re.match(
        r"(?:extends|implements|where|constructor|private|internal|protected|public)\b", code[k:k + 12]) is not None)


@dataclass(eq=False)
class Decl:
    kind: str  # "class" or "fun"
    name: str
    src: Src
    start: int  # where its annotations and modifiers start
    at: int  # the name's offset
    end: int  # the body's end (or the header's, without a body)
    body: tuple[int, int] | None
    mods: frozenset[str]
    supers: tuple[str, ...] = ()
    params: tuple[int, int] | None = None
    owner: Decl | None = None  # the innermost class around it
    top: bool = False


def _super_names(header: str) -> tuple[str, ...]:
    for _ in range(8):
        cut = re.sub(r"<[^<>]*>|\([^()]*\)", "", header)
        if cut == header:
            break
        header = cut
    # each name once: a header may repeat one thousands of times, and every reader takes the names as a set
    words = dict.fromkeys(re.findall(r"[A-Za-z_][\w.]*", header))
    return tuple(dict.fromkeys(w.rsplit(".", 1)[-1] for w in words if w not in ("extends", "implements", "by", "where")))


def _classes(src: Src) -> list[Decl]:
    code, out = src.code, []
    angles = _Stops(code, "[<>]", "<", ">", lambda c, j: c == ">")
    # a header ends at its first {, }, ; or = at its own bracket depth, or a newline it doesn't go on past. A blank
    # run is one event: no header starts past its first newline, and _continues answers the same for all of them
    heads = _Stops(code, r"[()[\]{};=]|\n[ \t\n]*", "([", ")]",
                   lambda c, j: c in "{};=" or c[0] == "\n" and not _continues(code, j))
    colons = _Stops(code, r"[()[\]:]", "([", ")]", lambda c, j: c == ":")
    for m in CLASS_HEAD.finditer(code):
        i = _skip_ws(code, m.end())
        if i < len(code) and code[i] == "<":  # its type parameters: past the > closing them, else to the end
            close = angles.first(i + 1)
            i = len(code) if close is None else close + 1
        # shortcut: a class head may read 3,000 header characters, read each header once if that gets too slow
        head_from, limit = i, min(len(code), i + 3000)
        i = heads.first(i, limit)
        i = limit if i is None else i
        body = (i, src.close(i)) if i < limit and code[i] == "{" else None
        header = code[head_from:i]
        if src.kotlin:
            colon = colons.first(head_from, i)
            supers = _super_names(code[colon + 1:i]) if colon is not None else ()
        else:
            ext = re.search(r"\b(?:extends|implements)\b", header)
            supers = _super_names(header[ext.start():]) if ext else ()
        start, mods = _prefix(src, m.start())
        out.append(Decl("class", m.group(1), src, start, m.start(1), body[1] if body else i, body, mods, supers))
    return out


def _kotlin_funs(src: Src) -> list[Decl]:
    code, out = src.code, []
    # a header ends at its first {, }, = or ; at its own paren depth, or a newline no {, =, : or where goes on from
    heads = _Stops(code, r"[(){}=;\n]", "(", ")", lambda c, j: c in "{}=;" or c == "\n" and not re.match(
        r"\s*[{=:]|\s*where\b", code[j:j + 40]))
    for m in KT_FUN.finditer(code):
        paren = code.find("(", m.end(), m.end() + 300)
        if paren < 0 or any(c in code[m.end():paren] for c in "{}=;"):
            continue
        name = re.search(r"([A-Za-z_]\w*)[ \t]*$", code[m.end():paren])
        if not name:
            continue
        close = src.close(paren)
        if close == paren:
            continue
        i, body = heads.first(close + 1), None
        if i is not None and code[i] == "{":
            body = (i, src.close(i))
        elif i is not None and code[i] == "=":
            b = _skip_ws(code, i + 1)
            body = (b, src.expr_end(b))
        start, mods = _prefix(src, m.start())
        at = m.end() + name.start(1)
        out.append(Decl("fun", name.group(1), src, start, at, body[1] if body else close, body, mods,
                        params=(paren, close)))
    return out


def _java_methods(src: Src) -> list[Decl]:
    code, out = src.code, []
    for m in CALLISH.finditer(code):
        name = m.group(1)
        if name in JAVA_KW:
            continue
        j = _back_ws(code, m.start() - 1)
        if j < 0 or not (code[j].isalnum() or code[j] in "_>]"):
            continue
        w = _word_back(code, j) if code[j] not in ">]" else None
        if w is not None and code[w:j + 1] in ("new", "return", "throw", "else", "case", "yield"):
            continue
        paren = m.end() - 1
        close = src.close(paren)
        t = THROWS.match(code, close + 1) if close != paren else None
        if t is None:
            continue
        brace = t.end() - 1
        type_start = j  # back over the return type: Map.Entry<K, V>[] and the like, at most RETURN_TYPE chars
        floor = max(0, j - RETURN_TYPE)
        while type_start > floor and code[type_start] in "]>":
            if code[type_start] == "]":
                type_start = _back_ws(code, code.rfind("[", floor, type_start) - 1)
                continue
            depth = 0
            while type_start > floor:
                depth += {">": 1, "<": -1}.get(code[type_start], 0)
                type_start -= 1
                if depth == 0:
                    break
            type_start = _back_ws(code, type_start)
        w = _word_back(code, type_start)
        start, mods = _prefix(src, w if w is not None else m.start())
        out.append(Decl("fun", name, src, start, m.start(1), src.close(brace), (brace, src.close(brace)), mods,
                        params=(paren, close)))
    return out


def _decls(src: Src) -> list[Decl]:
    classes = _classes(src)
    funs = _kotlin_funs(src) if src.kotlin else _java_methods(src)
    decls = sorted(classes + funs, key=lambda d: d.at)
    # owner: the smallest class (end - start, the first on a tie) whose body holds d.at. Class bodies are brace pairs,
    # so the ones open at a place are a stack; each entry keeps the smallest of itself and those under it
    opens, stack, k = sorted((c.body[0], n) for n, c in enumerate(classes) if c.body), [], 0
    # top: in no function's body; their ends' running maximum, in order of their starts
    bodies = sorted(f.body for f in funs if f.body)
    starts, reach = [s for s, _ in bodies], list(accumulate((e for _, e in bodies), max))
    for d in decls:
        while k < len(opens) and opens[k][0] < d.at:
            c = classes[opens[k][1]]
            while stack and stack[-1][0] < c.body[0]:
                stack.pop()
            mine = (c.end - c.start, opens[k][1])
            stack.append((c.body[1], min(mine, stack[-1][1]) if stack else mine))
            k += 1
        while stack and stack[-1][0] <= d.at:
            stack.pop()
        d.owner = classes[stack[-1][1][1]] if stack else None
        n = bisect.bisect_left(starts, d.at)
        d.top = d.owner is None and not (n and reach[n - 1] > d.at)
    return decls


@dataclass(eq=False)
class Site:
    kind: str
    src: Src
    pos: int
    end: int
    name: str
    keys: tuple[str, ...] = ()
    label: str = ""  # the user-visible text it declares (strong)
    regions: tuple[tuple[int, int], ...] = ()  # where to look for a string resource, in order (weak)
    role: str = ""  # call, arg, override, branch, xml, decl, dest
    args: tuple[int, int] | None = None
    target: str = ""  # an entry's component class
    screen: Screen | None = None

    @property
    def line(self) -> int:
        return self.src.line(self.pos)

    def holds(self, other: Site) -> bool:
        return other.src is self.src and self.pos <= other.pos <= self.end and other is not self


@dataclass(eq=False)
class Screen:
    kind: str  # class, composable, destination
    name: str
    src: Src
    at: int
    start: int
    end: int
    decl: Decl | None = None
    forced: bool = False  # a destination shows it
    added: bool = False  # a newer style (Content(), Children, Circuit, generated, Conductor), not a classic one
    parent: Screen | None = None

    def root(self) -> Screen:
        s = self
        while s.parent is not None:
            s = s.parent
        return s


class _Run:
    def __init__(self, files: list[Src], deadline: float | None):
        self.files, self.deadline = files, deadline
        self.code = [s for s in files if s.is_code]
        self.strings: dict[str, str] = {}
        self.id_text: dict[str, str] = {}
        self.sites: list[Site] = []
        self.dropped: Counter[str] = Counter()
        self.decls: dict[str, list[Decl]] = {}
        self.consts: dict[str, str] = {}
        self.helpers: dict[Decl, bool] = {}  # in_helper's answer per declaration
        self.param_names: dict[Decl, set[str]] = {}  # passes_through's parameter names per function
        self.string_refs: dict[str, tuple[_Found, list[int]]] = {}  # string_in's, per file
        self.string_places: dict[str, list[int]] = {}  # string_ref's, per file
        self.calls_in: dict[str, _Calls] = {}  # per file, for destinations() and child_branches()

    def resolve(self, value: str) -> str:
        if value.startswith("@string/"):
            return self.strings.get(value[8:], "")
        return "" if value.startswith(("@", "?")) else _clean(value)

    def resources(self) -> None:
        for s in self.files:
            if re.search(r"(?:^|/)res/values/[^/]+$", s.rel):
                for m in STRING_OPEN.finditer(s.code):
                    e, closed = _close(s.code, m.end(), "<string", "</string>")
                    name = dict(ATTR.findall(m.group(1))).get("name")
                    if closed and name and name not in self.strings:
                        self.strings[name] = _clean(s.text[m.end():e])
        for s in self.files:
            if s.res and s.res.group(1) in ("layout", "menu"):
                for m in XML_TAG.finditer(s.code):
                    attrs = dict(ATTR.findall(m.group(3)))
                    vid = attrs.get("android:id", "").rpartition("/")[2]
                    for a in ("android:text", "android:title", "app:title", "android:hint",
                              "android:contentDescription"):
                        if vid and _norm_id(vid) not in self.id_text and (text := self.resolve(attrs.get(a, ""))):
                            self.id_text[_norm_id(vid)] = text
                            break

    def string_in(self, src: Src, regions) -> str:
        if src.rel not in self.string_refs:  # the file's references, and from each the next one with a known string
            refs = _Found(src.code, STRING_REF)
            known = [len(refs.starts)] * (len(refs.starts) + 1)
            for k in range(len(refs.starts) - 1, -1, -1):
                known[k] = k if self.strings.get(refs.match(k)[1]) else known[k + 1]
            self.string_refs[src.rel] = refs, known
        refs, known = self.string_refs[src.rel]
        for a, b in regions:
            inside = refs.within(a, max(a, b + 1))
            if inside is None:  # an end inside a reference or a word: the region itself
                for m in STRING_REF.finditer(src.code, a, max(a, b + 1)):
                    if text := self.strings.get(m.group(1)):
                        return text
            elif (k := known[inside.start]) < inside.stop:
                return self.strings[refs.match(k)[1]]
        return ""

    def string_ref(self, src: Src, pos: int, endpos: int) -> re.Match | None:
        """STRING_REF.search(src.code, pos, endpos), from the places it can match at: the first one decides."""
        if src.rel not in self.string_places:
            self.string_places[src.rel] = [m.start() for m in STRING_AT.finditer(src.code)]
        places = self.string_places[src.rel]
        k = bisect.bisect_left(places, pos)
        return STRING_REF.match(src.code, places[k], endpos) if k < len(places) else None

    def parse(self) -> None:
        for s in self.code:
            _check(self.deadline)
            self.decls[s.rel] = _decls(s)
            for m in CONST.finditer(s.code):
                close = s.text.find('"', m.end())
                if close >= 0:
                    value = s.text[m.end():close]
                    self.consts[m.group(1)] = value if self.consts.get(m.group(1), value) == value else "\0"
        self.composables = {d.name for ds in self.decls.values() for d in ds if d.kind == "fun"
                            and "Composable" in d.mods and not _preview(d)}
        self.previews: dict[str, list[Decl]] = {}
        for s in self.code:
            prev = [d for d in self.decls[s.rel] if d.kind == "fun" and _preview(d)]
            self.previews[s.rel] = prev
            if prev:
                chars, done = list(s.code), 0
                for d in sorted(prev, key=lambda d: d.start):  # each character once: a preview inside one is blank
                    a = max(d.start, done)
                    if d.end + 1 > a:
                        chars[a:d.end + 1] = _spaces(s.code[a:d.end + 1])
                        done = d.end + 1
                s.ref = "".join(chars)
        self.tokens: dict[str, Counter[str]] = {}
        self.all_tokens: Counter[str] = Counter()
        for s in self.files:
            _check(self.deadline)
            t = Counter(WORD.findall(s.ref))
            self.tokens[s.rel] = t
            self.all_tokens.update(t)
        # on a tie the first declared, as `_decls` orders: by the name's place, a class before a function
        decls = [d for ds in self.decls.values() for d in ds]
        # each composable's name -> per file holding it, where it is a whole word of the file's ref: what
        # rf"\b{name}\b" finds there, a declaration name being a word; each file read once (call_sites, drop())
        names, self.uses = {d.name for d in decls if d.kind == "fun" and "Composable" in d.mods}, {}
        for f in self.code:
            if not names.isdisjoint(self.tokens[f.rel]):
                for m in re.finditer(r"\w+", f.ref):
                    if m[0] in names:
                        self.uses.setdefault(m[0], {}).setdefault(f.rel, []).append(m.start())
        self.fun_bodies = _Least((d for d in decls if d.kind == "fun" and d.body), lambda d: d.body,
                                 lambda d: (d.end - d.start, d.at))
        self.smallest = _Least(decls, lambda d: (d.start, d.end), lambda d: (d.end - d.start, d.at, d.kind == "fun"))
        self.first_class = _Least((d for d in decls if d.kind == "class"), lambda d: (d.start, d.end), lambda d: d.at)

    def fun_at(self, src: Src, pos: int) -> Decl | None:
        return self.fun_bodies.at(src, pos)

    def enclosing_name(self, src: Src, pos: int) -> str:
        d = self.fun_at(src, pos) or self.smallest.at(src, pos)
        return d.name if d is not None else PurePosixPath(src.rel).stem

    def add(self, kind: str, src: Src, pos: int, end: int, name: str, **kw) -> Site:
        site = Site(kind, src, pos, end, name, **kw)
        self.sites.append(site)
        return site

    def code_sites(self, src: Src) -> None:
        code, marks = src.code, None  # marks: the file's LAMBDA_MARK and `{` or `->` places, once a call has arguments
        for m in CALL_HANDLER.finditer(code):
            word = m.group(1)
            if word.startswith("set") and word.endswith("Listener") and (
                    NON_INPUT_LISTENER.fullmatch(word)
                    or not (word.startswith("setOn") or any(w in word for w in INPUT_LISTENER))):
                continue
            if word == "addCallback" and "onBackPressedDispatcher" not in code[max(0, m.start() - 60):m.start()]:
                continue
            i = m.end()
            args = (i, src.close(i)) if code[i] == "(" else None
            end, lam = args[1] if args else i, None
            k = _skip_ws(code, end + 1, newlines=False) if args else i
            if k < len(code) and code[k] == "{":
                lam = (k, src.close(k))
                end = lam[1]
            if args and marks is None:
                marks = _Found(code, LAMBDA_MARK), _Found(code, re.compile(r"\{|->"))
            a, b = (args[0] + 1, args[1]) if args else (i, i)  # its arguments, inside the parentheses
            if lam is None and (not args or marks[0].first(a, b) is None):
                if word.startswith("set") and re.compile(r"\s*(?:this|[A-Za-z_]\w*)\s*").fullmatch(code, a, b):
                    self.dropped["pass_through"] += 1
                continue
            if _empty(code, i, end):
                self.dropped["empty"] += 1
                continue
            view = self.receiver(src, m.start())
            call = self.call_around(src, m.start())  # Row(Modifier.clickable {...}) { Text(...) }: the Row's text
            lead = marks[1].first(a, b) if args else None  # its own arguments, never its body: a toast there is no label
            own = (args[0], args[1] if lead is None else lead) if args else None
            regions = ((own,) if own else ()) + ((call,) if call else ())
            self.add("handler", src, m.start(), end, view or self.enclosing_name(src, m.start()), regions=regions,
                     label=self.id_text.get(_norm_id(view), "") if view else "", role="call", args=args)
        if src.kotlin and "@Composable" in code:  # Compose's callbacks; elsewhere onX = {...} is plumbing
            for m in NAMED_ARG.finditer(code):
                word = m.group(1)
                p = _back_ws(code, m.start() - 1)
                if NON_INPUT_ARG.fullmatch(word) or p < 0 or code[p] not in "(,":
                    continue
                v = m.end()
                if v < len(code) and code[v] == "{":
                    end = src.close(v)
                    if _empty(code, v, end):
                        self.dropped["empty"] += 1
                        continue
                    if self.passes_through(src, m.start(), v + 1, end):
                        self.dropped["pass_through"] += 1
                        continue
                elif ref := re.match(r"[\w.]*::\w+", code[v:v + 200]):
                    end = v + ref.end()
                elif re.match(r"[A-Za-z_]\w*[ \t\n]*[,)]", code[v:v + 200]):
                    self.dropped["pass_through"] += 1
                    continue
                else:
                    continue
                call = self.call_around(src, m.start())
                callee = WORD.findall(code[max(0, call[0] - 80):call[0]])[-1:] if call else []
                name = word if callee and callee[0] in self.project_funs else self.enclosing_name(src, m.start())
                regions = ((call[0], m.start()), (end, call[1])) if call else ()
                self.add("handler", src, m.start(), end, name, regions=regions, role="arg")
        for d in self.decls[src.rel]:
            if d.kind == "fun" and d.name in HANDLER_FUNS and d.body:
                plain = {"return", "true", "false", "super", "null", d.name}  # up to its first other word, if any
                if all(w[0] in plain for w in WORD.finditer(code, d.body[0], d.body[1] + 1)):
                    self.dropped["empty"] += 1
                    continue
                self.add("handler", src, d.at, d.end, d.name, role="override")
        self.branches(src)
        self.effects(src)
        self.code_settings(src)
        if src.kotlin and NAV_FILE.search(code):
            self.destinations(src)
        if src.kotlin:
            self.content_screens(src)
            if "Children" in code:
                self.child_branches(src)

    def child_branches(self, src: Src) -> None:
        """Decompose's `Children(stack) { when (val child = it.instance) { is Root.Child.List -> ListContent(...) } }`:
        each branch is a destination named for its child type, showing the composable it calls."""
        code, branches = src.code, None  # the file's CHILD_BRANCH matches, once it has a Children lambda
        for m in re.finditer(r"\bChildren[ \t]*\(", code):
            close = src.close(m.end() - 1)
            t = _skip_ws(code, close + 1)
            if code[t:t + 1] != "{":
                continue
            lam = (t, src.close(t))
            branches = branches or _Found(code, CHILD_BRANCH)
            inside = branches.within(*lam)  # a brace is never in a branch's match nor a word: always answered
            k = inside.start
            while k < inside.stop:
                b = branches.match(k)
                i = _skip_ws(code, b.end())
                end = src.close(i) if code[i:i + 1] == "{" else src.expr_end(i)
                end = last = min(end, lam[1])
                # the one composable it shows; an arm showing alternatives (a loading pane or the content) shows none
                callee = self.calls_of(src).only(i, end)
                self.dests.append((Screen("destination", b[1].rsplit(".", 1)[-1], src, b.start(), b.start(), end,
                                          added=True), callee))
                # an arm of a `when (state)` inside a child's arm: part of that child
                k = bisect.bisect_right(branches.starts, last, k + 1, inside.stop)

    def calls_of(self, src: Src) -> _Calls:
        if src.rel not in self.calls_in:
            self.calls_in[src.rel] = _Calls(src, self.composables)
        return self.calls_in[src.rel]

    def content_screens(self, src: Src) -> None:
        """A class's `@Composable override fun Content()`, `View()` or `Render()` taking nothing or only a modifier and
        returning nothing (Voyager's screens, Decompose children, Appyx nodes) is a screen named for its class, like a
        NavHost destination, showing the project composable its body is one call of."""
        for d in self.decls.get(src.rel, []):
            if not (d.kind == "fun" and d.name in SCREEN_MEMBERS and d.body and d.owner is not None and d.params
                    and "override" in d.mods and "Composable" in d.mods and not _preview(d)):
                continue
            if _returns(d):
                continue
            # a screen's Content() takes nothing, or only its modifier: a Content(model) is a widget's
            given = src.code[d.params[0] + 1:d.params[1]].strip().removesuffix(",").strip() if d.params else ""
            if given and not MODIFIER_ONLY.fullmatch(given):
                continue
            # never a widget in a View screen (AbstractComposeView), a frame holding screens (an Appyx parent or
            # flow node), a list row, a generic helper (DialogOverlay<Model, Result>), or a class screen's own part
            # (an Activity's, Fragment's or Conductor Controller's composable content)
            end = d.owner.at + len(d.owner.name)
            if d.owner.name in self.based or src.code[end:end + 1] == "<":
                continue
            # a body that wraps its screen in a theme or scaffold shows the body itself
            callee = ""
            if (m := ONE_CALL.match(src.code, d.body[0] + (src.code[d.body[0]] == "{"))) \
                    and m[1] in self.composables and m[1] != d.name \
                    and not src.code[src.close(m.end() - 1) + 1:d.body[1] + 1].strip(" \t\n}"):
                callee = m[1]
            elif d.owner.name in self.composables and re.search(rf"\b{re.escape(d.owner.name)}[ \t]*\(",
                                                                src.code[d.body[0]:d.body[1] + 1]):
                callee = d.owner.name  # class NewUpdateScreen's Content() calls the composable NewUpdateScreen(...)
            screen = Screen("destination", d.owner.name, src, d.at, d.start, d.end, added=True)
            self.content_owners[(src.rel, d.owner.start)] = screen
            self.dests.append((screen, callee))

    def receiver(self, src: Src, pos: int) -> str:
        """The view a listener is set on: R.id.x in findViewById(R.id.x).setOn..., or binding.x / x."""
        before = src.code[max(0, pos - 160):pos]
        if m := RECEIVER_ID.search(before):
            return m.group(1)
        m = RECEIVER.search(before)
        return m.group(1) if m and m.group(1) not in GENERIC_RECEIVER else ""

    def call_around(self, src: Src, pos: int) -> tuple[int, int] | None:
        """The argument list `pos` sits in, with the call's trailing lambda: (its `(`, the end)."""
        code, depth, k = src.code, 0, pos - 1
        while k >= 0 and pos - k < 4000:
            c = code[k]
            if c in ")]}":
                depth += 1
            elif c in "([{":
                if depth == 0:
                    if c != "(":
                        return None
                    end = src.close(k)
                    t = _skip_ws(code, end + 1, newlines=False)
                    return (k, src.close(t) if t < len(code) and code[t] == "{" else end)
                depth -= 1
            k -= 1
        return None

    def passes_through(self, src: Src, pos: int, a: int, b: int) -> bool:
        """`{ onX(it) }` (the body src.code[a:b]) where onX is a parameter of the function around it: plumbing, not a
        new input."""
        # possessive: a body matches only with each blank run and the words before -> taken whole, so a body that
        # does not match fails without retrying every split of its blanks
        m = re.compile(r"\s*+(?:[\w, ]*+->)?\s*+([A-Za-z_]\w*)(?:\?\.invoke)?\s*\([^(){}]*\)\s*").fullmatch(src.code, a, b)
        f = self.fun_at(src, pos)
        if not (m and f and f.params):
            return False
        if f not in self.param_names:  # each word followed by `:` in the list, read once, not once per callback
            self.param_names[f] = {w[1] for w in re.compile(r"\b([A-Za-z_]\w*)\s*:").finditer(src.code, *f.params)}
        return m.group(1) in self.param_names[f]

    def branches(self, src: Src) -> None:
        code, pending = src.code, []
        for m in JAVA_CASE.finditer(code):
            if m.group(2) == "->":
                b = _skip_ws(code, m.end())
                end = src.close(b) if code[b:b + 1] == "{" else src.expr_end(b)
            else:
                end = _case_end(src, m.end())
            if re.compile(r"\s*").match(code, m.end(), end).end() == end:  # blank, without copying it
                pending.append(m.group(1))  # falls through to the next case
                continue
            self.branch(src, m.start(), end, [*pending, m.group(1)])
            pending = []
        k = 0
        while src.kotlin and (m := KT_BRANCH.search(code, k)):
            # a list with no -> after it has none after any later id of it either: go on from its last character,
            # where an id R (R.id.R.id.x) starts the next list
            arrow = re.compile(r"[ \t]*->").match(code, m.end())
            k = m.end() - 1 if arrow is None else arrow.end()
            if arrow is None:
                continue
            b = _skip_ws(code, arrow.end())
            end = src.close(b) if code[b:b + 1] == "{" else src.expr_end(b)
            self.branch(src, m.start(), end, BRANCH_IDS.findall(code[m.start():m.end()]))
        # shortcut: each test finds its line's end, quadratic in one line's tests but at memchr speed (0.8 s for a
        # 1 MiB line of them); bisect src.nl if longer lines turn up
        for m in ID_TEST.finditer(code):
            b = code.find("{", m.end(), m.end() + 200)
            end = src.close(b) if b >= 0 and ";" not in code[m.end():b] else code.find("\n", m.end())
            self.branch(src, m.start(), end if end >= 0 else len(code), [m.group(1)])

    def branch(self, src: Src, pos: int, end: int, ids: list[str]) -> None:
        """One branch of a dispatch on view or menu ids; named for its last id (the one written at the branch)."""
        label = next((t for v in ids if (t := self.id_text.get(_norm_id(v)))), "")
        self.add("handler", src, pos, end, ids[-1], keys=tuple("id:" + _norm_id(v) for v in ids), label=label,
                 role="branch")

    def effects(self, src: Src) -> None:
        code = src.code
        decls = {d.at for d in self.decls[src.rel]}
        for pattern, kind in ((MESSAGE, "message"), (IO, "io"), (PERMISSION, "permission"), (NOTIFY, "notify")):
            for m in pattern.finditer(code):
                if kind == "message" and (m.start() in decls or self.in_helper(src, m.start())):
                    continue  # a toast helper's declaration or body: its calls are the messages
                p = _skip_ws(code, m.end())
                end = src.close(p) if code[p:p + 1] == "(" else m.end()
                strings = self.string_ref(src, m.start(), end + 1) if kind == "message" else None
                name = strings.group(1) if strings else self.enclosing_name(src, m.start())
                self.add(kind, src, m.start(), end, name, regions=((m.start(), end),), role="call")

    def in_helper(self, src: Src, pos: int) -> bool:
        d = self.fun_at(src, pos) or self.first_class.at(src, pos)
        walked, found = [], False
        while d is not None:  # up to the first declaration already answered: each is answered once
            if d in self.helpers:
                found = self.helpers[d]
                break
            walked.append(d)
            if WRAPPER_NAME.fullmatch(d.name):
                found = True
                break
            d = d.owner
        for w in walked:
            self.helpers[w] = found
        return found

    def key_at(self, src: Src, i: int) -> str:
        m = KEY_ARG.match(src.code, i)
        if m is None:
            return ""
        if m.group(1) is not None:
            return src.text[m.start(1):m.end(1)]
        if m.group(2):
            return self.pref_key("@string/" + m.group(2))
        value = self.consts.get(m.group(3).rsplit(".", 1)[-1], "")
        return "" if value == "\0" else value

    def pref_key(self, raw: str) -> str:
        """A preference key as code and XML both write it: the string resource's text, else @name."""
        if raw.startswith("@string/"):
            return self.strings.get(raw[8:]) or "@" + raw[8:]
        return raw

    def code_settings(self, src: Src) -> None:
        code = src.code
        for pattern in (PREF_DECL, PREF_ACCESS, FIND_PREF):
            for m in pattern.finditer(code):
                if pattern is PREF_ACCESS:
                    line_start = code.rfind("\n", 0, m.start()) + 1
                    if not PREF_RECEIVER.search(code[max(line_start, m.start() - 60):m.start()]):
                        continue
                key = self.key_at(src, m.end())
                if key:
                    p = code.rfind("(", 0, m.end())
                    self.add("setting", src, m.start(), src.close(p), key, keys=("set:" + key,), role="call")

    def destinations(self, src: Src) -> None:
        code, contents = src.code, None
        for m in NAV_DEST.finditer(code):
            i = m.end()
            route = m.group(2) or ""
            if m.group(1) == "ui" and not route:  # Circuit's ui<State> { ... }, never any ui(...) call
                continue
            if code[i] == "(":
                close = src.close(i)
                arg = re.compile(r"\s*(?:route\s*=\s*)?(\"[^\"\n]*\"|[\w.]+)").match(src.text, i + 1, close)
                if not route and arg:
                    route = arg.group(1).strip('"')
                t = _skip_ws(code, close + 1, newlines=False)
                body = (t, src.close(t)) if code[t:t + 1] == "{" else None
                # the first content = { in the arguments, by bisect over the file's matches: a search of each
                # destination's arguments would read the destinations nested in them again
                if body is None and (c := (contents := contents or _Found(code, CONTENT_ARG)).first(i, close)) \
                        is not None:
                    b = CONTENT_ARG.match(code, c).end() - 1
                    body = (b, src.close(b))
            else:
                body = (i, src.close(i))
            if not route or body is None or body[0] == body[1]:
                continue
            callee = self.calls_of(src).first(body[0], body[1])
            self.dests.append((Screen("destination", route, src, m.start(), m.start(), body[1],
                                      added=m.group(1) == "ui"), callee))

    def xml_sites(self, src: Src) -> None:
        code, folder = src.code, PurePosixPath(src.rel).parent.name
        manifest = src.rel.endswith("AndroidManifest.xml")
        components: list[tuple[str, str]] = []
        for m in XML_TAG.finditer(code):
            slash, tag, raw = m.group(1), m.group(2), m.group(3)
            if slash in ("!", "?"):
                continue
            attrs = dict(ATTR.findall(raw))
            if manifest and tag in ("activity", "activity-alias", "service", "receiver"):
                if slash == "/":
                    if components:
                        components.pop()
                elif not raw.rstrip().endswith("/"):
                    target = attrs.get("android:targetActivity") or attrs.get("android:name", "")
                    components.append((target.rsplit(".", 1)[-1], attrs.get("android:label", "")))
            elif manifest and tag == "intent-filter" and not slash and components:
                end, _ = _close(code, m.end(), "<intent-filter", "</intent-filter>")
                actions = re.findall(r"<action\b[^<>]*android:name=\"([^\"]+)\"", code[m.end():end])
                if not actions or all(SYSTEM_ACTION.search(a) for a in actions):
                    continue
                name, label = components[-1]
                short = ",".join(sorted(a.rsplit(".", 1)[-1] for a in actions))
                self.add("entry", src, m.start(), end, name, keys=(f"filter:{name}:{short}",),
                         label=self.resolve(label), role="xml", target=name)
            elif folder.startswith("menu") and tag == "item" and not slash:
                vid = attrs.get("android:id", "").rpartition("/")[2]
                if vid:
                    title = self.resolve(attrs.get("android:title", "") or attrs.get("app:title", ""))
                    self.add("handler", src, m.start(), m.end(), vid, keys=("id:" + _norm_id(vid),), label=title,
                             role="xml")
            elif folder.startswith("layout") and "android:onClick" in attrs and not slash:
                self.add("handler", src, m.start(), m.end(), attrs["android:onClick"], role="xml")
            elif folder.startswith("xml") and not slash:
                last = tag.rsplit(".", 1)[-1].removesuffix("Compat")  # SwitchPreferenceCompat
                if last.endswith("Preference"):
                    key = self.pref_key(attrs.get("android:key") or attrs.get("app:key") or "")
                    title = self.resolve(attrs.get("android:title", "") or attrs.get("app:title", ""))
                    if key or title:
                        self.add("setting", src, m.start(), m.end(), key or title, keys=("set:" + key,) if key else (),
                                 label=title, role="xml")
                elif tag == "shortcut":
                    end, _ = _close(code, m.end(), "<shortcut", "</shortcut>")
                    target = re.search(r"android:targetClass=\"([^\"]+)\"", code[m.end():end])
                    self.add("entry", src, m.start(), m.end(), attrs.get("android:shortcutId", "shortcut"),
                             label=self.resolve(attrs.get("android:shortcutShortLabel", "")), role="xml",
                             target=target.group(1).rsplit(".", 1)[-1] if target else "")

    def screens(self) -> None:
        classes = [d for ds in self.decls.values() for d in ds if d.kind == "class"]
        by_name: dict[str, list[Decl]] = {}
        for c in classes:
            by_name.setdefault(c.name, []).append(c)
        naming: dict[str, list[Decl]] = {}  # a supertype's name -> the classes extending it
        for c in classes:
            for s in c.supers:
                naming.setdefault(s, []).append(c)

        def grown(base: re.Pattern) -> set[str]:
            # a project class extending a screen base is one too (BaseActivity<VB> : AppCompatActivity), and so is a
            # class extending one of those: each name joins once, then the classes extending it are looked at
            todo = [c.name for c in classes if any(
                base.fullmatch(s.removesuffix("Compat"))
                # a Controller is Conductor's only in a file that uses Conductor
                and (not s.endswith("Controller") or "conductor" in c.src.text) for s in c.supers)]
            out: set[str] = set()
            while todo:
                name = todo.pop()
                if name not in out:
                    out.add(name)
                    todo.extend(c.name for c in naming.get(name, ()))
            return out

        bases, classic = grown(SCREEN_BASE), grown(CLASSIC_BASE)
        extended = {s for c in classes for s in c.supers}
        cands: list[Screen] = []
        for c in classes:
            if c.name in bases and c.body and "abstract" not in c.mods and "sealed" not in c.mods \
                    and c.name not in extended:
                cands.append(Screen("class", c.name, c.src, c.at, c.start, c.end, decl=c, added=c.name not in classic))
        forced = {callee for _, callee in self.dests if callee}
        forced_classic = {callee for dest, callee in self.dests if callee and not dest.added}
        for ds in self.decls.values():
            for d in ds:
                # an @CircuitInject or @Destination screen is reached through generated code: never dead; an
                # @CircuitInject presenter returns its state and is no screen
                gen = not GENERATED.isdisjoint(d.mods) and not _returns(d)
                if d.kind == "fun" and d.body and "Composable" in d.mods and not _preview(d) and (
                        COMPOSE_SCREEN.fullmatch(d.name) or d.name in forced or gen):
                    cands.append(Screen("composable", d.name, d.src, d.at, d.start, d.end, decl=d,
                                        forced=d.name in forced or gen, added=gen or not (
                                            COMPOSE_SCREEN.fullmatch(d.name) or d.name in forced_classic)))
        dests = [s for s, _ in self.dests]
        self.name_places: dict[str, dict[str, list[int]]] = {}  # per file, where its candidates' names are words
        for s in cands:
            self.name_places.setdefault(s.src.rel, {}).setdefault(s.name, [])
        for f in self.code:
            if (places := self.name_places.get(f.rel)) is not None:
                for m in re.finditer(r"\w+", f.ref):
                    if m[0] in places:
                        places[m[0]].append(m.start())
        self.dead_screens = [s for s in cands if self.refs_outside(s) == 0 and not s.forced]
        alive = [s for s in cands if s not in self.dead_screens]
        ranges, seen = _Least(alive + dests, _span, _size), {}
        calls = {s: self.call_sites(s, ranges, seen) for s in alive if s.kind == "composable"}
        alive = [s for s in alive if s.kind != "composable" or s.forced
                 or len({c for c in calls[s] if c is not None}) < 2]
        ranges = alive + dests
        self.innermost, seen = _Least(ranges, _span, _size), {}
        named: dict[str, list[Screen]] = {}
        for s in alive:
            if s.kind == "composable":
                named.setdefault(s.name, []).append(s)
        for dest, callee in self.dests:
            if callee in named:  # a class's own private Screen() before a same-named one of another file
                here = [s for s in named[callee] if s.src is dest.src]
                own = [s for s in here if s.decl.owner is not None and s.decl.owner.name == dest.name]
                # every one of that name in its file: a Library(state, modifier) passing events on to the full
                # Library(state, onFilter, ...) is one screen
                for s in own or here or [s for s in named[callee] if s.src is named[callee][-1].src]:
                    _union_screens(dest, s)
        for s in alive:
            if s.kind == "composable":
                callers = self.call_sites(s, self.innermost, seen)
                if len(callers) == 1 and (only := next(iter(callers))) is not None and only is not s:
                    _union_screens(s, only)
        self.all_screens = ranges
        roots: dict[Screen, list[Screen]] = {}
        for s in ranges:
            roots.setdefault(s.root(), []).append(s)
        reps = {}
        for root, members in roots.items():
            members.sort(key=lambda s: (s.kind == "destination", s.src.rel, s.src.line(s.at)))
            reps[root] = members[0]
        order = sorted(roots, key=lambda r: (reps[r].src.rel, reps[r].src.line(reps[r].at), reps[r].name))
        width = max(2, len(str(len(order))))
        self.screen_ids = {r: f"S{i:0{width}d}" for i, r in enumerate(order, 1)}
        self.screen_list = [{"id": self.screen_ids[r], "name": _name(reps[r].name), "file": _path(reps[r].src.rel)} for r in order]
        self.token_screens: dict[str, set[Screen]] = {}
        self.res_screens: dict[tuple[str, str], set[Screen]] = {}
        files: dict[str, list[Screen]] = {}
        for s in ranges:
            files.setdefault(s.src.rel, []).append(s)
        for group in files.values():
            _read_screens(group, self.token_screens, self.res_screens)
        self.screen_names = {s.name for s in ranges if s.kind != "destination"}
        # the screens the design-system count sees: the classic styles (activities, fragments, ...Screen composables,
        # NavHost routes); a widget shared by the newer styles is still the screens' own feature UI
        self.classic_roots = {s.root() for s in ranges if not s.added}
        self.class_screens: dict[str, Screen | None] = {}
        for s in ranges:
            if s.kind == "class":
                self.class_screens[s.name] = s.root() if s.name not in self.class_screens else None
        # for screen_of, per file: its top-level declarations by place, and the screens using a name of those that
        # aren't screens
        self.tops = _Spans((d for ds in self.decls.values() for d in ds if d.top), lambda d: (d.start, d.end))
        self.file_roots = {rel: set().union(*(self.token_screens.get(d.name, set()) for d in ds
                                              if d.top and d.name not in self.screen_names))
                           for rel, ds in self.decls.items()}
        for s in ranges:
            self.add("screen", s.src, s.at, s.end, s.name, role="dest" if s.kind == "destination" else "decl",
                     keys=("screen:" + self.screen_ids[s.root()],)).screen = s.root()

    def refs_outside(self, s: Screen) -> int:
        a, b, ref = s.start, s.end + 1, s.src.ref
        if re.fullmatch(r"\w+", s.name) and a <= b and not any(
                0 < i < len(ref) and _wordy(ref[i - 1]) and _wordy(ref[i]) for i in (a, b)):
            places = self.name_places[s.src.rel][s.name]  # its own uses: the words of its name in its span
            own = bisect.bisect_left(places, b) - bisect.bisect_left(places, a)
        else:  # an end inside a word: the span itself
            own = len(re.findall(rf"\b{re.escape(s.name)}\b", ref[a:b]))
        return self.all_tokens[s.name] - own

    def call_sites(self, s: Screen, ranges: _Least, seen: dict) -> set[Screen | None]:
        """The screen ranges around the uses of composable `s` outside it (None for a use outside every screen): all of
        them when they are fewer than three, else three of them, which is all screens() asks."""
        if s.name not in seen:  # once per name: its uses in file order, and the first three ranges from each end
            places, around, uses = {}, [], self.uses.get(s.name, {})
            for f in self.code:
                if self.tokens[f.rel][s.name]:
                    ps = uses.get(f.rel, [])
                    places[f.rel] = (len(around), ps)
                    around += [ranges.at(f, p) for p in ps]
            seen[s.name] = places, _firsts(enumerate(around)), _firsts(reversed(list(enumerate(around))))
        places, head, tail = seen[s.name]
        i, ps = places.get(s.src.rel, (0, []))  # its own uses are the ones in its span: one run of them
        lo, hi = i + bisect.bisect_left(ps, s.start), i + bisect.bisect_right(ps, s.end)
        return {x for k, x in head if k < lo} | {x for k, x in tail if k >= hi}

    def classic_user(self, src: Src, pos: int) -> Screen | None:
        """The screen a use at `pos` counts for in the design-system rule: a classic one only, by the part it sits in
        (a Voyager class's Content() joined to a ...Screen composable isn't one)."""
        s = self.innermost.at(src, pos)
        if s is not None:
            return None if s.added else s.root()
        u = self.screen_of(src, pos)
        return u if u in self.classic_roots else None

    def screen_of(self, src: Src, pos: int) -> Screen | None:
        s = self.innermost.at(src, pos)
        if s is not None:
            return s.root()
        roots: set[Screen] = set()
        if src.is_code:  # the top-level declaration around it; when no screen uses that (a section of a section),
            # the file's other declarations that aren't screens themselves (a screen's name in another screen is a
            # way there, not a use of this file's code)
            around = sorted(self.tops.holding(src, pos), key=lambda d: (d.at, d.kind == "fun"))  # as _decls orders
            if owned := [self.content_owners[k] for d in around if (k := (src.rel, d.start)) in self.content_owners]:
                return owned[0].root()  # a Voyager screen class's own parts (its header, its rows) are its own
            roots = set().union(*(self.token_screens.get(d.name, set()) for d in around)) \
                or self.file_roots.get(src.rel, set())
        elif src.res:
            roots = self.res_screens.get((src.res.group(1), src.res.group(2)), set())
        return next(iter(roots)) if len(roots) == 1 else None

    def run(self) -> tuple[list[dict], list[dict], dict[str, int]]:
        self.resources()
        self.parse()
        self.project_funs = {d.name for ds in self.decls.values() for d in ds if d.kind == "fun"}
        self.dests: list[tuple[Screen, str]] = []
        self.content_owners: dict[tuple[str, int], Screen] = {}  # (file, class start) -> its Content() screen
        self.class_supers: dict[str, list[str]] = {}
        for ds in self.decls.values():
            for d in ds:
                if d.kind == "class":
                    self.class_supers.setdefault(d.name, []).extend(d.supers)
        # the names whose lineage (the name, its supers, theirs up the classes the project declares) holds a
        # container or screen base: from those bases down the project's classes, each name once
        naming: dict[str, list[str]] = {}  # a super's name -> the names of the classes extending it
        for n, ss in self.class_supers.items():
            for s in ss:
                naming.setdefault(s, []).append(n)
        todo, self.based = [x for x in {*self.class_supers, *naming} if CONTAINER_BASE.fullmatch(x)
                            or SCREEN_BASE.fullmatch(x.removesuffix("Compat"))], set()
        while todo:
            if (n := todo.pop()) not in self.based:
                self.based.add(n)
                todo += naming.get(n, [])
        for s in self.files:
            _check(self.deadline)
            if s.is_code:
                self.code_sites(s)
            else:
                self.xml_sites(s)
        _check(self.deadline)
        self.screens()
        self.drop()
        _check(self.deadline)
        for site in self.sites:
            if site.kind == "entry":  # the component's own screen
                site.screen = self.class_screens.get(site.target) if site.target else None
            elif site.kind != "screen":
                site.screen = self.screen_of(site.src, site.pos)
        return self.units()

    def drop(self) -> None:
        """Previews, dead code, design-system composables, catch-block messages; handlers that only dispatch to id
        branches (the branches are the units, uncounted), and id branches outside any handler (counted)."""
        res_used: dict[tuple[str, str], set[str]] = {}
        for s in self.files:
            hits = (((m.group(1), m.group(2)) if m.group(1) else ("layout", _snake(m.group(3)))
                     for m in RES_REF.finditer(s.ref))) if s.is_code else (
                (m.group(1), m.group(2)) for m in XML_RES_REF.finditer(s.code))
            for res in hits:
                res_used.setdefault(res, set()).add(s.rel)
        dead_files = {s.rel for s in self.files if s.res and not (
            res_used.get((s.res.group(1), s.res.group(2)), set()) - {s.rel})}
        dead_ranges: dict[str, list[tuple[int, int]]] = {}
        for s in self.dead_screens:
            dead_ranges.setdefault(s.src.rel, []).append((s.start, s.end))
            self.dropped["dead"] += 1
        for rel, ds in self.decls.items():
            for d in ds:
                if d.kind == "fun" and "private" in d.mods and self.tokens[rel][d.name] <= 1 and not _preview(d):
                    dead_ranges.setdefault(rel, []).append((d.start, d.end))
        design: dict[str, list[tuple[int, int]]] = {}
        # a call's user doesn't depend on the composable asking: each call of a name is read once, and a composable
        # takes the users of the calls it may count less those of its own
        calls: dict[str, dict[str, tuple[list[int], list[Screen | None]]]] = {}  # name -> file -> places, users
        counted: dict[tuple[str, str, int, int], Counter[Screen]] = {}

        def users(name: str, rel: str, lo: int, hi: int) -> Counter[Screen]:
            """Per screen, its calls of `name` in `rel` between lo and hi; every call of it for rel ""."""
            if not rel:
                return Counter(u for _, who in calls[name].values() for u in who if u is not None)
            at, who = calls[name].get(rel, ((), ()))
            return Counter(u for u in who[bisect.bisect_left(at, lo):bisect.bisect_right(at, hi)] if u is not None)

        for ds in self.decls.values():
            for d in ds:
                # an override member is dispatched, never called by name: its name says nothing of its users
                if d.kind == "fun" and d.body and "Composable" in d.mods and d.name not in self.screen_names \
                        and not (d.owner is not None and "override" in d.mods):
                    if d.name not in calls:
                        calls[d.name], uses = {}, self.uses.get(d.name, {})
                        for f in self.code:
                            if self.tokens[f.rel][d.name]:
                                at = [p for p in uses.get(f.rel, ())
                                      if re.compile(r"[ \t]*[({]").match(f.ref, p + len(d.name))]
                                calls[d.name][f.rel] = (at, [self.classic_user(f, p) for p in at])
                    # a private one is called from its own file only, a private member from its own class: a same
                    # name elsewhere isn't it
                    if "private" in d.mods:
                        lo, hi = (d.owner.start, d.owner.end) if d.owner is not None else (0, len(d.src.ref))
                        scope = (d.name, d.src.rel, lo, hi)
                    else:
                        lo, hi, scope = 0, len(d.src.ref), (d.name, "", 0, 0)
                    if scope not in counted:
                        counted[scope] = users(*scope)
                    found, own = counted[scope], users(d.name, d.src.rel, max(lo, d.start), min(hi, d.end))
                    if len(found) - sum(n == found[u] for u, n in own.items()) >= 3:
                        design.setdefault(d.src.rel, []).append((d.start, d.end))
        catches: dict[str, list[tuple[int, int]]] = {}
        for s in self.code:
            for m in CATCH.finditer(s.code):
                catches.setdefault(s.rel, []).append((m.start(), s.close(m.end() - 1)))

        def cover(spans):  # per file: the spans' starts in order and their ends' running maximum
            return {rel: ([a for a, _ in ss], list(accumulate((b for _, b in ss), max)))
                    for rel, ss in ((rel, sorted(ss)) for rel, ss in spans.items())}

        def inside(spans, site):  # some span starting at or before it reaches it
            starts, reach = spans.get(site.src.rel, ((), ()))
            k = bisect.bisect_right(starts, site.pos)
            return k > 0 and reach[k - 1] >= site.pos

        previews = cover({rel: [(d.start, d.end) for d in ds] for rel, ds in self.previews.items()})
        dead_ranges, design, catches = cover(dead_ranges), cover(design), cover(catches)
        kept = []
        for site in self.sites:
            if site.role not in ("decl", "dest") and inside(previews, site):
                self.dropped["preview"] += 1
            elif site.src.rel in dead_files or (site.role not in ("decl", "dest") and inside(dead_ranges, site)):
                self.dropped["dead"] += 1
            elif site.kind != "screen" and inside(design, site):
                self.dropped["design_system"] += 1
            elif site.kind == "message" and inside(catches, site):
                self.dropped["catch_message"] += 1
            else:
                kept.append(site)
        branches = [s for s in kept if s.role == "branch"]
        handlers = [s for s in kept if s.kind == "handler" and s.role in ("call", "arg", "override")]
        places: dict[str, list[int]] = {}  # per file, the branches' places in order
        for b in branches:
            places.setdefault(b.src.rel, []).append(b.pos)
        for ps in places.values():
            ps.sort()
        containers = set()
        for h in handlers:  # a handler holding a branch's place: the first place at or after its start is in it
            ps = places.get(h.src.rel, [])
            i = bisect.bisect_left(ps, h.pos)
            if i < len(ps) and ps[i] <= h.end:
                containers.add(h)
        spans: dict[str, list[tuple[int, int]]] = {}
        for h in handlers:
            spans.setdefault(h.src.rel, []).append((h.pos, h.end))
        held = cover(spans)
        # a dispatch on ids outside any handler this knows (a navigation listener, ...)
        lone = {b for b in branches if not inside(held, b)}
        if lone:
            self.dropped["orphan_branch"] += len(lone)
        self.sites = [s for s in kept if s not in containers and s not in lone]

    def units(self) -> tuple[list[dict], list[dict], dict[str, int]]:
        sites = sorted(self.sites, key=lambda s: (s.src.rel, s.line, s.pos, KINDS.index(s.kind), s.name))
        parent = list(range(len(sites)))
        index = {id(s): i for i, s in enumerate(sites)}

        def find(i):
            while parent[i] != i:
                parent[i] = parent[parent[i]]
                i = parent[i]
            return i

        def union(a, b):
            ra, rb = find(index[id(a)]), find(index[id(b)])
            if ra != rb:
                parent[max(ra, rb)] = min(ra, rb)

        first: dict[str, Site] = {}
        for s in sites:
            for key in s.keys:
                if key in first:
                    union(first[key], s)
                else:
                    first[key] = s
        handlers = [s for s in sites if s.kind == "handler" and s.role != "xml"]
        innermost = _Least(handlers, lambda h: (h.pos, h.end), lambda h: h.end - h.pos)
        calls = _Least((h for h in handlers if h.role == "call" and h.args), lambda h: (h.args[0] + 1, h.args[1] - 1),
                       lambda h: h.args[0])
        for h in handlers:  # a listener object's method, or a named callback, inside a listener call's arguments
            if h.role in ("override", "arg"):
                c = calls.at(h.src, h.pos)
                if c is not None:
                    union(c, h)
        effects = [s for s in sites if s.kind in EFFECTS]
        by_fun: dict[tuple[str, int], Site] = {}
        for e in effects:  # one function's share intent and chooser are one io
            if e.kind != "message" and (f := self.fun_at(e.src, e.pos)) is not None:
                if (e.kind, id(f)) in by_fun:
                    union(by_fun[e.kind, id(f)], e)
                else:
                    by_fun[e.kind, id(f)] = e
        in_file: dict[tuple[str, str], Site] = {}  # (file, function) -> the first handler there calling it
        on_screen: dict[tuple[int, str], Site] = {}  # (screen, function) -> the first handler on it calling it
        reach: dict[tuple, int] = {}  # (file[, screen]) -> the furthest end of the spans of its handlers so far
        found: dict[str, tuple[_Found, _Found]] = {}
        for h in handlers:
            if h.src.rel not in found:  # one file at a time: the handlers are in file order
                found = {h.src.rel: (_Found(h.src.code, CALL_NAME), _Found(h.src.code, FUN_REF))}
            a, b = h.pos, h.end + 1
            spans = [(f, f.within(a, b)) for f in found[h.src.rel]]
            if any(inside is None for _, inside in spans):  # an end inside a word or a call: the span itself
                names = set(CALL_NAME.findall(part := h.src.code[a:b])) | set(FUN_REF.findall(part))
            else:  # a call inside an earlier handler's span (of the file, on its screen) has its first handler
                low = reach.get((h.src.rel, id(h.screen)) if h.screen is not None else (h.src.rel,), -1)
                names = {f.match(k)[1] for f, inside in spans
                         for k in range(max(inside.start, bisect.bisect_right(f.ends, low)), inside.stop)}
            for key in ((h.src.rel,), (h.src.rel, id(h.screen))):
                reach[key] = max(reach.get(key, -1), b)
            for name in names:
                in_file.setdefault((h.src.rel, name), h)
                if h.screen is not None:
                    on_screen.setdefault((id(h.screen), name), h)
        for e in effects:
            around = innermost.at(e.src, e.pos)
            if around is not None:
                union(around, e)
                continue
            f = self.fun_at(e.src, e.pos)
            if f is None:
                continue
            same = in_file.get((e.src.rel, f.name))
            if same is not None:
                union(same, e)
            elif f.owner is not None and f.owner.name.endswith("ViewModel") and e.screen is not None:
                vm = on_screen.get((id(e.screen), f.name))
                if vm is not None:
                    union(vm, e)
        groups: dict[int, list[Site]] = {}
        for i, s in enumerate(sites):
            groups.setdefault(find(i), []).append(s)
        units = []
        for members in groups.values():
            rep = next((s for s in members if s.screen is not None), members[0])
            kind = min((s.kind for s in members), key=KINDS.index)
            label = next((s.label for s in members if s.label), "") or next(
                (t for s in members if s.kind == kind and (t := self.string_in(s.src, s.regions))), "")
            units.append({"kind": kind, "screen": self.screen_ids[rep.screen] if rep.screen else "shared",
                          "name": _name(rep.name), "label": label, "file": _path(rep.src.rel), "line": rep.line})
        units.sort(key=lambda u: (u["file"], u["line"], KINDS.index(u["kind"]), u["name"], u["label"]))
        width = max(3, len(str(len(units))))
        out = [{"id": f"A{i:0{width}d}", **u} for i, u in enumerate(units, 1)]
        return self.screen_list, out, dict(sorted(self.dropped.items()))


class _Spans:
    """Sites per file in their given order, sorted by where their span starts: `holding` finds the ones whose span
    holds a position by walking back from it only while an earlier span can still reach it."""

    def __init__(self, sites, span=lambda s: (s.pos, s.end)):
        self.span, self.by_file = span, {}
        for s in sites:
            self.by_file.setdefault(s.src.rel, []).append(s)
        self.starts, self.reach = {}, {}
        for rel, ss in self.by_file.items():
            ss.sort(key=lambda s: span(s)[0])  # stable: equal starts keep the given order
            self.starts[rel] = [span(s)[0] for s in ss]
            top, self.reach[rel] = -1, []
            for s in ss:
                top = max(top, span(s)[1])
                self.reach[rel].append(top)

    def holding(self, src: Src, pos: int) -> list[Site]:
        """In start order (the given order among equal starts)."""
        ss, reach, out = self.by_file.get(src.rel, []), self.reach.get(src.rel, []), []
        i = bisect.bisect_right(self.starts.get(src.rel, []), pos) - 1
        while i >= 0 and reach[i] >= pos:
            if self.span(ss[i])[1] >= pos:
                out.append(ss[i])
            i -= 1
        return out[::-1]


class _Least:
    """Per file, of the items whose span holds a position, the one with the least key (on a tie the first in `_Spans`
    order). A sweep over the spans' starts and ends settles the answer between each two of them, so a position costs
    one bisect however the spans nest."""

    def __init__(self, items, span, key):
        self.edges: dict[str, list[int]] = {}
        self.found: dict[str, list] = {}
        for rel, ds in _Spans(items, span).by_file.items():
            edges, found, heap, k = [], [], [], 0
            for p in sorted({x for d in ds for x in (span(d)[0], span(d)[1] + 1)}):
                while k < len(ds) and span(ds[k])[0] <= p:
                    heapq.heappush(heap, (key(ds[k]), k))
                    k += 1
                while heap and span(ds[heap[0][1]])[1] < p:  # one that ended leaves once it comes to the top
                    heapq.heappop(heap)
                edges.append(p)
                found.append(ds[heap[0][1]] if heap else None)
            self.edges[rel], self.found[rel] = edges, found

    def at(self, src: Src, pos: int):
        k = bisect.bisect_right(self.edges.get(src.rel, ()), pos) - 1
        return self.found[src.rel][k] if k >= 0 else None


class _Found:
    """A pattern's matches in a text, found once from its start, so that what a search of a stretch finds costs a
    bisect, not a read of the stretch: nested stretches would read each other's text."""

    def __init__(self, text: str, pattern: re.Pattern):
        self.text, self.pattern, self.starts, self.ends = text, pattern, array("I"), array("I")
        for m in pattern.finditer(text):
            self.starts.append(m.start())
            self.ends.append(m.end())

    def within(self, a: int, b: int) -> range | None:
        """The matches a search of text[a:b] finds, as indexes: those lying in it. None when a or b falls inside a
        match or a word, where a search of the stretch alone can find what the text's own matches hide."""
        # shortcut: on None the caller reads the stretch, as main did, so nested stretches whose ends split words are
        # quadratic again (a Compose callback's label region ends one character into its name); index those if they grow
        for i in (a, b):
            k = bisect.bisect_left(self.starts, i) - 1
            if k >= 0 and self.ends[k] > i or 0 < i < len(self.text) and _wordy(self.text[i - 1]) and _wordy(self.text[i]):
                return None
        lo = bisect.bisect_left(self.starts, a)
        return range(lo, max(lo, bisect.bisect_right(self.ends, b)))

    def match(self, k: int) -> re.Match:
        return self.pattern.match(self.text, self.starts[k])  # the match the text's search found there

    def first(self, a: int, b: int) -> int | None:
        """Where a search of text[a:b] finds the pattern first; None for nowhere."""
        inside = self.within(a, b)
        if inside is None:
            m = self.pattern.search(self.text[a:b])
            return None if m is None else a + m.start()
        return self.starts[inside.start] if inside else None


class _Calls:
    """The calls of capitalized names in a file (UPPER_CALL) and, from each, the next one of a project composable and
    of a ...Screen one, and from each of those the next one of another name: what a stretch calls, by bisect."""

    def __init__(self, src: Src, composables: set[str]):
        self.found, self.composables = _Found(src.code, UPPER_CALL), composables
        n = len(self.found.starts)
        self.names = [self.found.match(k)[1] for k in range(n)]
        self.kinds = {}
        for kind, keep in (("screen", lambda c: c in composables and COMPOSE_SCREEN.fullmatch(c)),
                           ("composable", lambda c: c in composables)):
            nxt, other = array("I", [n]) * (n + 1), array("I", [n]) * (n + 1)
            for k in range(n - 1, -1, -1):
                nxt[k] = k if keep(self.names[k]) else nxt[k + 1]
                j = nxt[k + 1]
                other[k] = j if j == n or self.names[j] != self.names[k] else other[j]
            self.kinds[kind] = nxt, other

    def first(self, a: int, b: int) -> str:
        """destinations(): the first ...Screen composable code[a:b] calls, else its first composable."""
        inside = self.found.within(a, b)
        if inside is None:
            known = [c for c in UPPER_CALL.findall(self.found.text[a:b]) if c in self.composables]
            return next((c for c in known if COMPOSE_SCREEN.fullmatch(c)), known[0] if known else "")
        for kind in ("screen", "composable"):
            if (k := self.kinds[kind][0][inside.start]) < inside.stop:
                return self.names[k]
        return ""

    def only(self, a: int, b: int) -> str:
        """child_branches(): the one ...Screen composable code[a:b] calls, else its one composable, else none."""
        inside = self.found.within(a, b)
        if inside is None:
            calls = {c for c in UPPER_CALL.findall(self.found.text[a:b]) if c in self.composables}
            named = {c for c in calls if COMPOSE_SCREEN.fullmatch(c)}
            return next(iter(named)) if len(named) == 1 else next(iter(calls)) if len(calls) == 1 else ""
        for kind in ("screen", "composable"):
            nxt, other = self.kinds[kind]
            if (k := nxt[inside.start]) < inside.stop and other[k] >= inside.stop:
                return self.names[k]
        return ""


def _read_screens(group: list[Screen], token_screens: dict[str, set[Screen]],
                  res_screens: dict[tuple[str, str], set[Screen]]) -> None:
    """Files the words (WORD) and resources (RES_REF) in the spans of one file's screens under the roots of the
    screens whose span holds them. Nested spans are read once: a screen reads only the text outside the screens it
    holds, and its words go to its own root and to the roots of the screens around it."""
    ref = group[0].src.ref
    words, refs = _Found(ref, WORD), _Found(ref, RES_REF)

    def res(m: re.Match) -> tuple[str, str]:
        return (m.group(1), m.group(2)) if m.group(1) else ("layout", _snake(m.group(3)))

    order, stack, inner = sorted(group, key=lambda s: (s.start, -s.end)), [], {id(s): [] for s in group}
    for s in order:
        while stack and stack[-1].end < s.start:
            stack.pop()
        if s.end < s.start or stack and stack[-1].end < s.end or None in (words.within(s.start, s.end + 1),
                                                                          refs.within(s.start, s.end + 1)):
            # spans crossing, or an end inside a word or a reference: each span read itself
            # shortcut: as main did, so such a file's nested screens are read once per screen around them (only
            # unbalanced braces cross spans); split the reads at the crossings if such files grow
            for s in group:
                part = ref[s.start:s.end + 1]
                for w in set(WORD.findall(part)):  # each word once: a run of the same words costs no more
                    _file(token_screens.setdefault(w, set()), (s.root(),))
                for m in RES_REF.finditer(part):
                    _file(res_screens.setdefault(res(m), set()), (s.root(),))
            return
        if stack:
            inner[id(stack[-1])].append(s)
        stack.append(s)
    # outer screens first; around counts the roots of the screens open at s, s included. Handing each screen all the
    # words of the screens it holds would cost memory in the square of the nesting
    stack, around = [], {}
    # a word met again takes only the roots of the screens opened since, when they are fewer than around's: filing
    # the same words of many nested screens, each its own root, under every root around them would cost time in the
    # square of the nesting. seen: the step each word was last filed at; lows: the shallowest the stack has been
    # (before its push) from each step on, so stack[:kept] stayed open since, and the word is filed under its roots
    # shortcut: nesting that opens the same roots again in many branches, each repeating the same words, still files
    # them once per screen opened since (at most the roots around); file by root if such files show up
    seen: dict[str | tuple[str, str], int] = {}
    lows: list[tuple[int, int]] = []
    for step, s in enumerate(order):
        while stack and stack[-1].end < s.start:
            r = stack.pop().root()
            around[r] -= 1
            if not around[r]:
                del around[r]
        while lows and lows[-1][1] >= len(stack):
            lows.pop()
        lows.append((step, len(stack)))
        stack.append(s)
        around[s.root()] = around.get(s.root(), 0) + 1
        ws, rs, a = set(), set(), s.start
        for c in [*inner[id(s)], None]:
            b = s.end + 1 if c is None else c.start
            ws.update(ref[words.starts[k]:words.ends[k]] for k in words.within(a, b))
            rs.update(res(refs.match(k)) for k in refs.within(a, b))
            if c is not None:
                a = c.end + 1
        for keys, into in ((ws, token_screens), (rs, res_screens)):
            for key in keys:
                got, last = into.setdefault(key, set()), seen.get(key)
                kept = 0 if last is None else lows[bisect.bisect_left(lows, (last + 1,))][1]
                if len(stack) - kept < len(around):
                    _file(got, (o.root() for o in stack[kept:]))
                else:
                    _file(got, around)
                seen[key] = step


def _file(got: set[Screen], roots: Iterable[Screen]) -> None:
    """Adds `roots` to a word's screens, keeping at most two: every reader only asks whether a name has exactly one
    screen (screen_of, file_roots), and a union of sets cut at two has one exactly when the whole union has."""
    for r in roots:
        if len(got) >= 2:
            return
        got.add(r)


def _preview(d: Decl) -> bool:
    return any(n.startswith("Preview") or n.endswith(("Preview", "Previews")) for n in d.mods)


def _empty(code: str, i: int, end: int) -> bool:
    """code[i:end + 1] is a lambda that does nothing (EMPTY_LAMBDA)."""
    return EMPTY_LAMBDA.fullmatch(code, i, end + 1) is not None


def _wordy(c: str) -> bool:
    """A character \\w matches."""
    return c.isalnum() or c == "_"


def _snake(binding: str) -> str:
    return re.sub(r"(?<!^)(?=[A-Z])", "_", binding).lower()


def _name(s: str) -> str:
    """A name as the output gives it: the source's text, so one line (control characters and runs of whitespace become
    one space), at most 80 characters."""
    return " ".join(CONTROL.sub(" ", s).split())[:80]


def _path(rel: str) -> str:
    return CONTROL.sub("?", rel)  # a file name may hold a newline: never a line of its own downstream


def _clean(s: str) -> str:
    s = re.sub(r"<[^<>]*>", "", s).replace("\\n", " ").replace("\\'", "'").replace('\\"', '"')
    s = " ".join(s.split()).strip('"')
    return s[:60]


def _case_end(src: Src, i: int) -> int:
    """The next case or default, or the } closing the switch, at i's own depth. A { ... } pair is passed in one step,
    and nothing after a { that never closes is at that depth."""
    code = src.code
    while (m := CASE_TOKEN.search(code, i)) is not None and m.group() == "{":
        if src.close(m.start()) == m.start():
            return len(code)
        i = src.close(m.start()) + 1
    return len(code) if m is None else m.start()


def _span(s: Screen) -> tuple[int, int]:
    return s.start, s.end


def _size(s: Screen) -> tuple[int, int]:
    """The innermost screen range around a place: the smallest, then the first to start."""
    return s.end - s.start, s.start


def _firsts(pairs) -> list:
    """The first three different screens of (index, screen) pairs, with their indexes."""
    out, met = [], set()
    for k, x in pairs:
        if x not in met:
            out.append((k, x))
            met.add(x)
            if len(out) == 3:
                break
    return out


def _union_screens(a: Screen, b: Screen) -> None:
    ra, rb = a.root(), b.root()
    if ra is not rb:
        first, other = sorted((ra, rb), key=lambda s: (s.src.rel, s.at))
        other.parent = first


def extract(source: Path, deadline: float | None = None) -> dict:
    """{"version", "screens": [{"id", "name", "file"}], "units": [{"id", "kind", "screen", "name", "label", "file",
    "line"}], "dropped": {reason: count}, "cut"}. TimeoutError once time.monotonic() passes `deadline`."""
    found = sorted(_walk(source, deadline))
    files, total, over = [], 0, len(found) > MAX_FILES
    for rel, path in found[:MAX_FILES]:
        _check(deadline)
        text = _read(path)
        if text is not None:
            total += len(text)
            if total > MAX_TOTAL_CHARS:  # the files after it in sorted order are left out, as past MAX_FILES
                over = True
                break
            files.append(Src(rel, text))
    screens, units, dropped = _Run(files, deadline).run()  # every place kept, however many
    return {"version": VERSION, "screens": screens, "units": units, "dropped": dropped, "cut": over}


if __name__ == "__main__":
    sys.stdout.write(json.dumps(extract(Path(sys.argv[1]))))
