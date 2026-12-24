"""The feature list harmonify owns: harmonify-data/features.json. Rows are added by the list-makers and the agent and
closed with `hmfy verdict`; every writer goes through edit(), which holds the list's lock. stdlib, system.files and
hmfy's locks only, so hmfy stays light."""

from __future__ import annotations

import contextlib
import json
import math
import os
import re
import threading
import time
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import datetime
from fractions import Fraction
from pathlib import Path
from typing import Literal

from harmonify.agent.hmfy import locks
from harmonify.system import files

FILE = "features.json"
LOCK = "features.lock"
PASSES = ("maker", "missing")
ORIGINS = {"ai": "F", "list": "L", "missing": "N"}  # id prefixes
CLOSED = frozenset({"works", "platform", "blocked", "dropped"})
COUNTED = frozenset({"works", "platform", "blocked"})
RESULTS = CLOSED | {"differs"}
LIMIT = 1 << 24  # a list this big is damaged, not a list
MAX_ROWS = 1000  # the rows one feature-list pass keeps
ANCHORS_PER_ROW = 3  # the anchors a row cites, more only for an app whose screens' rows would not fit (grain)
MAX_GRAIN = 6  # past it each step buys few rows for much coarser checks (Signal: 823 rows at 6, 611 at 18)
USAGE = "usage: works | works: better: <why> | \"works: native: <Android part> -> <HarmonyOS part>\" | differs: <how> | differs: platform: <why> | blocked: <category>: <why> | dropped: <why>"
NATIVE_USAGE = ('works: native: names both stock parts, in quotes: "works: native: <Android part> -> <HarmonyOS part>", '
                'for example "works: native: Android AlertDialog -> HarmonyOS AlertDialog"')
EXISTING = "existing"  # harmonify's own: the customer's HarmonyOS app already has it, by the code check
CATEGORIES = ("tool", "phone", "account", "real", "agc", "backend", "release", "failure", EXISTING, "other")
NAMED = ("agc", "backend")  # blocked: <category>: <what it waits for>: <why>
# kits Huawei opens only to its own system apps, so no customer can set one up in AppGallery Connect (Weather Service
# Kit: "当前仅面向系统应用开放，暂不对外开放", its preparation page). An `agc` block naming one is refused, and one saved
# before counts as `other`, by the kind SYSTEM_ONLY. Any name of Huawei's weather service: an AI also writes
# "Weather Service" or "WeatherServiceKit". Only before the first bracket: "Push Kit (weather service alerts)" is Push Kit
SYSTEM_KITS = re.compile(r"^[^(（]*(weather\s*(service|kit)|天气服务)", re.I)
SYSTEM_ONLY = "system-only"
NAME = 60  # characters of that name
KINDS = ("login", "key")  # an account block's: a login, or a key or ID it names (blocked: account: key: <name>: <why>)
_LOGIN = re.compile(r"login(?=[\s:(]|$)", re.I)  # "login", "login: <why>", "login (no test account)"
BLOCKED_USAGE = ("blocked needs a category: blocked: tool: <hmfy command or none>: <why> (for example blocked: tool: "
                 "put-file: <why>) | blocked: phone: <why> | blocked: account: login: <why> | "
                 "blocked: account: key: <key or ID>: <why> | blocked: real: <why> | "
                 "blocked: agc: <service or capability>: <why> | "
                 "blocked: backend: <which server>: <why> | blocked: release | blocked: failure: <why> | blocked: other: <why>")
_COMMAND = re.compile(r"[a-z][a-z-]{0,30}")
_DUPLICATE = re.compile(r"duplicate of ([FLN]\d+)", re.I)
_IDS = re.compile(r"[FLN]\d+(,[FLN]\d+)*,?")
_WORKS_WHY = re.compile(r"(better|native|existing):\s*(\S.*)", re.I)
# a full-width colon right after a leading keyword (an AI writing Chinese); one in the AI's own words stays
_KEYWORD_COLON = re.compile(r"^((?:\s*[A-Za-z][\w-]*\s*:)*\s*[A-Za-z][\w-]*\s*)：", re.ASCII)
# a service's, server's or key's name holds spaces and colons (https://host:8443): the first full-width one after it cuts
_NAME_COLON = re.compile(r"^((?:agc|backend|account\s*:\s*key)\s*:(?:(?!: )[^：])+?)\s*：\s*", re.IGNORECASE)
_MAIN_ID = re.compile(r"M[1-9]\d*")
_ANCHOR_ID = re.compile(r"A([0-9]+)")
Kind = Literal["new", "old", "no_main", "maker_failed", "unfinished", "no_list"]
Result = Literal["works", "fails", "unchecked", "untried"]
SCORED = ("list", "missing")  # the origins the score counts: the independent list, never the AI's own rows


