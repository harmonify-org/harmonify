import json
import math
import re
import subprocess
import sys
from types import SimpleNamespace

import pytest

from harmonify.agent.hmfy import android, gestures


@pytest.mark.parametrize("bad", ["tap 1", "tap 1 2; reboot", "swipe 1 2 3", "wait 99999ms", "tap 1 $(id)",
                                 "burst; burst", "tap -1 2", "launch; tap 1 2", "burst; tap 1 2"])
def test_gesture_steps_refuse_anything_else(bad):
    with pytest.raises(SystemExit):
        gestures.parse(bad)


def test_gesture_lines_keep_order_and_mark_times():
    steps = gestures.parse("swipe 900 1200 100 1200 2000; wait 300ms; swipe 100 1200 900 1200; burst")
    hm = gestures.harmonyos_line(steps, "")
    assert hm.index("900 1200 100 1200") < hm.index("sleep 0.3") < hm.index("100 1200 900 1200") \
        < hm.index("T$i")
    an = gestures.android_line(steps, "")
    assert an.index("input swipe 900 1200 100 1200") < an.index("sleep 0.3") < an.index("screencap")
    assert gestures.times("S1 1000000000\nS2 1312000000\n") == {"S1": 0, "S2": 312}
    assert gestures.android_line(gestures.parse("swipe 1 2 3 4 999999"), "").endswith("input swipe 1 2 3 4 15000")


def test_a_burst_starts_with_an_instant_action_but_after_a_gesture():
    tap = gestures.harmonyos_line(gestures.parse("tap 5 6; burst"), "")
    assert '(uitest uiInput click 5 6; echo "E1 $(date +%s%N)") & echo "S2' in tap
    assert "for i in 1 2 3 4 5 6 7 8 9 10 11 12;" in tap and tap.endswith("; wait")
    swipe = gestures.harmonyos_line(gestures.parse("swipe 1 2 3 4; burst"), "")
    assert "E1" not in swipe and "&;" not in swipe and "for i in 1 2 3 4 5 6 7 8;" in swipe
    launch = gestures.android_line(gestures.parse("launch; burst"), "a.b/.C")
    assert launch.index("am force-stop a.b;") < launch.index('echo "S1') < launch.index("(am start -a android.intent.action.MAIN -c android.intent.category.LAUNCHER -n a.b/.C;")


def test_show_marks_when_the_backgrounded_action_returned(capsys):
    out = "S1 1000000000\nE1 1480000000\nS2 1001000000\nT1 1002000000\n"
    assert gestures.times(out)["E1"] == 480
    gestures.show(out, gestures.parse("tap 5 6; burst"), {1: "g-1.jpeg"})
    assert capsys.readouterr().out.split("\n")[1:4] == ["S1 +0 ms  tap 5 6", "E1 +480 ms  tap returned", "g-1.jpeg  +2 ms"]


def _shot_env(monkeypatch, tmp_path, recv_writes):
    import contextlib
    from pathlib import Path

    from harmonify.agent.hmfy import android, harmonyos

    for m in (harmonyos, android):
        monkeypatch.setattr(m, "lock", lambda *a: contextlib.nullcontext())
        monkeypatch.setattr(m, "_inside", lambda p, o: Path(p))
    monkeypatch.setattr(harmonyos, "hm_lock", lambda: None)
    monkeypatch.setattr(harmonyos, "OUT", tmp_path)  # the pictures' folder, written beneath the work folder
    monkeypatch.setattr(harmonyos, "WORK", tmp_path.parent)

    calls = []
    monkeypatch.setattr(harmonyos, "calls", calls, raising=False)

    def fake_hdc(*a, **k):
        calls.append(a)
        if a[:2] == ("file", "recv") and recv_writes is not None:
            Path(a[3]).write_bytes(recv_writes)
        return ""

    monkeypatch.setattr(harmonyos, "hdc", fake_hdc)
    return harmonyos, android


@pytest.mark.parametrize("recv,ok", [(b"\xff\xd8\xff rest", True), (b"", False), (b"error text", False), (None, False)])
def test_screenshot_needs_a_real_jpeg(monkeypatch, tmp_path, recv, ok):
    h, _ = _shot_env(monkeypatch, tmp_path, recv)
    out = tmp_path / "s.jpeg"
    out.write_bytes(b"\xff\xd8old")  # a previous picture must not survive a failed shot
    if ok:
        h.calls.clear()
        h.screenshot(str(out))
        assert out.read_bytes().startswith(b"\xff\xd8")
        assert len(h.calls) == 2  # each hdc call is a phone round trip: the clear rides with the snapshot
    else:
        with pytest.raises(SystemExit, match="screenshot failed"):
            h.screenshot(str(out))
        assert not out.exists()


