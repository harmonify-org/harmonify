"""`hmfy trigger-work`: the app's scheduled work started on demand. The hilog lines are from a Mate 90
(CMM-AL00, 7.0.0.115) with a migrated app whose background refresh is a WorkScheduler extension."""

import json

from harmonify.agent.hmfy import harmonyos, verdicts
from harmonify.migration import features
from harmonify.toolchain import json5

B = "com.example.harmonify.p2"

MODULE = """{
  "module": {
    "name": "entry", // a comment
    "extensionAbilities": [
      { "name": "FeedRefreshWork", "srcEntry": "./ets/workscheduler/FeedRefreshWork.ets", "type": "workScheduler" },
      { "name": "WidgetFormAbility", "type": "form" },
      { "name": "bad name; reboot", 'type': 'workScheduler', },
    ],
  }
}"""

HILOG = f"""\
12-08 16:47:31.189 14088 14088 W A00000/{B}/App: DEBUG background refresh scheduled
12-08 16:47:38.983 15438 15438 W A00000/ple.harmonify.p2:workScheduler/App: DEBUG background refresh start
12-08 16:47:40.192 15438 15438 W A00000/ple.harmonify.p2:workScheduler/App: DEBUG background refresh done
12-08 16:48:09.589  1073  1097 E C01712/resource_schedule_service/WORK_SCHEDULER: [DumpCheckIdeWorkToRun:782]ideDebugList is empty, please add one work
12-08 16:51:00.064 16311 16311 W A00000/ple.harmonify.p2:workScheduler/App: DEBUG background refresh start
12-08 16:51:00.100 16311 16400 I C015B0/ple.harmonify.p2:workScheduler/NETSTACK: a request
12-08 16:51:00.200 15438 15438 I C01317/ple.harmonify.p2:workScheduler/AppKit: the earlier start's process, still alive
12-08 16:51:00.300 17000 17000 W A00000/other.harmonify.p2:workScheduler/App: another app's work
12-08 16:51:02.038 16311 16311 W A00000/ple.harmonify.p2:workScheduler/App: DEBUG background refresh done
""".splitlines()


def test_a_modules_scheduled_work_is_read_from_its_extensions(tmp_path, monkeypatch):
    assert json5.extension_names(MODULE, "workScheduler") == ["FeedRefreshWork", "bad name; reboot"]
    assert json5.extension_names(MODULE, "form") == ["WidgetFormAbility"]
    assert json5.extension_names('{"module": {}}', "workScheduler") == json5.extension_names("{", "workScheduler") == []
    app = tmp_path / "app"
    _modules(app, {"./products/phone": "", "./features/sync": MODULE, "../outside": MODULE.replace("Feed", "Out")})
    monkeypatch.setattr(harmonyos, "APP", app)
    # a name that isn't one never reaches the phone's shell; a folder outside the project is never read
    assert harmonyos.scheduled_work() == ["FeedRefreshWork"]


def _modules(app, modules):
    """`app` a project whose build-profile.json5 names `modules` ({srcPath: its module.json5}), in Huawei's layered
    layout or not."""
    app.mkdir(parents=True, exist_ok=True)
    (app / "build-profile.json5").write_text(json.dumps({"modules": [{"name": f"m{i}", "srcPath": p}
                                                                      for i, p in enumerate(modules)]}))
    for path, text in modules.items():
        (app / path / "src/main").mkdir(parents=True)
        (app / path / "src/main/module.json5").write_text(text or '{"module": {"name": "phone"}}', encoding="utf-8")



def test_a_lost_phone_is_an_answer_not_a_traceback(monkeypatch):
    from contextlib import nullcontext

    import pytest

    lost = "[Fail]ExecuteCommand need connect-key"  # hdc's answer with the phone unplugged
    monkeypatch.setattr(harmonyos, "hdc", lambda *a, **k: lost)
    monkeypatch.setattr(harmonyos, "scheduled_work", lambda: ["FeedRefreshWork"])
    monkeypatch.setattr(harmonyos, "_bundle", lambda: B)
    monkeypatch.setattr(harmonyos, "lock", lambda *a, **k: nullcontext())
    monkeypatch.setattr(harmonyos, "hm_lock", lambda: "hm.lock")
    with pytest.raises(SystemExit) as e:  # hmfy's main logs a SystemExit and asks harmonify about the phone
        harmonyos.trigger_work(["FeedRefreshWork"])
    assert lost in str(e.value.code)