def empty() -> dict:
    return {"format": 1, "list": {p: {"state": "waiting", "why": "", "tries": 0, "rows": 0} for p in PASSES},
            "rows": [], "announce": 0}


def _read(data_dir: Path) -> tuple[dict, bool]:
    """(the list, whether the file was there but damaged). A missing file is an empty list; an OSError raises."""
    try:
        with open(data_dir / FILE, "rb") as f:
            raw = f.read(LIMIT)
    except FileNotFoundError:
        return empty(), False
    try:
        d = json.loads(raw.decode("utf-8"))
    except ValueError:  # UnicodeDecodeError too
        return empty(), True
    if not (isinstance(d, dict) and isinstance(d.get("rows"), list) and isinstance(d.get("list"), dict)
            and all(isinstance(d["list"].get(p), dict) for p in PASSES)
            and all(isinstance(r, dict) and all(isinstance(r.get(k), str) for k in ("id", "name", "state", "reason"))
                    and isinstance(r.get("history"), list) and isinstance(r.get("verdicts"), list)
                    for r in d["rows"])):
        return empty(), True  # valid JSON, wrong shape: damaged like bad JSON
    for r in d["rows"]:
        if not isinstance(r.get("main", "detail"), str):  # a tampered main counts as detail
            r["main"] = "detail"
        if "anchors" in r and not (isinstance(r["anchors"], list) and all(isinstance(a, str) for a in r["anchors"])):
            r["anchors"] = []  # tampered anchors count as none
    return d, False


def load(data_dir: Path) -> dict:
    return _read(data_dir)[0]


def _dump(d: dict) -> bytes:
    return json.dumps(d, ensure_ascii=False, indent=1).encode("utf-8")


@contextlib.contextmanager
def edit(data_dir: Path, wait: float = 60, stop: threading.Event | None = None) -> Iterator[dict]:
    """The list under its lock; written back only if the block changed it. A damaged file is kept as
    features.json.bad first. Loop-side callers treat SystemExit (BUSY, "stopping") and OSError as a failed try."""
    with locks.lock(data_dir / LOCK, "features", wait, stop):
        d, bad = _read(data_dir)
        if bad:
            files.rename_beneath(data_dir, FILE, data_dir, FILE + ".bad")
        before = _dump(d)
        yield d
        after = _dump(d)
        if bad or after != before:
            files.replace_beneath(data_dir, FILE, after, 0o644)


def split_ids(a: list[str]) -> tuple[list[str], list[str]]:
    """The leading id arguments (PowerShell 5.1 splits `L001,F002` into two) and the rest."""
    n = 0
    while n < len(a) and _IDS.fullmatch(a[n]):
        n += 1
    return [i for x in a[:n] for i in x.split(",") if i], a[n:]


def parse_result(text: str) -> tuple[str, str]:
    while (ascii_colon := _KEYWORD_COLON.sub(r"\1: ", text, count=1)) != text:
        text = ascii_colon
    t = " ".join(text.split())
    if t.lower() == "works":
        return "works", ""
    kind, _, reason = t.partition(":")
    kind, reason = kind.strip().lower(), reason.strip()
    if kind == "works":  # better than the original (the Android side falls short) or native: the why says how
        if not (m := _WORKS_WHY.fullmatch(reason)):
            raise ValueError(USAGE)
        android, arrow, harmonyos = m[2].partition("->")
        if m[1].lower() == "native" and not (arrow and android.strip() and harmonyos.strip()):
            raise ValueError(NATIVE_USAGE)
        return "works", f"{m[1].lower()}: {m[2]}"
    if kind == "blocked":
        reason = _NAME_COLON.sub(r"\1: ", reason, count=1)
    if kind == "differs" and reason.lower().startswith("platform:"):
        kind, reason = "platform", reason[len("platform:"):].strip()
    if kind not in RESULTS - {"works"} or not reason:
        raise ValueError(USAGE)
    return kind, reason


def blocked_category(reason: str, new: bool = False) -> tuple[str, str]:
    """(category, command or kind) of a blocked verdict's reason (the text after `blocked:`): for `tool` its command
    ("none" or an hmfy command's name), for `account` its kind (KINDS), "" for one written before kinds;
    "" for any other. `release` needs no why, every other category does, a NAMED one a short name before it, and an
    `account: key` the key's; else ValueError, and for a `new` reason (a verdict's) an account without its kind."""
    category, _, why = reason.partition(":")
    category, why, command = category.strip().lower(), why.strip(), ""
    if category == "account":
        command = _account(why)[0]
        if not why or new and not command:
            raise ValueError(BLOCKED_USAGE)
        return category, command
    if category == "tool":
        command, _, why = why.partition(":")
        command, why = command.strip(), why.strip()
        if not _COMMAND.fullmatch(command):
            raise ValueError(BLOCKED_USAGE)
    if category in NAMED:  # cut at ": ", so a server's own colons stay in its name (https://host:8443)
        name, _, why = why.partition(": ")
        if not 0 < len(name.strip()) <= NAME:
            raise ValueError(BLOCKED_USAGE)
        why = why.strip()
        if category == "agc" and SYSTEM_KITS.search(name):
            if new:
                kit = name.strip()  # the customer picks another company's service, never the AI: it gets the requests
                raise ValueError(f"{kit} is open only to Huawei's system apps, so it can't be set up for this app in "
                                 "AppGallery Connect: build the feature on the service the original app uses; if this "
                                 "app can't use that one either, don't pick another company's service: differs: "
                                 f"platform: {kit} is only for Huawei's system apps, so this needs another service")
            return "other", SYSTEM_ONLY
    if category not in CATEGORIES or not why and category != "release":
        raise ValueError(BLOCKED_USAGE)
    return category, command