@pytest.mark.parametrize("rc,data,ok", [(0, b"\x89PNG\r\n\x1a\nx", True), (0, b"", False), (1, b"\x89PNG\r\n\x1a\nx", False),
                                        (0, b"error: closed", False)])
def test_src_screenshot_needs_a_real_png(monkeypatch, tmp_path, rc, data, ok):
    import subprocess

    _, a = _shot_env(monkeypatch, tmp_path, None)
    monkeypatch.setattr(a, "_serial", lambda: "s")
    monkeypatch.setattr(a, "adb_path", lambda: "adb")
    monkeypatch.setattr(a.subprocess, "run", lambda *x, **k: subprocess.CompletedProcess(x, rc, data, b""))
    out = tmp_path / "o.png"
    if ok:
        a.src_screenshot(str(out))
        assert out.read_bytes() == data
    else:
        with pytest.raises(SystemExit, match="failed"):
            a.src_screenshot(str(out))
        assert not out.exists()


def test_draghold_holds_at_the_edge_on_android_and_crawls_on_harmonyos():
    cmds = [c.strip() for c in gestures.android_line(gestures.parse("draghold 540 300 540 2700 4000"), "").split(";")]
    down = cmds.index("input motionevent DOWN 540 300")
    assert cmds[down + 1] == "sleep 0.7"
    moves = [c for c in cmds if c.startswith("input motionevent MOVE ")]
    assert 1 <= len(moves) <= 30
    points = [(540, 300)] + [tuple(map(int, c.split()[-2:])) for c in moves]
    assert all(math.dist(a, b) <= 100 for a, b in zip(points, points[1:]))
    up = cmds.index("input motionevent UP 540 2700")
    assert moves[-1] == "input motionevent MOVE 540 2700" and cmds[up - 1] == "sleep 4"
    # HarmonyOS: a 0.8 s long press, then the move over HOLD_MS (default 3000; uinput's -g needs at least 500)
    assert "uinput -T -g 1 2 3 4 800 3800" in gestures.harmonyos_line(gestures.parse("draghold 1 2 3 4"), "")
    assert "uinput -T -g 1 2 3 4 800 1300" in gestures.harmonyos_line(gestures.parse("draghold 1 2 3 4 0"), "")
    # both commands, through hmfy's own main in a child process (its import narrows the environment): one step
    # reaches the phone, two steps are refused before anything runs
    code = """if True:
        import json, sys
        import harmonify.agent.hmfy.__main__ as m
        from harmonify.agent.hmfy import android
        ran = []
        m.run_gestures = android.src_gestures = lambda _, steps, **k: ran.append(len(steps))
        got = {}
        for cmd in ("draghold", "src-draghold"):
            for arg in ("1 2 3 4", "1 2 3 4; draghold 5 6 7 8"):
                del ran[:]
                try:
                    m.main([cmd, arg])
                    got[cmd + " " + arg] = ran[:]
                except SystemExit as e:
                    got[cmd + " " + arg] = ["refused" if e.code else "ok", *ran]
        print(json.dumps(got))
    """
    r = subprocess.run([sys.executable, "-I", "-c", code], capture_output=True, text=True, timeout=60)
    got = json.loads(r.stdout.splitlines()[-1])
    for cmd in ("draghold", "src-draghold"):
        assert got[f"{cmd} 1 2 3 4"] == [1] and got[f"{cmd} 1 2 3 4; draghold 5 6 7 8"] == ["refused"], r.stdout + r.stderr


def test_key_steps_use_the_table_on_both_phones():
    steps = gestures.parse("key down; key enter; key home")
    assert "uitest uiInput keyEvent 2013" in gestures.harmonyos_line(steps, "")
    assert "uitest uiInput keyEvent Home" in gestures.harmonyos_line(steps, "")
    assert "input keyevent 66" in gestures.android_line(steps, "")
    with pytest.raises(SystemExit, match="not a key"):
        gestures.parse("key power")
    with pytest.raises(SystemExit, match="no Recents key"):
        gestures.harmonyos_line(gestures.parse("key recents"), "")
    assert "input keyevent 187" in gestures.android_line(gestures.parse("key recents"), "")


