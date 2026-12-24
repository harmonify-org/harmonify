import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

from harmonify import cli, config, messages, terminal
from harmonify.cli import migrations
from harmonify.migration import features, index, layout, records
from harmonify.migration.layout import Migration

from test_index import end, hold, make


def fixtures(tmp_path):
    """One migration per state (a child holds the running one's run lock); returns them and the child."""
    config.config_dir()
    top = Path(os.path.realpath(config.migrations_dir()))
    run = make("Cool_20261024-150000", created="2026-10-24T15:00:00Z")
    records.append(run, "run-start", sync=True, model="m1", effort="high", hm_serial="HM1", source="emulator")
    note = make("Note_20261024-140000", created="2026-10-24T14:00:00Z")
    layout.write_record(note, json.loads(note.record_file.read_text()) | {"app": "记账本"})
    records.append(note, "run-start", sync=True)  # no run-end: interrupted
    cap = make("Cool_20261019-190000", created="2026-10-19T19:00:00Z")
    records.append(cap, "run-start", sync=True, max_rounds=10)
    records.append(cap, "run-end", sync=True, reason="cap", n=10)
    done = make("Done_20261018-090000", created="2026-10-18T09:00:00Z")
    records.append(done, "run-start", sync=True)
    records.append(done, "round", n=1, start="2026-10-18T09:00:00Z", end="2026-10-18T10:05:00Z")
    records.append(done, "run-end", sync=True, reason="done", n=1)
    gone = make("Gone_20261017-090000", created="2026-10-17T09:00:00Z")
    newer = make("New_20261016-090000", created="2026-10-16T09:00:00Z")
    layout.write_record(newer, json.loads(newer.record_file.read_text()) | {"format": layout.FORMAT + 1, "harmonify": "9.0"})
    dup = make("Dup_20261015-090000", created="2026-10-15T09:00:00Z")
    shutil.copytree(str(dup.folder), str(top / "Dup_20261015-090001"), symlinks=True)
    drive = tmp_path / "drive"
    away = Migration(drive / "Away_20261014-090000")
    away.records.mkdir(parents=True)
    layout.write_record(away, {"format": 1, "id": "away", "app": "Away", "created": "2026-10-14T09:00:00Z"})
    index.add(*layout.open(away.folder))
    index.entries()  # indexes the scanned folders while they are all there
    (tmp_path / "out").mkdir()
    gone.folder.rename(tmp_path / "out" / gone.name)
    drive.rename(tmp_path / "unplugged")  # its parent gone: unavailable
    return (run, note, cap, done, gone, newer, dup, away), hold(run.folder, "run")


def say(capsys, *args, lang="en"):
    config.set_value("language", lang)
    messages.language.cache_clear()
    code = cli.main(list(args))
    out, err = capsys.readouterr()
    return code, out, err


