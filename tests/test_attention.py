import re
import sys
import time
import xml.etree.ElementTree as ET
from types import SimpleNamespace

import pytest

from harmonify import config, terminal
from harmonify.migration import agent_loop, attention, index
from harmonify.migration.activity import State
from harmonify.system import notify

from test_endings import QUIET, _loop, _rejected
from test_migrate import Harness, project
from test_records import mig


def _sent(monkeypatch):
    sent = []
    monkeypatch.setattr(notify, "send", lambda title, body: sent.append(body))
    return sent


def test_one_event_rings_once(tmp_path, monkeypatch):
    """One event notifies once however often a long wait raises it, and not at all with notifications off."""
    sent, rung = _sent(monkeypatch), []
    state = State(mig(tmp_path))
    state.live = SimpleNamespace(bell=lambda note: rung.append(1))
    for _ in range(3):
        attention.attention(state, "pause:ab12", "notify.paused", name="Cool_1", cause="waiting")
    assert sent == ["Cool_1 is paused: waiting"] and rung == [1]
    config.set_value("notifications", "off")
    attention.attention(state, "pause:cd34", "notify.paused", name="Cool_1", cause="waiting")
    assert len(sent) == 1 and rung == [1]


@pytest.mark.posix  # the same on every system, slow on Windows
def test_back_to_back_limits_ring_once(tmp_path, monkeypatch):
    limited = f"echo '{_rejected(time.time() + 90)}'"
    for name, second, rings in (("quiet", limited, 1), ("progress", f"echo x > migrated/g.ets; {limited}", 2)):
        (tmp_path / name).mkdir()
        sent = _sent(monkeypatch)
        outcome, *_ = _loop(tmp_path / name, monkeypatch, [limited, second, QUIET, QUIET])
        assert outcome[0] == "no-progress"
        assert len([b for b in sent if "usage limit" in b]) == rings, (name, sent)


def test_toast_text_is_data(monkeypatch):
    """A migration name is the user's data: it must never become PowerShell code."""
    got = []
    monkeypatch.setattr(notify.subprocess, "run", lambda argv, input, **k: got.append(input.decode()))
    body = 'Cool"; Remove-Item -Recurse C:\\ \'@ <x> 中'
    notify._toast("harmonify", body)
    script = got[0]
    inside = re.search(r"@'\n(.*?)\n'@", script, re.S)
    assert inside and script.count("'@") == 1 and "Remove-Item" not in script.replace(inside[1], "")
    texts = [e.text for e in ET.fromstring(inside[1]).iter("text")]
    assert texts == ["harmonify", body]


def test_macos_notification_goes_with_the_bell(monkeypatch, capsys):
    """macOS: a notifying terminal gets an escape sequence the text can't end, with the bell; Apple's gets the bell."""
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(terminal, "is_interactive", lambda: True)
    monkeypatch.setattr(notify.subprocess, "run", lambda *a, **k: pytest.fail("a program was started"))
    for var in ("TERM", "KITTY_WINDOW_ID"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("TERM_PROGRAM", "iTerm.app")
    attention.attention(None, "end", "notify.finished", name="Cool\x07\x1b\\")
    # the name is escaped as every message escapes it: no ESC or BEL reaches the sequence
    assert capsys.readouterr().out == "\a\x1b]9;harmonify: Cool\\x07\\x1b\\ is finished\x1b\\" and notify._toasts == []
    monkeypatch.setenv("TERM_PROGRAM", "Apple_Terminal")
    attention.attention(None, "end2", "notify.finished", name="Cool")
    assert capsys.readouterr().out == "\a" and notify.available() == "bell only"


def test_an_account_stop_rings_with_its_texts(tmp_path, monkeypatch, capsys):
    """A stop only the user can fix notifies with the login command and keeps the end screen; a user's stop is quiet."""
    sent = _sent(monkeypatch)
    migrate = Harness(tmp_path, monkeypatch, capsys)
    outcome = ("logged-out", "Invalid API key")
    monkeypatch.setattr(migrate, "run", lambda *a, **k: outcome)
    monkeypatch.setattr(agent_loop, "run", lambda *a, **k: outcome)
    code, out = migrate(project(tmp_path / "Cool"))
    assert code == 1 and "Claude Code is logged out" in out, out
    assert len(sent) == 1 and "stopped: Claude Code was logged out. Log in again:" in sent[0], sent
    outcome = ("stopped", "")
    name = index.entries()[0].name
    code, out = migrate(name)
    assert code == 130 and len(sent) == 1, sent
