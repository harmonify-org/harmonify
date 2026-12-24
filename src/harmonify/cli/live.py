"""harmonify migrate's live screen: what it draws from a run's State, as lines. Three pages on the
top line, picked with ←→: the run (the feature list beside the list of what the AI did), Time and Tokens. A wait's
question comes as a card over the greyed page.

It only reads harmonify's own facts: tool uses, the feature list, the records and the token counts kept beside each
session. An action's place is a file under source/ or migrated/ or a device harmonify chose itself; a command
line, an argument or a query is never shown. Every text goes through `_safe` and, in the kit, the run's mask."""

from __future__ import annotations

import math
import sys
import time
from collections.abc import Sequence

from harmonify import masking, terminal
from harmonify.cli import migrations
from harmonify.messages import printable, t
from harmonify.migration import features, pause, records, talk, translation
from harmonify.migration import tokens as token_counts
from harmonify.migration.activity import ORIGINAL, PHONE, Entry, Paused, State
from harmonify.terminal import blocks, keys, screen

WIDE = 100  # columns from which the feature list and the Activity list show side by side
LIST = 46  # the feature list's columns beside the Activity list
# the status line's colour for what the AI session waits on (harmonify.migration.stream.Status)
# yellow: a slowdown that fixes itself; red only for what the user must act on, never here
AI_COLOURS: dict[str, terminal.Colour] = {
    "starting": "grey", "waiting": "magenta", "thinking": "magenta", "answering": "green", "tool": "green",
    "background": "green", "compacting": "cyan", "compacted": "cyan", "retrying": "yellow", "rate_limit": "yellow",
    "network": "yellow"}
SELF_FIXING = ("usage-limit", "network", "ai-busy", "retry")  # the AI's waits that end by themselves: yellow
GRAPH = 6  # a graph's rows
SPAN = 20 * 60  # seconds the token rate looks back
# a pause's lines that say what ends it: grey, on the key line under its offers
CONTINUES = ("pause.phone_back", "pause.pin.then", "pause.blocked.then", "pause.replace.then")
LOSSES = ("pause.replace.loss", "pause.original_unbuilt.loss")  # a pause's data-loss line: a `·` line, always in view
MARKS: dict[str, tuple[str, terminal.Colour]] = {
    "works": ("✓", "green"), "platform": ("≠", "blue"), "blocked": ("✗", "red"), "differs": ("●", "yellow"),
    "built": ("■", "yellow"),
    "open": ("○", "grey")}  # marks every console font has, each its own shape: colour is never the only sign
KINDS: tuple[tuple[str, terminal.Colour], ...] = (
    ("input", "cyan"), ("output", "green"), ("cache_read", "grey"), ("cache_write", "blue"))
DOTS = ((0x01, 0x08), (0x02, 0x10), (0x04, 0x20), (0x40, 0x80))  # a braille cell's dots, top row first


def _safe(text: str) -> str:
    """Text from the project or the AI (a feature's name, its reason), masked first and its control characters
    escaped, as cli.migrate's."""
    return printable(masking.active().text(text))


def _paint_rows(rows: list[str], colour: terminal.Colour | None) -> list[str]:
    return [terminal.paint(row, colour) if colour and row.strip() else row for row in rows]


def _lr(left: str, right: str, width: int) -> str:
    """`left` and `right` at the two ends of `width` columns; `right` is dropped when both can't fit."""
    gap = width - terminal._width(left) - terminal._width(right)
    return left + " " * gap + right if gap >= 1 else terminal._cut(left or right, width)


def _reverse(text: str, width: int) -> str:
    """`text` on a filled bar `width` columns wide: the chosen row, or the page that shows. Without colours, as is."""
    plain = terminal.SGR.sub("", text)
    return f"\x1b[7m{terminal.pad(terminal._cut(plain, width), width)}\x1b[0m" if terminal._coloured() else text


def _amount(n: float) -> str:
    return f"{n / 1e6:.1f}M" if n >= 999_500 else f"{n / 1e3:.0f}k" if n >= 1000 else str(int(n))


def _clock(at: float) -> str:
    return time.strftime("%H:%M", time.localtime(at))


def _when(at: float) -> str:
    """The clock time, with the date before it for a moment before today (a round of an earlier day)."""
    then = time.localtime(at)
    return _clock(at) if then[:3] == time.localtime()[:3] else time.strftime("%Y-%m-%d %H:%M", then)


def _round_name(state: State, n: int) -> str:
    """A round's name: a step of the interactive fix mode is a follow-up, numbered among those."""
    return t("screen.follow_name", n=state.follow[n]) if n in state.follow else t("screen.round_name", n=n)