def test_list_and_status(tmp_path, capsys):
    """list and status show every state with its word and hint, newest first, with columns aligned for CJK names."""
    ms, child = fixtures(tmp_path)
    run, note, cap, done, gone, newer, dup, away = ms
    try:
        code, out, _ = say(capsys, "list")
        lines = out.splitlines()
        assert code == 0 and lines[0].split() == ["NAME", "APP", "STATE", "WHEN"]
        names = [line.split()[0] for line in lines[1:10]]
        assert names[:4] == [run.name, note.name, cap.name, done.name] and len(names) == 9
        row = {line.split()[0]: line for line in lines[1:10]}
        for m, word in ((run, "running"), (note, "stopped"), (cap, "stopped"), (done, "finished"), (gone, "missing"),
                        (newer, "needs a newer harmonify"), (dup, "duplicate"), (away, "unavailable")):
            assert word in row[m.name], (m.name, row[m.name])
        assert "started" in row[run.name] and "\x1b" not in out  # no colour codes outside a terminal
        hints = "\n".join(lines[11:])
        for text in (f"{gone.name} is missing: put it back at {gone.folder}", f"{away.name} is unavailable",
                     f"{newer.name} was made by a newer harmonify (9.0)", f"exists twice: {dup.folder}"):
            assert text in hints, text
        assert hints.count("exists twice") == 1, hints

        _, out, _ = say(capsys, "list", cap.name.lower())  # a full name, as the NAME column shows it
        assert [line.split()[0] for line in out.splitlines()[1:]] == [cap.name]

        _, out, _ = say(capsys, "list", "cool")
        assert [line.split()[0] for line in out.splitlines()[1:]] == [run.name, cap.name]

        for m in ms:
            code, out, _ = say(capsys, "status", m.name)
            there = m not in (gone, away)
            assert code == 0 and (str(m.logs) in out) == there, out
            assert out.rstrip().endswith("don't share it as it is.") == there, out
        _, out, _ = say(capsys, "status", note.name)
        assert "It was interrupted" in out and migrations.continue_command(note.folder) in out
        _, out, _ = say(capsys, "status", cap.name)
        assert "It reached its limit of 10 rounds." in out
        _, out, _ = say(capsys, "status", done.name)
        assert "1 h 5 min" in out and str(done.work / "migrated") in out
        _, out, _ = say(capsys, "status")  # no name: the running one
        assert run.name in out and "running for" in out and messages.t("left.unknown") in out and "Claude (through Claude Code), m1, effort high" in out
        assert "Working" not in out and "Waiting for the AI" not in out  # no AI session runs
        # its round's AI session retries the service again: another window sees what the screen says, calmly
        records.append(run, "session-start", sync=True, kind="round", stream="1.jsonl", n=1)
        run.sessions.mkdir(exist_ok=True)
        (run.sessions / "1.jsonl").write_text(json.dumps({"type": "system", "subtype": "api_retry", "attempt": 2,
                                                          "max_retries": 10, "error_status": 529,
                                                          "error": "overloaded"}) + "\n")
        _, out, _ = say(capsys, "status")
        assert "Retrying 2/10 · 529 overloaded" in out, out
        (run.sessions / "1.jsonl").write_text(json.dumps({"type": "assistant", "message": {"content": [
            {"type": "tool_use", "id": "t", "name": "Bash", "input": {"command": "./hmfy build"}}]}}) + "\n")
        _, out, _ = say(capsys, "status")
        assert "Building · " in out and "Working" not in out, out  # the open tool's word, as on the screen
        records.append(run, "round", sync=True, n=1, stream="1.jsonl")
        assert "Retrying" not in say(capsys, "status")[1]  # the session ended
        records.append(run, "session-start", sync=True, kind="build-fix-round", stream="b1.jsonl", n=1)
        (run.sessions / "b1.jsonl").write_text(json.dumps({"type": "assistant", "message": {"content": [
            {"type": "tool_use", "id": "b", "name": "Bash", "input": {"command": "harmonify-build build"}}]}}) + "\n")
        _, out, _ = say(capsys, "status")
        assert "Building · " in out, out  # the build-fix session's words, as the live screen says them
        records.append(run, "build-fix-round", sync=True, n=1, stream="b1.jsonl")

        _, out, _ = say(capsys, "list", lang="zh")
        rows = out.splitlines()[:10]
        assert rows[0].split() == ["名称", "应用", "状态", "时间"] and "记账本" in out
        starts = {terminal._width(r[:r.rindex(w)]) for r, w in zip(rows, ["时间", *(r.split()[-1] for r in rows[1:])])}
        assert len(starts) == 1, rows  # the WHEN column starts at one display column on every row
    finally:
        end(child)


def _ended(name, reason, created="2026-10-24T10:00:00Z"):
    m = make(name, created=created)
    records.append(m, "run-start", sync=True)
    records.append(m, "run-end", sync=True, reason=reason)
    return m


