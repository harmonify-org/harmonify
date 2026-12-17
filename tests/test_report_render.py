import html
import json
import re
import subprocess
import sys
import pytest

from harmonify import messages
from harmonify.agent.hmfy.locks import lock
from harmonify.migration import agent_loop, layout, log
from harmonify.migration.layout import Migration as M
from harmonify.report import facts, render
from harmonify.system import host
from conftest import git_bash, pasted
from test_records import FakeRun, mig
from test_report_facts import INIT_API, INIT_SUB, ROOT, _feature_list, _lines, _records, _stream, _usage, native
from test_source_size import CATALOG

M_ = 1_000_000  # usage at million scale: the report shows tokens in M only
CSP = """<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'">"""


def _result(text="ok", cost=1.0, usage=(1, 2, 3, 4)):
    return {"type": "result", "num_turns": 2, "result": text, "total_cost_usd": cost,
            "modelUsage": {"opus": _usage(*usage)}}


def _row(page, first_cell):
    return re.search(rf"<tr><td[^>]*>{first_cell}</td>.*?</tr>", page)[0]


def test_escapes_untrusted_text(tmp_path):
    _stream(M(tmp_path), 1, INIT_SUB,
            {"type": "assistant", "message": {"id": "m", "content": [
                {"type": "tool_use", "id": "r1", "name": "Read", "input": {"file_path": f"{ROOT}tmp/<script>x&y.txt"}}]}},
            {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "r1", "content": ""}]}},
            _result("<script>alert(1)</script> & co"))
    page = render.render(M(tmp_path))
    shown = html.escape(native("tmp/<script>x&y.txt"), quote=False)  # the agent's absolute path, in its OS's form
    assert "&lt;script&gt;alert(1)" in page and shown in page
    assert re.search(r"<div>Files and folders outside the work folder the AI read or searched:</div>"
                     + re.escape(f"<div>{shown}"), page)
    assert "<script" not in page and CSP in page


def test_ai_text_is_plain_escaped_text():
    out = render._ai_text("<script>x</script>\n**<b>x</b>**\n`<img src=x>`\n[a](javascript:alert(1))\n- one\n- two", "P")
    assert "<" not in out and "&amp;lt;" not in out
    assert out.count("&lt;") == 5  # script, /script, b, /b, img: each escaped once
    assert "javascript:" not in out and "\n- one\n- two" in out
    long = "\n".join(f"line {i} " + "x" * 90 for i in range(60))  # ~6,000 characters
    cut = render._ai_text(long, "P")
    assert cut.endswith("The AI's summary is longer; the rest isn't shown.".replace("'", "&#x27;"))
    assert all(line in long.split("\n") for line in cut.split("\n")[:-1])  # whole lines only
    one = render._ai_text("word " * 1000, "P")  # one 5,000-character paragraph
    assert one.startswith("word word") and len(one) < 4100
    assert facts.customer_paths("see ./migrated and source/app/x.json; the migrated app", "Notes-HarmonyOS") == \
        "see Notes-HarmonyOS and app/x.json; the migrated app"
    assert facts.customer_paths("open source/free, source/build.gradle", "P") == "open source/free, build.gradle"


def test_bare_migration_renders(tmp_path, monkeypatch):
    work = M(tmp_path / "Old App")
    (work.work / "app").mkdir(parents=True)
    (work.work / "NOTES.md").write_text("DONE\n")
    _stream(work, 1, INIT_SUB, _result())
    page = render.render(work)
    assert "<h1>Old App</h1>" in page and "<title>Migration report: Old App</title>" in page
    assert "Time and tokens" in page and "not recorded" in _row(page, "1")
    assert "App name and version" not in page and "What this report doesn't check" in page
    assert "outside the work folder" not in page and "Android to HarmonyOS" in page
    # paths with a space, quoted for the shell: on Windows for cmd.exe and PowerShell
    quoted = "&quot;Old App&quot;" if sys.platform == "win32" else "&#x27;Old App&#x27;"
    assert f"<code>harmonify install {quoted}</code>" in page and f"<code>{work.work / 'migrated'}</code>" in page
    assert "Claude Code&#x27;s own usage data and error reports go to Anthropic" in page
    if sys.platform != "win32":
        return
    # the report is read later, in any shell, whichever one made it (cmd.exe, once PowerShell): one command
    # every shell reads back, else one for each, and each line goes through the shell it names. Bob's & $x is quoted
    # three ways, so a line under another shell's name fails
    shells = {"PowerShell": "powershell", "cmd.exe": "cmd", "Git Bash": "bash"}
    for made_in, app in [*(("cmd", a) for a in ("Cool App", "Dollar$x", "Tick`x", "Quote“x”", "Bob's App",
                                                 "Bang! App", "Bob's & $x")), ("powershell", "Cool App")]:
        monkeypatch.setattr(host, "windows_shell", lambda shell=made_in: shell)
        work = M(tmp_path / made_in / app)
        (work.work / "app").mkdir(parents=True)
        _stream(work, 1, INIT_SUB, _result())
        page = render.render(work)
        assert not re.search(r"<code>[^<]*&(?![#\w]+;)", page), app  # Bob's & $x's & escaped in each line
        got = re.findall(r"<code>harmonify install (.*?)</code>(?:(?: in |（)(PowerShell|cmd\.exe|Git Bash))?", page)
        lines = [(shells[s], html.unescape(w)) for w, s in got if s] or [(s, html.unescape(w)) for w, _ in got
                                                                         for s in shells.values()]
        assert len(lines) == 3 and {s for s, _ in lines} == {"bash", "cmd", "powershell"}, (app, got)
        # Git Bash typed into reads ! in double quotes as history (bash -c doesn't): one line is never one with !
        assert "!" not in app or all(s for _, s in got), (app, got)
        lines = [(s, w) for s, w in lines if s != "bash" or git_bash()]
        assert [pasted(w, tmp_path, (s,))[s] for s, w in lines] == [[app]] * len(lines), (app, lines)