def system_only(reason: str) -> bool:
    """An `agc` block naming a kit only Huawei's system apps get (SYSTEM_KITS), saved before such a block was
    refused."""
    try:
        return blocked_category(reason)[1] == SYSTEM_ONLY
    except ValueError:
        return False


def _account(why: str) -> tuple[str, str]:
    """An account block's (kind, the key's name) from the text after `account:`: ("login", "") for a login (its own
    why optional), ("key", name) for `key: <name>: <why>`, ("", "") for anything else, written before kinds."""
    if _LOGIN.match(why):
        return "login", ""
    head, _, rest = why.partition(":")
    if head.strip().lower() == "key":
        name, _, rest = rest.strip().partition(": ")
        if 0 < len(name.strip()) <= NAME and rest.strip():
            return "key", name.strip()
    return "", ""


def account_kind(row: dict) -> str:
    """A blocked account row's kind (KINDS), "" for one written before kinds or any other row."""
    try:
        category, kind = blocked_category(str(row.get("reason", "")))
    except ValueError:
        return ""
    return kind if category == "account" else ""


def waiting(row: dict) -> int:
    """The round a lost tool blocked this row in, 0 when it doesn't wait: blocked by `tool: <command>` whose tool was
    lost (`tool_lost`, e.g. WebDriverAgent stopped answering) in one round only. It stays open until a later round
    blocks it again, as harmonify may start the tool again in between: a run never ends on a lost tool. A refusal,
    or a command that can't do it, closes at once."""
    return _waits(row["verdicts"]) if row.get("state") == "blocked" else 0


def _waits(verdicts: list[dict]) -> int:
    """waiting(), for a row whose last verdict is the last of `verdicts`."""
    rounds = []
    for v in reversed(verdicts):  # the last lost-tool blocks, one after another: never an older one
        if v.get("result") != "blocked" or not v.get("tool_lost"):
            break
        rounds.append(int(v.get("round", 0)))
    return max(rounds[0], 1) if rounds and len(set(rounds)) == 1 else 0


def blocked_why(reason: str) -> str:
    """A blocked reason's own words: after the category and, for `tool`, the command; a reason without a category
    is all words. "" when there are none (`release`)."""
    try:
        category, kind = blocked_category(reason)
    except ValueError:
        return reason.strip()
    why = reason.partition(":")[2]
    if kind == "login":  # "login: <why>", "login (no test account)": its why without the brackets
        own = _LOGIN.sub("", why.strip(), count=1).strip().removeprefix(":").strip()
        return own[1:-1].strip() if own.startswith("(") and own.endswith(")") else own
    if kind == "key":
        return why.strip().partition(":")[2].strip().partition(": ")[2].strip()
    return (why.partition(":")[2] if category == "tool"
            else why.strip().partition(": ")[2] if category in NAMED or kind == SYSTEM_ONLY else why).strip()


def blocked_name(reason: str) -> str:
    """What a blocked reason of a NAMED category waits for (a service, a server), or the key an `account: key` one
    waits for, in the AI's words; else ""."""
    try:
        category, kind = blocked_category(reason)
    except ValueError:
        return ""
    if kind == "key":
        return _account(reason.partition(":")[2].strip())[1]
    return reason.partition(":")[2].strip().partition(": ")[0].strip() if category in NAMED or kind == SYSTEM_ONLY \
        else ""


def blocked_reasons(rows: list[dict], log: list[dict]) -> dict:
    """Blocked rows by category (`commands`: the tool rows per hmfy command); a reason without a category counts
    as `older`. `android_fingers_refused`: the lines in `log` whose two-finger gesture the Android
    device refused (the caller passes this run's lines)."""
    out: dict = {c: 0 for c in CATEGORIES} | {"commands": Counter(), "older": 0}
    for r in rows:
        if r.get("state") != "blocked":
            continue
        try:
            category, command = blocked_category(str(r.get("reason", "")))
        except ValueError:
            out["older"] += 1
            continue
        out[category] += 1
        if category == "tool":  # an account's kind is no command
            out["commands"][command] += 1
    out["commands"] = dict(out["commands"])
    out["android_fingers_refused"] = sum(e.get("refused") == "fingers" for e in log)
    return out


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S%z")


