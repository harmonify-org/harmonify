"""The interactive fix mode's issues: what the customer works through on a finished migration. Their state comes
from the feature list and issues.jsonl alone, where every change is synced before anything acts on it, so a stop at
any moment loses nothing the customer typed or agreed to."""

from __future__ import annotations

from dataclasses import dataclass, field

from harmonify.migration import features, records
from harmonify.migration.layout import Migration

FILE = "issues.jsonl"
SETTLED = ("works", "platform", "dropped")  # a row in one of these needs nothing more
AI_STEPS = ("do", "plan", "fix", "check", "answer")  # the steps an AI session does; "undo" is harmonify's own
CHANGING = ("do", "fix")  # the steps that may change the code: what one changed is kept, and can be taken back
NAME = 80  # a typed issue's name: its first line, cut


@dataclass
class Issue:
    id: str  # "I003" once recorded; a feature's id while it is only read from the list
    rows: list[str]
    name: str  # its first feature's name, which it keeps, or a typed issue's first line
    typed: bool = False
    recorded: bool = False
    state: str = "open"  # open, queued, working, plan or settled
    thread: list[dict] = field(default_factory=list)  # its records, oldest first
    plan: dict | None = None  # the newest plan's answer, while it holds
    asked: dict | None = None  # what the customer asked for that hasn't started
    order: int = 0  # where that record stands in the file: the queue's order
    build: bool = False  # "The app does not build": nothing else is worked on until it is settled
    install: str = ""  # why harmonify's final install was refused: harmonify's own issue, not the customer's


@dataclass(frozen=True)
class Job:
    issue: str
    step: str
    way: int | None = None  # the plan's way the customer picked, from 1
    words: str = ""  # or how they want it, in their words
    all_: bool = False  # asked for by "plan all"


def read(m: Migration) -> list[dict]:
    return records.read(m, FILE)


def append(m: Migration, type: str, **fields: object) -> None:
    """OSError when the record couldn't be written: nothing may act on a change that isn't on disk."""
    if not records.append_to(m, FILE, type, sync=True, **fields):
        raise OSError("the issue's record couldn't be written")


def _nothing_to_do(row: dict) -> bool:
    """Settled, or a feature the customer chose not to have tried on the phones: never counted as open or listed by
    itself."""
    return row["state"] in SETTLED or row["state"] == "blocked" and str(row.get("reason", "")).startswith(
        features.EXISTING + ":")


def open_features(data: dict) -> int:
    """The features that still need something: what the question at a migration's end counts."""
    return sum(not _nothing_to_do(r) for r in data["rows"])


def issues(data: dict, recs: list[dict]) -> list[Issue]:
    """Every issue: the recorded ones, oldest first, then the ones read from the list in its order."""
    by_id = {r["id"]: r for r in data["rows"]}
    found: dict[str, Issue] = {}
    owner: dict[str, str] = {}  # a row's issue: the newest record naming it
    for n, r in enumerate(recs):
        kind, key = r.get("type"), str(r.get("issue") or r.get("id") or "")
        if kind == "issue":
            found[key] = Issue(key, [], _first_line(str(r.get("name") or r.get("text") or "")), typed=r.get("typed") is True,
                               recorded=True, build=r.get("build") is True, install=str(r.get("install") or ""))
        if kind in ("issue", "rows") and key in found:
            for row in r.get("rows") or []:
                if row in by_id:
                    owner[row] = key
        if key in found and kind != "issue":
            found[key].thread.append(r)
            if kind == "asked":
                found[key].order = n
    removed = {str(r.get("issue")) for r in recs if r.get("type") == "removed"}
    for row, key in owner.items():
        found[key].rows.append(row)
    out = []
    for issue in found.values():
        if issue.id in removed or not (issue.rows or issue.typed):  # removed, or every feature taken by a newer issue
            continue
        issue.rows.sort(key=list(by_id).index)
        if issue.rows and not issue.typed:
            issue.name = by_id[issue.rows[0]]["name"]
        _state(issue, by_id)
        out.append(issue)
    groups: dict[str, Issue] = {}
    for row in data["rows"]:
        if row["id"] in owner or _nothing_to_do(row):
            continue
        key = f"blocked:{row['reason']}" if row["state"] == "blocked" else row["id"]
        if key not in groups:
            groups[key] = Issue(row["id"], [], row["name"])
            out.append(groups[key])
        groups[key].rows.append(row["id"])
    return out


