import json
import re
import subprocess
import sys
from contextlib import nullcontext

import pytest

from harmonify.agent.hmfy import android, harmonyos, starts, verdicts
from harmonify.migration import features
from test_hmfy_text import decode, strip


def test_harmonyos_start_is_pinned_and_quotes_values():
    s = starts.parse(["--ability", "ViewAbility", "--uri", "x://a?b=$(id)", "--string", "k", "it's \"v\""], "harmonyos")
    line = starts.harmonyos_line(s, "com.app")
    assert "aa start -b com.app -a ViewAbility" in line and '-U "$u"' in line and '--ps k "$v1"' in line
    assert decode(line) == ["x://a?b=$(id)", "it's \"v\""] and "$(id)" not in strip(line)
    assert "-a EntryAbility" in starts.harmonyos_line(starts.parse([], "harmonyos"), "com.app")


def test_android_start_forms_stay_inside_the_original():
    pkg, launcher = "com.orig", "com.orig/.Main"
    assert starts.android_line(starts.parse(["--string", "k", "v"], "android"), pkg, launcher).count(
        "-a android.intent.action.MAIN -c android.intent.category.LAUNCHER -n \"$c\"") == 1  # resume keeps extras
    line = starts.android_line(starts.parse(["--activity", ".Outer$Inner"], "android"), pkg, launcher)
    assert '-n "$c"' in line and "com.orig/.Outer$Inner" in decode(line) and "$Inner" not in strip(line)
    assert " -p com.orig " in starts.android_line(starts.parse(["--uri", "x://y"], "android"), pkg, launcher) + " "


@pytest.mark.parametrize("a,phone,why", [
    (["--package", "com.other"], "android", "usage"),
    (["--string", "k", "-v"], "harmonyos", "start with -"),
    (["--uri", "x://" + "a" * 6000], "android", "6000 bytes"),
    (["--int", "k", "1.5"], "harmonyos", "usage"),
    (["--activity", "a b"], "android", "usage"),
    (["--uri", "-x://y"], "harmonyos", "URI can't start with -"),
    (["--int", "k", "2147483648"], "harmonyos", "at most 2147483647"),
    (["--int", "k", "2147483648"], "android", "at most 2147483647"),
    (["--uri", "file:///data/a.txt"], "harmonyos", "file: links aren't opened; .*hmfy put-file"),
    (["--uri", "file:///data/a.txt"], "android", "file: links aren't opened; .*hmfy src-put-file"),
    (["--uri", "CONTENT://media/external/1"], "harmonyos", "CONTENT: links aren't opened; .*hmfy put-file"),
    (["--uri", "CONTENT://media/external/1"], "android", "CONTENT: links aren't opened; .*hmfy src-put-file"),
    (["--uri", "DataShare:///x"], "harmonyos", "DataShare: links aren't opened; .*hmfy put-file"),
    (["--uri", "DataShare:///x"], "android", "DataShare: links aren't opened; .*hmfy src-put-file")])
def test_start_refuses_before_any_device_call(a, phone, why):
    with pytest.raises(SystemExit, match=why):
        starts.parse(a, phone)


def test_src_start_refuses_without_the_original(monkeypatch):
    monkeypatch.setattr(android, "adb", lambda *a, **k: pytest.fail("no device call"))
    monkeypatch.setattr(android, "SOURCE_PACKAGE", "")
    with pytest.raises(SystemExit, match="^refused: this migration's original app isn't installed"):
        android.src_start([])


def test_src_start_with_no_target_starts_the_launcher_activity(monkeypatch):
    calls = []
    monkeypatch.setattr(android, "SOURCE_PACKAGE", "com.orig")
    monkeypatch.setattr(android, "_launcher", lambda pkg: calls.append(pkg) or f"{pkg}/.Main")
    monkeypatch.setattr(android, "adb", lambda *a, **k: calls.append(a) or "Status: ok")
    monkeypatch.setattr(android, "closed_after_start", lambda adb, pkg: "")
    android.src_start([])
    start = calls[2][1]  # after the crash log's clear
    assert calls[0] == "com.orig" and "am start -W -a android.intent.action.MAIN" in start
    assert "android.intent.category.LAUNCHER -n \"$c\"" in start
    assert decode(start) == ["com.orig/.Main"]


def test_the_log_hides_uris_and_string_values():
    assert verdicts._logged_args("src-start", ["--uri", "x://s", "--string", "k", "secret", "--int", "n", "3",
                                                        "--int", "n", "oops"]) == [
        "--uri", "<text>", "--string", "k", "<text>", "--int", "n", "3", "--int", "n", "<text>"]