REUSED = """\
12-08 18:14:58.883 41866 41866 W A00000/ple.harmonify.p2:workScheduler/App: DEBUG background refresh start
12-08 18:15:00.412 41866 41866 W A00000/ple.harmonify.p2:workScheduler/App: DEBUG background refresh done
12-08 18:16:58.720 41866 41866 W A00000/ple.harmonify.p2:workScheduler/App: DEBUG background refresh start
12-08 18:17:00.084 41866 41866 W A00000/ple.harmonify.p2:workScheduler/App: DEBUG background refresh done
""".splitlines()


def test_a_start_is_a_work_process_that_logs_since():
    pid, mine, unscheduled = harmonyos.work_lines(HILOG, B, "12-08 16:50:55")
    assert pid == "16311" and len(mine) == 3 and not unscheduled  # one start's process, not another app's work
    assert harmonyos.work_lines(HILOG, B, "12-08 16:48:05") == ("16311", mine, True)
    assert harmonyos.work_lines(HILOG[:4], B, "12-08 16:48:05") == ("", [], True)  # the app hasn't scheduled it
    assert harmonyos.work_lines(HILOG, B, "12-08 16:52:00") == ("", [], False)
    # the system started the work again in its live process, two minutes after the first start
    assert harmonyos.work_lines(REUSED, B, "12-08 18:16:57") == ("41866", REUSED[2:], False)
    # a start asked for while the first one still ran: the system ignored it, and those lines are the first one's
    assert harmonyos.work_lines(REUSED[:2], B, "12-08 18:14:59") == ("", [], False)


def _setup(tmp_path, monkeypatch, log):
    data = tmp_path / "harmonify-data"
    (data / "records").mkdir(parents=True)
    monkeypatch.setattr(verdicts, "DATA", data)
    with features.edit(data) as d:
        features.add(d, "Background refresh", "list", 1)
        features.add(d, "Settings: dark mode", "list", 1)
    (data / "records" / "run.jsonl").write_text(json.dumps({"t": "2026-10-29T10:00:00Z", "type": "run-start"}),
                                                encoding="utf-8")
    (data / "records" / verdicts.LOG).write_text("".join(json.dumps(e) + "\n" for e in log), encoding="utf-8")
    return data


def test_a_works_after_trigger_work_says_the_timing_wasnt_checked(tmp_path, monkeypatch):
    def line(second, cmd, args=(), ok=True):
        return {"t": f"2026-10-29T10:00:{second:02d}.000Z", "cmd": cmd, "args": list(args), "phone": "harmonyos",
                "ok": ok}

    looked = [line(1, "install"), line(2, "ui")]
    start = line(3, "trigger-work", ["FeedRefreshWork"])
    for n, (log, given, noted) in enumerate((
            ([], ["L001"], set()),
            ([start, line(4, "ui")], ["L001"], {"L001"}),
            ([line(3, "trigger-work"), line(4, "ui")], ["L001"], set()),  # the listing starts nothing
            ([line(3, "trigger-work", ["FeedRefreshWork"], ok=False), line(4, "ui")], ["L001"], set()),  # didn't start
            ([start, line(4, "verdict", ["L002", "works"]), line(5, "ui")], ["L001"], set()),  # another row had it
            ([start, line(4, "ui")], ["L001,L002"], set()))):  # a batch can't say which row the work is
        data = _setup(tmp_path / str(n), monkeypatch, looked + log)
        verdicts.verdict_cmd([*given, "works"])
        rows = features.load(data)["rows"]
        assert {r["id"] for r in rows if features.triggered(r)} == noted, n
    row = next(r for r in rows if r["id"] == "L001")  # the last case's: a note, then the row checked again
    row["verdicts"][-1]["triggered"] = True
    row["verdicts"].append({"result": "works", "reason": ""})  # a later check again keeps the note
    assert features.triggered(row)
    row["verdicts"] += [{"result": "differs", "reason": "x"}, {"result": "works", "reason": ""}]
    assert not features.triggered(row)  # a differs in between: the plain works after it wasn't started by hmfy