def test_fingers_moves_two_fingers_on_harmonyos_and_says_why_not_on_android():
    line = gestures.harmonyos_line(gestures.parse("fingers 508 1500 208 1500 708 1500 1008 1500"), "")
    assert "uinput -T -m 508 1500 208 1500 708 1500 1008 1500 500" in line
    with pytest.raises(SystemExit) as e:
        gestures.android_line(gestures.parse("fingers 1 2 3 4 5 6 7 8 300"), "")
    assert str(e.value.code) == gestures.FINGERS_ANDROID
    for bad in ("fingers 1 2 3 4 5 6 7 8 9 10", "fingers 1 2 3 4 5 6 7 8 20000"):
        with pytest.raises(SystemExit):
            gestures.parse(bad)


SCREEN = ("Physical size: 1080x2400\nOverride size: 540x1200\n    mCurrentOrientation=0\n"
          "add device 1: /dev/input/event1\n  name: \"virtio_input_multi_touch_1\"\n"
          "    ABS_MT_POSITION_X : value 0, min 0, max 32767, fuzz 0, flat 0, resolution 0\n"
          "    ABS_MT_POSITION_Y : value 0, min 0, max 32767, fuzz 0, flat 0, resolution 0\n")


def _touches(call):
    """{slot: (x, y)} of one `adb emu event send` call."""
    got, slot = {}, None
    for e in call:
        kind, _, value = e.rpartition(":")
        if kind == "EV_ABS:ABS_MT_SLOT":
            slot = int(value)
        elif kind.startswith("EV_ABS:ABS_MT_POSITION_"):
            got.setdefault(slot, [None, None])["XY".index(kind[-1])] = int(value)
    return {k: tuple(v) for k, v in got.items()}


def test_fingers_on_the_emulator_land_where_the_screen_shows_them_turned_or_not():
    """Finger points are the screen's as shown, the touch range the upright one's; a turned screen is turned back."""
    (_, a), = gestures.parse("fingers 270 300 270 600 270 900 270 1199 100")
    screen = gestures.emulator_screen(SCREEN)
    assert screen == (540, 1200, 32767, 32767, 0)
    down, *moves, up = gestures.emulator_fingers(a, screen)
    assert _touches(down) == {0: (16384, 8192), 1: (16384, 24576)} and "EV_KEY:BTN_TOUCH:1" in down
    ys = [_touches(m)[0][1] for m in moves]
    assert ys == sorted(ys) and len(set(ys)) == len(ys) and _touches(moves[-1]) == {0: (16384, 16384), 1: (16384, 32741)}
    assert [e for e in up if "TRACKING_ID" in e] == ["EV_ABS:ABS_MT_TRACKING_ID:-1"] * 2 and up[-2:] == [
        "EV_KEY:BTN_TOUCH:0", gestures.SYN_REPORT]
    # turned: the shown screen's top left and bottom right corners are where the upright one's turned to
    corners = {r: _touches(gestures.emulator_fingers(gestures.parse(f"fingers 0 0 0 0 {w} {h} {w} {h}")[0][1],
                                                     screen[:4] + (r,))[0])
               for r, (w, h) in ((1, (1200, 540)), (2, (540, 1200)), (3, (1200, 540)))}
    assert corners == {1: {0: (32767, 0), 1: (0, 32767)}, 2: {0: (32767, 32767), 1: (0, 0)},
                       3: {0: (0, 32767), 1: (32767, 0)}}
    for bad in ("", SCREEN.replace("540x1200", "0x0").replace("1080x2400", "0x0"), SCREEN.replace("=0", "=?")):
        with pytest.raises(SystemExit, match="can't read the emulator's screen"):
            gestures.emulator_screen(bad)