def _row(data: dict, row_id: str) -> dict | None:
    return next((r for r in data["rows"] if r["id"] == row_id), None)


def add(data: dict, name: str, origin: str, round_n: int, detail: dict | None = None, main: str = "detail",
        anchors: list[str] | None = None) -> str:
    name = " ".join(name.split())
    if not name or len(name) > 200:
        raise ValueError("a feature name is 1 to 200 characters")
    prefix = ORIGINS[origin]
    n = max((int(r["id"][1:]) for r in data["rows"] if r["id"][0] == prefix), default=0) + 1
    row_id = f"{prefix}{n:03d}"
    data["rows"].append({"id": row_id, "name": name, "origin": origin, "added_round": round_n, "state": "open",
                         "reason": "", "history": [], "verdicts": [], "detail": detail or {}, "main": main,
                         **({"anchors": list(anchors)} if anchors is not None else {})})
    return row_id


def rename(data: dict, row_id: str, name: str, round_n: int) -> None:
    name = " ".join(name.split())
    if not name or len(name) > 200:
        raise ValueError("a feature name is 1 to 200 characters")
    if (row := _row(data, row_id)) is None:
        raise ValueError(f"no feature {row_id}")
    row["history"].append({"t": _now(), "round": round_n, "renamed": row["name"]})
    row["name"] = name


def built(data: dict, ids: list[str], round_n: int) -> None:
    """Marks rows as built (the AI's word, as its results are). An open one stays open and counts() shows it as in
    progress; one with a result keeps it (is_built reads open rows only), as a block needs the mark."""
    rows = []
    for i in ids:
        if (row := _row(data, i)) is None:
            raise ValueError(f"no feature {i}")
        rows.append(row)
    for row in rows:
        row["built"] = {"t": _now(), "round": round_n}


def is_built(row: dict) -> bool:
    """Whether `row` is marked built and has no result yet (a result takes over; a tampered mark counts as none)."""
    return row.get("state") == "open" and isinstance(row.get("built"), dict)


def verdict(data: dict, ids: list[str], kind: str, reason: str, evidence: dict, round_n: int) -> None:
    if kind not in RESULTS:
        raise ValueError(USAGE)
    rows = []
    for i in ids:
        if (row := _row(data, i)) is None:
            raise ValueError(f"no feature {i}")
        rows.append(row)
    if kind == "blocked" and evidence.get("phone_looks", 1) == 0 and (
            known := [r["id"] for r in rows if any(v["result"] == "differs" for v in r["verdicts"])]):
        raise ValueError(f"{', '.join(known)} had a difference: check it on the phone again before you block it, "
                         "or keep its differs result")
    if kind == "dropped":
        for row in rows:
            if row["origin"] == "ai":
                continue
            if row.get("main", "detail") != "detail":
                raise ValueError(f"{row['id']} checks main feature {row['main']}, so it can't be dropped: give it "
                                 f"the same result as the row it repeats")
            if not _DUPLICATE.search(reason):
                raise ValueError(f"{row['id']} comes from the independent list: it can be dropped only as dropped: "
                                 f"duplicate of <id>, and only if it checks a detail")
            if any(v["result"] in ("differs", "platform") for v in row["verdicts"]):
                raise ValueError(f"{row['id']} already had a differs result, so it can't be dropped: give it the "
                                 f"same result as the row it repeats")
    if kind == "dropped" and (m := _DUPLICATE.search(reason)):
        target = _row(data, m[1].upper())
        for row in rows:
            if target is None:
                raise ValueError(f"no feature {m[1].upper()} to be a duplicate of")
            if target is row:
                raise ValueError(f"{row['id']} cannot be a duplicate of itself")
            if target["state"] == "dropped":
                raise ValueError(f"{target['id']} is dropped: name the row it duplicates that is kept")
            if row["origin"] != "ai" and target["origin"] == "ai":
                raise ValueError(f"{row['id']} comes from the independent list: drop your own row instead "
                                 f"({target['id']}, as a duplicate of {row['id']})")
    for row in rows:
        if kind == "differs" and row["state"] in CLOSED and not waiting(row):
            row["history"].append({"t": _now(), "round": round_n, "reopened": row["state"]})
        row["verdicts"].append({"t": _now(), "round": round_n, "result": kind, "reason": reason, **evidence})
        row["state"], row["reason"] = kind, reason


