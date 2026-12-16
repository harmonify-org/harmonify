"""harmonify setup: numbered steps walked in order, each answer saved at once, progress kept in config.json's `setup`
(step number -> time), so an interrupted setup continues at its first unfinished step. A step's marker is written
only after its own saves landed: a kill between them redoes the step, never skips it. `migrate` runs the required
steps it lacks first (gate)."""

from __future__ import annotations

import sys
from collections.abc import Callable, Collection
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Literal

from harmonify import config, messages, terminal
from harmonify.messages import t

Outcome = Literal["done", "skipped", "stop"]
KEY = "setup"  # in config.json, not a setting: `config` neither lists nor resets it
SKIPPED = "skipped"  # the marker of an optional step skipped with Esc (a done step's is its time)


@dataclass(frozen=True)
class Ctx:
    again: bool  # the step has a marker: show the current answers as defaults
    from_command: str | None  # the command setup was routed from (migrate), for the closing line


def _always() -> bool:
    return True


def _nothing() -> str:
    return ""


@dataclass(frozen=True)
class Step:
    n: int  # internal (markers, code); people see position()
    title: str  # message key
    run: Callable[[Ctx], Outcome]
    check: Callable[[], bool] = _always  # live evidence it still holds; cheap: no network, no servers
    required: bool = False
    windows_only: bool = False
    answer: Callable[[], str] = _nothing  # the summary's text for it, "" for none


STEPS: list[Step] = []  # filled by the step modules below; walked in ORDER


# the walk's order: a number is a saved marker (config.json's setup), so a new step takes a new number and its place
# here
ORDER = (1, 2, 15, 3, 4, 5, 6, 7, 8, 16, 9, 10, 11, 17, 12, 13, 14)


def _applies(n: int, apps: str) -> bool:
    """Your apps (15) on a Mac only; Xcode (16) and the Android device (9) for `apps`, the pick made there
    (config.source_apps: Android only elsewhere). Git (2) is Windows-only by its step's windows_only. Signing in
    DevEco Studio (17) where DevEco Studio runs: not on Linux."""
    return {15: sys.platform == "darwin", 16: apps != "android", 9: apps != "ios",
            17: sys.platform != "linux"}.get(n, True)


def _numbers() -> list[int]:
    """The step numbers that apply here, in walk order."""
    apps = config.source_apps()  # once: each read is config.json's
    return [n for n in ORDER if (n != 2 or sys.platform == "win32") and _applies(n, apps)]


def total() -> int:
    return len(_numbers())


def position(n: int) -> int:
    """Step `n`'s place among the steps that apply here ("13 of 13" for the summary on Linux): the number shown
    everywhere a step is named."""
    return sum(1 for m in _numbers() if ORDER.index(m) <= ORDER.index(n))


def _registered() -> list[Step]:
    """Every step for this OS in walk order, whatever the Your apps pick."""
    return sorted((s for s in STEPS if not s.windows_only or sys.platform == "win32"), key=lambda s: ORDER.index(s.n))


def steps() -> list[Step]:
    apps = config.source_apps()
    return [s for s in _registered() if _applies(s.n, apps)]


def markers() -> dict[str, object]:
    """The finished steps' markers; reading never creates the settings folder."""
    raw = config._load(config.config_file()).get(KEY)
    return raw if isinstance(raw, dict) else {}


def _holds(s: Step) -> bool:
    try:
        return s.check()
    except Exception:  # a check that can't tell (an unreadable setting) counts as failing: the step is asked again
        return False


def _done(s: Step, marks: dict[str, object], live: bool) -> bool:
    return marks.get(str(s.n)) not in (None, SKIPPED) and (not live or _holds(s))


def _passed(s: Step, marks: dict[str, object], live: bool) -> bool:
    """Done (and holding), or an optional step skipped: resume passes over it."""
    return _done(s, marks, live) or (marks.get(str(s.n)) == SKIPPED and not s.required)


def unfinished(live: bool, required: bool = False, only: Collection[int] | None = None) -> list[int]:
    """The applying steps to do, in order: without a marker, or done but (with `live`) its check fails. With
    `required`, the required steps not done (`only`: of these step numbers; no other step's check runs)."""
    marks = markers()
    if required:
        return [s.n for s in steps() if s.required and (only is None or s.n in only) and not _done(s, marks, live)]
    return [s.n for s in steps() if not _passed(s, marks, live)]


def first_unfinished(live: bool) -> int | None:
    """The first step to do. live=False reads markers only (instant: bare `harmonify`); setup, the gate and doctor
    use live=True."""
    return next(iter(unfinished(live)), None)


def complete(live: bool = True, only: Collection[int] | None = None) -> bool:
    """Every applying required step (`only`: of these step numbers) is marked and (with `live`) still holds."""
    return not unfinished(live, required=True, only=only)


def mark(n: int, skipped: bool = False) -> None:
    """Step `n` done now, or skipped (which replaces a done step's marker only when its check no longer holds: Xcode
    removed since, or every setup would stop at it again)."""
    when = SKIPPED if skipped else datetime.now(timezone.utc).isoformat(timespec="seconds")
    keep = skipped and all(_holds(s) for s in STEPS if s.n == n)  # a done marker that still holds

    def change(data: dict[str, object]) -> None:
        old = data.get(KEY)
        old = old if isinstance(old, dict) else {}
        if not (keep and old.get(str(n)) not in (None, SKIPPED)):
            data[KEY] = {**old, str(n): when}

    config.update(change)


