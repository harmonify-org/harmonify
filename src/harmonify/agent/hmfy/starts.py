"""`hmfy start` / `src-start`: the app under test started (or brought back) with an ability or activity, an action, a
URI and extras. Only that app: the bundle and package come from the round's values, never from the agent."""

from __future__ import annotations

import re
import shlex
import sys
from typing import NamedTuple

from .gestures import LAUNCH_INTENT
from .shell_text import check, text_var

USAGE = {
    "harmonyos": "usage: hmfy start [--ability A [--module M]] [--action ACT] [--uri URI] [--string K V] [--int K N]"
                 " [--bool K true|false]",
    "android": "usage: hmfy src-start [--activity A] [--action ACT] [--uri URI] [--string K V] [--int K N]"
               " [--bool K true|false]",
}
NAME = r"[A-Za-z][A-Za-z0-9_.]{0,127}"
OPTIONS = {  # each at most once, with the pattern of its value (None: free text, only as octal on the line)
    "harmonyos": {"--ability": NAME, "--module": NAME, "--action": r"[A-Za-z0-9_.]{1,200}", "--uri": None},
    "android": {"--activity": r"\.?[A-Za-z0-9_$.]{1,200}", "--action": r"[A-Za-z0-9_.]{1,200}", "--uri": None},
}
EXTRAS = {"--string": ("string", None), "--int": ("int", r"[0-9]{1,10}"), "--bool": ("bool", r"true|false")}
KEY = r"[A-Za-z0-9_.:]{1,100}"
MAX_EXTRAS = 16
FLAGS = {"harmonyos": {"string": "--ps", "int": "--pi", "bool": "--pb"},
         "android": {"string": "--es", "int": "--ei", "bool": "--ez"}}


class Start(NamedTuple):
    component: str  # the ability or activity, "" when not given
    module: str
    action: str
    uri: str | None
    extras: tuple[tuple[str, str, str], ...]  # (kind, key, value), kind "string" | "int" | "bool"


def parse(a: list[str], phone: str) -> Start:
    """The options, checked before any phone call: exits with the usage or a `refused:` line."""
    usage, options = USAGE[phone], OPTIONS[phone]
    got: dict[str, str] = {}
    extras: list[tuple[str, str, str]] = []
    i = 0
    while i < len(a):
        o = a[i]
        if o in options and o not in got and i + 1 < len(a):
            if (pattern := options[o]) is not None and not re.fullmatch(pattern, a[i + 1]):
                sys.exit(usage)
            got[o] = a[i + 1]
            i += 2
        elif o in EXTRAS and i + 2 < len(a):
            kind, pattern = EXTRAS[o]
            if not re.fullmatch(KEY, a[i + 1]) or pattern is not None and not re.fullmatch(pattern, a[i + 2]):
                sys.exit(usage)
            extras.append((kind, a[i + 1], a[i + 2]))
            i += 3
        else:
            sys.exit(usage)
    if "--module" in got and "--ability" not in got:
        sys.exit(usage)
    if any(k == "int" and int(v) > 2**31 - 1 for k, _, v in extras):
        sys.exit("refused: an --int value is at most 2147483647")
    if len(extras) > MAX_EXTRAS:
        sys.exit(f"refused: at most {MAX_EXTRAS} extras")
    check([got.get("--uri", ""), *(v for _, _, v in extras)], "the URI and values")
    refuse_file(got.get("--uri", ""), phone)
    if phone == "harmonyos" and any(k == "string" and v.startswith("-") for k, _, v in extras):
        sys.exit("refused: a value can't start with - on the HarmonyOS phone (aa start reads it as an option)")
    if phone == "harmonyos" and got.get("--uri", "").startswith("-"):
        sys.exit("refused: a URI can't start with -")
    return Start(got.get("--ability") or got.get("--activity") or "", got.get("--module", ""), got.get("--action", ""),
                 got.get("--uri"), tuple(extras))


def _rest(s: Start, phone: str, uri_flag: str) -> tuple[list[str], list[str]]:
    """The octal variables (`u`, `v<n>`) and the URI and extra options that use them."""
    names, args = [], []
    if s.uri is not None:
        names.append(text_var("u", s.uri))
        args.append(f'{uri_flag} "$u"')
    for n, (kind, key, value) in enumerate(s.extras, 1):
        if kind == "string":
            names.append(text_var(f"v{n}", value))
            value = f'"$v{n}"'
        args.append(f"{FLAGS[phone][kind]} {key} {value}")
    return names, args


def harmonyos_line(s: Start, bundle: str) -> str:
    names, rest = _rest(s, "harmonyos", "-U")
    cmd = [f"aa start -b {shlex.quote(bundle)} -a {s.component or 'EntryAbility'}"]
    if s.module:
        cmd.append(f"-m {s.module}")
    if s.action:
        cmd.append(f"-A {s.action}")
    return "; ".join([*names, " ".join(cmd + rest)])