# am and aa answers seen on the phones (HUAWEI STK-L21, Android 10; HarmonyOS emulator), trimmed
AM_COLD = ("Starting: Intent { act=android.intent.action.VIEW dat=vnd.youtube:x }\nStatus: ok\nLaunchState: COLD\n"
           "Activity: com.orig/org.schabi.newpipe.RouterActivity\nTotalTime: 425\nComplete")
AM_BACK = ("Starting: Intent { act=android.intent.action.MAIN cat=[android.intent.category.LAUNCHER] cmp=com.orig/.Main }\n"
           "Warning: Activity not started, intent has been delivered to currently running top-most instance.\n"
           "Status: ok\nLaunchState: UNKNOWN (0)\nActivity: com.orig/.Main\nComplete")
AM_ERROR_IN_LINK = ("Starting: Intent { act=android.intent.action.VIEW dat=myapp://orders/PaymentError }\nStatus: ok\n"
                    "Activity: com.orig/.ErrorReportActivity\nComplete")
AM_CHOOSER = ("Starting: Intent { act=android.intent.action.VIEW dat=vnd.youtube:x }\nStatus: ok\n"
              "Activity: com.huawei.android.internal.app/.HwResolverActivity\nComplete")
AM_BROWSER = ("Starting: Intent { act=android.intent.action.VIEW dat=https://example.com/... }\nStatus: ok\n"
              "Activity: com.android.chrome/org.chromium.chrome.browser.ChromeTabbedActivity\nComplete")
AM_NO_APP = ("Starting: Intent { act=android.intent.action.VIEW dat=nohandler://x }\n"
             "Error: Activity not started, unable to resolve Intent { act=android.intent.action.VIEW dat=nohandler://x }")
AM_FRONT = ("Starting: Intent { act=android.intent.action.VIEW dat=https://example.com/... }\n"
            "Warning: Activity not started, its current task has been brought to the front\nStatus: ok\n"
            "LaunchState: UNKNOWN (0)\nComplete")  # no Activity: line; dumpsys names the activity in front
CHROME_IN_FRONT = ("    mResumedActivity: ActivityRecord{43b06 u0 "
                   "com.android.chrome/org.chromium.chrome.browser.ChromeTabbedActivity t768}")
AM_PERMISSION = ("Starting: Intent { act=android.intent.action.MAIN cat=[android.intent.category.LAUNCHER] cmp=com.orig/.Main }\n"
                 "Status: ok\nLaunchState: COLD\nActivity: com.google.android.permissioncontroller/"
                 "com.android.permissioncontroller.permission.ui.GrantPermissionsActivity\nComplete")  # Android 17
AM_OWN_RESOLVER = "Starting: Intent { dat=myapp://a }\nStatus: ok\nActivity: com.orig/.links.DeepLinkResolverActivity\nComplete"
AM_TIMEOUT = ("Starting: Intent { act=android.intent.action.VIEW dat=vnd.youtube:x }\nStatus: timeout\n"
              "Activity: com.android.chrome/com.google.android.apps.chrome.IntentDispatcher\nComplete")  # NewPipe in front
ORIG_IN_FRONT = "    mResumedActivity: ActivityRecord{43b07 u0 com.orig/org.schabi.newpipe.RouterActivity t769}"
AM_FORGED = ("Starting: Intent { act=android.intent.action.VIEW dat=nohandler:\nStatus: ok\nActivity: com.orig/.Main }\n"
             "Error: Activity not started, unable to resolve Intent { act=android.intent.action.VIEW dat=nohandler:\n"
             "Status: ok\nActivity: com.orig/.Main }")  # nohandler:%0AStatus:%20ok%0AActivity:%20com.orig/.Main, decoded
ORIG_CRASH = ("10-31 09:12:01.100  4321  4321 E AndroidRuntime: Process: com.orig, PID: 4321\n"
              "10-31 09:12:01.100  4321  4321 E AndroidRuntime: java.lang.RuntimeException: boom")
ORIG_NATIVE_CRASH = ("10-31 09:12:01.200  5678  5678 F DEBUG   : pid: 4321, tid: 4321, name: com.orig  >>> com.orig <<<\n"
                     "10-31 09:12:01.200  5678  5678 F DEBUG   : signal 11 (SIGSEGV), code 1 (SEGV_MAPERR), fault addr 0x0")
ADB_GONE = "adb.exe: device offline"
AA_OK = "start ability successfully."
AA_NO_APP = ("error: failed to start ability.\nError Code:10103101  Error Message:Failed to find a matching "
             "application for implicit launch.")