# `hmfy src-trigger-work`: the original's scheduled jobs on the Android device. From Feeder (F-Droid 4191) on
# harmonify's emulator image (android-36 google_apis), `dumpsys jobscheduler com.nononsenseapps.feeder`.
JOBS = """\
Registered 190 jobs:
  JOB #u0a214/2: cb4ae3f com.nononsenseapps.feeder/.background.FeederJobService
    u0a214 tag=*job*r/com.nononsenseapps.feeder/.background.FeederJobService
    Source: uid=u0a214 user=0 pkg=com.nononsenseapps.feeder
      PERIODIC: interval=+1h0m0s0ms flex=+1h0m0s0ms
  JOB #u0a214/7: 838e9 com.nononsenseapps.feeder/.background.FeederJobService
  JOB #u0a99/12: 1a2b3c com.example.other/androidx.work.impl.background.systemjob.SystemJobService
  JOB androidx.work.systemjobscheduler:u0a216/0: 32558c4 @androidx.work.systemjobscheduler@de.danoeh.antennapod/androidx.work.impl.background.systemjob.SystemJobService
    Source: uid=u0a216 user=0 pkg=de.danoeh.antennapod
Job history:
        -9m19s796ms START-P: #u0a214/2 com.nononsenseapps.feeder/.background.FeederJobService
        -9m17s219ms  STOP-P: #u0a214/2 com.nononsenseapps.feeder/.background.FeederJobService app called jobFinished
           -3s065ms START-P: #u0a214/2 com.nononsenseapps.feeder/.background.FeederJobService
           -3s062ms  STOP-P: #u0a214/2 com.nononsenseapps.feeder/.background.FeederJobService app called jobFinished
          -16s679ms   START: #u0a214/7 com.nononsenseapps.feeder/.background.FeederJobService
           -1s000ms   START: #u0a99/12 com.example.other/androidx.work.impl.background.systemjob.SystemJobService
           -4s063ms   START: #u0a216/0 @androidx.work.systemjobscheduler@de.danoeh.antennapod/androidx.work.impl.background.systemjob.SystemJobService
"""


def test_the_originals_jobs_and_a_start_since_the_trigger():
    from harmonify.agent.hmfy import android

    p = "com.nononsenseapps.feeder"
    assert android.jobs(JOBS, p) == [("2", ".background.FeederJobService"), ("7", ".background.FeederJobService")]
    assert android.jobs(JOBS, "com.example") == []  # another package's jobs, even one whose name starts the same
    assert android.job_started(JOBS, p, "2", 5)  # 3 s ago
    assert not android.job_started(JOBS, p, "7", 5)  # 16 s ago: before the trigger
    assert not android.job_started(JOBS, p, "12", 5)  # that id is another app's
    # WorkManager 2.10+ on Android 14+ keeps its jobs in its own namespace (AntennaPod 3130095, WorkManager 2.10.3)
    ap, wm = "de.danoeh.antennapod", "androidx.work.systemjobscheduler:0"
    assert android.jobs(JOBS, ap) == [(wm, "androidx.work.impl.background.systemjob.SystemJobService")]
    assert android.job_started(JOBS, ap, wm, 5)
    assert not android.job_started(JOBS, ap, "0", 5)  # no job 0 outside the namespace: `run` without -n can't find it
    # the app picks its namespace, and `adb shell` hands it to the device's sh: one sh would read is never offered
    for ns in ("a;reboot", "$(reboot)", "a|b"):
        assert android.jobs(f"  JOB {ns}:u0a216/1: 1 @{ns}@{ap}/.Job\n", ap) == []