def _refuse_if_running() -> None:
    """Setup refuses as a whole while a migration runs or waits: nearly every step changes what it uses."""
    if (holder := config.running_migration()) is None:
        return
    from harmonify.migration import index

    if (entry := index.running()) is None:
        raise config.ConfigError.keyed("lock.busy", holder=holder)
    other = "zh" if config.get("language")[0] == "en" else "en"
    raise config.ConfigError.keyed("setup.running", name=entry.name, other=other)


def _header(s: Step) -> str:
    return t("setup.header", n=position(s.n), total=total(), title=t(s.title))


def _esc(s: Step) -> str:
    return t("setup.esc.stop" if s.required else "setup.esc.skip")


# a done step's answer by its marker and the language: asked once (Java's is a program run)
_said: dict[tuple[int, object, str], str] = {}


def shown(now: Step | None, title: str = "", failing: Collection[int] = ()) -> terminal.Steps:
    """The steps as a setup screen shows them around step `now`'s questions: each done step with its answer. `now`
    None: the welcome, under `title`, before any step. `failing`: done steps whose check fails now (the summary's),
    shown as still to do."""
    marks = markers()

    def said(s: Step) -> str:
        key = (s.n, marks.get(str(s.n)), messages.language())
        if key not in _said:
            _said[key] = s.answer()
        return _said[key]

    def state(s: Step) -> Literal["done", "now", "todo", "skipped"]:
        if s is now:
            return "now"
        if s.n in failing:
            return "todo"
        return "done" if _done(s, marks, False) else "skipped" if _passed(s, marks, False) else "todo"

    rows = [(state(s), t(s.title), said(s) if state(s) == "done" else "") for s in steps()]
    done, left = (sum(row[0] in states for row in rows) for states in (("done",), ("now", "todo")))
    return terminal.Steps(
        page=t("setup.page"), place="" if now is None else t("setup.place", n=position(now.n), total=total()),
        title=t("setup.steps"), now=title or t(now.title), done=t("setup.steps.done", n=done),  # type: ignore[union-attr]
        left=t("setup.steps.left", n=left) if left else "", rows=rows)


def next_start() -> int:
    """The step a setup started now begins at, which every continue line names: the first unfinished step, or 1 when
    every step has a marker (a re-run)."""
    return first_unfinished(True) or 1


def run_setup(start: int | None = None, from_command: str | None = None, only: Collection[int] | None = None) -> int:
    """Walks the steps from `start` (default: next_start(); with every step marked a re-run shows every answer as the
    default and offers skipped steps again). Done and skipped steps are passed over unless it is a re-run. Exit code:
    0 when the walk ended, 1 when a step stopped it. Ctrl+C prints the continue line and goes on up (cli prints its
    stop line, exit 130). `only`: the step numbers walked (the gate's for a command using only those)."""
    _refuse_if_running()
    rerun = first_unfinished(True) is None
    try:
        with terminal.framed("", ""):  # the steps' frames nest in it: a note kept at a step's end isn't printed
            if start is None:          # when that step's frame closes but drawn on the next screen
                start = next_start()
                if not rerun and markers():
                    terminal.note(t("setup.continues", n=position(start)))
            return _walk(start, rerun, from_command, only)
    except KeyboardInterrupt:  # in a step
        print("\n" + t("setup.stopped", n=position(next_start())), file=sys.stderr, flush=True)
        raise


def _walk(start: int, rerun: bool, from_command: str | None, only: Collection[int] | None = None) -> int:
    try:
        for s in _registered():  # not steps(): Your apps picked in this walk can add the steps after it, not only drop
            marks = markers()
            apps = config.source_apps()  # read again each step: that pick decides the steps after it
            if ORDER.index(s.n) < ORDER.index(start) or (only is not None and s.n not in only) \
                    or not _applies(s.n, apps) or (not rerun and _passed(s, marks, True)):
                continue
            with terminal.framed(_header(s), _esc(s), steps=shown(s)):
                outcome = s.run(Ctx(again=_done(s, marks, False), from_command=from_command))
            if outcome == "done":
                mark(s.n)
            elif outcome == "skipped" and not s.required:
                mark(s.n, skipped=True)
                terminal.note(t("setup.skipped"))
            else:  # "stop", or Esc on a required step
                terminal.flush_notes()
                print(t("setup.stopped", n=position(s.n)), file=sys.stderr, flush=True)
                return 1
        return 0
    finally:
        terminal.flush_notes()  # the walk ended: what is still kept prints, before run_setup's Ctrl+C line


def gate(command: str, only: Collection[int] | None = None) -> bool:
    """Before a command runs: with a required step unfinished, setup runs from its first unfinished step; True when the
    command goes on (setup was complete, or is now). `only`: the step numbers the command uses (a continue with
    only its finish left): only those are required and walked."""
    if complete(only=only):
        return True
    n = next_start() if only is None else unfinished(True, required=True, only=only)[0]
    with terminal.framed("", ""):  # the routing line shows on the first step's screen
        terminal.note(t("setup.routing", n=position(n)))
        code = run_setup(start=n, from_command=command, only=only)
    if code == 0 and complete(only=only):
        print(t("setup.routing_done", command=command), flush=True)
        return True
    if code == 0:  # a step said done but its check still fails: never a silent exit 1
        left = first_unfinished(True) if only is None else unfinished(True, required=True, only=only)[0]
        print(t("setup.not_finished", n=position(left)), file=sys.stderr, flush=True)
    return False


from harmonify.setup import ai, basics, devices, network, signing_files, tools  # noqa: E402  (steps 1-14; need Step and Ctx above)

STEPS.extend([*basics.STEPS, *tools.STEPS, *network.STEPS, *ai.STEPS, *devices.STEPS, *signing_files.STEPS])
