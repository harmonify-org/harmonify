"""The app runs on API 21 and up: a function newer than 21 only inside a real version guard. The compiler finds every
other use (as a warning) once `strict_guards.js` stops it counting a try as a guard; `hmfy build` fails on them.
It runs on real phones too: `hmfy build` fails on a library built only for the emulator's processor."""

from __future__ import annotations

import re
from pathlib import Path

MIN_API = 21
PHONES = ("built for the emulator (x86_64) and not for real phones (arm64-v8a), where the app would crash: {libs}. Add "
          "\"arm64-v8a\" to every abiFilters in the build-profile.json5 of the module that builds them, and keep the "
          "others; a ready-made library needs its arm64-v8a file too")
PRELOAD = Path(__file__).with_name("strict_guards.js")
VALIDATOR = "openharmony/ets/build-tools/ets-loader/lib/fast_build/system_api/api_validator/api_validate_node.js"
UPDATE = "harmonify can't apply its API guard check to these HarmonyOS tools; update harmonify"
FIX = ("Wrap each newer use in `if (deviceInfo.sdkApiVersion >= N) { … } else { … }` right around it (a UI attribute: "
       "around the component in build(), or inside an AttributeModifier); a try, a helper or an early return doesn't "
       "count (import { deviceInfo } from '@kit.BasicServicesKit'). The if branch keeps the full behaviour; the else "
       "does the same job with API 21 functions, or, if API 21 has no way to do it, leaves that part out and you note "
       "it in JOURNAL.md.")
# the compiler takes no `sdkApiVersion` comparison for a function from API 26.0.0 on, only apiAvailable, which is
# itself API 26.0.0: so inside the `sdkApiVersion >= 26` check, never alone
FIX_26 = ("A function that needs API 26.0.0 or newer takes a second check inside that if (N is 26): "
          "`if (deviceInfo.apiAvailable('26.0.0')) { … } else { … }`, with the version its line above names.")
WARNING = re.compile(r"ArkTS:WARN File: (?P<path>[^\n]+?):(?P<line>\d+):\d+\s*\n[^\n]*?The '(?P<api>[^']+)' API is "
                     r"(?:supported|available) since SDK version (?P<n>\d+(?:\.\d+\.\d+)?)(?:\((?P<level>\d+)\))?")
SUPPRESS = re.compile(r"@(SuppressWarnings|Available)\b")


def hook_found(sdk: Path) -> bool:
    """The tools still have the compiler code `strict_guards.js` patches (`sdk` = the tools' folder)."""
    try:
        return "TryCatchValidator" in (sdk / "sdk/default" / VALIDATOR).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False


def level_text(level: int) -> str:
    """The setting to restore, as an error names it: the template's own, or the one a customer's project had."""
    return f"compatibleSdkVersion 6.0.1({level})" if level == MIN_API else \
        f"the compatibleSdkVersion the project started with (API {level})"


def newer_uses(out: str, app: Path, level: int = MIN_API) -> list[str]:
    """One line per newer function used without a guard, from hvigor's output. `level`: the app's lowest API."""
    found = []
    for m in WARNING.finditer(out):
        n = m["level"] or m["n"]  # a kit's "6.1.0(23)" is API 23; "26.0.0" has no other name
        path = Path(m["path"].strip())
        rel = path.relative_to(app) if path.is_relative_to(app) else path
        parts = rel.parts
        if "oh_modules" in parts:  # the store path: oh_modules/.ohpm/<pkg>@<v>/oh_modules/<pkg>/…, so after the last
            lib = parts[len(parts) - parts[::-1].index("oh_modules"):][:2]
            name = "/".join(lib if lib and lib[0].startswith("@") else lib[:1])
            found.append(f"the library {name} needs API {n} ('{m['api']}'): pick a version or library that runs "
                         f"on API {level}, or migrate what the app uses")
        else:
            found.append(f"{rel.as_posix()}:{m['line']}: '{m['api']}' needs API {n}")
    if len(re.findall(r"API is (?:supported|available) since SDK version", out)) > len(WARNING.findall(out)):
        found.append(UPDATE + " (its warnings changed form)")  # never pass a warning this parser didn't read
    return list(dict.fromkeys(found))


def suppressions(app: Path) -> list[str]:
    """App sources that switch the compiler's version check off (a comment counts too)."""
    hits = []
    for p in sorted([*app.rglob("*.ets"), *app.rglob("*.ts")]):
        rel = p.relative_to(app)
        # libraries and build output; `build` only as a module's output folder (a source folder may be named so)
        if {"oh_modules", "node_modules", ".hvigor"} & set(rel.parts) or rel.parts[1:2] == ("build",) \
                or not p.is_file():
            continue
        if SUPPRESS.search(p.read_text(encoding="utf-8", errors="replace")):
            hits.append(rel.as_posix())
    return hits


def hap_min_api(hap: Path) -> int | None:
    """The API level a built HAP says it needs (`app.minAPIVersion` in module.json: 60001021 → 21), or None."""
    import json
    import zipfile

    try:
        with zipfile.ZipFile(hap) as zf, zf.open("module.json") as f:
            raw = f.read(1_000_001)
        app = json.loads(raw).get("app") if len(raw) <= 1_000_000 else None
        v = app.get("minAPIVersion") if isinstance(app, dict) else None
    except Exception:  # the agent makes the HAP: anything unreadable is None
        return None
    return v % 1000 if isinstance(v, int) and not isinstance(v, bool) else None


def emulator_only(hap: Path) -> list[str]:
    """The libraries a built HAP has for an x64 computer's emulator (x86_64) and not for a phone (arm64-v8a). By name:
    a dependency's own libraries are there for both, whatever the app's abiFilters says."""
    import zipfile

    with zipfile.ZipFile(hap) as zf:
        names = set(zf.namelist())
    ours = (n.removeprefix("libs/x86_64/") for n in names if n.startswith("libs/x86_64/") and not n.endswith("/"))
    return sorted(n for n in ours if f"libs/arm64-v8a/{n}" not in names)