def merge(data: dict, pass_name: str, rows: list[dict], round_n: int, main: list[dict] | None = None,
          extra: dict | None = None) -> int:
    """A list pass's rows added as open rows, all or nothing, once per pass (a resumed run never doubles them), each
    new main feature first as its own main check row. `extra` (inventory.validate's third value plus the stored
    `anchors`) brings `not_user_facing` marks and `attach` ids for existing rows, and gets this merge's counts back.
    Returns how many rows were added, which the AI's next hmfy call announces."""
    lst = data["list"][pass_name]
    if lst.get("state") == "done":
        return 0
    extra = extra if extra is not None else {}
    stored = extra.get("anchors")
    new: list[dict] = []
    if pass_name == "maker":
        new = list(main or [])
        data["main"] = [{k: v for k, v in m.items() if k != "anchors"} for m in new]
        if isinstance(stored, dict) and stored["units"]:
            data["list"]["anchors"] = {"version": stored.get("version"), "units": len(stored["units"]),
                                       "cut": bool(stored.get("cut"))}
    elif isinstance(data.get("main"), list):
        have = {m.get("id") for m in data["main"] if isinstance(m, dict)}
        new = [m for m in main or [] if m["id"] not in have]
        data["main"] += [{k: v for k, v in m.items() if k != "anchors"} for m in new]
    origin = "list" if pass_name == "maker" else "missing"
    for m in new:
        add(data, m["name"], origin, round_n, {"steps": m["path"], "expected": m["expected"],
                                               "evidence": m["evidence"], "needs": m["needs"]}, main=m["id"],
            anchors=m.get("anchors"))
    for r in rows:
        add(data, r["name"], origin, round_n, {k: r[k] for k in ("steps", "expected", "evidence", "needs")},
            anchors=r.get("anchors"))
    n = len(new) + len(rows)
    extra["new_row_anchors"] = sum(len(r.get("anchors", [])) for r in data["rows"][len(data["rows"]) - n:])
    screen_of = screens(stored) if isinstance(stored, dict) else {}
    by_id = {r["id"]: r for r in data["rows"]}
    extra["attached"] = 0
    for e in extra.get("attach") or []:
        row = by_id.get(e["row"])
        if row is None or row.get("origin") not in SCORED or not screen_of:
            extra["dropped_ids"] = extra.get("dropped_ids", 0) + len(e["anchors"])
            continue
        have_ids = row["anchors"] if isinstance(row.get("anchors"), list) else []
        kept = cite(have_ids + e["anchors"], screen_of, per_row(data["list"]))[0]
        joined = [a for a in dict.fromkeys(e["anchors"]) if a in kept and a not in have_ids]
        row["anchors"] = have_ids + joined
        extra["attached"] += len(joined)
        extra["dropped_ids"] = extra.get("dropped_ids", 0) + len(e["anchors"]) - len(joined)
    merged: Counter = Counter()
    if marks := extra.get("not_user_facing"):
        if not isinstance(have_marks := data["list"].get("not_user_facing"), dict):
            have_marks = data["list"]["not_user_facing"] = {}
        for a, why in marks.items():
            if not isinstance(old := have_marks.get(a), str) or old.startswith("dup:"):  # first valid writer wins
                have_marks[a] = why
                merged[why.partition(":")[0]] += 1
    extra["merged"] = dict(merged)
    lst.update(state="done", why="", rows=n)
    lst.pop("over", None)
    data["announce"] = data.get("announce", 0) + n
    return n


def known(a: object, units: int) -> bool:
    """Whether `a` is an id of a stored set of `units` units, exactly as stored: A, then max(3, len(str(units)))
    digits, 1..units (so A1 or A0001 is unknown)."""
    return (isinstance(a, str) and (m := _ANCHOR_ID.fullmatch(a)) is not None and len(m[1]) == max(3, len(str(units)))
            and 1 <= int(m[1]) <= units)


def screens(stored: dict) -> dict[str, str]:
    """Each known id of a stored anchor set (inventory.stored_anchors' shape) -> its screen, `shared` for a unit no
    stored screen owns."""
    owned = {s["id"] for s in stored["screens"]}
    n = len(stored["units"])
    return {u["id"]: u["screen"] if u["screen"] in owned else "shared" for u in stored["units"] if known(u["id"], n)}


def per_row(lst: dict) -> int:
    """A list's stored grain: 3 for a list made before it (or a damaged value)."""
    v = lst.get("per_row")
    return v if type(v) is int and ANCHORS_PER_ROW <= v <= MAX_GRAIN else ANCHORS_PER_ROW


def rows_needed(stored: dict, k: int) -> int:
    """The rows a stored anchor set's screens need at `k` anchors a row (shared ones ride on screen rows)."""
    on = Counter(s for s in screens(stored).values() if s != "shared")
    return sum(math.ceil(n / k) for n in on.values())