def test_the_iphone_lists_the_originals_background_tasks_and_the_simulator_says_it_has_none(tmp_path, monkeypatch,
                                                                                           capsys):
    import plistlib

    import pytest

    from harmonify.agent.hmfy import ios
    from harmonify.devices import iphone

    app = tmp_path / "records/original-app.app"  # NetNewsWire 7.2's Info.plist
    app.mkdir(parents=True)
    (app / "Info.plist").write_bytes(plistlib.dumps({"BGTaskSchedulerPermittedIdentifiers": [
        "com.ranchero.NetNewsWire.FeedRefresh"], "UIBackgroundModes": ["fetch", "processing", "remote-notification"]}))
    monkeypatch.setattr(ios, "DATA", tmp_path)
    monkeypatch.setattr(ios, "SOURCE_PACKAGE", "dev.harmonify.mk247nyzgn.64a826407334")
    monkeypatch.setattr(iphone, "devicectl", lambda *a, **k: pytest.fail("no device call"))
    with pytest.raises(SystemExit) as e:
        ios.commands([])["src-trigger-work"]()  # the Simulator's
    assert "Simulator" in str(e.value.code)
    monkeypatch.setattr(ios, "IPHONE", True)
    ios.commands([])["src-trigger-work"]()
    assert "com.ranchero.NetNewsWire.FeedRefresh" in capsys.readouterr().out
    with pytest.raises(SystemExit) as e:
        ios.commands(["com.ranchero.NetNewsWire.Other"])["src-trigger-work"]()
    assert "com.ranchero.NetNewsWire.FeedRefresh" in str(e.value.code)  # the usage names the app's own


def test_the_iphones_original_is_never_left_paused_by_the_debugger(tmp_path, monkeypatch):
    """Whenever lldb didn't get from READY to END, harmonify ends it, so the original is never left paused."""
    import subprocess
    import sys
    from contextlib import nullcontext
    from pathlib import Path
    from types import SimpleNamespace

    import pytest

    from harmonify.agent.hmfy import ios
    from harmonify.devices import iphone

    task, killed = "com.ranchero.NetNewsWire.FeedRefresh", []

    def devicectl(udid, *args, **k):
        if args[1] == "launch":
            Path(args[args.index("--json-output") + 1]).write_text(
                json.dumps({"result": {"process": {"processIdentifier": 4242}}}), encoding="utf-8")
        else:
            killed.append(args)
        return 0, ""

    real_popen, said, wda = subprocess.Popen, [], SimpleNamespace(fails=False)

    def home():
        if wda.fails:
            raise ConnectionResetError("reset")

    def lldb(*a, **k):  # Xcode's lldb with ios_bgtask.py, as a script that says `said` and then hangs
        if said == ["NO LLDB"]:
            raise OSError("xcrun: not found")
        lines = "".join(f"print('HMFY {w}', flush=True);" for w in said)
        return real_popen([sys.executable, "-c", lines + "import time; time.sleep(600)" if said[-1:] != ["END"]
                           else lines], **{**k, "env": None})

    monkeypatch.setattr(ios, "IPHONE", True)
    monkeypatch.setattr(ios, "_tasks", lambda: [task])
    monkeypatch.setattr(ios, "_bundle", lambda: "com.ranchero.NetNewsWire-Evergreen")
    monkeypatch.setattr(ios, "_udid", lambda: "00008110-001A2B3C4D5E6F70")
    monkeypatch.setattr(ios, "_xcode", lambda: SimpleNamespace(developer="/Applications/Xcode.app/Contents/Developer"))
    monkeypatch.setattr(ios, "_locked", lambda label: nullcontext())
    monkeypatch.setattr(ios, "_client", lambda: SimpleNamespace(home=home))
    monkeypatch.setattr(ios.time, "sleep", lambda s: None)
    monkeypatch.setattr(ios.subprocess, "Popen", lldb)
    monkeypatch.setattr(iphone, "devicectl", devicectl)

    def run(words, wda_fails=False):
        said[:] = words
        wda.fails = wda_fails
        killed.clear()
        with pytest.raises(SystemExit) if words[-2:] != ["RAN", "END"] else nullcontext() as e:
            ios.commands([task])["src-trigger-work"]()
        return [k for k in killed if "SIGKILL" in k and "4242" in k], e

    assert run(["READY", "SUBMITTED", "RAN", "END"])[0] == []  # detached, the app runs on in the background
    assert run(["END"])[0]  # lldb never attached
    gone, e = run(["READY"], wda_fails=True)  # the app never went to the background: lldb isn't waited on for minutes
    assert gone and "WebDriverAgent" in str(e.value.code)
    assert run(["NO LLDB"])[0]  # lldb didn't start
