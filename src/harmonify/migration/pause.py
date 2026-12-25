"""Waits inside a run: a `pause` record starts one and a `resume` record ends it, both fsynced and carrying the same
`id`. While the run lock is held and a pause has no resume, the migration is waiting; a stop during a wait leaves no
`resume`, and the lock, then free, makes it stopped."""

from __future__ import annotations

import contextlib
import functools
import os
import re
import secrets
import sys
import time
from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from http import HTTPStatus

from harmonify import messages, system
from harmonify.messages import Key, t
from harmonify.migration import attention, log, records
from harmonify.migration.activity import Paused, State
from harmonify.migration.layout import Migration

LOG = log.logger("loop")
STEP = 60  # seconds: the longest sleep before the wall clock is read again (a computer that slept skips ahead)
LABEL = re.compile(r"(?i)^(?:API )?Error:\s*")  # Claude Code's own "API Error:": the card says "Error:" once
# an HTTP status in the AI tool's error: Codex's "last status: 429", Claude Code's "API Error: Request rejected (429)"
HTTP = re.compile(r"(?:\bstatus:?\s*|\bHTTP\s*|API Error:\s*|Request rejected \()([1-5]\d\d)\b", re.I)


@dataclass(frozen=True)
class Offer:
    """A way out of a pause the user picks on the live screen. `act` runs before the resume; one returning False
    didn't happen (a "no" inside it), and the pause goes on with its menu."""
    label_key: str
    act: Callable[[], bool | None]


def wait(m: Migration, cause: str, params: dict, done: Callable[[], bool], gaps: Iterable[float],
         state: State | None = None, offers: Sequence[Offer] = (),
         resumed: Callable[[], dict] | None = None, event: str = "", answer: bool = False) -> None:
    """Waits `gaps` seconds one after another, asking `done()` after each but the last, until it says yes, an offer is
    picked or the last gap is over. Each gap ends at a wall-clock moment, so time the computer spent asleep counts (a
    usage limit's reset doesn't move). The user is rung once for `event`: back-to-back waits of one cause pass the
    first one's. `answer`: only an offer ends it."""
    pid = secrets.token_hex(4)
    records.append(m, "pause", sync=True, id=pid, cause=cause, params=params, **({"answer": True} if answer else {}))
    sized = isinstance(gaps, Sequence)
    LOG.info(f"paused ({cause}, {params}); checks after "
             + (", ".join(f"{g:.0f} s" for g in gaps) if sized else "every few seconds"))  # type: ignore[union-attr]
    last = len(gaps) - 1 if sized else -1  # type: ignore[arg-type]
    labels = tuple(o.label_key for o in offers)
    since = time.time()
    if state is not None:
        state.chosen, state.selected = None, None  # a key typed as an earlier wait ended picks nothing here
        state.stopped_in = None  # only this wait's stop counts
        attention.attention(state, event or f"pause:{pid}", "notify.paused", name=m.name,
                            cause=cause_text(cause, params))
    try:
        for i, gap in enumerate(gaps):
            deadline = time.time() + gap
            if state is not None:
                state.pause = Paused(cause, params, since, deadline, labels)
            while (left := deadline - time.time()) > 0 and _picked(state, offers) is None:
                _nap(min(left, 1 if offers else STEP))  # an offer is picked on the screen: taken within a second
            if (n := _picked(state, offers)) is not None:
                LOG.info(f"picked: {offers[n].label_key}")
                if offers[n].act() is not False:
                    break
                state.chosen = None  # type: ignore[union-attr]  # declined inside the offer: back to the menu
            if i == last or done():
                break
            LOG.info(f"still paused ({cause})")
    except BaseException as e:  # a stop (Ctrl+C) during the wait: still open, said on the end screen; not an error
        from harmonify.migration.agent_loop import Stopped  # not at import: the loop imports this module

        if state is not None and isinstance(e, (Stopped, KeyboardInterrupt)):
            state.stopped_in = state.pause
        raise
    finally:
        if state is not None:
            state.pause, state.chosen = None, None
    records.append(m, "resume", sync=True, id=pid, **(resumed() if resumed else {}))
    LOG.info(f"resumed after {(time.time() - since) / 60:.0f} min ({cause})")


