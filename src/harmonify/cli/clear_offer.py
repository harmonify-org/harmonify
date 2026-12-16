"""The done screen's offer to clear the data of the apps harmonify installed: asked only when the test account was
typed into an app, once per migration, default keep. Only apps the installs index proves harmonify's, on a phone
connected now, are cleared, each proven again right before; never an app the user installed, nor anything on
harmonify's emulator. Only an explicit answer is recorded (never a value), so a timeout asks again next time."""

from __future__ import annotations

import contextlib

from harmonify import config, messages, terminal
from harmonify.devices import matching, phone_state
from harmonify.devices.matching import Device
from harmonify.messages import t
from harmonify.migration import fix, installs, log, records, secrets
from harmonify.migration.layout import Migration
from harmonify.terminal import blocks

LOG = log.logger("clear")
App = tuple[str, str, str]  # kind, serial as the records name it ("emulator" for harmonify's), app ID


def ask(m: Migration) -> None:
    """Never raises: a device or index error prints the line and leaves the question for next time."""
    try:
        _ask(m)
    except Exception as e:
        LOG.warning(f"the clear-data offer couldn't run: {type(e).__name__}: {e}")
        with contextlib.suppress(OSError):  # a closed window: the end screen went nowhere either
            _say("!", t("end.clear_unavailable", why=str(e) or type(e).__name__))


def _ask(m: Migration) -> None:
    recs = fix.this_run(records.read(m))  # a fix run asks again about what it typed
    typed = list(dict.fromkeys((str(r.get("phone")), str(r.get("serial")), str(r.get("app") or ""))
                               for r in recs if r.get("type") == "account" and r.get("ok") is True))
    if not typed or any(r.get("type") == "clear-offer" for r in recs):
        return
    ours: list[App] = list(dict.fromkeys((e["kind"], e["serial"], e["app"]) for e in installs.entries()
                                         if e.get("migration") == m.name))
    live = _connected({kind for kind, *_ in typed + ours})
    targets: list[tuple[App, Device]] = []
    lines: list[str] = []
    handled: set[App] = set()
    for kind, serial, app in ours:
        device = _device(kind, serial, live)
        if device is None:  # named only where the account was typed: elsewhere it never logged in
            if (kind, serial) in {(k, s) for k, s, _ in typed}:
                lines.append(_away(kind, serial, app))
            handled.add((kind, serial, app))
        elif _proven(kind, serial, app, device):
            targets.append(((kind, serial, app), device))
            handled.add((kind, serial, app))
    for kind, serial, app in typed:  # typed into an app harmonify can't prove its own: the user logs out
        # never the emulator nor the iOS Simulator: stopped, or deleted, at the run's end; the iPhone's original
        # harmonify clears and deletes itself (the end screen says whether it did)
        if app and serial != "emulator" and kind not in ("ios", "iphone") and (kind, serial, app) not in handled:
            lines.append(t("end.clear_not_ours", app=app, device=_where(kind, serial))
                         if _device(kind, serial, live) is not None else _away(kind, serial, app))
    for line in dict.fromkeys(lines):
        _say("!", line)
    if not targets:
        return
    by_device: dict[str, list[str]] = {}
    for (kind, serial, app), _ in targets:
        by_device.setdefault(_where(kind, serial), []).append(app)
    warn = [terminal.printable(t("end.clear_target", device=d, apps=", ".join(apps))) for d, apps in by_device.items()]
    try:  # what it clears stays in view
        yes = terminal.confirm(t("end.clear_ask"), default=False, warn=warn, done=t("end.clear_label"),
                               esc_cancels=False, timeout=config.question_timeout(), unanswered=None)
    except terminal.NotATerminal:
        return  # no one to answer: asked again next time
    if yes is None:
        return  # no answer: keep, and ask again next time
    results = []
    live = _connected({kind for (kind, *_), _ in targets}) if yes else live  # the answer may come long after the question
    for (kind, serial, app), device in targets if yes else []:
        where = _where(kind, serial)
        # proven again: DevEco may have installed the user's own build meanwhile, or another phone took the serial
        if _device(kind, serial, live) is None or not _proven(kind, serial, app, device):
            _say("!", t("end.clear_changed", app=app, device=where))
            results.append({"kind": kind, "serial": serial, "app": app, "ok": False, "why": "changed"})
            continue
        ok, why = phone_state.clear(device, app)
        _say("✓", t("end.clear_done", app=app, device=where)) if ok else \
            _say("!", t("end.clear_failed", app=app, device=where, reason=why or "?"))
        LOG.info(f"clear {app} on {device.serial}: " + ("cleared" if ok else f"failed: {why}"))
        results.append({"kind": kind, "serial": serial, "app": app, "ok": ok, **({} if ok else {"why": why})})
    records.append(m, "clear-offer", answer="clear" if yes else "keep",
                   targets=[{"kind": k, "serial": s, "app": a} for (k, s, a), _ in targets], results=results)


def _say(mark: str, text: str) -> None:
    """A line under the end screen in its style: one column in, under its mark."""
    print("\n".join(" " + row for row in blocks.marked(mark, terminal.printable(text), blocks.columns() - 1)), flush=True)


def _where(kind: str, serial: str) -> str:
    return secrets.device_text(kind, serial, messages.language())


def _away(kind: str, serial: str, app: str) -> str:
    """The line for an app on a device that isn't connected: the user clears it there."""
    return t("end.clear_offline", device=_where(kind, serial), app=app)


def _proven(kind: str, serial: str, app: str, device: Device) -> bool:
    """The installs index proves the app on the phone now is the copy harmonify installed: its update time, read
    now, is the recorded one (never "can't be read")."""
    return installs.proven(kind, serial, app, phone_state.app_updated(device, app))


def _connected(kinds: set[str]) -> dict[str, set[str]]:
    """The ready serials now of each of `kinds` that is a phone's (an iOS run lists no Android devices: no adb)."""
    return {kind: {d.serial for d in matching.listed(kind, details=False) if d.ready}  # type: ignore[arg-type]
            for kind in ("harmonyos", "android") if kind in kinds}


def _device(kind: str, serial: str, live: dict[str, set[str]]) -> Device | None:
    """The phone a record names, when it is connected now. Never harmonify's emulator: it is stopped at the run's end,
    and another run may be using it (end.account_typed names it)."""
    return Device(kind, serial, "device") if serial in live.get(kind, ()) else None  # type: ignore[arg-type]