def _age(seconds: float) -> str:
    s = max(int(seconds), 0)
    # seconds in tens: a still screen is drawn again every 10 s, not every second
    return t("screen.age.now") if s < 10 else t("screen.age.s", n=s // 10 * 10) if s < 60 else \
        t("screen.age.min", n=s // 60) if s < 3600 else t("screen.age.h", n=s // 3600)


def _state(row: dict) -> str:
    """A row's state as the list shows it: a blocked row that waits for a tool counts as to do, as in the counts."""
    state = "built" if features.is_built(row) else row.get("state")
    return state if isinstance(state, str) and state in MARKS and not features.waiting(row) else "open"


def _line(values: Sequence[float], width: int, rows: int) -> list[str]:
    """`values` as one line over `width` columns and `rows` lines, the newest at the right: fine dots where the
    terminal has them, else columns of blocks."""
    most = max(values, default=0) or 1
    if len(values) < 2 or width < 2:
        return [""] * rows

    def at(x: float) -> float:
        lo = int(x)
        return values[lo] + (values[min(lo + 1, len(values) - 1)] - values[lo]) * (x - lo)

    if not keys.tty.braille():
        out = []
        for row in range(rows):
            cells = ""
            for x in range(width):
                level = at(x / (width - 1) * (len(values) - 1)) / most * rows - (rows - 1 - row)
                cells += "█" if level >= 1 else " ▁▂▃▄▅▆▇"[int(level * 8)] if level > 0 else " "
            out.append(cells)
        return out
    cells_, last = [[0] * width for _ in range(rows)], None
    for x in range(width * 2):
        # within the graph whatever the values: a sum that fell (a counts file dropped) draws at the floor
        y = round(min(max(at(x / (width * 2 - 1) * (len(values) - 1)) / most, 0), 1) * (rows * 4 - 1))
        for yy in range(min(y, y if last is None else last), max(y, y if last is None else last) + 1):
            row = rows * 4 - 1 - yy
            cells_[row // 4][x // 2] |= DOTS[row % 4][x % 2]
        last = y
    return ["".join(chr(0x2800 + c) for c in r) for r in cells_]


def _graph(title: str, points: Sequence[tuple[float, float]], width: int, colour: terminal.Colour, top: str,
           since: float, now: float, low: str = "0", head: int = 1) -> list[str]:
    """A titled line graph of (time, value) points from `since` to `now`: the scale's ends at its left (`low`: the
    line starts from its first value, a sum that only grows), clock times under it. Too few points yet, or nothing
    but zeros: one grey line saying so. The title wraps, over `head` lines at least (the graph beside it)."""
    titles = terminal.wrap(title, width)
    titles += [""] * (head - len(titles))
    gutter = max(terminal._width(top), terminal._width(low), 6) + 2  # the scale's column (a Chinese unit is wide)
    room = width - gutter
    if len(points) < 3 or room < 12 or now - since < 120 or top == low or not any(v for _, v in points):
        return [*titles, "", terminal.paint(t("screen.graph.soon"), "grey")]
    n = min(room * 2, 240)
    values, i = [], 0
    for k in range(n):  # the points' value at each of `n` even times, the last known held
        at = since + (now - since) * k / (n - 1)
        while i + 1 < len(points) and points[i + 1][0] <= at:
            i += 1
        values.append(points[i][1])  # before the first point: its value, never a drop to the floor
    if low != "0":
        values = [v - points[0][1] for v in values]
    out = [*titles, ""]
    for k, row in enumerate(_line(values, room, GRAPH)):
        label = top if k == 0 else low if k == GRAPH - 1 else ""
        out.append(" " * (gutter - 2 - terminal._width(label)) + terminal.paint(label, "grey") + "  "
                   + terminal.paint(row, colour))
    axis: list[str] = [" "] * room
    ticks = [*(_clock(since + (now - since) * k / 4) for k in range(4)), t("screen.age.now")]
    for k in (0, 4, 2, 1, 3):  # the ends first: a narrow graph leaves out the times that would touch another
        text = ticks[k]
        wide = terminal._width(text)  # a Chinese "now" takes two columns a character
        start = round(k / 4 * (room - 1)) - (wide if k == 4 else wide // 2 if k else 0)
        start = max(0, min(start, room - wide))
        if all(c == " " for c in axis[max(start - 2, 0):start + wide + 2]):
            axis[start:start + wide] = [text, *([""] * (wide - 1))]
    return [*out, " " * gutter + terminal.paint("".join(axis).rstrip(), "grey")]


def _beside(left: list[str], right: list[str], width: int, gap: int = 6) -> list[str]:
    """Two blocks side by side, each half of `width`; one under the other when a half would be too narrow."""
    half = (width - gap) // 2
    if half < 36:
        return [*left, "", *right]
    rows = max(len(left), len(right))
    left, right = left + [""] * (rows - len(left)), right + [""] * (rows - len(right))
    return [terminal.pad(terminal._cut(a, half), half + gap) + terminal._cut(b, half) for a, b in zip(left, right)]


def _half(width: int, gap: int = 6) -> int:
    half = (width - gap) // 2
    return half if half >= 36 else width


def _numbers(items: Sequence[tuple[str, str, str, terminal.Colour]], width: int) -> list[str]:
    """A row of numbers: each a coloured mark and its name, then the number bold with its share grey."""
    each = max(width // len(items), 12)
    if each * len(items) > width and len(items) > 1:  # a narrow window: two rows of them
        half = len(items) // 2
        return [*_numbers(items[:half], width), *_numbers(items[half:], width)]
    names = "".join(terminal.pad(terminal.paint("■", c) + " " + terminal.paint(name, "grey"), each)
                    for name, _, _, c in items)
    values = "".join(terminal.pad("  " + terminal.paint(value, "bold") + "  " + terminal.paint(share, "grey"), each)
                     for _, value, share, _ in items)
    return [names, values]


def _rounds(state: State) -> list[tuple[int, float, float | None]]:
    """Each round with times: (n, start, end; None while it runs), from the records, newest first."""
    done, started = {}, {}
    for r in records.with_unended(state.m, state.records()):  # one harmonify was closed during: to its stream's end
        if not isinstance(r.get("n"), int):
            continue
        if r.get("type") == "round":
            done[r["n"]] = (records.seconds(r.get("start")), records.seconds(r.get("end")), r.get("unended") is True)
        elif r.get("type") == "session-start" and r.get("kind") == "round":
            started[r["n"]] = records.seconds(r.get("t"))
    out: list[tuple[int, float, float | None]] = []
    for n, (a, b, unended) in done.items():
        # (the records' times are whole seconds)
        if unended and a >= int(state.opened_wall) and state.steps["migrating"].status == "now" and n == max(started):
            out.append((n, a, None))  # no end yet because it runs: this run's newest
        elif a > -math.inf and b > -math.inf:
            out.append((n, a, b))
    return sorted(out, reverse=True)


def _at(row: dict) -> float | None:
    """When the row got its newest result (State.recount read it once: the screen asks for it twice a second)."""
    return row.get("at")


def _checked(state: State) -> list[float]:
    """When each row that counts as checked got its result, oldest first."""
    return sorted(at for r in state.rows if _state(r) in features.COUNTED and (at := _at(r)))


def _chips(state: State, width: int) -> list[str]:
    """The top line: harmonify, then the three pages (the app, the time, the tokens), the one that shows filled."""
    def chip(page: str, text: str, colour: terminal.Colour | None = "grey") -> str:
        text = f" {text} "
        return _reverse(text, terminal._width(text)) if state.page == page else \
            terminal.paint(text, colour) if colour else text

    took = t("screen.so_far", time=migrations.duration(time.monotonic() - state.opened))
    left = "" if state.pause or not state.estimated or state.steps["migrating"].status != "now" else \
        migrations.left_text(state.left)
    app = terminal.paint("harmonify", "bold") + " " + chip("run", _safe(t("screen.app", app=state.app)), None)
    tokens = ""
    if state.usage:
        i, o, r, w = (sum(getattr(s, k) for s in state.usage) for k, _ in KINDS)
        share = round(r / (i + r + w) * 100) if i + r + w else 0
        tokens = t("screen.tokens.chip", input=_amount(i), output=_amount(o), share=share)
    clock = " · ".join(x for x in (took, left) if x)
    if terminal._width(app) + terminal._width(clock) + terminal._width(tokens) + 6 <= width:
        return [_lr(app, chip("time", clock) + (chip("tokens", tokens) if tokens else ""), width)]
    if terminal._width(app) + terminal._width(clock) + 3 <= width:  # narrower: the tokens on a line of their own
        return [_lr(app, chip("time", clock), width), *([_lr("", chip("tokens", tokens), width)] if tokens else [])]
    # narrower still: the time, the time left and the tokens each whole on a line of their own
    own = [("time", took), ("time", left), ("tokens", tokens)] if terminal._width(clock) + 2 > width else \
        [("time", clock), ("tokens", tokens)]
    return [terminal._cut(app, width), *(_lr("", chip(page, text), width) for page, text in own if text)]


def _steps(state: State, width: int) -> str:
    """The steps on one line: done ones grey with ✓, the one that runs bold (a round's number after Migrating) and
    in its long words while the line holds them. A narrow window drops the done steps first."""
    ios, source = state.platform == "ios", state.source
    labels = {"checked": "screen.short.checked", "copied": "screen.short.copied",
              "android_build": "screen.short.ios_build" if ios else "screen.short.android_build",
              "original": "screen.short.original" if source else "screen.short.source_only",
              "migrating": "screen.step.migrating", "final": "screen.short.final", "report": "screen.step.report"}
    wda = state.activity.now == "ios_wda"
    running = {"original": t("screen.step.source_only") if not source else
               t("screen.step.ios_ready" if wda else "screen.step.ios_simulator") if source == "simulator" else
               t("screen.step.iphone_ready" if wda else "screen.step.iphone_start") if source == "iphone" else
               t("screen.step.original_emulator") if source == "emulator" else
               t("screen.step.original_phone", serial=source),
               "android_build": t(f"screen.step.{state.platform}_build")}

    def parts(long: bool) -> list[str]:
        out = []
        for key, step in state.steps.items():
            label = _safe(running[key] if long and step.status == "now" and key in running else t(labels[key]))
            if step.status == "done":
                note = " " + t("screen.step.android_built_note", variant=state.built) \
                    if long and key == "android_build" and state.built else ""
                out.append(terminal.paint("✓", "green") + " " + terminal.paint(label + _safe(note), "grey"))
            elif step.status != "now":
                out.append(terminal.paint(f"○ {label}", "grey"))
            elif state.pause is not None:
                wait = migrations.duration(max(time.time() - state.pause.since, 0))
                out.append(terminal.paint("‖", "yellow") + " " + terminal.paint(
                    t("screen.step.paused", step=label, time=wait), "bold"))
            else:
                more = t("screen.round", n=state.round) if key == "migrating" and state.round else \
                    t("screen.build_fix_ios" if ios else "screen.build_fix", n=state.fixing) \
                    if key == "android_build" and state.fixing else ""
                out.append(terminal.paint("●", "cyan") + " " + terminal.paint(label, "bold") + (f" {more}" if more else ""))
        return out

    shown = parts(long=True)
    if terminal._width("   ".join(shown)) > width:
        shown = parts(long=False)  # the short words before any step is dropped
    now = next((i for i, s in enumerate(state.steps.values()) if s.status == "now"), 0)
    while now > 0 and terminal._width("   ".join(shown)) > width:
        shown, now = shown[1:], now - 1  # narrower still: the step that runs outlasts the done ones before it
    return terminal._cut("   ".join(shown), width)


def _bar(state: State, width: int) -> str:
    """One line to the window's edge, filled by the counts: works, differs because of HarmonyOS, blocked, being
    fixed, and the rest still to do."""
    counts = state.so_far()
    if counts is None or not sum(counts):
        return terminal.paint("█" * width, "grey")
    working, platform, progress, _, blocked = counts
    out, used = "", 0
    for n, colour in ((working, "green"), (platform, "blue"), (blocked, "red"), (progress, "yellow")):
        cells = min(max(round(n / sum(counts) * width), 1 if n else 0), width - used)
        out, used = out + terminal.paint("█" * cells, colour), used + cells  # type: ignore[arg-type]
    return out + terminal.paint("█" * (width - used), "grey")


def _head(state: State, width: int, tight: bool) -> list[str]:
    counts = state.so_far()
    line = blocks.counts_line(counts, final=False, width=width, lead="") if counts is not None else ""
    lines = [*_chips(state, width), "", _steps(state, width), "", _bar(state, width), *line.split("\n"), ""]
    return [x for x in lines if x] if tight else lines


def _keys(state: State, width: int, asking: bool = False) -> list[str]:
    """The key line: what the arrows do here, how to stop, and the command to continue (on its own line when the
    window is narrow). `asking`: under a question, whose own keys the arrows are: only how to stop."""
    def key(name: str, what: str) -> str:
        return terminal.paint(name, "bold") + " " + terminal.paint(what, "grey")

    run = state.page == "run"
    parts = [key("←→", t("screen.key.pages")), key("↑↓", t("screen.key.features" if run else "screen.key.scroll"))]
    if not run or state.cursor is not None:
        parts.append(key("Esc", t("screen.key.back")))
    if run and not state.telling and (log := state.ai) is not None and log.healed and log.status().kind != "done":
        parts.append(key("?", t("screen.key.details")))
    if run and state.box_shown and not state.telling:  # the last to go before the stop key: nothing else says it
        parts.append(key("S", t("screen.key.say")))
    if run and state.box_shown and state.telling:  # the line typed on: its own keys
        parts = [key("Esc", t("screen.key.clear" if state.box.strip() else "screen.key.close")),  # the first to go
                 key("Enter", t("screen.key.tell")), key("Tab", t("screen.key.tell_later"))]
    parts = [] if asking else parts
    parts.append(key(t("screen.key.ctrl_c"), t("screen.key.stop")))
    while len(parts) > 1 and terminal._width("    ".join(parts)) > width:
        parts.pop(0)  # a narrow window: the stop key outlasts the others
    left = "    ".join(parts)
    command = terminal.paint(migrations.continue_command(state.m.folder), "grey")
    if terminal._width(left) + terminal._width(command) + 2 <= width:
        return [_lr(left, command, width)]
    return [terminal._cut(left, width), terminal._cut(command, width)]


def _footer(state: State, width: int, asking: bool = False) -> list[tuple[int, list[str]]]:
    """The screen's last lines with each one's priority (a short window drops the lowest first): API-key billing and
    the cost estimate, keep the window and the phones, no Studio, Windows Update, and the key line."""
    command = migrations.continue_command(state.m.folder)
    one = state.source in ("", "emulator", "simulator")  # only the HarmonyOS phone (or the Mac's own Simulator)
    lines = [(95, [t("screen.billing", provider=state.billing)] if state.billing else []),
             (39, [t("screen.cost", cost=f"{state.cost:,.2f}", tool=state.tool)] if state.cost is not None else []),
             (28, [t("screen.emulator_note")] if state.source == "emulator" else []),
             (30, [t("screen.windows_update")] if sys.platform == "win32" else []),
             (32, [t(f"screen.footer.keep{'_awake' if state.awake else ''}{'_one' if one else ''}")]),
             (30, [t("screen.footer.studio_ios" if state.platform == "ios" else  # no Android Studio
                     "screen.footer.studio_one" if one else "screen.footer.studio")])]
    out = [(priority, [terminal.paint(row, "grey") for text in texts
                       for row in terminal.wrap(_safe(text), width, "", keep=command)])
           for priority, texts in lines if texts]
    return [*out, (100, _keys(state, width, asking))]


def _status(state: State, width: int) -> list[str]:
    """Under the page: what the AI session that runs does, in any step, behind the working mark (a frame a screen
    tick), and after `?` the error its AI tool last retried under it, wrapped. Nothing during a pause: its card
    says why."""
    if state.pause is not None or (log := state.ai) is None or (doing := log.status()).kind == "done":
        state.shown.clear()
        return []
    if (shown := state.shown.show(doing, state.activity.word())) is None:
        return []
    s, word = shown
    head, *details = map(_safe, migrations.ai_now(s, word))
    mark = terminal.turning(int(time.monotonic() / screen.frame_time()))  # a frame each frame its screen draws
    line = terminal.paint(f"{mark} {head}", AI_COLOURS[s.kind]) + "".join(terminal.paint(" · " + d, "grey")
                                                                           for d in details)
    if not (state.detail and (healed := log.healed)):
        return [line]
    error = f"{_safe(healed[0])} · {migrations.took(log.clock() - healed[1])}"
    return [line, *(terminal.paint(x, "grey") for x in terminal.wrap(error, width, " " * (terminal._width(mark) + 1)))]


def turns(state: State) -> bool:
    """The live screen draws ten times a second for the AI line's working mark: not on the classic Windows console,
    which draws a frame slowly (the same test as its plain mark)."""
    return state.ai is not None and state.pause is None and keys.tty.braille()


def _tell(state: State, width: int) -> list[str]:
    """The last things the customer said to the AI, each with whether the AI got it, which is its AI tool's
    own word, never the AI's; under them the line they type on, while it is open (S). Nothing: no line."""
    P = terminal.paint
    out = []
    said = talk.messages(state.m)
    # one from an earlier run that waited on this screen keeps its line when the AI gets it, and says so
    state.waited |= {x.key for x in said if x.read is None}
    said = [x for x in said if x.key in state.waited or x.at >= int(state.opened_wall)]  # a record's time: whole seconds
    keep = [*said[-2:], *[x for x in said if x.read is None][-3:]]  # what still waits stays in sight
    for x in [x for x in said if x in keep]:
        mark, word = (P("✓", "green"), t("screen.tell.given" if x.given else "screen.tell.read",
                                           time=_clock(x.read))) if x.read is not None else \
            (P("○", "yellow"), t("screen.tell.later" if x.later else "screen.tell.waiting"))
        left = f"{mark} " + _safe(" ".join(x.text.split()))
        room = width - terminal._width(word) - 2
        out.append(_lr(left if terminal._width(left) <= room else terminal._cut(left, room - 1) + "…", P(word, "grey"),
                       width))
    if not state.telling:
        return [P("─" * width, "grey"), *out] if out else []
    hint = t("screen.tell.hint" if state.talks or state.steps["migrating"].status != "now" else "screen.tell.hint_next")
    cursor = "\x1b[7m \x1b[0m" if terminal._coloured() and int(time.time() * 2) % 2 == 0 else " "
    typed = terminal.wrap(_safe(state.box), width - 3)[-3:] if state.box else []
    body = [(P("› ", "cyan") if k == 0 else "  ") + row + (cursor if k == len(typed) - 1 else "")
            for k, row in enumerate(typed)] or [P("› ", "cyan") + cursor + " " + P(terminal._cut(hint, width - 5), "grey")]
    # a secret harmonify knows is in the line: Enter won't take it (State._type), and this says why
    refused = [P(row, "grey") for row in terminal.wrap(t("screen.tell.secret"), width - 2)] \
        if state.box and masking.active().text(state.box) != state.box else []
    return [P("─" * width, "grey"), *out, *body, *refused]


def _feature_rows(state: State, width: int, rows: int) -> list[str]:
    """The feature list in its own order: mark, id, name, and the time of its result; the chosen row filled, what
    its result says in a few lines at the list's foot. It stands at the newest result while none is chosen."""
    head = [terminal.paint(t("screen.features"), "bold") + "  " + terminal.paint(str(len(state.rows)), "grey"), ""]
    if not state.rows:
        return [*head, terminal.paint(t("screen.features.none"), "grey")]
    peek: list[str] = []
    zh = translation.shown(state.m)  # the AI's words in Chinese when a finished run translated them
    if state.cursor is not None:
        row = state.rows[state.cursor]
        mark, colour = MARKS[_state(row)]
        at = _at(row)
        why = str(row.get("reason") or "")
        if row.get("state") == "blocked" and why.startswith(features.EXISTING + ":"):  # harmonify's own words
            why = t("screen.existing")
        else:
            why = translation.reason(zh, row)
        said = [terminal.paint(x, "grey") for x in terminal.wrap(_safe(why), width)[:4]
                if x.strip()]
        peek = [terminal.paint("─" * width, "grey"), "",
                *[terminal.paint(x, "bold") for x in terminal.wrap(_safe(f"{row.get('id')}  {zh(str(row.get('name')))}"), width)[:2]],
                _lr(terminal.paint(f"{mark} " + t(f"screen.state.{_state(row)}"), colour),
                    terminal.paint(f"{_clock(at)}, {_age(time.time() - at)}" if at else "", "grey"), width), *said]
    room = max(rows - len(head) - len(peek), 1)
    at_row = state.cursor if state.cursor is not None else state.newest()
    start = max(0, min(at_row - room // 2, len(state.rows) - room))
    out = []
    for i, row in enumerate(state.rows[start:start + room], start):
        mark, colour = MARKS[_state(row)]
        when = _at(row) if _state(row) != "open" else None
        name = _safe(zh(str(row.get("name"))))
        left = terminal.paint(mark, colour) + " " + terminal.paint(str(row.get("id")), "grey") + "  " \
            + (terminal.paint(name, "grey") if _state(row) == "open" else name)
        line = _lr(terminal._cut(left, width - 7), terminal.paint(_clock(when), "grey") if when else "", width)
        out.append(_reverse(line, width) if i == state.cursor else line)
    return [*head, *out, *([""] * (room - len(out))), *peek][:rows]


def _place(entry: Entry) -> str:
    """An action's place in words: a device as it was when the action happened."""
    kind, _, device = entry.place.partition(":")
    if kind == PHONE:
        return t("screen.place.phone", serial=device) if device else t("screen.place.phone_one")
    if kind == ORIGINAL:
        return t("screen.place.simulator") if device == "simulator" else \
            t("screen.place.iphone") if device == "iphone" else \
            t("screen.place.emulator") if device == "emulator" else \
            t("screen.place.android", serial=device) if device else ""
    return entry.place


def _activity(state: State, width: int, rows: int) -> list[str]:
    """What was done, the newest at the foot: each action with its place under it and its age at the end, a
    repeated one counted on one line, and each feature's result where it came. The action in progress is the last
    line, marked while it runs."""
    live = state.pause is None and any(s.status == "now" for s in state.steps.values()) and state.activity.busy()
    title = terminal.paint(t("screen.activity"), "bold") + ("  " + terminal.paint("●", "cyan") if live else "")
    now, ios = time.time(), state.platform == "ios"
    zh = translation.shown(state.m)
    items: list[tuple[float, list[str]]] = []
    history = list(state.activity.history)
    for k, e in enumerate(history):
        if not e.key:
            continue
        current = live and k == len(history) - 1
        key = e.key + ("_ios" if ios and e.key in ("build_fix_build", "reading") else "")
        text = _safe(t(f"now.{key}", device=state.simulator, xcode=state.xcode))
        times = "  " + terminal.paint(t("screen.times", n=e.times), "grey") if e.times > 1 else ""
        mark = terminal.paint("●", "cyan") if current else terminal.paint("·", "grey")
        when = t("screen.age.now") if current else _age(now - e.at)
        place = _safe(_place(e))
        # the count and the age always show: a long action is cut for them
        room = width - terminal._width(when) - terminal._width(times) - 2
        left = f"{mark} " + (text if terminal._width(text) + 2 <= room else terminal._cut(text, room - 3) + "…") + times
        items.append((e.at, [_lr(left, terminal.paint(when, "grey"), width),
                             *([terminal.paint("  " + terminal._cut(place, width - 2), "grey")] if place else [])]))
    for row in state.rows:
        if _state(row) != "open" and (at := _at(row)) and at >= state.opened_wall:
            mark, colour = MARKS[_state(row)]
            left = terminal.paint(mark, colour) + " " + terminal.paint(
                _safe(f"{row.get('id')} {zh(str(row.get('name')))}"), "bold") + "  " \
                + terminal.paint(t(f"screen.state.{_state(row)}"), colour)
            items.append((at, [_lr(terminal._cut(left, width - 12), terminal.paint(_age(now - at), "grey"), width)]))
    items.sort(key=lambda item: item[0])
    shown: list[list[str]] = []
    used, room = 0, rows - 2
    for _, group in reversed(items):  # a blank line between two: room to read
        if used + len(group) + 1 > room + 1:
            break
        shown.append(group)
        used += len(group) + 1
    lines = [line for group in reversed(shown) for line in [*group, ""]][:-1] if shown else \
        [terminal.paint(t("screen.activity.none"), "grey")]
    return [title, "", *([""] * max(room - len(lines), 0)), *lines][:rows]


def _run_page(state: State, width: int, rows: int) -> list[str]:
    if width >= WIDE:
        left = _feature_rows(state, LIST, rows)
        right = _activity(state, width - LIST - 4, rows)
        left, right = left + [""] * (rows - len(left)), right + [""] * (rows - len(right))
        return [terminal.pad(a, LIST + 4) + b for a, b in zip(left, right)]
    # a narrow window: the Activity list, and the feature list while a feature is chosen
    return _feature_rows(state, width, rows) if state.cursor is not None else _activity(state, width, rows)


def _round_list(state: State, width: int, tokens: bool) -> list[str]:
    """The rounds as the Activity list writes things: a mark and its name, from when to when at the end, and one
    grey line under it."""
    rounds, now = _rounds(state), time.time()
    out = [terminal.paint(t("screen.rounds"), "bold") + "  " + terminal.paint(str(len(rounds)), "grey"), ""]
    if not rounds:
        return [*out, terminal.paint(t("screen.rounds.none"), "grey")]
    for n, start, end in rounds:
        mark = terminal.paint("✓", "green") if end is not None else terminal.paint("●", "cyan")
        name = terminal.paint(_round_name(state, n), "bold") + ("" if end is not None else "  " + terminal.paint(
            t("screen.running"), "cyan"))
        span = t("screen.from_to", start=_when(start), end=_clock(end) if end is not None else t("screen.age.now"))
        took = migrations.duration((end if end is not None else now) - start)
        done = sum(1 for r in state.rows if _state(r) in features.COUNTED and r.get("verdicts")
                   and r["verdicts"][-1].get("round") == n)
        used = next((_amount(s.total) for s in state.usage if s.kind == "round" and s.n == n), "")
        under = " · ".join(x for x in ((t("screen.tokens.n", n=used) if tokens and used else ""), took,
                                       ("" if tokens else t("screen.checked.n", n=done))) if x)
        out += [_lr(f"{mark} {name}", terminal.paint(span, "grey"), width), terminal.paint("  " + under, "grey"), ""]
    return out[:-1]


def _time_page(state: State, width: int) -> list[str]:
    now, half = time.time(), _half(width)
    recs = state.records()
    step = state.steps["migrating"]
    # a finished step keeps its time; the pauses since this run opened, also one before its first round
    # (a run that only finishes never began it: the earlier runs' rounds)
    spent = step.took if step.status == "done" and step.took is not None else state.migrating()
    rounds = max(spent - state.waiting(), 0)
    paused = records.waiting_seconds(recs, since=state.opened_wall, now=now)
    # harmonify's own steps: what is left of this run's time without its rounds and without the pauses outside them
    # (a pause during the final install is paused time, never both)
    span = spent - state.before if step.began else 0
    own = max(now - state.opened_wall - span - (paused - state.waiting()), 0)
    total = rounds + own + paused or 1
    numbers = _numbers([(t("screen.time.rounds"), migrations.duration(rounds), f"{round(rounds / total * 100)}%", "green"),
                        (t("screen.time.own"), migrations.duration(own), f"{round(own / total * 100)}%", "blue"),
                        (t("screen.time.paused"), migrations.duration(paused), f"{round(paused / total * 100)}%", "red")],
                       width)
    checked = _checked(state)
    since = state.opened_wall
    before = sum(1 for at in checked if at < since)
    grown = [(since, float(before)), *((at, float(before + k + 1)) for k, at in enumerate(c for c in checked if c >= since)),
             (now, float(len(checked)))]
    window = max((now - since) / 4, 900)  # the results in the time before each point: never a pace before a result
    pace = [(at, sum(1 for c in checked if at - window < c <= at) / window * 3600)
            for at in (since + (now - since) * k / 48 for k in range(49))]
    hours = rounds / 3600
    an_hour = t("screen.pace", n=f"{len(checked) / hours:.0f}") if hours >= 0.25 and len(checked) >= 3 else \
        t("screen.pace.soon")
    lead = t("screen.checked.lead", n=len(checked), total=len(state.rows))
    head = max(len(terminal.wrap(x, half)) for x in (lead, an_hour))
    held = [terminal.paint(t("screen.held"), "bold") + "  " + terminal.paint(migrations.duration(paused), "grey"), ""]
    spans = sorted((s for s in records.pause_spans(recs, now) if s[2] > state.opened_wall), key=lambda s: -s[1])
    for r, a, b in spans[:6]:
        cause = pause.cause_text(str(r.get("cause")), r.get("params"))
        held += [_lr(terminal.paint("‖", "yellow") + " " + terminal._cut(_safe(cause[:1].upper() + cause[1:]), half - 12),
                     terminal.paint(migrations.duration(b - a), "grey"), half),
                 terminal.paint("  " + t("screen.at", time=_clock(a)), "grey"), ""]
    if not spans:
        held.append(terminal.paint(t("screen.held.none"), "grey"))
    return [terminal.paint(t("screen.page.time"), "bold"), "",
            *terminal.wrap(t("screen.time.lead", rounds=migrations.duration(rounds)), width), "",
            *numbers, "", "",
            *_beside(_graph(lead, grown, half, "green", str(len(checked)), since, now, str(before), head),
                     _graph(an_hour, pace, half, "cyan", t("screen.pace.top", n=f"{max(v for _, v in pace):.0f}"),
                            since, now, head=head), width), "", "",
            *_beside(_round_list(state, half, tokens=False), held, width)]


def _tokens_page(state: State, width: int) -> list[str]:
    now, half = time.time(), _half(width)
    title = terminal.paint(t("screen.page.tokens"), "bold")
    if not state.usage:
        return [title, "", terminal.paint(t("screen.tokens.none"), "grey")]
    sums = [sum(getattr(s, k) for s in state.usage) for k, _ in KINDS]
    total = sum(sums) or 1
    numbers = _numbers([(t(f"screen.tokens.{k}"), _amount(v), f"{round(v / total * 100)}%", c)
                        for (k, c), v in zip(KINDS, sums)], width)  # type: ignore[misc]
    samples = [s for s in state.samples if s[0] >= now - SPAN]
    rate = [(b[0], max(b[1] - a[1], 0) / max(b[0] - a[0], 1) * 60) for a, b in zip(samples, samples[1:])]
    recent = [s for s in samples if s[0] >= now - 90]  # the last minute and a half: one reading says little
    last = max(recent[-1][1] - recent[0][1], 0) / max(recent[-1][0] - recent[0][0], 1) * 60 if len(recent) > 1 else 0
    grown = [(at, float(n)) for at, n in [*state.grown, *list(state.samples)[-1:]]]  # up to the newest reading
    since = state.opened_wall
    titles = (t("screen.tokens.rate", n=_amount(last)) if len(rate) > 2 else t("screen.tokens.rate.soon"),
              t("screen.tokens.grown", n=_amount(total)))
    head = max(len(terminal.wrap(x, half)) for x in titles)
    lead = terminal.wrap(t("screen.tokens.lead", n=_amount(total)), width)
    # the table: a row for every session, the token columns under the marks of the numbers above
    cols = [t("screen.col.time"), t("screen.col.features"), *(t(f"screen.tokens.{k}") for k, _ in KINDS)]
    need = max(terminal._width(c) for c in cols) + 4  # a column holds its head with its mark and a gap
    name_w = max(width // 4, 22)
    each = (width - name_w) // len(cols)
    if each < need:  # a narrow window: the token columns only
        cols = cols[2:]
        name_w = max(min(24, width - need * len(cols)), 18)
        each = max((width - name_w) // len(cols), 8)
    lean = len(cols) == 4
    marked = each >= need  # narrower still: the heads without their marks

    def cells(values: Sequence[str], colour: terminal.Colour | None) -> str:
        return "".join(" " * max(each - terminal._width(v), 0) + (terminal.paint(v, colour) if colour else v)
                       for v in values)

    heads = "".join(" " * max(each - terminal._width(terminal._cut(name, each - 2)) - (2 if c and marked else 0), 0)
                    + (terminal.paint("■", c) + " " if c and marked else "") + terminal.paint(terminal._cut(name, each - 2), "grey")
                    for name, c in zip(cols, ([] if lean else [None, None]) + [c for _, c in KINDS]))
    table = [terminal.paint(t("screen.tokens.went"), "bold"), "", " " * name_w + heads, ""]
    times = {n: (a, b) for n, a, b in _rounds(state)}
    # a row for each round, the newest first, then one for each other kind of session
    groups: dict[tuple[str, int], list] = {}
    for s in state.usage:
        groups.setdefault((s.kind, s.n if s.kind == "round" else 0), []).append(s)
    for (kind, n), group in sorted(groups.items(), key=lambda g: (g[0][0] != "round", -g[0][1], token_counts.KINDS.index(g[0][0]))):
        name = _round_name(state, n) if kind == "round" else t(f"screen.session.{kind}")
        # a counts file left marked running (harmonify was killed) is no running round: the records say which is
        took, done, running = "·", "·", any(s.running for s in group) and (kind != "round" or times.get(n, (0, 0))[1] is None)
        if kind == "round" and n in times:
            a, b = times[n]
            took = migrations.duration((b if b is not None else now) - a)
            done = str(sum(1 for r in state.rows if _state(r) in features.COUNTED and r.get("verdicts")
                           and r["verdicts"][-1].get("round") == n))
        mark = terminal.paint("●", "cyan") if running else terminal.paint("✓", "green")
        lead_ = f"{mark} " + terminal.paint(name, "bold") + ("  " + terminal.paint(t("screen.running"), "cyan") if running else "")
        values = [*([] if lean else [took, done]), *(_amount(sum(getattr(s, k) for s in group)) for k, _ in KINDS)]
        table += [terminal.pad(terminal._cut(lead_, name_w - 1), name_w) + cells(values, "bold" if running else None), ""]
    table += [terminal.paint("─" * min(name_w + each * len(cols), width), "grey"), "",
              terminal.pad("  " + terminal.paint(t("screen.all"), "bold"), name_w)
              + cells([*([] if lean else ["", ""]), *(_amount(v) for v in sums)], "bold")]
    return [title, "", *lead, "", *numbers, "", "",
            # from its first reading: a computer that slept has none for that time
            *_beside(_graph(titles[0], rate, half, "cyan", _amount(max((v for _, v in rate), default=0)),
                            max(since, now - SPAN, rate[0][0] if rate else 0), now, head=head),
                     _graph(titles[1], grown, half, "blue", _amount(total),
                            max(since, grown[0][0]) if grown else since, now, _amount(grown[0][1]) if grown else "0",
                            head),
                     width), "", "", *table, "", terminal.paint(t("screen.tokens.plan"), "grey")]


def _scrolled(state: State, lines: list[str], rows: int) -> list[str]:
    """`lines` from the page's scroll position, with a grey line at an end that has more."""
    state.scroll = max(0, min(state.scroll, len(lines) - rows))  # the keys can't know the page's length
    shown = lines[state.scroll:state.scroll + rows]
    if state.scroll and shown:
        shown[0] = terminal.paint("↑ " + t("screen.more", n=state.scroll), "grey")
    if state.scroll + rows < len(lines) and shown:
        shown[-1] = terminal.paint("↓ " + t("screen.more", n=len(lines) - state.scroll - rows) + "  ·  "
                                   + t("screen.more.keys"), "grey")
    return shown


def _pause_lines(state: State, p: Paused, inner: int, offers: bool, tight: bool = False,
                 least: bool = False) -> list[str]:
    """A wait's words: what happened (bold), its data-loss line (`·`), what to do, its offers as a menu picked with
    the arrows and Enter (or the number), and what ends it, grey."""
    command = migrations.continue_command(state.m.folder)

    def rows(text: str, colour: terminal.Colour | None = None, mark: str = "") -> list[str]:
        wrapped = terminal.wrap(_safe(text), inner, " " * len(mark), keep=command)
        wrapped[0] = mark + wrapped[0][len(mark):]
        return _paint_rows(wrapped, colour)

    now = time.time()  # the wall clock: a computer that slept shows the time that really passed
    then = t("time.min", n=max(1, math.ceil((p.next - now) / 60)))
    cause = pause.cause_text(p.cause, p.params)
    # `least`: a window too short for the rest: what happened, the data-loss line and the offers
    out = [*([] if least else [terminal.paint("‖ " + t("screen.paused", time=migrations.duration(
        max(now - p.since, 0))), "yellow"), ""]),
           *rows(cause if cause.startswith("harmonify") else cause[:1].upper() + cause[1:],
                 "yellow" if p.cause in SELF_FIXING else "bold")]
    ends = [t("pause.usage_limit.then")] if p.cause == "usage-limit" and "retry" not in p.params else \
        [t({"install_blocked": "pause.install_blocked.then", "storage": "pause.storage.then",
            "retry": "pause.retry.then"}.get(p.cause, "pause.network.then"), time=then)] \
        if p.cause in ("network", "ai-busy", "install_blocked", "storage", "retry") else []
    losses, continues = {t(k) for k in LOSSES}, {t(k) for k in CONTINUES}
    lines = pause.then_lines(p.cause, p.params)
    for line in lines:  # data loss first, then what to do
        if line in losses:
            out += rows(line, mark="· ")
    said = [] if least else [line for line in lines if line not in losses and line not in continues]
    if said:
        out.append("")
    for line in said:
        out += rows(line, "grey" if p.offers else None)
    ends += [line for line in lines if line in continues]
    if p.offers and offers:
        sel = state.selected
        out.append("")
        for i, key in enumerate(p.offers):  # a long offer goes on under its text
            first, *more = terminal.wrap(_safe(t(key, app=str(p.params.get("app", "?")))), inner - 5)
            out += [terminal.option(i, first, i == sel, inner + 2)[2:], *(" " * 5 + row for row in more)]
        out.append("")
        out += rows(t("term.keys.menu") if least else "  ·  ".join(
            [t("term.keys.menu"), *(end.rstrip(".。") for end in ends)]), "grey")
    elif ends:
        out.append("")
        for end in ends:
            out += rows(end, "grey")
    return [row for row in out if row.strip()] if tight else out


def _cells(text: str, start: int, end: int) -> str:
    """The columns `start` to `end` of a plain `text`, padded to that width (a wide character cut in half: a space)."""
    out, at = "", 0
    for ch in text:
        w = terminal._cols(ch)
        if at >= start and at + w <= end:
            out += ch
        elif at < end and at + w > start:
            out += " " * (min(at + w, end) - max(at, start))
        at += w
    return terminal.pad(out, end - start)


def _carded(state: State, p: Paused, page: list[str], width: int, keep: int) -> list[str]:
    """`page` greyed, with the wait's card over its middle, never over its last `keep` lines: only the question has
    colour."""
    state.offers_shown = (p.cause, p.since)  # a number picks one of this wait's choices only once they are drawn
    card_w = min(100, width - 2) if width >= 40 else width
    side = 3 if width >= 40 else 1  # a narrow window: the card takes all of it
    inner = max(card_w - 2 - 2 * side, 4)
    room = max(len(page) - keep, 1)  # the key line and the command to continue stay in view under it
    tight = len(_pause_lines(state, p, inner, offers=True)) + 4 > room  # a short window: no blank lines
    body = _pause_lines(state, p, inner, offers=True, tight=tight)
    if len(body) + 2 > room:  # shorter still: what happened, the data-loss line and the offers outlast the rest
        body = _pause_lines(state, p, inner, offers=True, tight=True, least=True)
    edge = terminal.paint("┃", "yellow")
    blank = [] if tight else [f"{edge}{' ' * (card_w - 2)}{edge}"]
    rows = [f"{edge}{' ' * side}{terminal.pad(terminal._cut(row, inner), inner)}{' ' * side}{edge}" for row in body]
    frame_ = len(rows) + 2 <= room  # no room for its frame: the edges alone
    card = [*([terminal.paint("┏" + "━" * (card_w - 2) + "┓", "yellow")] if frame_ else []), *blank, *rows, *blank,
            *([terminal.paint("┗" + "━" * (card_w - 2) + "┛", "yellow")] if frame_ else [])][:room]
    x, top = (width - card_w) // 2, max((room - len(card)) // 2, 0)
    out = []
    for i, line in enumerate(page):
        plain = terminal.SGR.sub("", line)
        if top <= i < top + len(card):
            out.append(terminal.paint(_cells(plain, 0, x), "grey") + card[i - top]
                       + terminal.paint(_cells(plain, x + card_w, width).rstrip(), "grey"))
        else:
            out.append(terminal.paint(plain, "grey") if plain.strip() else "")
    return out


def frame(state: State, width: int, height: int, notice: str | None, asking: bool = False) -> list[str]:
    """The live screen in `height` lines of at most `width` columns (CJK counts 2): the top (the pages, the steps,
    the bar and the counts), the page, then the `!` notices, what the AI waits for and the footer. A short window
    drops the notices first, then the footer's least needed lines, then the blank lines; the key line with the
    command to continue goes last. A wait shows as a card over the greyed page. `asking`: the screen over a question
    asked under it (terminal.Under): the top and the wait's words, without the footer and the wait's offers."""
    p = state.pause
    if asking:
        top = _head(state, width, tight=height < 14)
        block = [f" {terminal.paint('┃', 'yellow')} {row}" for row in _pause_lines(state, p, width - 3, offers=False)] \
            if p is not None else []
        return [terminal._cut(line, width) for line in [*top, *block]][:height]
    said: list[tuple[int, list[str]]] = []  # the `!` lines, each with its priority, as the footer's
    if state.on_battery():
        said.append((21, blocks.marked("!", t("screen.on_battery"), width)))
    said += [(20, blocks.marked("!", _safe(text), width)) for text in state.notices]
    # the Ctrl+C prompt, the Ctrl+Z hint, "Stopping…": what the user acts on now, never dropped
    urgent = blocks.marked("!", notice, width) if notice else []
    status = _status(state, width)
    tight = height < 28
    head = _head(state, width, tight)
    offered = bool(p and p.offers)  # the arrows pick an offer: the key line says only how to stop
    # the line to type on and its key: the run's page, while no wait's offers take the keys, in a window with room
    # for it (and while a round can still give the AI what is typed: none comes once the run's rounds are over)
    state.box_shown = state.page == "run" and state.typing and not offered and height >= 20 and not state.heard
    foot = _footer(state, width, offered)
    extra = [*said, *foot]  # in the order they show
    fixed = len(head) + len(urgent) + (len(status) + 1 if status else 0) + 1
    kept: list[int] = []
    for i in sorted(range(len(extra)), key=lambda i: -extra[i][0]):
        # the page keeps 12 lines before anything but the key line is added: the notices go first, then the footer's
        if extra[i][0] == 100 or height - fixed - sum(len(extra[k][1]) for k in kept) - len(extra[i][1]) >= 12:
            kept.append(i)
    marks = [row for i in sorted(kept) if i < len(said) for row in extra[i][1]]
    tell = _tell(state, width) if state.box_shown else []
    bottom = [*tell, *([""] if tell and not tight else []), *marks, *urgent, *([*status, ""] if status else []),
              *(row for i in sorted(kept) if i >= len(said) for row in extra[i][1])]
    rows = max(height - len(head) - len(bottom) - (0 if tight else 1), 1)
    page = _run_page(state, width, rows) if state.page == "run" else \
        _scrolled(state, _time_page(state, width) if state.page == "time" else _tokens_page(state, width), rows)
    page = [*page, *([""] * (rows - len(page)))]
    lines = [terminal._cut(line, width) for line in [*head, *page, *([] if tight else [""]), *bottom]]
    if p is not None:
        lines = [terminal._cut(line, width)
                 for line in _carded(state, p, lines, width, len(_keys(state, width, offered)))]
    if len(lines) <= height:
        return lines
    # the stop key first, then the command
    keys = [terminal._cut(line, width) for line in _keys(state, width, offered)][:height]
    if p is not None:
        keys = [terminal.paint(terminal.SGR.sub("", line), "grey") for line in keys]
    return [*lines[:height - len(keys)], *keys]