@pytest.mark.parametrize("phone", ["harmonyos", "android"])
def test_open_uri_lets_the_system_pick_the_app(phone):
    uri = "myapp://share?id=7&t=$(id)'\"ünï"
    line = starts.open_uri_line(starts.parse_uri([uri], phone), phone)
    assert decode(line) == [uri] and "$(id)" not in strip(line)
    assert not {"-b", "-n", "-p"} & set(strip(line).split())  # no app named: the system picks it
    if phone == "harmonyos":  # a tapped link reaches only an app that declares itself browsable
        assert strip(line).endswith('aa start -A ohos.want.action.viewData -e entity.system.browsable -U "$u"')
    else:
        assert strip(line).endswith('am start -W -a android.intent.action.VIEW -d "$u"')


@pytest.mark.parametrize("uri,why", [
    ("Content://media/external/1", "Content: links aren't opened"),
    ("example.com/x", "needs a scheme"),
    ("-U", "needs a scheme"),
    ("192.168.1.1:8080/x", "needs a scheme"),
    ("12:30", "needs a scheme"),
    ("myapp://a\u00a0b", "whitespace"),
    ("myapp://a\nb", "control characters"),
    ("myapp://" + "a" * 5993, "more than 6000 bytes"),
    ("myapp://a\ud800", "not valid UTF-8")])
def test_open_uri_refuses(uri, why):
    with pytest.raises(SystemExit, match=why):
        starts.parse_uri([uri], "android")
    assert starts.parse_uri(["myapp://" + "a" * 5992], "android")  # exactly the budget is taken


@pytest.mark.parametrize("uri", ["my_app://open", "2gis://x", "vnd.youtube:x", "com.app+v2-beta://y"])
def test_open_uri_takes_the_schemes_apps_really_declare(uri):
    assert starts.parse_uri([uri], "android") == uri


@pytest.mark.parametrize("uri", ["my_app://open", "2gis://x", "_x://y"])
def test_open_uri_refuses_on_harmonyos_what_it_does_not_read_as_a_scheme(uri):
    """Seen on a PLR-AL30: aa answers success for these and the phone offers unrelated apps; my-app:// finds no app."""
    with pytest.raises(SystemExit, match="HarmonyOS doesn't read") as e:
        starts.parse_uri([uri], "harmonyos")
    verdict = re.search(r'"blocked: (.+)"', str(e.value.code))[1]  # the verdict it suggests is one hmfy verdict takes
    assert features.blocked_category(verdict) == ("tool", "open-uri")
    assert starts.parse_uri(["vnd.youtube:x"], "harmonyos") == "vnd.youtube:x"