def _first_line(text: str) -> str:
    line = " ".join((text.strip().splitlines() or [""])[0].split())
    return line if len(line) <= NAME else line[:NAME - 1] + "…"


def _with(waits: dict | None, asked: dict) -> dict:
    """`asked` as the issue's next step: what the customer wrote for a step that hasn't begun stays asked for, with
    what they write after it (an issue holds one step, and a later message never takes an earlier one's place)."""
    if waits is None or not (waits.get("step") == asked.get("step") == "do" and waits.get("words") and asked.get("words")):
        return asked
    # a step that was cut off and is asked for again (`again`) came before what they wrote while it worked
    first, then = (asked, waits) if asked.get("again") is True else (waits, asked)
    again = {"again": True} if first.get("again") is True else {}
    return {**asked, "words": f"{first['words']}\n{then['words']}", **again}


def _state(issue: Issue, by_id: dict[str, dict]) -> None:
    """The issue's state from its records in order; "rows" stands for what its features say now."""
    state = before = "rows"
    for r in issue.thread:
        kind = r.get("type")
        if kind == "asked" and state == "working":  # asked while a step runs: it waits for that step's end
            issue.asked = _with(issue.asked, r)
        elif kind == "asked":
            before = state if state != "queued" else before
            state, issue.asked = "queued", _with(issue.asked, r)
        elif kind == "cancelled":
            state, issue.asked = (before if state == "queued" else state), None
        elif kind == "step-start":
            state, issue.asked = "working", None
        elif kind == "step-end":
            step, ok = r.get("step"), r.get("ok") is True
            if ways(r):  # the AI's ways to go on wait for the customer's choice, whichever step gave them
                state, issue.plan = "plan", {**r["answer"], "found": r["answer"].get("found") or r["answer"].get("answer", "")}
            elif step == "plan" and ok and isinstance(r.get("answer"), dict):
                state, issue.plan = "plan", r["answer"]
            # an answer (what the customer asked for changed no code), or a plan that never came: where it was
            elif step in ("answer", "plan") or step == "do" and ok and not r.get("changed"):
                state = before if before != "queued" else "rows"
            elif ok:
                state, issue.plan = "rows", None
            else:  # a fix that was cut off: its plan still waits
                state = "plan" if issue.plan else "rows"
            if issue.asked is not None:  # what was asked meanwhile comes next
                before, state = state, "queued"
        elif kind in ("closed", "install-over"):
            state = "settled"
        elif kind == "undone":
            state = "rows"
        elif kind == "message" and state == "settled":
            state = "rows"
    if state == "rows" and issue.build:  # settled once a fix of it ended with a build that passed, while that fix holds
        state = "settled" if built(issue.thread) else "open"
    elif state == "rows":
        state = "settled" if issue.rows and all(by_id[i]["state"] in SETTLED for i in issue.rows) else "open"
    issue.state = state


def ways(end: dict) -> bool:
    """A step's end that gave ways to go on (a plan, or what the customer asked for when it can go several ways)."""
    answer = end.get("answer")
    return end.get("ok") is True and end.get("step") in ("plan", "do") and isinstance(answer, dict) and bool(answer.get("ways"))


def built(thread: list[dict]) -> dict | None:
    """The build issue's last fix when it ended with a build that passed and wasn't taken back since."""
    ends = [r for r in thread if r.get("type") == "step-end" and (r.get("step") == "fix" or r.get("after"))]
    undone = {r.get("round") for r in thread if r.get("type") == "undone"}
    return ends[-1] if ends and ends[-1].get("builds") is True and ends[-1].get("round") not in undone else None