def test_ios_source_title(tmp_path):
    (M(tmp_path).work / "source/App.xcodeproj").mkdir(parents=True)
    _stream(M(tmp_path), 1, INIT_SUB, _result())
    assert '<div class="from">iOS to HarmonyOS' in render.render(M(tmp_path))


def test_report_platform_from_record(tmp_path):
    """The record says what the migration was made from; the source tree's own markers are only the fallback."""
    m = M(tmp_path)
    (m.work / "source/app/src/main").mkdir(parents=True)
    (m.work / "source/app/src/main/AndroidManifest.xml").write_text("<manifest/>")
    m.records.mkdir(parents=True)
    layout.write_record(m, {"format": layout.FORMAT, "source_platform": "ios"})
    _stream(m, 1, INIT_SUB, _result())
    assert '<div class="from">iOS to HarmonyOS' in render.render(m)


def _compared_run(m, platform):
    """A run of `platform`'s app on harmonify's own device, its original not installed, a build fix, a better and a
    native row."""
    from test_report_facts import _feature_list

    layout.write_record(m, {"format": layout.FORMAT, "id": "1", "app": "Rainy", "created": "2026-11-04T10:00:00Z",
                            "harmonify": "0.2", "project": "/p", "app_id": "com.example.rainy", "module": "app",
                            "variant": "Rainy", "source_platform": platform, "source_device": "emulator",
                            "source_apk": False, "fingerprint": "", "app_version": "1.0", "withheld": {"files": [],
                            "count": 0, "replaced": []}, "run": {"android_device": "emulator", "ai": "claude"}})
    _records(m, {"type": "run-start", "harmonify": "0.2", "source": "emulator", "emulator_image": "7"})
    _stream(m, 1, INIT_SUB, _result())
    _stream(m, "build-1", INIT_SUB, _result())
    _feature_list(m, [("M1", "works", ""), ("detail", "works", "better: the blur"),
                      ("detail", "works", "native: the system sheet")])
    return html.unescape(render.render(m))


def test_ios_report_column(tmp_path):
    """An iOS app's report names iOS and the iOS Simulator wherever an Android one names Android."""
    page = _compared_run(mig(tmp_path), "ios")
    assert "<th>What the iOS original does</th>" in page and '<div class="from">iOS to HarmonyOS' in page
    assert "iOS Simulator, harmonify's own" in page and facts.IOS_FALLS_SHORT in page and facts.IOS_STOCK in page
    assert "on iOS and HarmonyOS" in page and render.BUILD_NOTE_IOS in page
    assert not re.findall(r"(?i)android|\bapk\b|gradle|emulator|google", page)
    assert "both phones" not in page  # the original ran in the iOS Simulator, not on a second phone
    assert "Screenshots and screen text from the iOS Simulator and the HarmonyOS phone" in page
    assert "The apps in the iOS Simulator and on the HarmonyOS phone talk to their own servers" in page


def test_android_report_has_no_apple(tmp_path):
    page = _compared_run(mig(tmp_path), "android")
    assert "<th>What the Android original does</th>" in page and "Android emulator, harmonify's own" in page
    assert facts.ANDROID_FALLS_SHORT in page and facts.ANDROID_STOCK in page and render.BUILD_NOTE in page
    assert "apple" not in page.lower() and "iOS" not in page and "Simulator" not in page