def android_line(s: Start, package: str, launcher: str) -> str:
    """`launcher` (`pkg/activity`) is used only with no activity, action or URI: the launcher's intent, so a
    running task is brought back. `-n` and `-p` keep the start inside `package`; `-W` has am answer with the
    start's own result (`Status: ok`) and the activity it opened."""
    names, rest = _rest(s, "android", "-d")
    if s.component:
        names.insert(0, text_var("c", f"{package}/{s.component}"))
        form = '-n "$c"'
    elif s.action or s.uri is not None:
        form = f"-p {shlex.quote(package)}"
    else:
        names.insert(0, text_var("c", launcher))
        form = f'{" ".join(LAUNCH_INTENT)} -n "$c"'
    cmd = [f"am start -W {form}"]
    if s.action:
        cmd.append(f"-a {s.action}")
    return "; ".join([*names, " ".join(cmd + rest)])


OPEN_URI_USAGE = {"harmonyos": "usage: hmfy open-uri URI", "android": "usage: hmfy src-open-uri URI"}
# wider than the RFC: an app's filter may name `my_app` or `2gis`; digits and dots alone are an address (127.0.0.1:80)
SCHEME = re.compile(r"(?=[0-9.]*[A-Za-z_])([A-Za-z0-9_][A-Za-z0-9_+.-]*):")
# a file the app reads goes through the phone's storage, as a user's does
FILE_SCHEMES = {"file", "content", "datashare"}
FILE_WAY = {"harmonyos": "hmfy put-file, then the Files app", "android": "hmfy src-put-file, then the Files app"}


def parse_uri(a: list[str], phone: str) -> str:
    """`open-uri`'s one argument, checked before any phone call: exits with the usage or a `refused:` line. The scheme
    comes first, so the URI never starts with - (aa start would read it as an option)."""
    if len(a) != 1:
        sys.exit(OPEN_URI_USAGE[phone])
    uri = a[0]
    check([uri], "the URI")
    if any(c.isspace() for c in uri):
        sys.exit("refused: a URI can't hold whitespace (write a space as %20)")
    if not (m := SCHEME.match(uri)):
        sys.exit("refused: the URI needs a scheme (e.g. https: or the app's own myapp:)")
    if phone == "harmonyos" and not re.fullmatch(r"[A-Za-z][A-Za-z0-9+.-]*", m[1]):  # seen on a PLR-AL30, API 26
        sys.exit(f"refused: HarmonyOS doesn't read {m[1]}: as a scheme (a letter first, then letters, digits, +, . or -): "
                 f"it would offer unrelated apps; a row that needs this link: \"blocked: tool: open-uri: HarmonyOS "
                 f"doesn't read {m[1]}: as a scheme\"")
    refuse_file(uri, phone)
    return uri


def refuse_file(uri: str, phone: str) -> None:
    if (m := SCHEME.match(uri)) and m[1].lower() in FILE_SCHEMES:
        sys.exit(f"refused: {m[1]}: links aren't opened; open a file the way a user does: {FILE_WAY[phone]}")


def open_uri_line(uri: str, phone: str) -> str:
    """The system's own start for a link: no bundle or package, so the phone picks the app, as when a user taps it.
    On HarmonyOS a tapped link reaches only an app whose skill declares `entity.system.browsable`, so the start asks
    for it too. On Android `-W` waits for the start and names the activity that opened it; no BROWSABLE category,
    which a link in a chat app or a text view doesn't carry either."""
    if phone == "harmonyos":
        return f'{text_var("u", uri)}; aa start -A ohos.want.action.viewData -e entity.system.browsable -U "$u"'
    return f'{text_var("u", uri)}; am start -W -a android.intent.action.VIEW -d "$u"'


TAKES = {**{o: 1 for p in OPTIONS.values() for o in p}, **dict.fromkeys(EXTRAS, 2)}


def logged_args(a: list[str]) -> list[str]:
    """The arguments as logged: the URI and string values (and anything unexpected) as "<text>"."""
    out: list[str] = []
    i = 0
    while i < len(a):
        if (n := TAKES.get(a[i])) is None:
            out.append("<text>")
            i += 1
            continue
        got = a[i + 1:i + 1 + n]
        if a[i] in ("--uri", "--string") and len(got) == n:
            got[-1] = "<text>"
        elif a[i] in EXTRAS and len(got) == n and (pat := EXTRAS[a[i]][1]) and not re.fullmatch(pat, got[-1]):
            got[-1] = "<text>"
        out += [a[i], *got]
        i += 1 + n
    return out
