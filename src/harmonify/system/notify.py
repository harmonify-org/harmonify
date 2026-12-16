"""Desktop notifications: Linux through org.freedesktop.Notifications on the session bus, Windows as a toast shown by a
short PowerShell script, macOS through the terminal's own notification escape sequence, written with the bell (in a
terminal that has none, the bell alone). Fire and forget: nothing here can stop or delay a migration for long."""

from __future__ import annotations

import logging
import os
import subprocess
import sys
import threading
import time
from xml.sax.saxutils import escape

from harmonify.system import host

LOG = logging.getLogger("harmonify.notify")
EXPIRE_MS = 10_000
TIMEOUT = 5  # seconds for a D-Bus call
TOAST_SECONDS = 10
# Windows PowerShell's own app identity: a console program can't show a toast without one that has a Start menu
# shortcut. The installer registers harmonify's own (Harmonify.Harmonify) and switches this constant.
AUMID = "{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\\WindowsPowerShell\\v1.0\\powershell.exe"
# macOS: the terminals (by TERM_PROGRAM) that show a desktop notification for iTerm2's OSC 9 (kitty: terminal_app)
MAC_TERMINALS = {"iTerm.app": "iTerm2", "ghostty": "Ghostty", "WezTerm": "WezTerm", "kitty": "kitty"}
WAIT_END = 2  # seconds migrate waits at its exit for a toast still being handed to PowerShell
# The texts reach the script only XML-escaped inside the single-quoted here-string (quotes escaped too, so no line
# can end it): data, never code.
TOAST = """$ErrorActionPreference = 'Stop'
$null = [Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime]
$null = [Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType = WindowsRuntime]
$xml = New-Object Windows.Data.Xml.Dom.XmlDocument
$xml.LoadXml(@'
<toast><visual><binding template="ToastGeneric"><text>{title}</text><text>{body}</text></binding></visual></toast>
'@)
[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier('{aumid}').Show(
    [Windows.UI.Notifications.ToastNotification]::new($xml))

"""  # the blank line last: -Command - reads stdin like a prompt and runs a multi-line statement only after one
_failed: set[str] = set()  # each kind of failure is logged once
_toasts: list[threading.Thread] = []


def _xml(text: str, quotes: bool = False) -> str:
    return escape(" ".join(text.split()), {"'": "&apos;", '"': "&quot;"} if quotes else {})


def _bus(member: str, signature: str = "", args: tuple = ()) -> tuple:
    """Bounded as a whole: jeepney bounds the authentication and the reply, but not the bus Hello in between."""
    from harmonify.system import bounded, dbus

    return bounded(lambda: dbus.call("SESSION", "org.freedesktop.Notifications", "/org/freedesktop/Notifications",
                                     "org.freedesktop.Notifications", member, signature, args, TIMEOUT), TIMEOUT + 2,
                   "notify")


def terminal_app() -> str | None:
    """macOS: the terminal harmonify runs in, by name, when it shows desktop notifications; else None (Apple's
    Terminal, or one inside tmux)."""
    if os.environ.get("TERM") == "xterm-kitty" or ("KITTY_WINDOW_ID" in os.environ and "TERM_PROGRAM" not in os.environ):
        return "kitty"
    return MAC_TERMINALS.get(os.environ.get("TERM_PROGRAM", ""))


def sequence(title: str, body: str) -> str:
    """macOS: the escape sequence (OSC 9) that has this terminal show `title` and `body` as a desktop notification,
    written with the bell; "" elsewhere and in a terminal that has none. Control characters are left out: the text
    can never end the sequence."""
    if sys.platform != "darwin" or terminal_app() is None:
        return ""
    text = "".join(c for c in " ".join(f"{title}: {body}".split()) if c.isprintable())
    return f"\x1b]9;{text}\x1b\\"


def available() -> str | None:
    """None when notifications can be shown; "unconfirmed" on Windows and in a macOS terminal that shows them (none
    confirms a notification was shown); "bell only" in a macOS terminal that can't; else the reason."""
    if sys.platform == "darwin":
        return "unconfirmed" if terminal_app() else "bell only"
    if sys.platform == "win32":
        return "unconfirmed"
    if not sys.platform.startswith("linux"):
        return "not on this OS"
    try:
        _bus("GetServerInformation")
    except Exception as e:
        return getattr(e, "name", "") or "no notification service on the session bus"
    return None


def send(title: str, body: str) -> None:
    """Shows one notification (macOS: nothing, the bell carries it, see sequence); every error is logged once and
    swallowed."""
    try:
        if sys.platform == "win32":  # a slow PowerShell never holds the caller
            th = threading.Thread(target=_toast, args=(title, body), daemon=True, name="toast")
            th.start()
            _toasts.append(th)
        elif sys.platform.startswith("linux"):
            # shortcut: the body is escaped as markup, which every common Linux notification service reads; one
            # without body-markup would show the entities (GetCapabilities would tell, if that ever matters)
            _bus("Notify", "susssasa{sv}i", ("harmonify", 0, "", title, _xml(body), [], {}, EXPIRE_MS))
    except Exception as e:
        _log(e)


def wait(seconds: float = WAIT_END) -> None:
    """Gives toasts still being shown up to `seconds` before the process exits (a daemon thread dies with it)."""
    end = time.monotonic() + seconds
    for th in _toasts:
        th.join(max(0.0, end - time.monotonic()))


def _toast(title: str, body: str) -> None:
    def data(text: str) -> str:  # ASCII only: PowerShell reads stdin in the console's code page
        return _xml(text, quotes=True).encode("ascii", "xmlcharrefreplace").decode()

    script = TOAST.format(aumid=AUMID, title=data(title), body=data(body))
    try:
        subprocess.run([host.powershell(), "-NoProfile", "-NonInteractive", "-Command", "-"], input=script.encode(),
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=TOAST_SECONDS, check=True,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except Exception as e:
        _log(e)


def _log(e: Exception) -> None:
    if type(e).__name__ not in _failed:
        _failed.add(type(e).__name__)
        LOG.warning(f"a desktop notification failed: {e!r}")