def _before_round_1(m, platform, outcome="", then=(), end="10:13"):
    """A run stopped before round 1 with one recorded build-fix round: 13 minutes from start to stop, 8 of them the
    AI's build fix, whose change is listed. `outcome`: step 3's, "" while the original app doesn't build yet; `then`:
    what the run recorded after the build fix, before it stopped at `end`."""
    layout.write_record(m, {"format": layout.FORMAT, "id": "1", "app": "Rainy", "created": "2026-11-04T10:00:00Z",
                            "harmonify": "0.2", "project": "/p", "app_id": "com.example.rainy", "module": "app",
                            "variant": "debug", "source_platform": platform, "source_device": "emulator",
                            "source_apk": False, "fingerprint": "", "app_version": "1.4", "withheld": {"files": [
                                "app/keys.properties"], "count": 1, "replaced": []},
                            "run": {"android_device": "emulator", "ai": "claude"},
                            "android_build": {"agent_wrote": True, "changes": [["app/build.gradle", 2, 1]]}
                            | ({"outcome": outcome, "variant": "debug"} if outcome else {})})
    (m.work / "screenshots").mkdir()  # made with the work folder, empty before round 1
    (m.records / "build-fix-changes.diff").write_text(
        "--- a/app/build.gradle\n+minSdk 24\n" + "".join(f"+line {i}\n" for i in range(60)), encoding="utf-8")
    _records(m, {"type": "run-start", "t": "2026-11-04T10:00:00Z", "harmonify": "0.2", "ai": "claude", "model": "opus-x",
                 "tool_version": "2.1.326", "effort": "medium", "hm_serial": "ABC2259",
                 "source": "" if platform == "ios" else "emulator"},
             {"type": "phone-setting", "t": "2026-11-04T10:00:05Z", "kind": "harmonyos", "serial": "ABC2259", "change": "on"},
             {"type": "session-start", "t": "2026-11-04T10:05:00Z", "kind": "build-fix-round", "stream": "build-1.jsonl",
              "n": 1},
             {"type": "build-fix-round", "t": "2026-11-04T10:12:40Z", "n": 1, "start": "2026-11-04T10:05:00Z",
              "end": "2026-11-04T10:12:40Z", "exit": "stopped", "stream": "build-1.jsonl"},
             *then,
             {"type": "phone-setting", "t": f"2026-11-04T{end}:20Z", "kind": "harmonyos", "serial": "ABC2259",
              "change": "restored"},
             {"type": "run-end", "t": f"2026-11-04T{end}:20Z", "reason": "stopped", "n": 0, "text": ""})
    # read outside its copy, in another migration's build copy, and in its own; an iOS one's stream names no folder,
    # as Codex's, and reads its own copy where the migration's folder was before it moved
    reads = [f"{ROOT}tmp/outside.txt", f"{ROOT}old/Other_1/harmonify-data/build-copy/app/other.txt",
             str(m.build_root / "app/inside.txt")]
    reads += [f"{ROOT}old/{m.folder.name}/harmonify-data/build-copy/app/moved.txt"] if platform == "ios" else []
    _stream(m, "build-1", INIT_SUB | ({} if platform == "ios" else {"cwd": str(m.build_root)}),
            {"type": "assistant", "message": {"id": "m", "content": [
                {"type": "tool_use", "id": f"r{i}", "name": "Read", "input": {"file_path": f}} for i, f in enumerate(reads)]}},
            {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": f"r{i}", "content": ""}
                                                     for i in range(len(reads))]}},
            _result())
    return _english(m)


def _english(m):
    return html.unescape(render.render(m)).split('<div class="wrap" lang="zh-Hans">')[0]


@pytest.mark.parametrize("platform", ["android", "ios"])
def test_a_run_stopped_in_the_build_fix_gets_a_short_report(tmp_path, platform):
    """A run stopped during the build fix gets a short report of what is true that early, nothing about features."""
    en = _before_round_1(mig(tmp_path), platform)
    name = {"android": "Android", "ios": "iOS"}[platform]
    assert "<h1>Rainy 1.4</h1>" in en  # the source app's, not the migration folder's name
    assert f"harmonify was still making your {name} app build when the run stopped. Continue with" in en
    assert f"harmonify migrate {tmp_path.name}</code>: the build fix goes on with the AI's changes so far." in en
    assert "harmonify install " not in en and "Needs your setup" not in en
    # the run's 13 minutes and the build fix's 8 are both there, with the 5 between them said: the parts add up
    assert all(re.search(rf">{n}\smin<", en) for n in (13, 8, 5)) and "final build and install" not in en
    assert not re.search(r">6\smin<", en)
    assert "opus-x" in _dd(en, "AI") and "Claude Code 2.1.326" in _dd(en, "AI")  # from the run's start: no round has them
    assert f"Changes the AI made to build your {name} app" in en and "app/build.gradle: 2 lines added, 1 removed" in en
    assert re.search(r"<details>(?:(?!</details>).)*\+minSdk 24", en, re.S)  # the diff is there, folded
    assert "Phone settings harmonify changed" in en and "app/keys.properties" in en  # the file kept out of the AI's copy
    # what the build fix read outside its copy is named, another migration's build copy too; its own copy is not
    assert native("tmp/outside.txt") in en and native("old/Other_1/harmonify-data/build-copy/app/other.txt") in en
    assert "inside.txt" not in en and "moved.txt" not in en
    assert "Phones used" not in en and "source code only" not in en
    assert not re.findall(r"(?i)screenshot|feature|migrated (?:app|code)|HarmonyOS app is|each round|own servers|"
                          r"on the phones' screens", en)
    other = r"(?i)\bios\b|apple|xcode|simulator" if platform == "android" else r"(?i)android|\bapk\b|gradle\b|emulator|google"
    assert not re.findall(other, en.replace("app/build.gradle", ""))