def jobs(found: list[Issue]) -> list[Job]:
    """What waits for the phones, one issue at a time: a step that a wait cut off first (it keeps its place, so no
    other issue's step runs between its tries: its copy of the project spans only its own change), then what the
    customer asked for directly, then the "plan all" queue, each in the order it was asked."""
    waiting = [i for i in found if i.state == "queued" and i.asked]
    if broken := [i for i in found if i.build and i.state != "settled"]:  # the build first, and nothing beside it
        waiting = [i for i in waiting if i in broken]
    asked = [i.asked for i in sorted(waiting, key=lambda i: (i.asked.get("again") is not True,  # type: ignore[union-attr]
                                                             i.asked.get("all") is True, i.order))]  # type: ignore[union-attr]
    return [Job(str(r.get("issue")), str(r.get("step")), r.get("way") if isinstance(r.get("way"), int) else None,
                str(r.get("words") or ""), r.get("all") is True) for r in asked if r]


def _next_id(m: Migration) -> str:
    return f"I{sum(r.get('type') == 'issue' for r in read(m)) + 1:03d}"


def new(m: Migration, text: str, files: list[str] | None = None, name: str = "") -> str:
    """A problem the customer typed: its first message is the issue. `name`: their words as typed, when `text` names
    an attached file by where harmonify put it for the AI."""
    key = _next_id(m)
    append(m, "issue", id=key, typed=True, text=text, rows=[], **({"name": name} if name and name != text else {}))
    append(m, "message", issue=key, text=text, files=files or [])
    return key


def build_failed(m: Migration, text: str) -> str | None:
    """The issue for a project whose final build failed, made once while it is open; None when there is one."""
    if any(i.build and i.state != "settled" for i in issues(features.load(m.data), read(m))):
        return None
    key = _next_id(m)
    append(m, "issue", id=key, typed=True, build=True, text=text, rows=[])
    return key


def install_refused(m: Migration, text: str, why: str, at: float) -> None:
    """The issue for a final install refused at `at` for what the project says, in place of one that names another
    reason. Not made again while it is open, nor when one was made since `at` (its fix waits for the next install)."""
    recs = read(m)
    if any(r.get("install") and records.seconds(r.get("t")) >= at for r in recs) or \
            any(i.install == why and i.state != "settled" for i in issues(features.load(m.data), recs)):
        return
    install_over(m, ok=False)
    append(m, "issue", id=_next_id(m), typed=True, install=why, text=text, rows=[])


def install_over(m: Migration, ok: bool) -> None:
    """The final install went in (`ok`), or was refused for something else: settles an issue about the old refusal, but not
    one the customer asked work on, nor one that has features, which say how it stands."""
    recs = read(m)
    if any(r.get("install") for r in recs):
        for i in issues(features.load(m.data), recs):
            if i.install and not i.rows and i.state in ("open", "plan"):
                append(m, "install-over", issue=i.id, ok=ok)


def went_in(issue: Issue) -> bool:
    """An install issue settled by a final install that went in."""
    return issue.state == "settled" and any(r.get("type") == "install-over" and r.get("ok") is True for r in issue.thread)


def take(m: Migration, rows: list[str]) -> str:
    """The recorded issue of exactly these features: the one that has them, else a new one (a feature taken out of its
    group, or an issue so far only read from the list)."""
    data = features.load(m.data)
    for issue in issues(data, read(m)):
        if issue.recorded and issue.rows == rows:
            return issue.id
    key = _next_id(m)
    append(m, "issue", id=key, rows=rows)
    return key


def ask(m: Migration, issue: str, step: str, way: int | None = None, words: str = "", all_: bool = False,
        again: bool = False) -> None:
    """`again`: harmonify asks for a step a wait cut off once more (it goes first, `jobs`)."""
    append(m, "asked", issue=issue, step=step, **({"way": way} if way else {}), **({"words": words} if words else {}),
           **({"all": True} if all_ else {}), **({"again": True} if again else {}))


