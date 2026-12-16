import pytest

from harmonify.agent.hmfy import android, gestures

INTENT = "-a android.intent.action.MAIN -c android.intent.category.LAUNCHER"


def test_src_launch_and_the_burst_launch_use_the_launcher_intent(monkeypatch):
    """Android resumes a task on a later start only when its root intent is the launcher's."""
    calls = []
    monkeypatch.setattr(android, "adb", lambda *a, **k: calls.append(a) or (
        "com.x/.Main\n" if "query-activities" in a else "123" if "pidof" in a
        else "Status: ok\n" if a[-1].startswith("am start -W") else ""))
    monkeypatch.setattr(android.time, "sleep", lambda s: None)
    android.src_launch("com.x")
    assert ("shell", f"am start -W {INTENT} -n com.x/.Main") in calls
    line = gestures.android_line(gestures.parse("launch; burst"), "com.x/.Main")
    assert f"am start {INTENT} -n com.x/.Main" in line


CRASH = """--------- beginning of crash
10-31 09:11:00.000  1200  1200 E AndroidRuntime: FATAL EXCEPTION: main
10-31 09:11:00.000  1200  1200 E AndroidRuntime: Process: com.x, PID: 1200
10-31 09:11:00.000  1200  1200 E AndroidRuntime: java.lang.IllegalStateException: an older crash
10-31 09:12:01.100  4321  4321 E AndroidRuntime: FATAL EXCEPTION: main
10-31 09:12:01.100  4321  4321 E AndroidRuntime: Process: com.x, PID: 4321
10-31 09:12:01.100  4321  4321 E AndroidRuntime: java.lang.RuntimeException: Unable to create application com.x.App
10-31 09:12:01.100  4321  4321 E AndroidRuntime: \tat android.app.ActivityThread.handleBindApplication(A.java:1)
10-31 09:12:01.100  4321  4321 E AndroidRuntime: Caused by: java.lang.UnsupportedOperationException: MMKV 2.0+ requires 64-bit App
"""


def test_src_launch_says_when_the_app_closed_right_after_starting(monkeypatch, capsys):
    """am start says "Status: ok" even when the app dies in Application.onCreate: the launch checks the app's process
    and shows the crash, so the previous app left on the screen is never taken for this one."""
    calls = []

    def adb(*a, **k):
        calls.append(a)
        if a[-1].startswith("am start -W"):
            return "Status: ok\nActivity: com.x/.Main\n"
        return {"query-activities": "com.x/.Main\n", "-d": CRASH}.get(next((w for w in a if w in ("query-activities",
                                                                                              "-d")), ""), "")

    monkeypatch.setattr(android, "adb", adb)
    monkeypatch.setattr(android.time, "sleep", lambda s: None)
    with pytest.raises(SystemExit, match="com.x isn't running"):
        android.src_launch("com.x")
    out = capsys.readouterr().out
    assert "com.x closed right after it started" in out and "MMKV 2.0+ requires 64-bit App" in out
    assert "handleBindApplication" not in out and "an older crash" not in out  # the last crash, no stack frames
    assert calls.index(("logcat", "-b", "crash", "-c")) < calls.index(("shell", f"am start -W {INTENT} -n com.x/.Main"))


def test_an_app_in_its_own_named_process_runs_unless_its_crash_is_logged(monkeypatch):
    """pidof matches only the exact name: an android:process `com.x:ui` launcher is a running app, but a `com.x:svc`
    still alive beside a main process that crashed is not."""
    monkeypatch.setattr(android.time, "sleep", lambda s: None)
    ps = "NAME\ninit\ncom.x:ui\ncom.xy\n"
    assert android.closed_after_start(lambda *a: ps if "ps" in a[-1] else "", "com.x") == ""
    assert "closed right after" in android.closed_after_start(lambda *a: "com.xy com.x.other" if "ps" in a[-1] else "",
                                                              "com.x")
    crashed = android.closed_after_start(lambda *a: ps if "ps" in a[-1] else CRASH if "-d" in a else "", "com.x")
    assert "closed right after" in crashed and "MMKV" in crashed


def test_src_stop_app_needs_the_original_package(monkeypatch):
    monkeypatch.setattr(android, "adb", lambda *a, **k: pytest.fail("no device call"))
    for bad in ("", "com.x; reboot"):
        monkeypatch.setattr(android, "SOURCE_PACKAGE", bad)
        with pytest.raises(SystemExit, match="^refused: this migration's original app isn't installed"):
            android.src_stop_app()