def test_a_run_stopped_after_the_build_fix_and_before_round_1_says_so(tmp_path):
    """A run stopped after the build fix and before round 1 gets the short report without the build-fix sentence."""
    en = _before_round_1(mig(tmp_path / "a"), "android", outcome="built")
    assert "was still making" not in en and "Needs your setup" not in en and "harmonify install " not in en
    assert "harmonify migrate a</code>" in en and "Phones used" not in en
    own = mig(tmp_path / "c")  # the customer gave the APK on a continue: step 3 has nothing left to build
    own.records.mkdir(parents=True, exist_ok=True)
    (own.records / "original-app.apk").write_bytes(b"apk")
    scope = own.work / "migrated/AppScope"  # and brought their own HarmonyOS project (--into), named otherwise
    (scope / "resources/base/element").mkdir(parents=True)
    (scope / "resources/base/element/string.json").write_text('{"string": [{"name": "app_name", "value": "RainyHM"}]}')
    (scope / "app.json5").write_text('{"app": {"versionName": "9.9.9"}}')
    en = _before_round_1(own, "android")
    assert "<h1>Rainy 1.4</h1>" in en  # still the source app's: nothing was migrated into it yet
    # the emulator starts to install the APK, before any install is recorded
    assert "was still making" not in en and "Google's services" in en and "Phones used" not in en
    (own.records / "build-fix-changes.diff").write_text(
        "--- a/app/build.gradle\n" + "".join(f"+line {i}\n" for i in range(9)) + "+minSdk 24\n", encoding="utf-8")
    _records(own, {"type": "run-start", "t": "2026-11-04T11:00:00Z", "ai": "claude", "source": "emulator"},
             {"type": "run-end", "t": "2026-11-04T11:01:00Z", "reason": "crash-loop", "n": 0, "text": "API Error: 500"})
    en = _english(own)
    assert "+minSdk 24" in en and not re.search(r"<details>(?:(?!</details>).)*\+minSdk 24", en, re.S)  # a short diff stays open
    assert "API Error: 500" in en and "rounds in a row" not in en  # no round failed: there was none
    m = mig(tmp_path / "b")  # the original app installed and the feature list made, then the stop
    _stream(m, "inventory-maker-1", INIT_SUB, _result())
    _feature_list(m, [("M1", "open", ""), ("detail", "open", "")])
    en = _before_round_1(m, "android", outcome="built", end="10:33", then=[
        {"type": "run-end", "t": "2026-11-04T10:12:50Z", "reason": "stopped", "n": 0, "text": ""},
        {"type": "run-start", "t": "2026-11-04T10:12:50Z", "harmonify": "0.2", "ai": "claude", "model": "sonnet-y",
         "tool_version": "2.1.400", "effort": "high", "hm_serial": "ABC2259", "source": "emulator"},
        {"type": "original-app", "t": "2026-11-04T10:12:55Z", "installed": True, "device": "emulator", "clean": False},
        {"type": "session-start", "t": "2026-11-04T10:13:00Z", "kind": "inventory", "stream": "inventory-maker-1.jsonl"},
        {"type": "inventory", "t": "2026-11-04T10:30:00Z", "pass": "maker", "try": 1, "start": "2026-11-04T10:13:00Z",
         "end": "2026-11-04T10:30:00Z", "stream": "inventory-maker-1.jsonl"}])
    assert "Android emulator, harmonify's own" in _dd(en, "Phones used") and "HarmonyOS phone" not in _dd(en, "Phones used")
    assert "<h2>Features</h2>" not in en and "migrated</div>" not in en and "not tried" not in en.lower()
    # 33 minutes of run: 8 of build fix and 17 of feature list are the AI's, as the Total row has them, 8 harmonify's
    assert all(re.search(rf">{n}\smin<", en) for n in (33, 25, 8)) and re.search(r"Total</td>.*?>25\smin<", en, re.S)
    assert "beside round 1" not in en and "compared" not in en  # no round to be beside, and nothing compared yet
    assert all(x in _dd(en, "AI") for x in ("opus-x", "sonnet-y", "2.1.326", "2.1.400"))  # the second run's too
    # each phone is one the original app was installed on: not one whose install failed
    failed = mig(tmp_path / "d")
    en = _before_round_1(failed, "android", outcome="built", then=[
        {"type": "original-app", "t": "2026-11-04T10:12:41Z", "installed": True, "device": "emulator", "clean": True},
        {"type": "run-end", "t": "2026-11-04T10:12:42Z", "reason": "stopped", "n": 0, "text": ""},
        {"type": "run-start", "t": "2026-11-04T10:12:43Z", "ai": "gpt", "hm_serial": "ABC2259", "source": "R58M12XYZ"},
        {"type": "original-app", "t": "2026-11-04T10:12:44Z", "installed": False, "device": "R58M12XYZ", "why": "x"}])
    assert "Android emulator, harmonify's own" in _dd(en, "Phones used") and "XYZ" not in _dd(en, "Phones used")
    # and only an AI a session ran on was sent anything: the second run started on GPT and stopped before one
    assert "Sent to Anthropic" in en and "Sent to OpenAI" not in en


def test_a_short_report_never_promises_the_ais_changes_a_fresh_build_copy_replaces(tmp_path):
    """A short report of a reopened source-only build that stopped before step 3 says only to continue."""
    m = mig(tmp_path)
    _before_round_1(m, "android")
    record = layout.open(m.folder)[1]
    layout.write_record(m, record | {"android_build": record["android_build"] | {"reopen": True}})
    en = _english(m)
    assert "goes on with the AI's changes" not in en and f"harmonify migrate {tmp_path.name}</code>" in en


def test_a_build_fix_round_whose_log_is_lost_still_gets_the_short_report(tmp_path):
    """The round's record says the build fix ran: the short report, its tokens not counted."""
    m = mig(tmp_path)
    _before_round_1(m, "android")
    (m.sessions / "build-1.jsonl").unlink()
    en = _english(m)
    assert "was still making" in en and re.search(r">Build fix</td>.*?not counted", en, re.S)