def _picked(state: State | None, offers: Sequence[Offer]) -> int | None:
    n = state.chosen if state is not None else None
    return n if n is not None and 0 <= n < len(offers) else None


@contextlib.contextmanager
def answering(m: Migration, cause: str, params: dict) -> Iterator[None]:
    """A question that can't answer itself, asked while the run lock is held: `pause` with `answer: true` until it is
    answered, so status and list say "waiting for your answer". A stop during it leaves no resume (the lock decides)."""
    pid = secrets.token_hex(4)
    records.append(m, "pause", sync=True, id=pid, cause=cause, params=params, answer=True)
    LOG.info(f"asking ({cause}, {params})")
    yield
    records.append(m, "resume", sync=True, id=pid)
    LOG.info(f"answered ({cause})")


def _nap(seconds: float) -> None:
    """The one place a wait sleeps. A stop's signal ends it at once: its handler raises (on Windows only between
    slices)."""
    if os.name != "nt":
        return time.sleep(seconds)
    while seconds > 0:
        time.sleep(step := min(seconds, system.SLICE))
        seconds -= step


def opened(m: Migration, runs: list[dict]) -> dict | None:
    """The open pause of the last run that decides its state: one waiting for an answer, else the newest, written
    since the run lock's holder took it. Pauses nest: a question answered inside a device wait closes only its own.
    A run killed during a wait leaves its pause open: whoever holds the lock next isn't waiting on it."""
    starts = [i for i, r in enumerate(runs) if r.get("type") == "run-start"]
    last = runs[starts[-1]:] if starts else []
    if any(r.get("type") == "run-end" for r in last):
        return None
    try:
        taken = int(os.stat(m.run_lock).st_mtime)  # the holder wrote its line there when it took the lock
    except OSError:
        return None
    resumed = {r.get("id") for r in last if r.get("type") == "resume"}
    open_ = [r for r in reversed(last) if r.get("type") == "pause" and r.get("id") not in resumed
             and records.seconds(r.get("t")) >= taken]
    return next((r for r in open_ if r.get("answer") is True), open_[0] if open_ else None)


def clock(epoch: object, lang: str | None = None, today: date | None = None) -> str:
    """A moment as the user reads it: "14:05" today, "Oct 25 14:05" that year, else "2027-01-02 14:05"; "?" when it
    isn't a time."""
    try:
        d = datetime.fromtimestamp(float(epoch))  # type: ignore[arg-type]
    except (TypeError, ValueError, OverflowError, OSError):
        return "?"
    today = today or datetime.now().date()
    say = functools.partial(messages.render, lang or messages.language())
    if d.date() == today:
        return f"{d:%H:%M}"
    if d.year == today.year:
        return say("when.date", month=say(f"when.month.{d.month}"), day=d.day) + f" {d:%H:%M}"
    return f"{d:%Y-%m-%d %H:%M}"


def _retry_text(params: dict, t: Callable[..., str]) -> str:
    """Why the AI tool stopped: its own last words and the retries it ran out of; a pause an older harmonify saved has
    neither."""
    if "text" not in params:
        return t("pause.retry")
    text, n = messages.printable(LABEL.sub("", str(params["text"]), count=1)), params.get("attempts")
    said = [t("pause.retry_error", text=text)] if text else []
    if isinstance(n, int) and n > 0:
        said.append(t("pause.retry_attempts_one" if n == 1 else "pause.retry_attempts", n=n))
    return " · ".join(said) or t("pause.retry_silent")


def answered(said: str) -> str:
    """The HTTP status in what the AI tool said, by its code and name; "" without one (a plan's own limit: harmonify's
    sentence says it in the user's language). The whole message stays in the log."""
    if not (hit := HTTP.search(said)):
        return ""
    try:
        return f"{hit[1]} {HTTPStatus(int(hit[1])).phrase}"
    except ValueError:  # a code HTTP doesn't name
        return hit[1]