def test_list_marks_states(capsys, monkeypatch):
    """The marks say the state without colour; in a terminal each has its colour, and the user's turn is "! needs you"."""
    stopped = _ended("Cool_20261024-150000", "stopped", "2026-10-24T15:00:00Z")
    done = _ended("Done_20261023-090000", "done", "2026-10-23T09:00:00Z")
    out_ = _ended("Out_20261022-090000", "logged-out", "2026-10-22T09:00:00Z")
    _, out, _ = say(capsys, "list")
    row = {line.split()[0]: line for line in out.splitlines()[1:4]}
    assert "‖ stopped" in row[stopped.name] and "✓ finished" in row[done.name] and "! needs you" in row[out_.name]
    assert f"! {out_.name} needs you: run harmonify status {out_.name}" in out and "\x1b" not in out

    monkeypatch.setattr(terminal, "is_interactive", lambda: True)
    monkeypatch.delenv("NO_COLOR", raising=False)
    _, out, _ = say(capsys, "list")
    for text, colour in (("‖ stopped", "33"), ("✓ finished", "32"), ("! needs you", "31"), ("!", "31")):
        assert f"\x1b[{colour}m{text}\x1b[0m" in out, text
    assert out.startswith("\x1b[90mNAME")


def test_status_shows_counts_and_next_step(tmp_path, capsys, monkeypatch):
    """status shows the name and state, the AI's feature counts, ~/ paths, and the continue command as the next step."""
    for var in ("USERPROFILE", "HOME"):  # Windows reads the home folder from USERPROFILE
        monkeypatch.setenv(var, str(tmp_path))
    m = _ended("Cool_20261024-150000", "stopped")
    with features.edit(m.data) as d:
        ids = [features.add(d, f"F{i}", "list", 1) for i in range(4)]
        features.verdict(d, ids[:2], "works", "", {}, 1)
        features.verdict(d, ids[2:3], "blocked", "needs NFC", {}, 1)
    _, out, _ = say(capsys, "status", m.name)
    lines = out.splitlines()
    assert lines[0].startswith(m.name + "   ‖ stopped by you, ") and "You stopped it." not in out
    assert lines[1].split(None, 1) == ["Features", "2 working · 1 to do · 1 blocked   (the AI's own count)"]
    command = migrations.continue_command(m.folder)
    log = next(i for i, line in enumerate(lines) if line.split()[:1] == ["Log"])
    assert terminal.short_path(m.logs) in lines[log] and str(tmp_path) not in out
    assert out.count(command) == 1 and lines[log + 2] == "To continue: " + command
    assert lines[-1].endswith("don't share it as it is.")

    finished = _ended("Done_20261023-090000", "done")
    with features.edit(finished.data) as d:
        ids = [features.add(d, f"F{i}", "list", 1) for i in range(3)]
        features.verdict(d, ids[:1], "works", "", {}, 1)
        features.verdict(d, ids[1:2], "differs", "badge", {}, 1)
    _, out, _ = say(capsys, "status", finished.name)
    assert "✓ finished" in out and "1 working · 2 not finished   (the AI's own count)" in out and "To continue" not in out


def test_name_resolution(capsys):
    """Full name in any case, a unique app part, several outside a terminal (names newest first), unknown."""
    a = make("Cool_20261019-190000", created="2026-10-19T19:00:00Z")
    b = make("Cool_20261024-150000", created="2026-10-24T15:00:00Z")
    c = make("Note_20261020-080000", created="2026-10-20T08:00:00Z")
    assert migrations.pick(a.name.upper()).folder == a.folder
    assert migrations.pick("note").folder == c.folder
    with pytest.raises(terminal.NotATerminal) as e:
        migrations.pick("cool")
    assert e.value.choices == (b.name, a.name)
    code, _, err = say(capsys, "status", "nothing")
    assert code == 1 and "No migration named nothing" in err and b.name in err and c.name in err