def test_an_original_app_that_cant_be_built_is_said_without_a_comparison_before_round_1(tmp_path):
    """An original app step 3 gave up on is said unbuilt before round 1, with no comparison claimed."""
    m = mig(tmp_path)
    _before_round_1(m, "ios")
    record = layout.open(m.folder)[1]
    layout.write_record(m, record | {"android_build": record["android_build"] | {"outcome": "source-only",
                                                                                 "why": "failed_ios"}})
    en = _english(m)
    assert "the iOS build failed" in en and "compared with the source code only" not in en and "was still making" not in en


def _dd(page, label):
    return re.search(rf"<dt>{label}</dt><dd[^>]*>(.*?)</dd>", page, re.S)[1]


def test_no_em_dash(tmp_path):
    _stream(M(tmp_path), 1, INIT_SUB, _result())
    page = render.render(M(tmp_path))
    assert "—" not in page and "apple" not in page.lower()


def test_cost_row_rules(tmp_path):
    _stream(M(tmp_path / "sub"), 1, INIT_SUB, _result())
    assert "Cost estimate" not in render.render(M(tmp_path / "sub"))
    _stream(M(tmp_path / "mix"), 1, INIT_API, _result(cost=2.5))
    _stream(M(tmp_path / "mix"), 2, INIT_SUB, _result(cost=9.0))
    page = render.render(M(tmp_path / "mix"))
    assert "Cost estimate" in page and "$2.50 at Anthropic&#x27;s API prices" in page
    assert "1 round ran on your Claude subscription and isn&#x27;t in it" in page
    # no init event: not known how it was billed
    _stream(M(tmp_path / "unknown"), 1, _result())
    assert "Cost estimate" not in render.render(M(tmp_path / "unknown"))
    _stream(M(tmp_path / "unknown"), 2, INIT_API, _result(cost=2.5))
    page = render.render(M(tmp_path / "unknown"))
    assert "at least $2.50" in page and "subscription" not in page
    # the customer's own AI service: its host named as untested, and never a cost at Anthropic's prices
    rows = []
    for images in (True, False):  # False: the customer accepted a model that did not read the test picture
        m = M(tmp_path / f"own-{images}")
        _stream(m, 1, INIT_API, _result(cost=2.5))
        m.record_file.parent.mkdir(parents=True, exist_ok=True)
        m.record_file.write_text(json.dumps({"run": {
            "ai": "custom", "login": "api_key", "model": "glm-x", "effort": "",
            "custom": {"url": "https://api.example.com/anthropic", "format": "anthropic", "key": True,
                       "images": images}}}), encoding="utf-8")
        page = render.render(m)
        assert "Cost estimate" not in page and not re.search(r"\$\d", page)
        rows.append(re.search(r"<dt>AI</dt><dd>(.*?)</dd>", page)[1])
        assert "api.example.com" in rows[-1] and "tested" in rows[-1]
    assert rows[1].startswith(rows[0]) and rows[1] != rows[0]  # and that its screens weren't compared reliably


def test_loop_writes_report_on_failure(tmp_path, monkeypatch):
    m = mig(tmp_path)
    (m.sessions / "1.jsonl").write_text("")
    agent_loop._end(FakeRun(m), None, m, [], ("round-failed", "boom"))
    page = (tmp_path / "MIGRATION-REPORT.html").read_text(encoding="utf-8")
    assert "Round 1 ended with an error: boom" in page

    def broken(work):
        raise ValueError("bad")

    monkeypatch.setattr(render, "write", broken)
    with log.opened(m):
        agent_loop._end(FakeRun(m), None, m, [], ("cap", ""))
    assert "report: ValueError: bad" in (m.logs / "harmonify-001.log").read_text()


def test_rebuild_refused_while_running(tmp_path):
    m = mig(tmp_path)
    layout.write_record(m, {"format": layout.FORMAT})
    _records(m, {"type": "run-start", "max_rounds": 3})
    _stream(m, 1, INIT_SUB, _result())
    cmd = [sys.executable, "-I", "-m", "harmonify.report", str(tmp_path)]
    with lock(m.run_lock, "migration run", wait=0):
        r = subprocess.run(cmd, capture_output=True, text=True)
    assert r.returncode == 1 and r.stderr.strip() == (
        "this migration is in use (a run, or harmonify serving installs); build the report again when it stops. A "
        "run writes its report when it ends.")
    assert not (tmp_path / "MIGRATION-REPORT.html").exists()
    r = subprocess.run(cmd, capture_output=True, text=True)
    assert r.returncode == 0 and (tmp_path / "MIGRATION-REPORT.html").is_file()


def test_token_units():
    """One form for every token count: millions with two decimals, the unit kept on the number."""
    assert [render._n(n) for n in (0, 4_999, 5_000, 360_000, 2_027_418, 175_982_438)] == [
        "0", "under 0.01\u00a0M", "0.01\u00a0M", "0.36\u00a0M", "2.03\u00a0M", "175.98\u00a0M"]