def grain(stored: dict | None) -> int:
    """How many anchors a row may cite: 3 while the screens' rows fit in half a pass (the other half for what
    anchors don't name: looks, languages, the fixed checklist), else the least that fits, at most MAX_GRAIN."""
    if not stored:
        return ANCHORS_PER_ROW
    return next((k for k in range(ANCHORS_PER_ROW, MAX_GRAIN + 1) if rows_needed(stored, k) <= MAX_ROWS // 2),
                MAX_GRAIN)


def grain_after(stored: dict, was: int, over: int) -> int:
    """The grain for a pass's second try after its first wrote `over` rows (more than MAX_ROWS) at grain `was`: the
    least above it whose rows, packed as the first try packed them, would fit with a fifth to spare."""
    target = rows_needed(stored, was) * MAX_ROWS / over * 0.8
    return next((k for k in range(was + 1, MAX_GRAIN + 1) if rows_needed(stored, k) <= target), MAX_GRAIN)


def cite(ids: object, screen_of: dict[str, str], most: int = ANCHORS_PER_ROW) -> tuple[list[str], int]:
    """A row's anchors: in order, at most `most` ids of `screen_of` (the list's grain), each on the screen of the first
    non-shared one or shared; and how many of `ids` were left out (none when `ids` isn't a list)."""
    given = ids if isinstance(ids, list) else []
    kept: list[str] = []
    screen = ""
    for a in given:
        s = screen_of.get(a) if isinstance(a, str) else None
        if s is None or a in kept or len(kept) == most or s != "shared" and screen and s != screen:
            continue
        screen = screen or (s if s != "shared" else "")
        kept.append(a)
    return kept, len(given) - len(kept)


def citations(data: dict) -> dict[str, frozenset[str]]:
    """Anchor id -> the kept list rows (L, N, main checks included) citing it, known ids only, none on a list without
    `list.anchors`. A dropped row's anchors count for the row its `duplicate of` reasons lead to, and are dropped
    when that isn't a kept list row."""
    units = info.get("units") if isinstance(info := data["list"].get("anchors"), dict) else None
    if type(units) is not int:
        return {}
    by_id = {r["id"]: r for r in data["rows"]}
    out: dict[str, set[str]] = {}
    for r in data["rows"]:
        cited = r.get("anchors")
        if r.get("origin") not in SCORED or not isinstance(cited, list):
            continue
        target: dict | None = r
        for _ in data["rows"]:
            if target is None or target["state"] != "dropped":
                break
            target = by_id.get(m[1].upper()) if (m := _DUPLICATE.search(target["reason"])) else None
        if target is None or target["state"] == "dropped" or target.get("origin") not in SCORED:
            continue
        for a in cited:
            if known(a, units):
                out.setdefault(a, set()).add(target["id"])
    return {a: frozenset(ids) for a, ids in out.items()}


def settled(data: dict) -> bool:
    return all(data["list"].get(p, {}).get("state") in ("done", "failed") for p in PASSES)


def open_ids(data: dict) -> list[str]:
    """The rows still to do: no closing result, or blocked by a lost tool in one round only (waiting)."""
    return [r["id"] for r in data["rows"] if r["state"] not in CLOSED or waiting(r)]


def ready(data: dict) -> str:
    """"" when the finish holds: both passes settled, at least one row, every row closed; else why not."""
    if not settled(data):
        return "the feature list is not done yet"
    if not data["rows"]:
        return "the feature list has no rows"
    if ids := open_ids(data):
        waits = sum(bool(waiting(r)) for r in data["rows"])
        return ("open: " + ", ".join(ids[:20]) + (f" and {len(ids) - 20} more" if len(ids) > 20 else "")
                + (f" ({waits} wait for a later round: a lost harmonify tool blocked them)" if waits else ""))
    return ""


def counted_ever(data: dict, since: int = 0) -> set[str]:
    """The rows with any verdict that counts (works, platform, blocked) after round `since` (a fix run's start), even
    one reopened since: a first-time close is a row new to this set. A lost tool's block counts only once it closes
    the row (waiting)."""
    return {r["id"] for r in data["rows"] if any(v.get("result") in COUNTED and (not since or int(v.get("round", 0)) > since)
                                                 and not _waits(r["verdicts"][:i + 1])
                                                 for i, v in enumerate(r["verdicts"]))}


def counts(data: dict) -> tuple[int, int, int, int, int] | None:
    """(working, platform, in progress, to do, blocked) for the live screen, all rows by state; dropped rows aren't
    counted; None without rows. In progress: a difference being fixed, or built and not checked yet."""
    if not data["rows"]:
        return None
    # a tool's block in one round: to do
    n = Counter("open" if waiting(r) else "differs" if is_built(r) else r["state"] for r in data["rows"])
    return n["works"], n["platform"], n["differs"], n["open"], n["blocked"]


def verdict_time(row: dict) -> float | None:
    """When `row` got its newest result, in epoch seconds; None without one, or when its time can't be read."""
    with contextlib.suppress(AttributeError, TypeError, ValueError, OverflowError, IndexError, KeyError):
        return datetime.strptime(row["verdicts"][-1].get("t"), "%Y-%m-%dT%H:%M:%S%z").timestamp()
    return None


def closed_at(data: dict) -> list[float]:
    """When each row that counts as closed now (works, platform, blocked) got that verdict, in seconds since the
    epoch; a row whose verdict's time can't be read, or that waits (waiting), is left out. Rows blocked in the same
    second count once: one decision closed them, not that much work."""
    out, together = [], set()
    for r in data["rows"]:
        if r["state"] in COUNTED and r["verdicts"] and not waiting(r):
            with contextlib.suppress(AttributeError, TypeError, ValueError, OverflowError):
                t = datetime.strptime(r["verdicts"][-1].get("t"), "%Y-%m-%dT%H:%M:%S%z").timestamp()
                if r["state"] != "blocked":
                    out.append(t)
                elif t not in together:
                    out.append(t)
                    together.add(t)
    return out


def _works_why(row: dict, prefix: str) -> str:
    reason = str(row.get("reason", ""))
    return reason[len(prefix):].strip() if row.get("state") == "works" and reason.startswith(prefix) else ""


def better(row: dict) -> str:
    """The why of a row that works better than the original (`works: better: <why>`), else ""."""
    return _works_why(row, "better:")


def native(row: dict) -> str:
    """The why of a row that works the native HarmonyOS way (`works: native: <why>`), else ""."""
    return _works_why(row, "native:")


def existing(row: dict) -> str:
    """What the AI checked on a working row the customer's own HarmonyOS app already handled (`works: existing:
    <what>`), else "". A later plain `works` (a fix run's check again) keeps it; a `differs` since doesn't."""
    if row.get("state") != "works":
        return ""
    for v in reversed(row["verdicts"]):
        if v.get("result") != "works":
            return ""
        if str(v.get("reason", "")).startswith("existing:"):
            return str(v["reason"])[len("existing:"):].strip()
    return ""


def triggered(row: dict) -> bool:
    """Whether a working row's check started scheduled work with `hmfy trigger-work`: the work was seen, the
    system's own timing wasn't. A later plain `works` keeps it, as for `existing`."""
    if row.get("state") != "works":
        return False
    for v in reversed(row["verdicts"]):
        if v.get("result") != "works":
            return False
        if v.get("triggered"):
            return True
    return False


def _had(row: dict, result: str) -> bool:
    return any(v.get("result") == result for v in row["verdicts"])


def _last_phone(row: dict) -> dict | None:
    return next((v for v in reversed(row["verdicts"]) if v.get("result") in ("works", "differs", "platform")), None)


def group(row: dict) -> Literal["worked", "failed", "unchecked", "untried", "dropped"]:
    """A row's result, from its history in order: it works when it ends `works`; it doesn't when its last
    phone result was a difference or something HarmonyOS can't provide, whatever was written after; else it wasn't
    checked (blocked) or tried."""
    if row["state"] in ("works", "dropped"):
        return "worked" if row["state"] == "works" else "dropped"
    last = _last_phone(row)
    if row["state"] in ("differs", "platform") or (last is not None and last["result"] != "works"):
        return "failed"
    return "unchecked" if row["state"] == "blocked" else "untried"


def limit(row: dict) -> bool:
    """Its last phone result was something HarmonyOS can't provide the same way (`differs: platform`)."""
    return (last := _last_phone(row)) is not None and last["result"] == "platform"


ANSWERED = ("matches", "replaced", "differs", "missing", "nothing to migrate")  # a code answer that places a row


def checked(row: dict, answer: str) -> str:
    """group(row), except a platform limit the code check answered: placed by that answer, as a blocked row is,
    so the same missing feature counts the same whichever check found it. A plain `matches` doesn't move it: the
    check isn't told the agent's reason, so it can't contradict it (`replaced` names the substitute)."""
    g = group(row)
    return "unchecked" if g == "failed" and limit(row) and answer in ANSWERED and answer != "matches" else g


def after_differs(row: dict) -> bool:
    """Blocked after a difference: it doesn't work (group), and the code check still reads it first."""
    return row["state"] == "blocked" and (last := _last_phone(row)) is not None and last["result"] == "differs"


def original(row: dict) -> dict:
    """The list-maker's own name, steps and expected result, whatever the AI renamed the row to."""
    name = next((h["renamed"] for h in row["history"] if isinstance(h, dict) and "renamed" in h), row["name"])
    detail = row.get("detail") if isinstance(row.get("detail"), dict) else {}
    return {"name": name, "steps": detail.get("steps", ""), "expected": detail.get("expected", "")}


def percent(share: Fraction, any_failed: bool, any_worked: bool) -> int:
    """A whole percent, half up, exactly; 100 only when nothing failed, 0 only when nothing worked."""
    p = math.floor(100 * share + Fraction(1, 2))
    return 99 if p == 100 and any_failed else 1 if p == 0 and any_worked else p


@dataclass(frozen=True)
class MainResult:
    id: str
    name: str
    source: str
    path: str
    result: Result
    rows: tuple[str, ...]  # its linked list rows, dropped left out
    failed: tuple[tuple[str, str, str], ...]  # (id, original name, reason)
    blocked: tuple[str, ...]  # its linked rows not checked on the phone
    reasons: tuple[str, ...]  # their blocked categories, CATEGORIES order, older reasons as other
    worked: int
    untried: int
    no_row: bool


@dataclass(frozen=True)
class Score:
    kind: Kind
    main: tuple[MainResult, ...]
    placed: Counter[str]  # every list row but the dropped, by place
    blocked: dict[str, int]  # list rows by category, older reasons as other, rows blocked after a difference left out
    dropped: int
    limits: Counter[str] = field(default_factory=Counter)  # the platform limits' places


def _category(row: dict) -> str:
    try:
        return blocked_category(str(row.get("reason", "")))[0]
    except ValueError:
        return "other"


def _failed_reason(row: dict) -> str:
    """A failed row's reason: the one of the phone result that decided it, whatever was written after."""
    last = _last_phone(row)
    return str(last.get("reason", "")) if last is not None and last["result"] != "works" else row["reason"]


def _mains(data: dict) -> list[dict]:
    seen: set[str] = set()
    out = []
    for m in data.get("main") or []:
        if (isinstance(m, dict) and all(isinstance(m.get(k), str) for k in ("id", "name", "source", "path"))
                and _MAIN_ID.fullmatch(m["id"]) and m["id"] not in seen):
            seen.add(m["id"])
            out.append(m)
    return out


def _kind(data: dict) -> Kind:
    maker = data["list"]["maker"].get("state")
    if maker == "done":
        return "old" if not isinstance(data.get("main"), list) else "new" if _mains(data) else "no_main"
    if maker == "failed":
        return "maker_failed"
    if not data["rows"] and all(data["list"][p].get("state") == "waiting" for p in PASSES):
        return "no_list"
    return "unfinished"


def _main_result(m: dict, linked: list[tuple[dict, str]]) -> MainResult:
    groups = [g for _, g in linked]
    result: Result = "fails" if "failed" in groups else "untried" if "untried" in groups else \
        "unchecked" if "unchecked" in groups or not groups else "works"
    blocked = [r for r, g in linked if g == "unchecked"]
    categories = {_category(r) for r in blocked}
    return MainResult(m["id"], m["name"], m["source"], m["path"], result,
                      tuple(r["id"] for r, _ in linked),
                      tuple((r["id"], original(r)["name"], _failed_reason(r)) for r, g in linked if g == "failed"),
                      tuple(r["id"] for r in blocked), tuple(c for c in CATEGORIES if c in categories),
                      groups.count("worked"), groups.count("untried"), not groups)


def place(row: dict, answer: str) -> str:
    """Where a counted row goes, the first that applies: seen working on the phone ("worked"), seen differing
    there ("failed", but a platform limit the check answered goes by that answer: `checked`), not tried ("untried"),
    the code check's `answer` ("matches", with "replaced"; "differs", "missing", "nothing to migrate"), another answer
    ("cant"), else "unchecked"."""
    g = checked(row, answer)
    if g in ("worked", "failed", "untried"):
        return g
    if answer in ANSWERED:
        return "matches" if answer == "replaced" else answer
    return "cant" if answer else "unchecked"


def score(data: dict, answers: dict[str, str]) -> Score:
    """The list rows (L, N), every one but the dropped, each placed once, with the code check's `answers` by row
    id. A row blocked after a difference was checked and doesn't work. Main features are reported beside them."""
    kind = _kind(data)
    mains = _mains(data) if kind == "new" else []
    linked: dict[str, list[tuple[dict, str]]] = {m["id"]: [] for m in mains}
    placed: Counter[str] = Counter()
    limits: Counter[str] = Counter()
    dropped = 0
    blocked = dict.fromkeys(CATEGORIES, 0)
    for r in data["rows"]:
        if r.get("origin") not in SCORED:
            continue
        g = group(r)
        if g == "dropped":
            dropped += 1
            continue
        answer = answers.get(r["id"], "")
        placed[where := place(r, answer)] += 1
        if limit(r):
            limits[where] += 1
        if g == "unchecked":
            blocked[_category(r)] += 1
        if (m := r.get("main", "detail")) in linked:
            linked[m].append((r, checked(r, answer)))
    main = tuple(_main_result(m, linked[m["id"]]) for m in mains)
    return Score(kind, main, placed, blocked, dropped, limits)


def round_now(data_dir: Path) -> int:
    """The current round: the highest <n> of records/sessions/<n>.jsonl, 0 when none."""
    try:
        names = os.listdir(data_dir / "records" / "sessions")
    except OSError:
        return 0
    return max((int(m[1]) for n in names if (m := re.fullmatch(r"(\d+)\.jsonl", n))), default=0)