def _emulator(monkeypatch, tmp_path, emulator=True, answer="OK"):
    """harmonify's emulator (or a real phone) behind a fake adb; returns the calls and the locks taken."""
    import contextlib
    import re

    from harmonify.agent.hmfy import harmonyos

    work = tmp_path / "work"
    (work / "screenshots").mkdir(parents=True)
    for m in (harmonyos, android):
        monkeypatch.setattr(m, "OUT", work / "screenshots")
    monkeypatch.setattr(harmonyos, "WORK", work)
    monkeypatch.chdir(work)
    monkeypatch.setattr(android, "EMULATOR", emulator)
    monkeypatch.setattr(android, "src_lock", lambda: tmp_path / "lock")
    sent, locks = [], []
    monkeypatch.setattr(android, "lock", lambda *a: locks.append(a) or contextlib.nullcontext())

    def run(*a, timeout=60):
        sent.append(a)
        if a == ("shell", gestures.SCREEN_LINE):
            return SCREEN
        if a[0] == "shell":  # on the phone's own clock (far from the computer's): its steps, their tools, frames
            phone = 10**15 + len(sent) * 10**9
            out = [f"S{k} {phone + int(k) * 10**8}" for k in re.findall(r'echo "S(\d+)', a[1])]
            out += [f"E{k} {phone + int(k) * 10**8 + 5 * 10**7}" for k in re.findall(r'echo "E(\d+)', a[1])]
            if m := re.search(r"for i in ([\d ]+); do echo \"T", a[1]):
                out += [f"T{i} {phone + 10**9 + int(i) * 12 * 10**7}" for i in m[1].split()]
            return "\n".join(out) + "\n"
        if a[0] == "pull":
            for i in range(1, gestures.MAX_FRAMES + 1):
                (tmp_path / a[2] / f"{i}.png").write_bytes(b"\x89PNG\r\n\x1a\n")
            return ""
        return answer(a) if callable(answer) else answer
    monkeypatch.setattr(android, "runner", lambda: run)
    return sent, locks


def test_a_mixed_gesture_on_the_emulator_runs_in_order_under_one_lock(monkeypatch, tmp_path, capsys):
    """A mixed gesture on the emulator runs in step order under one lock and one screen read; a burst only at the end."""
    sent, locks = _emulator(monkeypatch, tmp_path)
    prefix, steps = gestures.command(["--burst", "screenshots/p", "tap 1 2; fingers 1 2 3 4 5 6 7 8 40; wait 1ms; "
                                      "fingers 1 2 3 4 5 6 7 8 20; tap 3 4"])
    android.src_gestures(prefix, steps)
    assert len(locks) == 1 and sent.count(("shell", gestures.SCREEN_LINE)) == 1
    # each run of console calls (a fingers step) starts with fingers down and ends with every finger lifted
    said = "".join("D" if "EV_KEY:BTN_TOUCH:1" in a else "U" if "EV_KEY:BTN_TOUCH:0" in a else "m" if a[0] == "emu"
                   else "s" for a in sent[2:])
    assert re.fullmatch(r"Dm+U s Dm+U s s", " ".join(re.findall(r"Dm+U|s", said)))
    shell = [a[1] for a in sent if a[0] == "shell" and a[1] != gestures.SCREEN_LINE]
    assert ["input tap 1 2" in shell[0], "sleep 0.001" in shell[1], "input tap 3 4" in shell[2]] == [True] * 3
    assert sent[0][1] == shell[0] and sent[1] == ("shell", gestures.SCREEN_LINE) and sent[-1][0] == "pull"
    out = capsys.readouterr().out
    steps_said = [l.split()[0] + " " + l.split()[3] for l in out.splitlines() if l[:1] == "S"]
    assert steps_said == ["S1 tap", "S2 fingers", "S3 wait", "S4 fingers", "S5 tap"]
    assert "S1 +0 ms" in out and (tmp_path / "work/screenshots/p-1.png").is_file()


def test_a_mixed_gestures_times_share_one_clock(monkeypatch, tmp_path, capsys):
    """Each shell part's phone times move to the computer's clock, so the steps start at 0 and never go back."""
    _emulator(monkeypatch, tmp_path)
    android.src_gestures(*gestures.command(["--burst", "screenshots/p", "tap 1 2; fingers 1 2 3 4 5 6 7 8 300; tap 3 4"]))
    out = capsys.readouterr().out
    at = {m[1]: int(m[2]) for m in re.finditer(r"^(S\d) \+(-?\d+) ms", out, re.M)}
    assert list(at) == ["S1", "S2", "S3"] and at["S1"] == 0 and at["S1"] <= at["S2"] and at["S3"] - at["S2"] >= 300
    frames = [line for line in out.splitlines() if ".png" in line]
    assert len(frames) == gestures.BURST + gestures.LATE and all(re.search(r"\+\d+ ms$", f) for f in frames), out