def test_headline_and_the_parts_it_counts_agree(tmp_path):
    """The headline counts app code without blank or comment lines; parts and the size table count like ghloc.dev."""
    m = M(tmp_path)
    src = m.work / "source"
    for rel, text in {"res/layout/a.xml": "<a/>\n", "Localizable.xcstrings": CATALOG,
                      "A.kt": "// note\nval a = 1\n\nval b = 2 // two\n",
                      **{f"w{i}.js": "x\n" * 100 for i in range(3)},
                      "_library/Lib/L.java": "class L {}\n", "_library/Lib/build.gradle": "plugins {}\n"}.items():
        (src / rel).parent.mkdir(parents=True, exist_ok=True)
        (src / rel).write_text(text)
    page = render.render(m)
    assert '<div class="v">4</div>' in page  # A.kt 2, a.xml 1, the library's L.java 1 (not its build script)
    assert "<dt>Lines the AI can read</dt><dd>327 lines</dd>" in page  # + the comment, the catalog's 21, 300 of .js, 2
    cells = r"</td><td[^>]*>".join
    library = re.search(r"<td[^>]*>Library source" + cells(["", "2", "1", "2"]), page)
    code = re.search(r"<td[^>]*>The app&#x27;s code \(the number at the top\)" + cells(["", "4", "4", "6"]), page)
    assert library and code and library.start() < code.start()  # the library's code adds up to the headline too
    assert re.search(r"<td[^>]*>Translations" + cells(["", "0", "·", "6"]), page)  # the catalog's German lines
    assert re.search(r"<td[^>]*>Lines the AI can read" + cells(["", "8", "", "327"]), page)


def test_a_time_the_local_clock_cant_show_renders(tmp_path, monkeypatch):
    """A year-1 time the local clock can't show is left out, and the report is still written."""
    import time

    tzset = getattr(time, "tzset", lambda: None)  # Windows has no zone switch: its clock refuses year 1 anyway
    m = mig(tmp_path)
    layout.write_record(m, {"format": layout.FORMAT})
    _records(m, {"type": "round", "n": 1, "start": "0001-01-01T00:00:00Z", "end": "0001-01-01T01:00:00Z"},
             {"type": "install", "ok": True, "t": "0001-01-01T00:00:00Z"})
    _stream(m, 1, INIT_SUB, _result())
    monkeypatch.setenv("TZ", "America/New_York")
    tzset()
    try:
        page = render.render(m)
    finally:
        monkeypatch.delenv("TZ")
        tzset()
    assert "0001-" not in page and "Last install" not in page


def test_installed_on_keeps_the_serials_case(tmp_path):
    """hdc serials are case-sensitive: the report shows the one the app went to as it is."""
    _records(M(tmp_path), {"type": "run-start"}, {"type": "final-build", "ok": True, "errors": 0},
             {"type": "final-install", "ok": True, "serial": "23E0223c27000530"},
             {"type": "run-end", "reason": "done", "n": 1})
    page = render.render(M(tmp_path))
    assert "<dt>Installed on</dt><dd><div>The HarmonyOS phone, serial ending 0530, " in page
    assert "Try the app on your HarmonyOS phone; harmonify installed it." in page
    signed = "Your signing files are set up in the project, so DevEco Studio on this computer needs no signing step."
    assert signed not in page  # an older migration has no record of it: nothing is claimed
    _records(M(tmp_path), {"type": "run-start"}, {"type": "project-signing", "written": True, "why": ""},
             {"type": "run-end", "reason": "done", "n": 1})
    assert signed in render.render(M(tmp_path))


def test_only_images_count_as_phone_screenshots(tmp_path):
    """Only images count as phone screenshots; the AI tool's temp folder is among the other files."""
    m = M(tmp_path)
    shots = m.work / "screenshots"
    (shots / "burst").mkdir(parents=True)
    (shots / "burst/a-1.jpeg").write_bytes(b"x")
    (shots / "s.PNG").write_bytes(b"x")
    (shots / "pattern.txt").write_text('"q"')
    assert facts._du(shots, images=True) == (2, 5)
    (m.work / ".harmonify/tmp").mkdir(parents=True)
    (m.work / ".harmonify/ui.json").write_text("{}")
    (m.work / ".harmonify/tmp/scratch").write_bytes(b"x" * 2000)
    assert facts._kept(m, m.data / "migrated") == [
        "2 phone screenshots and 2 files of screen text and phone logs, under 1\u00a0KB",
        "Other harmonify files (the feature list, the AI's notes, logs, settings and build copies), 2\u00a0KB"]


def test_codex_speed_is_output_over_time_outside_tool_calls(tmp_path):
    """Codex's output/s divides by the record's span minus its tool time; a bad or short basis shows "not timed"."""
    m = M(tmp_path)
    m.record_file.parent.mkdir(parents=True, exist_ok=True)
    m.record_file.write_text(json.dumps({"run": {"ai": "gpt"}}))
    turn = {"type": "turn.completed", "usage": {"input_tokens": 10, "output_tokens": 30_000}}
    when = {"start": "2026-10-23T10:00:00Z", "end": "2026-10-23T10:10:00Z"}  # 600 s of wall clock
    net = {"connect_host": "chatgpt.com"}
    _records(m, {"type": "run-start", "ai": "gpt"}, {"type": "round", "n": 1, **when},
             {"type": "run-start", "ai": "gpt"},
             {"type": "round", "n": 2, **when, "span_s": 400, "tools_s": 100, "connect_ms": 180, **net},
             {"type": "round", "n": 3, **when, "span_s": 400, "tools_s": 100, "connect_ms": None, **net},
             {"type": "round", "n": 4, **when, "span_s": 20, "tools_s": 15, "connect_ms": 200, **net},
             {"type": "round", "n": 5, **when, "span_s": True, "tools_s": 1, "connect_ms": 220, **net},
             {"type": "round", "n": 6, **when, "span_s": 100, "tools_s": 150, "connect_ms": 190, **net})
    for n in (1, 2, 4, 5, 6):
        _stream(m, n, {"type": "thread.started", "thread_id": "t"}, turn)
    _stream(m, 3, {"type": "thread.started", "thread_id": "t"})  # stopped: no turn.completed
    page = render.render(m)

    def speed(first):
        row = re.search(rf"<tr( class=\"total\")?><td[^>]*>{first}</td>.*?</tr>", page)[0]
        return re.search(r'<td class="num"[^>]*>([^<]*)</td></tr>', row)[1]

    assert [speed(n) for n in ("1", "2", "3", "4", "5", "6")] == [
        "50", "100", "not counted", "not timed", "not timed", "not timed"]
    assert speed("Total") == "67"  # 60,000 output over 600 + 300 s
    page = html.unescape(page)
    assert "Output/s of round 1: over the whole time, tool calls included, as harmonify didn't time tool calls then." \
        in page
    assert render.UNTIMED.format(rounds="rounds 4, 5, 6") in page
    assert "measured by harmonify; it includes Codex's start-up and any retries." in page
    assert "The total covers rounds 1, 2." in page and "Speed" not in page
    assert "<dd>195 ms to chatgpt.com (median of 4 rounds, 180 to 220 ms)." in page