def test_hmfy_dispatches_forwards_and_refuses_open_uri_before_any_device_call():
    """Through hmfy's own main in a child process (its import narrows the environment)."""
    code = """if True:
        import json
        import harmonify.agent.hmfy.__main__ as m
        from harmonify.agent.hmfy import android, harmonyos
        harmonyos.hdc = android.adb = lambda *a, **k: print("DEVICE CALL")
        android.SOURCE_PACKAGE = "com.orig"
        got = {}
        for argv in (["open-uri"], ["src-open-uri"], ["open-uri", "FILE:///a"], ["src-open-uri", "file:///a"],
                     ["src-open-uri", "x://a", "b"]):
            try:
                m.main(argv)
            except SystemExit as e:
                got[" ".join(argv)] = str(e.code)
        sent = []
        m.MAILBOX, m.forward = "box", lambda argv: sent.append(argv) or exit(0)
        for argv in (["open-uri", "x://a"], ["src-open-uri", "x://a"]):
            try:
                m.main(argv)
            except SystemExit:
                pass
        print(json.dumps([got, sent]))
    """
    r = subprocess.run([sys.executable, "-I", "-c", code], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0 and "DEVICE CALL" not in r.stdout, r.stdout + r.stderr
    got, sent = json.loads(r.stdout.splitlines()[-1])
    assert got == {
        "open-uri": "usage: hmfy open-uri URI",
        "src-open-uri": "usage: hmfy src-open-uri URI",
        "open-uri FILE:///a": "refused: FILE: links aren't opened; open a file the way a user does: hmfy put-file, "
                              "then the Files app",
        "src-open-uri file:///a": "refused: file: links aren't opened; open a file the way a user does: "
                                  "hmfy src-put-file, then the Files app",
        "src-open-uri x://a b": "usage: hmfy src-open-uri URI"}
    assert sent == [["open-uri", "x://a"], ["src-open-uri", "x://a"]]  # a sandboxed AI tool's call reaches the phone


def test_src_open_uri_refuses_without_the_original(monkeypatch):
    monkeypatch.setattr(android, "adb", lambda *a, **k: pytest.fail("no device call"))
    monkeypatch.setattr(android, "SOURCE_PACKAGE", "")
    with pytest.raises(SystemExit, match="^refused: this migration's original app isn't installed"):
        android.src_open_uri(["myapp://a"])


@pytest.mark.parametrize("out,ok,checked,says", [
    (AM_COLD, True, True, ""),
    (AM_BACK, True, True, ""),
    (AM_ERROR_IN_LINK, True, True, ""),
    (AM_CHOOSER, True, False, "choose-an-app dialog is open: pick the original app with Just once"),
    (AM_BROWSER, True, False, "com.android.chrome is in front, not the original app (com.orig)"),
    (AM_FRONT, True, False, "com.android.chrome is in front, not the original app (com.orig)"),
    (AM_PERMISSION, True, False, "may be a dialog of the original"),
    (AM_OWN_RESOLVER, True, True, ""),
    (AM_TIMEOUT, True, True, ""),
    (AM_NO_APP, False, False, "am didn't answer Status: ok"),
    (AM_FORGED, False, False, "am didn't answer Status: ok"),
    (ADB_GONE, False, False, "am didn't answer Status: ok")])
def test_src_open_uri_reads_ams_own_result(monkeypatch, capsys, out, ok, checked, says):
    crash_checks = []
    monkeypatch.setattr(android, "SOURCE_PACKAGE", "com.orig")
    monkeypatch.setattr(android, "adb", lambda *a, **k: "" if a[0] != "shell"
                        else (ORIG_IN_FRONT if out == AM_TIMEOUT else CHROME_IN_FRONT) if a[1].startswith("dumpsys")
                        else out)
    monkeypatch.setattr(android, "closed_after_start", lambda adb, pkg: crash_checks.append(pkg) or "")
    monkeypatch.setattr(android.time, "sleep", lambda s: None)
    if ok:
        android.src_open_uri(["myapp://a"])
    else:
        with pytest.raises(SystemExit, match="src-open-uri failed"):
            android.src_open_uri(["myapp://a"])
    printed = capsys.readouterr().out
    assert crash_checks == (["com.orig"] if checked else []) and says in printed
    if out in (AM_OWN_RESOLVER, AM_TIMEOUT):  # the original opened: nothing to say, least of all a chooser
        assert "choose-an-app" not in printed and "in front" not in printed


@pytest.mark.parametrize("log,says", [(ORIG_CRASH, "boom"), (ORIG_NATIVE_CRASH, "SIGSEGV")])
def test_src_open_uri_fails_on_a_crash_of_the_original_behind_another_activity(monkeypatch, capsys, log, says):
    """am names what is in front: a crash of the original, Java or native, fails the command even when that is
    another app."""
    monkeypatch.setattr(android, "SOURCE_PACKAGE", "com.orig")
    monkeypatch.setattr(android, "adb", lambda *a, **k: {"shell": AM_PERMISSION, "logcat": log if "-d" in a
                                                         else ""}[a[0]])
    monkeypatch.setattr(android.time, "sleep", lambda s: None)
    with pytest.raises(SystemExit, match="src-open-uri failed"):
        android.src_open_uri(["myapp://a"])
    assert "com.orig crashed after the start" in (out := capsys.readouterr().out) and says in out


def test_src_open_uri_with_nothing_named_in_front_is_no_failure(monkeypatch, capsys):
    """No Activity: line and an empty dumpsys say nothing about the original: it need not be running."""
    monkeypatch.setattr(android, "SOURCE_PACKAGE", "com.orig")
    monkeypatch.setattr(android, "adb", lambda *a, **k: AM_FRONT if a[0] == "shell" and a[1].startswith("u=") else "")
    monkeypatch.setattr(android, "closed_after_start", lambda adb, pkg: pytest.fail("the original need not run"))
    monkeypatch.setattr(android.time, "sleep", lambda s: None)
    android.src_open_uri(["myapp://a"])


@pytest.mark.parametrize("answer", [AM_PERMISSION, AM_FRONT, AM_TIMEOUT])
@pytest.mark.parametrize("command", ["src-launch", "src-start"])
def test_a_start_of_the_original_always_checks_it_still_runs(monkeypatch, capsys, command, answer):
    """These starts name the original, so what am says is in front (its permission dialog, the launcher after a crash)
    never excuses it: with no process of it the command fails and shows why."""
    monkeypatch.setattr(android, "SOURCE_PACKAGE", "com.orig")
    monkeypatch.setattr(android, "_launcher", lambda pkg: f"{pkg}/.Main")
    monkeypatch.setattr(android, "adb", lambda *a, **k: answer if "am start -W" in a[-1] else "")
    monkeypatch.setattr(android.time, "sleep", lambda s: None)
    with pytest.raises(SystemExit, match="com.orig isn't running"):
        android.src_launch("com.orig") if command == "src-launch" else android.src_start([])
    assert "com.orig closed right after it started" in capsys.readouterr().out


@pytest.mark.parametrize("command", ["src-launch", "src-start"])
def test_a_start_am_refused_says_so_and_not_that_the_app_closed(monkeypatch, capsys, command):
    monkeypatch.setattr(android, "SOURCE_PACKAGE", "com.orig")
    monkeypatch.setattr(android, "_launcher", lambda pkg: f"{pkg}/.Main")
    monkeypatch.setattr(android, "adb", lambda *a, **k: "Error: Activity class {com.orig/.Main} does not exist.")
    with pytest.raises(SystemExit) as e:
        android.src_launch("com.orig") if command == "src-launch" else android.src_start([])
    assert e.value.code == 1 and "am didn't answer" in capsys.readouterr().out


def test_src_open_uri_reports_a_crash_of_the_original(monkeypatch, capsys):
    monkeypatch.setattr(android, "SOURCE_PACKAGE", "com.orig")
    monkeypatch.setattr(android, "adb", lambda *a, **k: AM_COLD if a[0] == "shell" else "")
    monkeypatch.setattr(android, "closed_after_start", lambda adb, pkg: f"{pkg} closed right after it started")
    with pytest.raises(SystemExit, match="src-open-uri failed"):
        android.src_open_uri(["vnd.youtube:x"])
    assert "com.orig closed right after it started" in capsys.readouterr().out


# aa dump -l on a BRA-AL00 (HarmonyOS 7.0.0.109) after open-uri 'https://example.com', trimmed
AA_BROWSER_IN_FRONT = ("User ID #100\n  current mission lists:{\n    Mission ID #447  mission name "
                       "#[#com.huawei.hmos.browser:entry:MainAbility]  lockedState #0  mission affinity #[]\n"
                       "        bundle name [com.huawei.hmos.browser]\n        state #FOREGROUND  start time [536470643]")


@pytest.mark.parametrize("front,says", [("com.huawei.hmos.browser", True), ("com.orig.hm", False)])
def test_open_uri_says_when_another_app_than_this_one_is_in_front(monkeypatch, capsys, front, says):
    monkeypatch.setattr(harmonyos, "BUNDLE", "com.orig.hm")
    monkeypatch.setattr(harmonyos, "hdc", lambda *a, **k: AA_BROWSER_IN_FRONT.replace("com.huawei.hmos.browser", front)
                        if a[-1] == "aa dump -l" else AA_OK)
    monkeypatch.setattr(harmonyos, "lock", lambda *a, **k: nullcontext())
    monkeypatch.setattr(harmonyos, "hm_lock", lambda: "hm.lock")
    monkeypatch.setattr(harmonyos.time, "sleep", lambda s: None)
    harmonyos.open_uri(["https://example.com"])
    assert ("com.huawei.hmos.browser is in front, not this app (com.orig.hm)" in capsys.readouterr().out) == says


@pytest.mark.parametrize("out,ok", [(AA_OK, True), (AA_NO_APP, False), ("[Fail]ExecuteCommand need connect-key", False)])
def test_open_uri_reads_aas_own_result(monkeypatch, capsys, out, ok):
    monkeypatch.setattr(harmonyos, "hdc", lambda *a, **k: out)
    monkeypatch.setattr(harmonyos, "lock", lambda *a, **k: nullcontext())
    monkeypatch.setattr(harmonyos, "hm_lock", lambda: "hm.lock")
    monkeypatch.setattr(harmonyos.time, "sleep", lambda s: None)
    if ok:
        harmonyos.open_uri(["https://example.com"])
    else:
        with pytest.raises(SystemExit):
            harmonyos.open_uri(["nohandler://x"])
    assert ("close the phone's \"no app available\" dialog with hmfy back" in capsys.readouterr().out) == (
        out == AA_NO_APP)


def test_the_log_hides_the_link():
    assert verdicts._logged_args("src-open-uri", ["myapp://a?token=secret"]) == ["<text>"]