@pytest.mark.parametrize("broken", ["migrations.json", "config.json"])
def test_bare_never_fails(capsys, broken):
    """A broken index or settings file never stops the bare summary; a stopped migration shows how to continue it."""
    m = make("Cool_20261024-150000")
    records.append(m, "run-start", sync=True)
    records.append(m, "run-end", sync=True, reason="cap")
    code, out, _ = say(capsys)
    assert code == 0 and "Unfinished migrations:" in out and migrations.continue_command(m.folder) in out
    (config.config_path() / broken).write_text("{")
    messages.language.cache_clear()
    assert cli.main([]) == 0
    out = capsys.readouterr().out
    assert "Commands (" in out and (broken == "config.json" or "Unfinished migrations:" not in out)


def test_odd_data_never_crashes(tmp_path, capsys, monkeypatch):
    """Odd folder names, a read-only settings folder, out-of-range times and a NUL in the index never crash it."""
    config.config_dir()
    top = Path(os.path.realpath(config.migrations_dir()))
    m = make("Diary_20261016-100000")
    odd = "ä" if sys.platform == "darwin" else "\udce4"  # byte 0xe4 on POSIX; a lone surrogate on Windows; APFS: UTF-8
    raw = str(top / f"Di{odd}ry_20261016-100000")
    os.rename(m.folder, raw)
    assert [str(e.folder) for e in index.entries()] == [raw]  # saved, then read back as the same name
    assert [str(e.folder) for e in index.entries(save=False)] == [raw]

    tzset = getattr(time, "tzset", lambda: None)  # Windows has no zone switch: this part runs in its own zone
    monkeypatch.setenv("TZ", "America/New_York")
    tzset()
    try:
        late = make("Late_20261016-100000", created="0001-01-01T00:00:00Z")  # west of UTC: before year 1 locally
        records.append(late, "run-start", sync=True)
        with open(late.records / "run.jsonl", "a") as f:  # a hand-edited time
            f.write(json.dumps({"t": "0001-01-01T00:00:00Z", "type": "run-end", "reason": "cap"}) + "\n")
        assert say(capsys, "list")[0] == 0 and say(capsys, "status", late.name)[0] == 0
    finally:
        monkeypatch.delenv("TZ")
        tzset()

    away = tmp_path / "away" / "Away_20261014-090000"
    Migration(away).records.mkdir(parents=True)
    layout.write_record(Migration(away), {"format": 1, "id": "away", "app": "Away", "created": "2026-10-14T09:00:00Z"})
    shutil.rmtree(config.config_path() / "locks")  # a fresh settings folder: no locks/ to make either
    config.config_path().chmod(0o500)  # read-only: the path is shown, not registered
    try:
        code = cli.main(["status", str(away)])
        assert code == 0 and str(away) in capsys.readouterr().out
        assert cli.main(["list"]) == 0  # its heal is not saved this time
    finally:
        config.config_path().chmod(0o700)

    path = config.config_path() / index.INDEX
    path.write_text(json.dumps({"format": 1, "migrations": [{"id": "x", "folder": "/a\u0000b"}]}))
    code, _, err = say(capsys, "list")
    assert code == 1 and "Can't read the list of migrations" in err
    assert cli.main([]) == 0


def test_closed_pipe_is_quiet(tmp_path):
    """`harmonify help | head -0`: no traceback, no "Exception ignored", no exit 120."""
    env = os.environ | {"HARMONIFY_CONFIG_DIR": str(tmp_path / "cfg")}
    p = subprocess.Popen([sys.executable, "-m", "harmonify", "help"], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                         env=env)
    p.stdout.close()  # before it writes: it starts in far more than this takes
    assert p.wait(60) == 1 and p.stderr.read() == b""
    if os.path.exists("/dev/full"):  # a full disk: likewise
        with open("/dev/full", "wb") as full:
            p = subprocess.run([sys.executable, "-m", "harmonify", "help"], stdout=full, stderr=subprocess.PIPE,
                               env=env, timeout=60)
        assert p.returncode == 1 and p.stderr == b""