def cause_text(cause: str, params: object, lang: str | None = None, today: date | None = None) -> str:
    """What a pause is waiting for, in the user's language (a newer harmonify's cause: its own word)."""
    params = params if isinstance(params, dict) else {}
    t = functools.partial(messages.render, lang or messages.language())
    if cause == "usage-limit" and "retry" in params:  # no usable reset: harmonify's own next try
        if said := answered(str(params.get("said") or "")):  # never "usage limit": a service's 429 ends so too
            return t("pause.ai_answered_retry", said=said, time=clock(params["retry"], lang, today))
        return t("pause.usage_limit_retry", time=clock(params["retry"], lang, today))
    if cause == "usage-limit":  # by the AI's name; a pause an older harmonify saved has none
        return t("pause.usage_limit" if params.get("ai") else "pause.usage_limit_plain", ai=str(params.get("ai", "")),
                 time=clock(params.get("resets"), lang, today))
    if cause == "network":
        return t("pause.network")
    if cause == "ai-busy":
        return t("pause.ai_busy")
    if cause == "retry":
        return _retry_text(params, t)
    if cause == "your-turn":  # the interactive fix mode: nothing is asked of the AI
        return t("pause.your_turn")
    if cause.startswith("signing."):
        return _signing_text(cause, params, t)
    if cause == "original-unbuilt":
        return t("pause.original_unbuilt_ios" if params.get("ios") else "pause.original_unbuilt")
    if cause == "proxy-login":
        return t("pause.proxy_login_needed" if params.get("needed") else "pause.proxy_login",
                 host=str(params.get("host", "?")))
    serial, kind = str(params.get("serial", "?")), params.get("kind")
    kind_key = Key(f"device.kind.{kind if kind in ('harmonyos', 'android') else 'harmonyos'}")
    match cause:
        case "phone-missing" if state := str(params.get("state") or ""):  # still listed, not usable: what it is
            key = "pause.phone_reading" if state.lower() == "connected" else "pause.phone_listed"
            return t(key, serial=serial, state=state)
        case "phone-missing":
            return t("pause.phone_missing", serial=serial)
        case "android-missing":
            return t("pause.android_missing", serial=serial)
        case "android-none":
            return t("pause.android_none")
        case "no-phone" | "declined":
            return t("pause.declined", kind=kind_key)
        case "unconfirmed":
            return t("pause.unconfirmed_only")
        case "apk-cant-run":
            return t("pause.apk_cant_run", serial=serial, why=str(params.get("why", "?")))
        case "pin" | "locked":
            return t(f"pause.{cause}", kind=kind_key, serial=serial)
        case "taps_blocked" | "install_blocked":
            return t(f"pause.{cause}", serial=serial)
        case "storage":
            return t("pause.storage", kind=kind_key, serial=serial)
        case "replace":
            return t("pause.replace", kind=kind_key, serial=serial, app=str(params.get("app", "?")))
    return cause


def _signing_text(cause: str, params: dict, t: Callable[..., str]) -> str:
    p = {k: str(v) for k, v in params.items()}
    match cause:
        case "signing.phone":
            return t("pause.signing_phone", serial=p.get("serial") or p.get("udid", "?"))
        case "signing.profile_expired":
            return t("pause.profile_expired", date=p.get("date", "?"))
        case "signing.profile_missing":
            return t("pause.profile_missing", app=p.get("app", "?"), bundle=p.get("bundle", "?"))
    return t("pause.signing_files", why=p.get("why", "?"))