def test_codex_passes_get_output_per_second_like_rounds(tmp_path):
    """The feature list's and code check's output/s use each session's own record time outside tool calls."""
    m = M(tmp_path)
    m.record_file.parent.mkdir(parents=True, exist_ok=True)
    m.record_file.write_text(json.dumps({"run": {"ai": "gpt"}}))
    turn = {"type": "turn.completed", "usage": {"input_tokens": 10, "output_tokens": 30_000}}
    when = {"start": "2026-10-23T10:00:00Z", "end": "2026-10-23T10:10:00Z"}  # 600 s
    _records(m, {"type": "run-start"}, {"type": "inventory", "pass": "maker", "try": 1, **when, "span_s": 400,
                                        "tools_s": 100, "stream": "inventory-maker-1.jsonl"},
             {"type": "inventory", "pass": "missing", "try": 1, **when, "outcome": "retry"},  # never started
             {"type": "inspect", "state": "done", **when})
    for name in ("inventory-maker-1", "inventory-maker-1-2", "inspect-1"):  # -2: killed, no record: not timed
        _lines(m.sessions / f"{name}.jsonl", {"type": "thread.started", "thread_id": "t"}, turn)
    page = render.render(m)

    def speed(first):
        return re.search(rf'<tr><td[^>]*>{first}</td>.*?<td class="num"[^>]*>([^<]*)</td></tr>', page)[1]

    assert (speed("Feature list"), speed("Code check")) == ("100", "50")
    assert "Output/s of the code check: over the whole time" in html.unescape(page)


def test_header_input_counts_the_feature_lists_reads_too(tmp_path):
    m = M(tmp_path)
    _stream(m, 1, INIT_SUB, _result(usage=(1 * M_, 2 * M_, 3 * M_, 4 * M_)))
    (m.sessions / "inventory-maker-1.jsonl").write_text(
        json.dumps(INIT_SUB) + "\n" + json.dumps(_result(usage=(10 * M_, 20 * M_, 300 * M_, 40 * M_))) + "\n",
        encoding="utf-8")
    page = render.render(m)
    assert "380.00\u00a0M" in page and ("<dt>Input</dt><dd>336.00\u00a0M (303.00\u00a0M cached)</dd>"
                                         "<dt>Output</dt><dd>44.00\u00a0M</dd>") in page


def test_the_feature_list_is_in_the_table_total_and_the_cost_estimate(tmp_path):
    m = M(tmp_path)
    _stream(m, 1, INIT_SUB, _result(usage=(1 * M_, 2 * M_, 3 * M_, 4 * M_)))
    (m.sessions / "inventory-maker-1.jsonl").write_text(
        json.dumps(INIT_API) + "\n" + json.dumps(_result(cost=2.5, usage=(10 * M_, 20 * M_, 300 * M_, 40 * M_)))
        + "\n", encoding="utf-8")
    page = render.render(m)
    assert re.search(r"<tr><td[^>]*>Feature list</td>", page) and "$2.50 at Anthropic" in page
    # Input (cache writes and reads too), its cached part, Output
    assert re.search(r'<tr class="total"><td[^>]*>Total</td>.*?>336.00\u00a0M \(303.00\u00a0M cached\)<.*?>44.00\u00a0M<',
                     page, re.S)