def say(m: Migration, issue: str, text: str, files: list[str] | None = None) -> None:
    """A message in an issue: the AI does what it asks, whatever that is: an answer, ways to choose from, or
    a change it checks on the phones."""
    append(m, "message", issue=issue, text=text, files=files or [])
    ask(m, issue, "do", words=text)


def report(m: Migration, row: str, text: str, files: list[str] | None = None) -> str:
    """The customer's report on a working feature: it is open again at once, and its counts with it."""
    key = take(m, [row])
    reopen(m, key, [row])
    say(m, key, text, files)
    return key


def reopen(m: Migration, key: str, rows: list[str]) -> None:
    """The features of `rows` that counted as done (works, or differs because of HarmonyOS) are open again, for the
    customer's report on them in issue `key`. `at`: how many issue records there were, for `close`."""
    at = len(read(m))
    with features.edit(m.data) as data:
        for r in data["rows"]:
            if r["id"] in rows and r["state"] in ("works", "platform"):
                agreed = r.pop("agreed", None)  # kept with the entry: `close` gives it back
                r["history"].append({"t": features._now(), "round": records.last_round(m), "reopened": r["state"],
                                     "issue": key, "at": at, **({"agreed": agreed} if isinstance(agreed, dict) else {})})
                r["state"], r["reason"] = "open", ""


def close(m: Migration, issue: str) -> None:
    """Left as it is: settled without changing its features. One the issue itself opened again (`reopen`, or the
    plan that named it) is as it was before, but only while the app is still the one that result was seen on: the
    result is its newest, no step is at work or cut off half way, and no change was kept or taken back since. Its
    entry stops saying `reopened`, so a later undo of an older fix reads the feature as never reported on."""
    thread = read(m)
    # a step that may keep a change is at work, or cut off by a wait with its half change still in the project
    # (`again`, until taken back)
    busy = [r.get("step") in CHANGING and (r.get("type") == "step-start" or r.get("again") is True)
            for r in thread if r.get("type") in ("step-start", "step-end", "taken-back")][-1:] == [True]
    ended = {r.get("round"): n for n, r in enumerate(thread) if r.get("type") == "step-end"}
    undone = {r.get("round"): n for n, r in enumerate(thread) if r.get("type") == "undone"}
    kept = [n for n, r in enumerate(thread)
            if r.get("type") == "step-end" and r.get("changed") and r.get("round") not in undone]
    with features.edit(m.data) as data:
        for r in data["rows"] if not busy else ():
            # the newest time it was opened again: a try taken back since wrote its own entry after it
            h = next((x for x in reversed(r["history"]) if isinstance(x, dict) and x.get("reopened")), {})
            v = r["verdicts"][-1] if r["verdicts"] else {}
            at = h.get("at")
            if r["state"] != "open" or h.get("issue") != issue or v.get("result") != h["reopened"] \
                    or not isinstance(at, int) or any(n >= at for n in kept) \
                    or any(n >= at > ended.get(round_, -1) for round_, n in undone.items()):
                continue
            h["left"] = h.pop("reopened")
            r["state"], r["reason"] = h["left"], str(v.get("reason") or "")
            if isinstance(h.get("agreed"), dict):
                r["agreed"] = h["agreed"]
    append(m, "closed", issue=issue)


def remove(m: Migration, issue: str) -> None:
    append(m, "removed", issue=issue)


def plan_all(m: Migration, found: list[Issue]) -> int:
    """A plan asked for every open issue that has none; how many. Never the build issue: its step is the repair."""
    n = 0
    for issue in found:
        if issue.state == "open" and not issue.build:
            key = issue.id if issue.recorded else take(m, issue.rows)
            ask(m, key, "plan", all_=True)
            n += 1
    return n


def stop_plan_all(m: Migration, found: list[Issue]) -> int:
    """The "plan all" queue dropped; the plans made stay, and the issue being studied still gets its plan."""
    waiting = [i for i in found if i.state == "queued" and i.asked and i.asked.get("all") is True]
    for issue in waiting:
        append(m, "cancelled", issue=issue.id)
    return len(waiting)