def then_lines(cause: str, params: object) -> list[str]:
    """What to do and what ends a device or signing pause, for the screen and status; [] for the other causes. A
    data-loss line (pause.replace.loss) and the "continues by itself" line come as their own lines."""
    params = params if isinstance(params, dict) else {}
    kind = params.get("kind")
    kind_key = Key(f"device.kind.{kind if kind in ('harmonyos', 'android') else 'harmonyos'}")
    declined = params.get("declined") if isinstance(params.get("declined"), list) else []  # still plugged in
    match cause:
        case "phone-missing" if state := str(params.get("state") or "").lower():  # still listed: its own fix
            serial, other = str(params.get("serial", "?")), str(params.get("other") or "")
            lines = [t("pause.phone_reading.do"), t("pause.phone_back")] if state == "connected" else [  # ready
                t("pause.phone_listed.do", serial=serial, other=other) if other else
                t(f"device.{state}.fix") if state in ("unauthorized", "offline") else t("phone.none.fix"),
                t("pause.phone_back")]
        case "phone-missing":
            lines = [t("pause.phone_missing.do"), *_driver(), t("pause.phone_back")]
        case "no-phone" | "declined":  # declined: the "no"s are the whole story while one is still plugged in
            lines = [] if cause == "declined" and declined else [t("phone.none.fix"), t("pause.phone_back")]
        case "android-missing" | "android-none":
            lines = [*_driver(cause == "android-missing"), t("pause.phone_back")]
        case "apk-cant-run":
            lines = [t("pause.apk_cant_run.do")]
        case "pin":
            return [t("pause.pin.do"), t("pause.pin.then")]
        case "locked":
            return [t("pause.locked.do")]
        case "taps_blocked" | "install_blocked":  # the install's next try: the screen's line (it knows the time)
            maker = params.get("maker") if params.get("maker") in ("xiaomi", "oppo", "vivo") else "other"
            return [t(f"maker.{maker}"), *([t("pause.blocked.then")] if cause == "taps_blocked" else [])]
        case "storage":  # the screen adds when it tries again
            return [t("pause.storage.do", size=str(params.get("size", "?")))]
        case "replace" if kind == "android":  # the offers below also keep the app
            lines = [t("pause.replace.loss"), t("pause.replace.do"), t("pause.replace.then")]
        case "replace":
            return [t("pause.replace.loss"), t("pause.replace.do"), t("pause.replace.then")]
        case "signing.phone":
            return [t("pause.signing_phone.why", udid=str(params.get("udid", "?")))]
        case "signing.profile_expired":
            return [t("pause.profile_expired.do", bundle=str(params.get("bundle", "?")))]
        case "signing.files":  # a profile can't fix it: only the files offer is there
            return [t("pause.signing_files.do")] if params.get("files_only") else []
        case "proxy-login":
            return [t("pause.proxy_login_needed.do" if params.get("needed") else "pause.proxy_login.do")]
        case "original-unbuilt":
            from harmonify.android.build import why_text  # not at import: the build imports this module

            why = why_text(str(params.get("why") or "failed"), {"text": str(params.get("text") or "")},
                           ios=bool(params.get("ios")))
            error = str(params.get("error") or "")
            # `failed`: no AI round could fix it, and "What failed" already says what its reason would
            return [*([t("pause.original_unbuilt.failed", error=error)] if error else []),
                    *([t("pause.original_unbuilt.why", why=why)] if params.get("why") != "failed" else []),
                    t("pause.original_unbuilt.saved"),
                    t("pause.original_unbuilt.loss")]
        case _:
            return []
    if declined:  # a "no" to a phone during this wait: how to be asked about it again
        lines.append(t("pause.declined.do", kind=kind_key, serial=", ".join(map(str, declined))))
    if why := params.get("no_emulator"):  # the emulator offer isn't there: say why
        from harmonify import messages

        own = why == messages.render("en", "virt.fail.emulator")  # the emulator's own no already says it can't run
        lines.append(t("virt.fail.emulator") if own else t("pause.no_emulator", why=str(why)))
    return lines


def _driver(missing: bool = True) -> list[str]:
    """A phone the computer doesn't list at all: on Windows it may lack its USB driver, a Mac may be asking to allow
    the accessory."""
    if not missing:
        return []
    if os.name == "nt":
        return [t("pause.phone_missing.windows")]
    return [t("setup.accessory.macos")] if sys.platform == "darwin" else []


def with_declined(runs: list[dict], p: dict) -> dict:
    """The open pause `p`'s params with the phones declined during it and still plugged in (the `declined` records
    after it), as the screen shows them; for status, which reads the records."""
    params = dict(p.get("params") or {}) if isinstance(p.get("params"), dict) else {}
    named = list(params.get("declined") or []) if isinstance(params.get("declined"), list) else []
    after = runs[next((i for i, r in enumerate(runs) if r is p), len(runs)):]
    for r in after:
        if r.get("type") == "declined" and isinstance(serial := r.get("serial"), str):
            named = [s for s in named if s != serial] + ([] if r.get("gone") else [serial])
            params["kind"] = r.get("kind")
    return params | ({"declined": named} if named or "declined" in params else {})