def test_the_score_and_the_features_section(tmp_path, monkeypatch):
    from test_report_facts import ACCOUNT, _feature_list, _inspected

    m = mig(tmp_path / "scored")
    _feature_list(m, [("M1", "works", ""), ("M2", "blocked", ACCOUNT), ("detail", "works", "better: <b>blur</b>"),
                      ("detail", "differs", "no icon")], mains=("Cart", "Login"))
    _inspected(m, "done", {"L002": "matches"})
    page = render.render(m)
    assert re.search(r'<div class="score"><div class="figs"><div class="fig migrated"><div class="pct">100%</div>'
                     r'<div class="lbl"><[^>]+>migrated<.*<div class="pct">75%</div><div class="lbl">match the <[^>]+>original<.*'
                     r'<div class="pct">50%</div><div class="lbl">seen working on the <[^>]+>phone<.*'
                     r'<div class="pct">0%</div><div class="lbl">not <[^>]+>migrated<.*</div></div><table class="sum"><tr><th>'
                     r'On the phone</th><td>3 of 4 features could be reached: 2 work, 1 differs\.</td></tr>', page)
    # each number's "?" says what it counts, under an id no other "?" on the page has, and in Chinese on a Chinese page
    tip = r'aria-describedby="(tip-[^"]+)">\?<span class="box" id="\1" role="tooltip">([^<]+)<'
    tips, numbers = re.findall(tip, page), ("migrated", "match", "seen", "missing")
    assert len({key for key, _ in tips}) == len(tips) and {f"tip-{k}-en" for k in numbers} <= dict(tips).keys()
    monkeypatch.setattr(messages, "language", lambda: "zh")
    zh = dict(re.findall(tip, render.render(m)))
    assert all(not zh[f"tip-{k}-zh"].isascii() for k in numbers)
    assert "<h2>Features</h2>" in page and "<h3>Main features (2)</h3>" in page and "<h3>Other features</h3>" in page
    section = page[page.index("<h2>Features</h2>"):page.index("<h2>What to do next</h2>")]
    assert section.count("<details><summary><span class=\"chip") == 2  # one per main feature, chip first
    assert '<span class="mn">Better than the original</span>' in section and '<span class="mn">Differ</span>' in section
    assert "<th>Feature</th><th>What the Android original does</th><th>On HarmonyOS</th>" in section
    assert "&lt;b&gt;blur&lt;/b&gt;" in section and "<script" not in page
    bare = mig(tmp_path / "bare")
    assert 'class="score"' not in render.render(bare) and "<h2>Features</h2>" not in render.render(bare)


def test_only_a_source_copy_calls_itself_a_development_copy(monkeypatch):
    """A release (installed from its wheel) shows its own version; a copy run from the source folder says it isn't one."""
    from types import SimpleNamespace as NS

    for origin, shown in ((None, "0.2.47"), (NS(url="file:///x.whl", archive_info=NS()), "0.2.47"),
                          (NS(url="file:///src", dir_info=NS(editable=True)), "0.2.47 (a development copy, not a release)")):
        monkeypatch.setattr(render.importlib.metadata, "distribution", lambda name, o=origin: NS(version="0.2.47", origin=o))
        assert render._version() == shown


@pytest.mark.skipif(sys.platform == "win32", reason="time.tzset is POSIX only")
def test_every_time_is_in_the_footers_offset(monkeypatch):
    """A run across a daylight-saving change: its winter and summer times both read in the offset the footer names."""
    import time
    from datetime import datetime, timezone

    monkeypatch.setenv("TZ", "Europe/Berlin")
    time.tzset()
    try:
        offset = datetime.now().astimezone().utcoffset()
        for utc in (datetime(2026, 1, 15, 12, tzinfo=timezone.utc), datetime(2026, 7, 15, 12, tzinfo=timezone.utc)):
            assert facts._local(utc).utcoffset() == offset
    finally:
        monkeypatch.undo()
        time.tzset()



def test_a_built_ios_app_is_counted_as_kept(tmp_path):
    """A built iOS app folder's size is kept like an APK's, and named an app."""
    m = M(tmp_path)
    (m.records / "original-app.app/Frameworks").mkdir(parents=True)
    (m.records / "original-app.app/Weather").write_bytes(b"x" * 3000)
    (m.records / "original-app.app/Frameworks/lib").write_bytes(b"x" * 2000)
    assert "A copy of the original app (app), 5 KB" in facts._kept(m, m.data / "migrated")



def test_a_report_of_rounds_on_two_ais_names_each_rounds_own_tool():
    """After a switch of AI, each tool gets its own version, and a stopped round's reason names the tool that ran it."""
    claude = facts.Round(1, None, None, 3, 10, 0, 0, 5, "partly", None, False, ["claude-x"], ["2.1.1"],
                         source="requests", ended_early="stopped")
    codex = facts.Round(2, None, None, 4, 10, 0, 0, 5, "partly", None, False, ["gpt-x"], ["0.1.0"],
                        source="requests", ended_early="stopped", codex=True)
    info = facts.RunInfo(["medium"], [], [], None)
    assert "claude-x, gpt-x, effort medium, Claude Code 2.1.1, Codex 0.1.0" in render._run_rows([claude, codex], info)
    empty = facts.ListUsage([0, 0, 0, 0], None, None, [], None, None, None)
    table = render._Rounds([claude, codex], "each AI tool", empty, [], empty, empty)
    assert table._reason("round 1", claude) == render.WHY_CUT_CLAUDE.format(Unit="Round 1")
    assert table._reason("round 2", codex) == render.WHY_CUT.format(Unit="Round 2")


def test_a_code_check_stopped_twice_says_which_try_each_note_is_for():
    """A code check stopped twice has one note per session, each named by its try."""
    stopped = [facts.ListPass("inspect", k, "partly", False, "", "requests", "stopped", codex=True) for k in (1, 2)]
    checked = facts.ListUsage([10, 0, 0, 5], 2, "partly", stopped, None, None, None)
    empty = facts.ListUsage([0, 0, 0, 0], None, None, [], None, None, None)
    notes = render._Rounds([], "Codex", empty, [], empty, checked).notes()
    assert render.WHY_CUT.format(Unit="The code check") in notes
    assert render.WHY_CUT.format(Unit="The code check (2nd try)") in notes