def test_the_fingers_move_over_their_ms(monkeypatch):
    """The moves are spread over the step's MS, on time, the last one at its end."""
    clock, slept = [100.0], []
    monkeypatch.setattr(android, "time", SimpleNamespace(  # android's clock only, not every module's
        monotonic=lambda: clock[0], sleep=lambda s: slept.append(s) or clock.__setitem__(0, clock[0] + s)))
    (_, a), = gestures.parse("fingers 1 2 3 4 5 6 7 8 200")
    calls = gestures.emulator_fingers(a, gestures.emulator_screen(SCREEN))
    android._emulator_fingers(lambda *x: "OK", calls, a[-1])
    moves = len(calls) - 2
    assert len(slept) == moves + 1 and slept[0] == 0 and all(s > 0 for s in slept[1:])
    assert sum(slept) == pytest.approx(0.2)


def test_only_a_real_refusal_is_marked_in_the_log(tmp_path):
    """hmfy's exit marks a two-finger gesture a real Android phone refused; one the emulator failed isn't a refusal."""
    from harmonify.agent.hmfy import verdicts
    from harmonify.migration import layout

    data = tmp_path / layout.DATA
    (data / "records").mkdir(parents=True)
    code = """if True:
        import contextlib, sys
        from pathlib import Path
        import harmonify.agent.hmfy.__main__ as hmfy
        from harmonify.agent.hmfy import android, gestures, verdicts
        verdicts.DATA, hmfy.MAILBOX = Path(sys.argv[1]), None
        android.lock, android.src_lock = lambda *a: contextlib.nullcontext(), lambda: Path(sys.argv[1]) / "lock"
        android.runner = lambda: lambda *a, **k: sys.argv[2] if a == ("shell", gestures.SCREEN_LINE) else "KO: no"
        for emulator in (False, True):
            android.EMULATOR = emulator
            try:
                hmfy.main(["src-gestures", "fingers 1 2 3 4 5 6 7 8"])
            except SystemExit:
                pass
            else:
                sys.exit("hmfy main didn't exit")
    """
    r = subprocess.run([sys.executable, "-I", "-c", code, str(data), SCREEN], capture_output=True, text=True,
                       timeout=60)
    assert r.returncode == 0, r.stdout + r.stderr
    log = [json.loads(line) for line in (data / "records" / verdicts.LOG).read_text(encoding="utf-8").splitlines()]
    assert [e.get("refused") for e in log] == ["fingers", None] and all(e["cmd"] == "src-gestures" for e in log)


@pytest.mark.parametrize("fail", ["KO: bad event", KeyboardInterrupt])
def test_the_fingers_are_always_lifted(monkeypatch, tmp_path, fail):
    def answer(a):
        if a[3] != "EV_ABS:ABS_MT_SLOT:0" or "EV_ABS:ABS_MT_TRACKING_ID:1" in a:  # the down and the lift
            return "OK"
        if isinstance(fail, str):
            return fail
        raise fail
    sent, _ = _emulator(monkeypatch, tmp_path, answer=answer)
    with pytest.raises(SystemExit if isinstance(fail, str) else fail):
        android.src_gestures(None, gestures.parse("fingers 1 2 3 4 5 6 7 8 100"))
    emu = [a for a in sent if a[0] == "emu"]
    assert len(emu) == 3 and list(emu[-1][3:]) == ["EV_ABS:ABS_MT_SLOT:0", "EV_ABS:ABS_MT_TRACKING_ID:-1",
                                                   "EV_ABS:ABS_MT_SLOT:1", "EV_ABS:ABS_MT_TRACKING_ID:-1",
                                                   "EV_KEY:BTN_TOUCH:0", gestures.SYN_REPORT]


def test_nothing_touches_the_device_before_a_refusal(monkeypatch, tmp_path):
    """A prefix outside screenshots/ and a fingers step on another Android device are refused before any call."""
    sent, _ = _emulator(monkeypatch, tmp_path)
    with pytest.raises(SystemExit, match="refused: /etc/x"):
        android.src_gestures(*gestures.command(["--burst", "/etc/x", "tap 1 2; fingers 1 2 3 4 5 6 7 8"]))
    assert sent == []
    sent, _ = _emulator(monkeypatch, tmp_path / "phone", emulator=False)
    with pytest.raises(SystemExit) as e:
        android.src_gestures(None, gestures.parse("tap 1 2; fingers 1 2 3 4 5 6 7 8"))
    assert str(e.value.code) == gestures.FINGERS_ANDROID and sent == []
