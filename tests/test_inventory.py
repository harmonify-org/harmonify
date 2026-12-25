import json
import shutil
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from harmonify import config
from harmonify.ai import backend
from harmonify.ai.claude_code import ClaudeCode
from harmonify.migration import agent_loop, features, inventory, layout, records, stall
from harmonify.migration.activity import State
from harmonify.migration.inventory import Inventory

from test_endings import QUIET, _clock, _loop
from test_index import make
from test_project import android

ROWS = {"rows": [{"name": "Add an item", "steps": "tap +", "expected": "a row", "evidence": ["Main.kt:12"],
                  "main": "detail", "needs": ""}]}
M1 = {"id": "M1", "name": "Add items", "source": '"Add items"', "path": "tap +", "expected": "a new row",
      "evidence": [], "needs": ""}


def _row(name, main="detail"):
    return {"name": name, "steps": "", "expected": "", "evidence": [], "needs": "", "main": main}


def _inventory_env(tmp_path, monkeypatch, answers):
    """A migration and a stand-in Claude Code whose pass, after a short run, writes the next answer (none left: an
    empty list) to answer.json in its working folder and prints one result line; `starts` names each pass started."""
    m = make("Cool_20261028-100000")
    m.sessions.mkdir()
    answers, starts = iter(answers), []

    class Tool(ClaudeCode):
        def prepare_round(self, m, kind="migrate"):
            pass

        def env(self, m, kind="migrate"):
            return self._base_env(m, "inventory")  # never env(): its login lookup would run the real claude

        def effort_env(self, effort):
            return {"EFFORT": effort}

        def inventory_command(self, m, model, effort, prompt, **_):
            assert not self.checking  # a list pass runs beside the rounds: nothing of theirs hidden
            starts.append(next(p for p, text in backend.INVENTORY_PROMPTS.items() if text == prompt))
            assert not (m.inventory / "answer.json").exists()  # never an earlier pass's
            line = json.dumps({"type": "result", "subtype": "success", "is_error": False, "result": ""})
            return [sys.executable, "-c", "import pathlib, sys, time; time.sleep(0.3); "
                    "pathlib.Path('answer.json').write_text(sys.argv[2]); print(sys.argv[1])",
                    line, json.dumps(next(answers, {"rows": []}))]

    monkeypatch.setattr(inventory.ai, "get", lambda name: Tool())
    return m, starts


class _Run:
    """Runs what it is given (test_records' FakeRun runs its own script instead)."""

    def start(self, name, argv, **popen):
        self.p = subprocess.Popen(argv, **popen)
        return self.p

    def stop(self, name, grace):
        if self.p.poll() is None:
            self.p.kill()
        self.p.wait()


class _FolderGone(_Run):
    """The pass's working folder is gone when its process starts."""

    def start(self, name, argv, **popen):
        shutil.rmtree(popen["cwd"])
        return super().start(name, argv, **popen)


def _inventory(m, run=_Run):
    return Inventory(m, run(), "claude", "m", "medium")


def _until(inv, done):
    end = time.monotonic() + 30
    while not done():
        assert time.monotonic() < end
        inv.tick(False)
        time.sleep(0.05)


def _until_idle(inv):
    _until(inv, lambda: not inv.running())


def test_merge_once_and_a_resumed_pass_starts_again(tmp_path, monkeypatch):
    d = features.empty()
    assert features.merge(d, "maker", ROWS["rows"], 1) == 1
    assert features.merge(d, "maker", ROWS["rows"], 2) == 0  # a resumed run never doubles the rows
    assert [r["id"] for r in d["rows"]] == ["L001"] and d["list"]["maker"]["state"] == "done"
    m, starts = _inventory_env(tmp_path, monkeypatch, answers=[ROWS])
    with features.edit(m.data) as d:
        d["list"]["maker"]["state"] = "running"  # left by a killed run
    envs = []

    class Run(_Run):
        def start(self, name, argv, **popen):
            envs.append(popen["env"].get("EFFORT"))
            return super().start(name, argv, **popen)

    state = State(m)
    inv = Inventory(m, Run(), "claude", "m", "medium", state=state)
    inv.tick(False)
    assert starts == []  # never outside a round boundary
    inv.tick(True)
    assert starts == ["maker"] and state.ai is inv.current.streamlog  # the screen's status line follows the pass
    _until(inv, lambda: starts == ["maker", "missing"])  # merged, and the missing pass starts at once
    assert inv.running()
    inv.wait(state)  # returns once the missing pass has ended too: the list settled before a round
    assert features.load(m.data)["rows"] and not inv.running() and state.ai is None
    assert features.load(m.data)["list"]["missing"]["state"] == "done"  # its `{"rows": []}`: nothing missing
    inv.wait(State(m))  # settled: at once, nothing started
    assert starts == ["maker", "missing"] and envs == ["medium", "medium"]  # the command's effort


def test_a_resumed_pass_keeps_the_stopped_pass_stream(tmp_path, monkeypatch):
    m, starts = _inventory_env(tmp_path, monkeypatch, answers=[ROWS, ROWS])
    inv = _inventory(m)
    inv.tick(True)
    inv.stop()  # the run stops: the pass stays running, its try uncounted
    inv = _inventory(m)
    inv.tick(True)  # the resumed run starts the same try again
    inv.stop()
    assert starts == ["maker", "maker"]
    assert {p.name for p in m.sessions.glob("inventory-maker-*")} == {"inventory-maker-1.jsonl",
                                                                       "inventory-maker-1-2.jsonl"}


def test_a_list_reset_after_it_settled_is_made_again(tmp_path, monkeypatch):
    m, starts = _inventory_env(tmp_path, monkeypatch, answers=[])
    with features.edit(m.data) as d:
        for p in features.PASSES:
            d["list"][p]["state"] = "done"
    inv = _inventory(m)
    inv.tick(True)
    with features.edit(m.data) as d:  # damaged and reset: both passes waiting again
        d.clear()
        d.update(features.empty())
    inv.tick(True)
    assert starts == ["maker"]
    inv.stop()


def test_a_bad_answer_is_retried_once_then_failed(tmp_path, monkeypatch):
    m, starts = _inventory_env(tmp_path, monkeypatch, answers=[{"rows": []}, {"no": "rows"}] * 2)
    inv = _inventory(m)
    inv.tick(True)
    _until_idle(inv)
    assert features.load(m.data)["list"]["maker"]["state"] == "retry"
    inv.tick(False)
    assert starts == ["maker"]  # the retry waits for the next round boundary
    inv = _inventory(m)  # try 2 in a continued run: a pass left to retry is no earlier run's failure
    inv.wait(State(m))
    lst = features.load(m.data)["list"]
    assert lst["maker"]["state"] == "failed" and "list" in lst["maker"]["why"]
    assert lst["missing"]["state"] == "failed" and features.settled(features.load(m.data))
    assert features.load(m.data)["rows"] == []
    inv.wait(State(m))
    assert starts == ["maker", "maker"]  # failed for this run: its later rounds start no pass
    _inventory(m).wait(State(m))  # the next run: one more run of tries, two
    assert starts == ["maker"] * 4 and features.settled(features.load(m.data))
    _inventory(m).wait(State(m))  # once, ever: no run after it tries again
    assert starts == ["maker"] * 4


def _failed_earlier(m):
    """The customer's list as an earlier run left it, saved by a harmonify from before the extra tries."""
    with features.edit(m.data) as d:
        d["list"] = {"maker": {"state": "failed", "why": "harmonify's sandbox (Seatbelt) didn't pass its check",
                               "tries": 2, "rows": 0, "over": 0},
                     "missing": {"state": "failed", "why": "the list-maker failed", "tries": 0, "rows": 0, "over": 0},
                     "per_row": 3}


def test_a_list_an_earlier_run_failed_is_made_in_the_next_run(tmp_path, monkeypatch):
    """A list an earlier run failed is made in the next run that reaches a round."""
    m, starts = _inventory_env(tmp_path, monkeypatch, answers=[{**ROWS, "main": [M1]}])
    _failed_earlier(m)
    inv = _inventory(m)  # a run that reaches no round (a finish-only continue) leaves it as it was
    assert features.settled(features.load(m.data))
    edit = features.edit

    def full(*a, **kw):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(features, "edit", full)
    inv.wait(State(m))
    assert starts == [] and features.settled(features.load(m.data))
    monkeypatch.setattr(features, "edit", edit)
    inv.wait(State(m))  # before the same run's next round
    d = features.load(m.data)
    assert starts == ["maker", "missing"] and [d["list"][p]["state"] for p in features.PASSES] == ["done", "done"]
    assert [r["name"] for r in d["rows"] if r["origin"] == "list"][-1] == "Add an item"


def _stalling_env(monkeypatch, probes, notices, script=""):
    """A stand-in Claude Code whose pass prints one line, then stays silent (or, with `notices`, keeps printing
    network retry notices) until it is ended; the stall times are cut short and `probes` answer the network probe once
    the pass has printed (then True); `script`, when given, is the pass instead. Returns the migration and the list
    pass."""
    for name, value in (("NETWORK_STALL", 0.2), ("PROBE_AGAIN", 0.05), ("PROBE_EVERY", 0.05), ("NOTICE_GAP", 0.1)):
        monkeypatch.setattr(stall, name, value)
    probes = iter(probes)

    def reachable(url):
        starting = inv.current and not inv.current.streamlog.replies  # its first line would undo what was seen before
        return starting or next(probes, True)

    monkeypatch.setattr(inventory.network, "reachable", reachable)
    _clock(monkeypatch)
    m = make("Cool_20261029-100000")
    m.sessions.mkdir()
    retry = json.dumps({"type": "system", "subtype": "api_retry", "attempt": 1, "max_retries": 10,
                        "error_status": None, "error": "Connection error"})

    class Tool(ClaudeCode):
        def prepare_round(self, m, kind="migrate"):
            pass

        def env(self, m, kind="migrate"):
            return self._base_env(m, "inventory")

        def login_kind(self, m):
            return "subscription"

        def api_url(self, login):
            return "https://ai.example"

        def inventory_command(self, m, model, effort, prompt, **_):
            if script:
                return [sys.executable, "-c", script]
            loop = f"print({retry!r}, flush=True); time.sleep(0.02)" if notices else "time.sleep(0.05)"
            return [sys.executable, "-c", "import time\nprint('{\"type\": \"system\", \"subtype\": \"init\"}', "
                    f"flush=True)\nfor _ in range(3000):\n    {loop}"]

    monkeypatch.setattr(inventory.ai, "get", lambda name: Tool())
    inv = _inventory(m)
    return m, inv


def _ends(m):
    return [(r["ending"], r["outcome"]) for r in records.read(m) if r["type"] == "inventory"]


def test_a_silent_list_pass_gets_its_grace_once_the_host_is_back():
    class Check:
        down, back_since, now = True, 100.0, 0.0

        def __call__(self):
            return ""

        def clock(self):
            return self.now

    check = Check()
    cur = SimpleNamespace(stall=check, streamlog=SimpleNamespace(notice_last=None))
    for after, ended in ((stall.NETWORK_STALL - 1, ""), (stall.NETWORK_STALL, "network")):
        check.now = check.back_since + after
        assert Inventory._stalled(cur) == ended


def test_a_cut_pauses_the_list_wait_without_using_a_try(monkeypatch):
    """A list pass stalled on the network shows the network pause and is not ended by it; silent past the grace
    after the host is back, it goes back to retry with its try unused, and the retry waits for the host first."""
    m, inv = _stalling_env(monkeypatch, [False, False], notices=False)
    real, alive, waits = inventory.pause.wait, [], []

    class Retry(Exception):
        pass

    def wait(*a, **k):
        alive.append(inv.running() and inv.current.p.poll() is None)
        real(*a, **k)
        waits.append(a)
        if len(waits) == 2:  # the retry's wait: the test ends there
            raise Retry
        alive.append(inv.running() and inv.current.p.poll() is None)

    monkeypatch.setattr(inventory.pause, "wait", wait)
    with pytest.raises(Retry):
        inv.wait(State(m))
    assert [r["cause"] for r in records.read(m) if r["type"] == "pause"] == ["network"] * 2
    assert alive == [True, True, False]  # the retry's wait: no pass runs
    assert _ends(m) == [("network", "retry")]
    assert features.load(m.data)["list"]["maker"].get("tries", 0) == 0


def test_no_list_pass_runs_beside_a_round(tmp_path, monkeypatch):
    """List first, on every system (older Windows: a pass's hidden labels and a round's clash): the maker, its retry
    and the missing pass all end before any of the first round's setup (its env, its prepare) or the round itself, and
    none starts during or after the rounds."""
    m, starts = _inventory_env(tmp_path, monkeypatch, answers=[{"no": "rows"}, ROWS])  # a retry, then the rows
    inv = _inventory(m)
    Tool = type(inventory.ai.get("claude"))  # the stand-in tool, the rounds' too
    seen, live = [], []
    started, ended, prepared, env = agent_loop.session_started, agent_loop._end_session, agent_loop.prepare_round, \
        Tool.env

    def note(what):  # what happened, with a list pass running, a round running, the list settled
        seen.append((what, inv.running(), bool(live), features.settled(features.load(m.data))))

    def start(m, backend, kind, *a, **k):  # a session's process has just started
        note(kind)
        live.extend([1] if kind == "round" else [])
        return started(m, backend, kind, *a, **k)

    def end(*a, **k):
        live.clear()
        return ended(*a, **k)

    def prepare(m, backend, state, url, event, kind="migrate"):
        note(f"prepare {kind}")
        return prepared(m, backend, state, url, event, kind)

    def tool_env(self, m, kind="migrate"):
        note(f"env {kind}")
        return env(self, m, kind)

    monkeypatch.setattr(agent_loop, "session_started", start)
    monkeypatch.setattr(agent_loop, "_end_session", end)
    monkeypatch.setattr(agent_loop, "prepare_round", prepare)
    monkeypatch.setattr(Tool, "env", tool_env)
    (o, n, _, _) = _loop(m.folder, monkeypatch, [QUIET] * 3, inventory=inv)
    assert (o[0], starts) == ("no-progress", ["maker", "maker", "missing"])
    passes = [i for i, e in enumerate(seen) if "inventory" in e[0]]
    rounds = [e for e in seen if "inventory" not in e[0]]
    assert [e[0] for e in seen].count("inventory") == 3 and {"env inventory", "prepare inventory"} <= {e[0] for e in seen}
    assert {"env migrate", "prepare migrate", "round"} <= {e[0] for e in rounds}
    # every pass, its prepare included, before the round's first env or prepare; none with a round running
    assert passes[-1] < seen.index(rounds[0]) and not any(e[2] for e in seen if "inventory" in e[0])
    # nothing of a round with a pass running or the list unsettled
    assert all(not running and settled for _, running, _, settled in rounds)
    assert n == 2 and features.load(m.data)["rows"]  # round 1's snapshot after the list: its rows aren't its change


def test_notices_with_the_host_reachable_use_a_try(monkeypatch):
    """Network notices still coming the stall time after the host answered the probe: a crash that uses a try."""
    m, inv = _stalling_env(monkeypatch, [], notices=True)
    inv.tick(True)
    _until_idle(inv)
    (rec,) = [r for r in records.read(m) if r["type"] == "inventory"]
    assert (rec["exit"], rec["ending"], rec["outcome"]) == ("retrying", "crash", "retry")
    assert rec["span_s"] >= rec["tools_s"] >= 0 and rec["stream"] == "inventory-maker-1.jsonl"  # the report's output/s
    assert "Connection error" in rec["why"]
    assert features.load(m.data)["list"]["maker"]["tries"] == 1


def test_a_pass_that_gives_up_on_a_cut_keeps_its_try(monkeypatch):
    """Claude Code ends its turn by itself during a cut, before the pass's own check would (measured: about 193 s):
    read as network, the pass goes back to retry with its try unused."""
    error = json.dumps({"type": "result", "subtype": "success", "is_error": True,
                        "result": "API Error: Connection error."})
    m, inv = _stalling_env(monkeypatch, [False] * 10, notices=False,
                           script=f"import sys\nprint({error!r})\nsys.exit(1)")
    inv.tick(True)
    _until_idle(inv)
    assert _ends(m) == [("network", "retry")]
    assert features.load(m.data)["list"]["maker"].get("tries", 0) == 0



def test_a_usage_limit_waits_for_its_reset_without_using_a_try(monkeypatch):
    """The AI account at its limit when the list is made: the list waits for the reset, as a round would, and keeps
    both its tries for after it (never two tries used up in two seconds, and a run with no list)."""
    resets = time.time() + 3600
    limit = json.dumps({"type": "rate_limit_event", "rate_limit_info": {"status": "rejected", "resetsAt": resets}})
    failed = json.dumps({"type": "result", "is_error": True, "result": "You've hit your weekly limit"})
    m, inv = _stalling_env(monkeypatch, [], notices=False,
                           script=f"import sys\nprint({limit!r})\nprint({failed!r})\nsys.exit(1)")
    waits = []

    class Reset(Exception):
        pass

    def wait(m_, resets_at, state, event="", said=""):
        waits.append((resets_at, said))
        raise Reset

    monkeypatch.setattr(agent_loop, "_wait_usage_limit", wait)
    with pytest.raises(Reset):
        inv.wait(State(m))
    assert waits == [(resets, "You've hit your weekly limit")]
    assert _ends(m) == [("usage-limit", "retry")]
    lst = features.load(m.data)["list"]
    assert lst["maker"]["state"] == "retry" and lst["maker"].get("tries", 0) == 0
    assert not features.settled({"list": lst})


def test_each_main_feature_gets_one_main_check_built_from_its_path():
    answer = {"main": [M1 | {"evidence": ["Main.kt:12"]},
                       {"id": "M2", "name": "Edit items", "source": '"Edit items"', "path": "tap an item, type, save",
                        "expected": ""}],  # an empty expected is never refused
              "rows": [_row("Add an empty item", main="M1"), _row("Dark theme"), _row("Delete")]}
    rows, _, _ = inventory.validate(answer)
    d = features.empty()
    assert features.merge(d, "maker", rows, 1, inventory.validate_main(answer)) == 5
    assert [(r["id"], r["main"], r["name"], r["detail"]["steps"], r["detail"]["expected"], r["detail"]["evidence"])
            for r in d["rows"][:2]] == [("L001", "M1", "Add items", "tap +", "a new row", ["Main.kt:12"]),
                                        ("L002", "M2", "Edit items", "tap an item, type, save", "", [])]
    assert [r["main"] for r in d["rows"][2:]] == ["detail"] * 3  # the AI's own link is never kept
    assert d["list"]["maker"]["rows"] == d["announce"] == 5
    assert [x.rows for x in features.score(d, {}).main] == [("L001",), ("L002",)]
    e = features.empty()
    features.merge(e, "maker", [_row("Add")], 1, main=[])
    assert e["main"] == [] and len(e["rows"]) == 1  # the key exists even when empty


def test_a_main_feature_the_missing_pass_adds_gets_its_main_check():
    m2 = {"id": "M2", "name": "Sync", "source": '"Sync"', "path": "tap sync", "expected": "synced", "evidence": [],
          "needs": "an account"}
    d = features.empty()
    features.merge(d, "maker", [_row("Delete")], 1, main=[M1])
    assert features.merge(d, "missing", [_row("Sync now", main="M2"), _row("Edit", main="M1")], 2,
                          main=[M1, m2]) == 3  # M1 repeated: no second main check
    assert [x["id"] for x in d["main"]] == ["M1", "M2"]
    assert [(r["id"], r["origin"], r["main"]) for r in d["rows"][2:]] == [
        ("N001", "missing", "M2"), ("N002", "missing", "detail"), ("N003", "missing", "detail")]
    assert d["rows"][2]["detail"] == {"steps": "tap sync", "expected": "synced", "evidence": [], "needs": "an account"}
    old = features.empty()
    old["list"]["maker"]["state"] = "done"
    assert features.merge(old, "missing", [_row("X", main="M1")], 2, main=[m2]) == 1
    assert "main" not in old and old["rows"][0]["main"] == "detail"  # only the maker creates the key


def test_a_missing_pass_adds_a_main_feature_only_with_a_quote_from_the_description():
    text = "Full description (fastlane/metadata/android/en-US/full_description.txt):\nKeep  lists\nin sync"
    assert inventory.quoted('"Keep lists in sync"', text)  # whitespace collapsed
    assert not inventory.quoted('"Share lists by mail"', text)
    assert not inventory.quoted("the app is useless without it: Main.kt:3", text)
    assert not inventory.quoted('""', text)
    assert not inventory.quoted('"Full description"', text)  # harmonify's own label, not the app's text
    assert not inventory.quoted('"App name (launcher label): Keep"', text + "\n\nApp name (launcher label): Keep")
    assert not inventory.quoted('"in sync"', text)  # under 12 characters
    # M1 repeated as is (a copy: its row keeps the link), M2 reused for something else (its row -> detail), M7 new
    have = {"M1": "Add items", "M2": "Edit items"}
    kept, rows = inventory.keep_missing(
        [{"id": "M1", "name": "add  ITEMS", "source": "x", "path": "p"},
         {"id": "M2", "name": "Share lists", "source": '"Keep lists in sync"', "path": "p"},
         {"id": "M7", "name": "Sync", "source": '"Keep lists in sync"', "path": "p"},
         {"id": "M8", "name": "Mail", "source": '"Share lists by mail"', "path": "p"}],
        [{"name": "a", "main": "M1"}, {"name": "b", "main": "M2"}, {"name": "c", "main": "M7"},
         {"name": "d", "main": "M8"}], have, text)
    assert [e["id"] for e in kept] == ["M7"] and [r["main"] for r in rows] == ["M1", "detail", "M7", "detail"]


@pytest.mark.symlinks
def test_the_description_is_read_from_fixed_places_cut_and_never_through_a_link(tmp_path):
    src = tmp_path / "src"
    meta = src / "fastlane/metadata/android/en-US"
    meta.mkdir(parents=True)
    (meta / "full_description.txt").write_text("x" * 9000)
    (tmp_path / "elsewhere.txt").write_text("linked title")
    (meta / "title.txt").symlink_to(tmp_path / "elsewhere.txt")
    (src / "README.md").write_text("A list app")
    out = inventory.description(src)
    assert out.described and "Full description (fastlane/metadata/android/en-US/full_description.txt):" in out.text
    assert "x" * 8192 in out.text and "x" * 8193 not in out.text and "linked title" not in out.text
    assert "README (README.md):\nA list app" in out.text
    labelled = android(tmp_path / "bare", **{"app/src/main/res/values/strings.xml":
                                            '<resources><string name="n">Cool Mall</string></resources>'})
    bare = inventory.description(labelled)  # the label alone is no description
    assert not bare.described and inventory.fence(bare).startswith("```\nNone: the app has no store text")
    assert "App name (launcher label): Cool Mall" in inventory.fence(bare)


def test_an_ios_apps_store_text_label_and_words(tmp_path, monkeypatch):
    """An iOS app: fastlane deliver's store text under the same labels (so a quote of a label line is still no
    quote), its name as Xcode's build settings gave it (the record's app), and the goal in Swift words."""
    src = tmp_path / "src"
    meta = src / "fastlane/metadata/en-US"
    meta.mkdir(parents=True)
    for name, text in (("name.txt", "Rainy"), ("subtitle.txt", "Weather at a glance"),
                       ("description.txt", "Forecasts")):
        (meta / name).write_text(text)
    out = inventory.description(src, ios_label="Rainy Days")
    assert out.described and "Title (fastlane/metadata/en-US/name.txt):\nRainy" in out.text
    assert "Short description (fastlane/metadata/en-US/subtitle.txt):\nWeather at a glance" in out.text
    assert "Full description (fastlane/metadata/en-US/description.txt):\nForecasts" in out.text
    assert out.text.endswith("App name: Rainy Days")
    assert not inventory.quoted('"Title (fastlane/metadata/en-US/name.txt):"', out.text)
    assert not inventory.quoted('"App name: Rainy Days"', out.text)
    assert "the app's first screen" in inventory.fence(inventory.description(tmp_path / "none", ios_label=""), True)
    read = []
    monkeypatch.setattr(inventory.project, "read", lambda source: read.append(source))  # Android's reader
    m, starts = _inventory_env(tmp_path, monkeypatch, answers=[{"rows": [_row("Add a city")]}])
    layout.write_record(m, json.loads(m.record_file.read_text()) | {"source_platform": "ios", "app": "Rainy Days"})
    (m.work / "source").mkdir(parents=True)
    inv = _inventory(m)
    inv.tick(True)
    goal = (m.inventory / "INVENTORY-GOAL.md").read_text()
    assert "Swift or Objective-C" in goal and "a newer iOS version" in goal
    assert "going back: iOS has no back key" in goal and "the app's first screen" in goal
    assert "App name: Rainy Days" in goal and "{os}" not in goal and "Android" not in goal and "launcher" not in goal
    _until(inv, lambda: features.load(m.data)["rows"])  # the merge reads the description again
    assert read == []


def test_an_ios_apps_name_is_its_records_read_once_and_a_broken_record_reads_as_android(monkeypatch):
    """The name comes from the record layout.open reads, once: a record replaced by a broken one between two reads
    crashed the pass. A record harmonify can't read describes the app as Android's, as before."""
    m = make("Rainy_20261028-100000")
    layout.write_record(m, json.loads(m.record_file.read_text()) | {"source_platform": "ios", "app": "Rainy Days"})
    (m.work / "source").mkdir(parents=True)
    inv, real, reads = _inventory(m), config._load, []

    def once(path):  # the first read sees the record, every later one a broken file
        reads.append(path)
        if len(reads) > 1:
            raise config.ConfigError.keyed("config.unreadable", path=path, error="JSONDecodeError")
        return real(path)

    monkeypatch.setattr(config, "_load", once)
    assert inv._description().text == "App name: Rainy Days"
    monkeypatch.setattr(config, "_load", real)
    m.record_file.write_text("{")
    monkeypatch.setattr(inventory.project, "read", lambda source: SimpleNamespace(label="Rainy"))  # Android's reader
    assert inv._description().text == "App name (launcher label): Rainy"


def test_a_pass_reads_the_record_once_for_its_goal_and_description(tmp_path, monkeypatch):
    """The goal's platform and the description's app name come from one read of the record: a record replaced
    by a broken one after that read never pairs an iOS goal with an Android description."""
    m, starts = _inventory_env(tmp_path, monkeypatch, answers=[{"rows": [_row("Add a city")]}])
    layout.write_record(m, json.loads(m.record_file.read_text()) | {"source_platform": "ios", "app": "Rainy Days"})
    (m.work / "source").mkdir(parents=True)
    monkeypatch.setattr(inventory.project, "read", lambda source: SimpleNamespace(label="Rainy"))  # Android's reader
    real, reads = config._load, []

    def once(path):  # the record's first read sees it, every later one a broken file
        if Path(path) == m.record_file:
            reads.append(path)
            if len(reads) > 1:
                raise config.ConfigError.keyed("config.unreadable", path=path, error="JSONDecodeError")
        return real(path)

    monkeypatch.setattr(config, "_load", once)
    inv = _inventory(m)
    inv.tick(True)
    goal = (m.inventory / "INVENTORY-GOAL.md").read_text()
    assert "Swift or Objective-C" in goal and "App name: Rainy Days" in goal and "launcher" not in goal


def test_an_android_apps_play_text_wins_over_a_root_fastlane_folder(tmp_path):
    """fastlane deliver's folder is an iOS app's store text: an Android app's own Play text is read as before."""
    src = tmp_path / "src"
    (src / "app/src/main/play/listings/en-US").mkdir(parents=True)
    (src / "app/src/main/play/listings/en-US/title.txt").write_text("Play title")
    (src / "fastlane/metadata/en-US").mkdir(parents=True)
    (src / "fastlane/metadata/en-US/name.txt").write_text("Store name")
    out = inventory.description(src)
    assert "Title (app/src/main/play/listings/en-US/title.txt):\nPlay title" in out.text and "Store name" not in out.text


def test_a_pass_answer_writes_main_and_the_goal_quotes_the_description(tmp_path, monkeypatch):
    maker = {"main": [M1 | {"id": " M1 ", "name": " Add  items"}, {"id": "M1", "name": "dup", "source": "", "path": ""},
                      {"id": "X", "name": "bad"}],  # an id and a name with spaces around are collapsed
             "rows": [_row("Add an item", main="M1"), _row("Dark theme")]}
    missing = {"main": [{"id": "M2", "name": "Sync", "source": '"Keep lists in sync"', "path": "p"},
                        {"id": "M3", "name": "Mail", "source": '"mail"', "path": "p"}],
               "rows": [_row("Sync now", main="M2"), _row("Mail it", main="M3")]}
    m, starts = _inventory_env(tmp_path, monkeypatch, answers=[maker, missing])
    (m.work / "source").mkdir(parents=True)
    (m.work / "source/README.md").write_text("Keep lists in sync\n```\nnot a fence")
    inv = _inventory(m)
    inv.tick(True)
    goal = (m.inventory / "INVENTORY-GOAL.md").read_text()
    assert "README (README.md):\nKeep lists in sync\n\'\'\'\nnot a fence\n```" in goal and "{description}" not in goal
    assert "{per_row}" not in goal and "at most 3 of these ids" in goal
    assert "a newer Android version" in goal and "{os}" not in goal and "{list_read}" not in goal
    _until(inv, lambda: starts == ["maker", "missing"])
    shown = json.loads((m.inventory / "MAKER-ROWS.json").read_text())
    assert shown["main"] == [{"id": "M1", "name": "Add items", "path": "tap +"}]
    assert [(r["name"], r["main"]) for r in shown["rows"]] == [("Add items", "M1"), ("Add an item", "detail"),
                                                               ("Dark theme", "detail")]
    _until_idle(inv)
    d = features.load(m.data)
    assert d["described"] is True and [e["id"] for e in d["main"]] == ["M1", "M2"]
    assert [r["main"] for r in d["rows"]] == ["M1", "detail", "detail", "M2", "detail", "detail"]


def test_steps_and_a_path_written_as_lists_of_steps_are_kept():
    rows, why, _ = inventory.validate({"rows": [{"name": "Add", "steps": ["Open the list.", "Tap +"], "expected": ["Shown"]}]})
    assert why == "" and rows[0]["steps"] == "Open the list.; Tap +" and rows[0]["expected"] == "Shown"
    main = inventory.validate_main({"main": [{"id": "M1", "name": "Add", "path": ["Launch.", 7, "Tap +"]}]})
    assert main[0]["path"] == "Launch.; Tap +"


def _anchor_set(n):
    """A stored anchor set of `n` units, all on one screen."""
    return {"version": 1, "screens": [{"id": "S01", "name": "Main", "file": "app/src/Main.kt"}],
            "units": [{"id": f"A{i:0{max(3, len(str(n)))}d}", "screen": "S01", "kind": "handler", "label": f"Do {i}", "name": f"do{i}",
                       "line": i, "file": "app/src/Main.kt"} for i in range(1, n + 1)],
            "dropped": {}, "cut": False}


def _fake_extract(monkeypatch, got):
    calls = []
    monkeypatch.setattr(inventory.anchors, "extract", lambda source, **_: calls.append(source) or got)
    return calls


def test_maker_start_stores_anchors_once_and_writes_the_text(tmp_path, monkeypatch):
    m, starts = _inventory_env(tmp_path, monkeypatch, answers=[])
    calls = _fake_extract(monkeypatch, _anchor_set(2))
    unlink = inventory.files.unlink_beneath

    def windows_unlink(root, rel):  # Windows' walk refuses a root that doesn't exist (open_root), outside its suppress
        if not root.is_dir():
            raise OSError(40, "a link or not a folder", str(root))
        unlink(root, rel)

    monkeypatch.setattr(inventory.files, "unlink_beneath", windows_unlink)
    assert not m.inventory.exists()  # a new migration's first maker start
    inv = _inventory(m)
    for _ in range(2):  # a retry or a resumed run reuses the stored set
        inv.tick(True)
        assert (m.inventory / "ANCHORS.txt").read_text() == inventory.anchors.text(_anchor_set(2))
        inv.stop()
    assert starts == ["maker", "maker"] and calls == [m.work / "source"]
    assert inventory.stored_anchors(m) == _anchor_set(2)
    aborted = make("Bad_20261031-100000")  # an aborted extraction is stored too: never run again, no text
    aborted.sessions.mkdir()
    (aborted.inventory).mkdir()
    (aborted.inventory / "ANCHORS.txt").write_text("an earlier pass's")
    calls = _fake_extract(monkeypatch, {**_anchor_set(0), "aborted": True})
    inv = _inventory(aborted)
    for _ in range(2):
        inv.tick(True)
        assert not (aborted.inventory / "ANCHORS.txt").exists()
        inv.stop()
    assert len(calls) == 1 and inventory.stored_anchors(aborted)["aborted"] is True
    damaged = _anchor_set(1)
    del damaged["units"][0]["file"]  # edited by hand: read as no anchors, never a crash in ANCHORS.txt
    aborted.records.joinpath("anchors.json").write_text(json.dumps(damaged))
    assert inventory.stored_anchors(aborted) is None


def test_maker_start_extracts_with_the_records_platform(tmp_path, monkeypatch):
    m, _ = _inventory_env(tmp_path, monkeypatch, answers=[])
    record = json.loads(m.record_file.read_text())
    m.record_file.write_text(json.dumps(record | {"source_platform": "ios", "target": ["ios/Shop.xcodeproj", "Shop"]}))
    calls = []
    monkeypatch.setattr(inventory.anchors, "extract", lambda source, **kw: calls.append(kw) or _anchor_set(1))
    inv = _inventory(m)
    inv.tick(True)
    inv.stop()
    assert calls == [{"platform": "ios", "target": ("ios/Shop.xcodeproj", "Shop")}]  # the app's own target


def _missing_start(m, rows, list_anchors, not_user_facing=None):
    """features.json as a merged maker left it, with `rows` (name, origin, anchors, state, reason) added."""
    with features.edit(m.data) as d:
        d["list"]["maker"]["state"] = "done"
        if list_anchors:
            d["list"]["anchors"] = list_anchors
        if not_user_facing:
            d["list"]["not_user_facing"] = not_user_facing
        for name, origin, cited, state, reason in rows:
            row = features._row(d, features.add(d, name, origin, 1))
            row.update(anchors=cited, state=state, reason=reason)


def test_missing_pass_gets_only_uncovered_anchors(tmp_path, monkeypatch):
    m, starts = _inventory_env(tmp_path, monkeypatch, answers=[])
    calls = _fake_extract(monkeypatch, _anchor_set(0))
    m.records.joinpath("anchors.json").write_text(json.dumps(_anchor_set(6)))
    _missing_start(m, [("Do 1", "list", ["A001"], "open", ""),
                       ("Do 5", "list", ["A005"], "dropped", "duplicate of L001"),  # counts for L001
                       ("Do 4", "ai", ["A004"], "open", ""),  # the AI's own rows cover nothing
                       ("Do 6", "list", ["A099", "A4", "A0004"], "open", "")],  # unknown ids, aliases too
                   {"version": 1, "units": 6, "cut": False},
                   {"A002": "dup:A001", "A003": "dup:A004", "A006": "dead"})  # an older list's dup: covers nothing
    d = features.load(m.data)
    assert inventory.coverage(d, _anchor_set(6)) == ({"A001", "A005"}, {"A006"}, {"A002", "A003", "A004"})
    assert features.citations(d) == {"A001": frozenset({"L001"}), "A005": frozenset({"L001"})}
    inv = _inventory(m)
    inv.tick(False)
    assert starts == ["missing"] and calls == []
    assert (m.inventory / "ANCHORS.txt").read_text() == inventory.anchors.text(_anchor_set(6), {"A002", "A003", "A004"})
    rows = json.loads((m.inventory / "MAKER-ROWS.json").read_text())["rows"]
    assert [r["anchors"] for r in rows] == [["A001"], ["A005"], ["A099", "A4", "A0004"]]
    inv.stop()


def test_a_list_merged_before_anchors_gets_none(tmp_path, monkeypatch):
    m, starts = _inventory_env(tmp_path, monkeypatch, answers=[])
    calls = _fake_extract(monkeypatch, _anchor_set(2))
    _missing_start(m, [("Do 1", "list", ["A001"], "open", "")], None)
    m.inventory.mkdir()
    (m.inventory / "ANCHORS.txt").write_text("the maker's")
    inv = _inventory(m)
    inv.tick(False)
    assert starts == ["missing"] and calls == []
    assert not (m.inventory / "ANCHORS.txt").exists() and not (m.records / "anchors.json").exists()
    inv.stop()


def _two_screens():
    """Six stored units: A001-A003 on S01, A004-A005 on S02, A006 shared."""
    s = _anchor_set(6)
    s["screens"].append({"id": "S02", "name": "Edit", "file": "app/src/Edit.kt"})
    for u in s["units"][3:5]:
        u["screen"] = "S02"
    s["units"][5]["screen"] = "shared"
    return s


LIST_ANCHORS = {"version": 1, "units": 6, "cut": False}


def _shaped(sizes):
    """A stored anchor set whose screen i holds sizes[i] units (ids in order)."""
    s = _anchor_set(sum(sizes))
    s["screens"] = [{"id": f"S{i + 1:03d}", "name": f"Tool {i}", "file": f"app/src/T{i}.kt"} for i in range(len(sizes))]
    k = 0
    for i, n in enumerate(sizes):
        for u in s["units"][k:k + n]:
            u["screen"] = f"S{i + 1:03d}"
        k += n
    return s


BIG = [60] * 40 + [3] * 71  # a large app's shape: few busy screens, 2,613 places, 871 rows at 3 a row


def test_a_big_app_gets_a_stored_grain_and_a_plan(tmp_path, monkeypatch):
    """An app whose screens can't fit at 3 places a row gets a coarser grain, stored with the list and used by every
    check of it, and a per-screen plan in the goal and ANCHORS.txt."""
    m, starts = _inventory_env(tmp_path, monkeypatch, answers=[])
    _fake_extract(monkeypatch, _shaped(BIG))
    inv = _inventory(m)
    inv.tick(True)
    assert starts == ["maker"] and features.load(m.data)["list"]["per_row"] == 6
    goal = (m.inventory / "INVENTORY-GOAL.md").read_text()
    assert "at most 6 of these ids" in goal and "1,000 rows" in goal and "about" in goal
    text = (m.inventory / "ANCHORS.txt").read_text()
    assert "## S001 Tool 0 (T0.kt) about 10 rows\n" in text and "## S041 Tool 40 (T40.kt) about 1 row\n" in text
    inv.stop()
    ids = [u["id"] for u in _shaped(BIG)["units"][:8]]
    answer = {"rows": [_row("Many") | {"anchors": ids}]}
    assert inventory.validate(answer, _shaped(BIG), per_row=6)[0][0]["anchors"] == ids[:6]
    assert inventory.validate(answer, _shaped(BIG))[0][0]["anchors"] == ids[:3]
    d = features.empty() | {"rows": []}
    d["list"]["per_row"] = 6
    features.merge(d, "maker", [_row("Many") | {"anchors": ids[:2], "main": "detail", "detail": {}} for _ in [0]], 1,
                   [], {"anchors": _shaped(BIG)})
    d["list"]["missing"]["state"] = "running"
    features.merge(d, "missing", [], 1, [], {"anchors": _shaped(BIG), "attach": [{"row": "L001", "anchors": ids}]})
    assert d["rows"][0]["anchors"] == ids[:6]  # attach keeps the stored grain


def test_both_passes_check_their_answers_at_the_stored_grain(tmp_path, monkeypatch):
    """The maker's answer is checked at the stored grain (6 ids a row kept, not 3), and the missing pass, which has
    no pass after it, isn't told to leave anything."""
    ids = [u["id"] for u in _shaped(BIG)["units"][:8]]
    m, starts = _inventory_env(tmp_path, monkeypatch, answers=[{"rows": [_row("Many") | {"anchors": ids}]}])
    _fake_extract(monkeypatch, _shaped(BIG))
    inv = _inventory(m)
    inv.tick(True)
    _until(inv, lambda: starts == ["maker", "missing"])
    goal = (m.inventory / "INVENTORY-GOAL.md").read_text()
    assert "at most 6 of these ids" in goal and "once the list has about 900 rows" not in goal
    assert features.load(m.data)["rows"][0]["anchors"] == ids[:6]
    inv.stop()


def test_a_list_made_before_keeps_three(tmp_path, monkeypatch):
    """A list merged before the grain was stored keeps 3 a row, whatever its stored set is now."""
    m, starts = _inventory_env(tmp_path, monkeypatch, answers=[])
    _fake_extract(monkeypatch, _anchor_set(0))
    m.records.joinpath("anchors.json").write_text(json.dumps(_shaped(BIG)))
    _missing_start(m, [("Do 1", "list", ["A0001"], "open", "")], {"version": 1, "units": 2613, "cut": False})
    inv = _inventory(m)
    inv.tick(False)
    goal = (m.inventory / "INVENTORY-GOAL.md").read_text()
    assert starts == ["missing"] and "at most 3 of these ids" in goal and "1,000 rows" not in goal
    assert " rows\n" not in (m.inventory / "ANCHORS.txt").read_text() and "per_row" not in features.load(m.data)["list"]
    inv.stop()


def test_try_two_after_too_many_rows_is_coarser_and_told(tmp_path, monkeypatch):
    """A try refused for more than 1,000 rows makes the next coarser and says why, never the same goal again."""
    m, starts = _inventory_env(tmp_path, monkeypatch, answers=[{"rows": [{"name": f"R{i}"} for i in range(1001)]}])
    _fake_extract(monkeypatch, _shaped([12] * 100))  # 400 rows at 3: fits, but this try overpacks
    inv = _inventory(m)
    inv.tick(True)
    first = (m.inventory / "INVENTORY-GOAL.md").read_text()
    _until_idle(inv)
    lst = features.load(m.data)["list"]
    assert lst["maker"]["state"] == "retry" and lst["maker"]["over"] == 1001 and lst["per_row"] == 3
    inv.tick(True)
    goal = (m.inventory / "INVENTORY-GOAL.md").read_text()
    assert starts == ["maker", "maker"] and features.load(m.data)["list"]["per_row"] == 4
    assert "1,001 rows" in goal and "at most 4 of these ids" in goal and "1,001 rows" not in first
    assert "may carry more anchors" in goal and "leave the rest to the next pass" not in goal
    inv.stop()  # stopped mid-try: a resumed run starts it again with the same grain
    inv.tick(True)
    assert features.load(m.data)["list"]["per_row"] == 4 and starts == ["maker"] * 3  # not 6
    inv.stop()
    with features.edit(m.data) as d:  # that try refused for its length too: the list failed
        d["list"]["maker"].update(state="failed", tries=2, over=1001)
        d["list"]["missing"]["state"] = "failed"
    inv = _inventory(m)  # the next run's first try is coarser again
    inv.wait(State(m))
    assert features.load(m.data)["list"]["per_row"] > 4 and starts == ["maker"] * 5


def test_at_the_cap_try_two_leaves_the_rest_to_the_missing_pass(tmp_path, monkeypatch):
    """At grain 6 a try refused for its length can't be coarser: the maker is told to stop near the limit and leave
    the rest to the missing pass, never that a row may carry more."""
    m, starts = _inventory_env(tmp_path, monkeypatch, answers=[{"rows": [{"name": f"R{i}"} for i in range(1001)]}])
    _fake_extract(monkeypatch, _shaped(BIG))
    inv = _inventory(m)
    inv.tick(True)
    first = (m.inventory / "INVENTORY-GOAL.md").read_text()
    assert "once the list has about 900 rows" in first and "the next pass gets every anchor no row covers" in first
    _until_idle(inv)
    inv.tick(True)
    goal = (m.inventory / "INVENTORY-GOAL.md").read_text()
    assert starts == ["maker", "maker"] and features.load(m.data)["list"]["per_row"] == 6
    assert "1,001 rows" in goal and "stop at about 900 rows and leave the rest" in goal
    assert "may carry more anchors" not in goal
    inv.stop()


def test_a_damaged_grain_or_length_reads_as_none(tmp_path, monkeypatch):
    """A hand-edited features.json: a grain that isn't 3..6 reads as 3, a refused length that isn't a number as none."""
    assert [features.per_row({"per_row": v}) for v in ("6", 7, 2, True, None, 4)] == [3, 3, 3, 3, 3, 4]
    m, starts = _inventory_env(tmp_path, monkeypatch, answers=["not a list"])
    _fake_extract(monkeypatch, _two_screens())
    inv = _inventory(m)
    inv.tick(True)
    _until_idle(inv)
    path = m.data / features.FILE
    d = json.loads(path.read_text())
    d["list"]["maker"]["over"] = "1500"
    path.write_text(json.dumps(d))
    inv.tick(True)
    assert starts == ["maker", "maker"] and "1,500" not in (m.inventory / "INVENTORY-GOAL.md").read_text()
    inv.stop()


def test_try_two_after_another_failure_gets_the_same_goal(tmp_path, monkeypatch):
    m, starts = _inventory_env(tmp_path, monkeypatch, answers=["not a list"])
    _fake_extract(monkeypatch, _two_screens())
    inv = _inventory(m)
    inv.tick(True)
    first = (m.inventory / "INVENTORY-GOAL.md").read_text()
    _until_idle(inv)
    assert features.load(m.data)["list"]["maker"].get("over", 0) == 0
    inv.tick(True)
    assert starts == ["maker", "maker"] and (m.inventory / "INVENTORY-GOAL.md").read_text() == first
    inv.stop()
    d = features.empty() | {"rows": []}
    d["list"]["maker"]["over"] = 1500
    features.merge(d, "maker", [], 1, [], {})
    assert "over" not in d["list"]["maker"]  # a merged pass is no longer over


def test_an_app_that_fits_gets_todays_goal_and_anchors_text(tmp_path, monkeypatch):
    """Grain 3: the goal names the app's source folder and has no big-app plan or limit line; ANCHORS.txt has no row
    counts."""
    m, starts = _inventory_env(tmp_path, monkeypatch, answers=[])
    _fake_extract(monkeypatch, _two_screens())
    inv = _inventory(m)
    inv.tick(True)
    goal = (m.inventory / "INVENTORY-GOAL.md").read_text()
    assert features.load(m.data)["list"]["per_row"] == 3
    assert f"`{m.work / 'source'}` is an app's original source code" in goal and "{source}" not in goal
    assert "1,000 rows" not in goal and (m.inventory / "ANCHORS.txt").read_text() == \
        inventory.anchors.text(_two_screens())
    inv.stop()



def test_row_anchors_keep_three_on_one_screen_plus_shared():
    stored = _two_screens()
    answer = {"rows": [_row("Edit") | {"anchors": ["A099", "A004", "A001", "A006", "A005", "A4", 7]},
                       _row("Shared first") | {"anchors": ["A006", "A001", "A002", "A003", "A004"]},
                       _row("Not a list") | {"anchors": "A001"}],
              "main": [M1 | {"anchors": ["A002", "A004", "A006"]}]}
    rows, why, extra = inventory.validate(answer, stored)
    assert why == "" and [r["anchors"] for r in rows] == [["A004", "A006", "A005"], ["A006", "A001", "A002"], []]
    assert extra["dropped_ids"] == 6  # A099, A001 (off screen), A4, 7; then A003 (a fourth) and A004 (off screen)
    main = inventory.validate_main(answer, stored)
    assert main[0]["anchors"] == ["A002", "A006"]
    d = features.empty()
    features.merge(d, "maker", rows, 1, main, extra | {"anchors": stored})
    assert [r["anchors"] for r in d["rows"]] == [["A002", "A006"], ["A004", "A006", "A005"],
                                                 ["A006", "A001", "A002"], []]  # the main check first
    assert d["list"]["anchors"] == LIST_ANCHORS and "anchors" not in d["main"][0]
    rows, _, extra = inventory.validate(answer)  # no stored anchors: none kept, none counted
    assert [r["anchors"] for r in rows] == [[], [], []] and extra["dropped_ids"] == 0
    assert inventory.validate_main(answer)[0]["anchors"] == []


def test_not_user_facing_codes_and_attach_are_validated():
    stored = _two_screens()
    answer = {"not_user_facing": [
        {"id": "A001", "why": "debug"}, {"id": "A002", "why": "Dead: nothing opens it"}, {"id": "A003", "why": "dup: A001"},
        {"id": "A004", "why": "other: shown only on tablets"}, {"id": "A005", "why": "nope"},
        {"id": "A006", "why": "other: " + "x" * 61}, {"id": "A099", "why": "debug"}, {"id": "A005", "why": "other: same as A041"},
        {"id": "A005", "why": "other:checked by L004"}, {"id": "A001", "why": "dead"},
        # the other: text is asked for in Chinese; an id beside Chinese text is still an id
        {"id": "A005", "why": "other:已由L004覆盖"}, {"id": "A005", "why": "other:与A041相同"},
        {"id": "A005", "why": "other:与M1重复"}, {"id": "A005", "why": "other:见L004"},
        {"id": "A005", "why": "other:已由主列表检查"}, {"id": "A003", "why": "other:记录数据库是否已完成初始化"}],
        "attach": [{"row": "L001", "anchors": ["A004", "A001"]}, {"row": "F001", "anchors": ["A005"]},
                   {"row": "N099", "anchors": ["A005"]}, {"row": "L002", "anchors": ["A005"]}]}
    rows, why, extra = inventory.validate(answer, stored, given={"A004", "A005"})
    assert (rows, why) == ([], "no rows")
    # dup: is gone, and an other: saying the place is checked elsewhere is refused
    assert extra["not_user_facing"] == {"A001": "debug", "A002": "dead", "A004": "other:shown only on tablets",
                                        "A003": "other:记录数据库是否已完成初始化"}
    assert [a["row"] for a in extra["attach"]] == ["L001", "F001", "N099", "L002"]
    assert extra["attach"][0]["anchors"] == ["A004"] and extra["dropped_ids"] == 1  # A001 wasn't given
    assert inventory.validate(answer, stored)[2]["attach"] == []  # the maker never attaches
    d = features.empty()
    d["list"]["maker"]["state"], d["list"]["anchors"] = "done", LIST_ANCHORS
    for origin, cited in (("list", ["A006"]), ("list", ["A001"]), ("ai", [])):
        features.add(d, "x", origin, 1, anchors=cited)
    features.merge(d, "missing", rows, 2, extra=(extra := extra | {"anchors": stored}))
    # F001 is the AI's own, N099 doesn't exist, L002's anchors are on S01
    assert [r["anchors"] for r in d["rows"]] == [["A006", "A004"], ["A001"], []]
    assert extra["attached"] == 1 and extra["dropped_ids"] == 4


def _anchored_run(tmp_path, monkeypatch):
    """A maker that cites anchors and marks one, then a missing pass that only attaches and marks; returns the
    migration and the missing pass's answer."""
    maker = {"rows": [_row("Edit") | {"anchors": ["A004", "A001"]}, _row("Look") | {"anchors": ["A006"]}],
             "not_user_facing": [{"id": "A002", "why": "debug"}]}
    missing = {"attach": [{"row": "L001", "anchors": ["A005", "A001", "A003"]}],
               "not_user_facing": [{"id": "A003", "why": "other:tablet layout only"}, {"id": "A002", "why": "dead"}]}
    m, starts = _inventory_env(tmp_path, monkeypatch, answers=[maker, missing])
    _fake_extract(monkeypatch, _two_screens())
    inv = _inventory(m)
    inv.tick(True)
    _until(inv, lambda: starts == ["maker", "missing"])
    _until_idle(inv)
    return m, missing


def test_attach_only_answer_is_accepted_and_merged_once(tmp_path, monkeypatch):
    m, missing = _anchored_run(tmp_path, monkeypatch)
    d = features.load(m.data)
    assert d["list"]["missing"]["state"] == "done" and d["list"]["anchors"] == LIST_ANCHORS
    assert [r["anchors"] for r in d["rows"]] == [["A004", "A005"], ["A006"]]  # A001 and A003 are on S01
    assert d["list"]["not_user_facing"] == {"A002": "debug", "A003": "other:tablet layout only"}  # first writer wins
    before = json.dumps(d)
    rows, _, extra = inventory.validate(missing, _two_screens(), {"A001", "A003", "A005"})
    assert features.merge(d, "missing", rows, 3, [], extra | {"anchors": _two_screens()}) == 0
    assert json.dumps(d) == before  # a resumed run never applies it twice
    d["list"]["not_user_facing"]["A002"] = "dup:A001"  # an older list's dup: covers nothing and gives way
    d["list"]["missing"]["state"] = "waiting"
    features.merge(d, "missing", [], 4, [], {"not_user_facing": {"A002": "dead"}, "anchors": _two_screens()})
    assert d["list"]["not_user_facing"]["A002"] == "dead"


def test_inventory_record_has_the_anchor_counts(tmp_path, monkeypatch):
    m, _ = _anchored_run(tmp_path, monkeypatch)
    got = [(r["pass"], r["anchor_ids_dropped"], r["attached"], r["new_row_anchors"], r["not_user_facing"])
           for r in records.read(m) if r["type"] == "inventory"]
    assert got == [("maker", 1, 0, 2, {"debug": 1}), ("missing", 2, 1, 0, {"other": 1})]


def test_attach_onto_a_dropped_row_counts_for_its_target():
    stored = _anchor_set(3)
    d = features.empty()
    d["list"]["maker"]["state"], d["list"]["anchors"] = "done", {"version": 1, "units": 3, "cut": False}
    features.add(d, "Do 1", "list", 1, anchors=["A001"])
    features._row(d, features.add(d, "Do 1 again", "list", 1, anchors=[])).update(state="dropped",
                                                                                 reason="duplicate of L001")
    _, why, extra = inventory.validate({"attach": [{"row": "L002", "anchors": ["A002"]}]}, stored, {"A002", "A003"})
    assert why == "no rows"
    features.merge(d, "missing", [], 2, extra=extra | {"anchors": stored})
    assert inventory.coverage(d, stored) == ({"A001", "A002"}, set(), {"A003"})
    assert features.citations(d)["A002"] == frozenset({"L001"})


def test_a_readme_line_that_starts_like_the_app_name_line_can_be_quoted(tmp_path):
    """Only the description's own app-name line (its last) is a label; a README line that starts the same way
    is the app's text and can be quoted."""
    src = tmp_path / "src"
    src.mkdir()
    (src / "README.md").write_text("App name: Notes Pro, sync your notes everywhere\n")
    out = inventory.description(src, ios_label="Jotter Notes")
    assert out.text.endswith("App name: Jotter Notes")
    assert inventory.quoted('"App name: Notes Pro, sync your notes everywhere"', out.text)
    assert not inventory.quoted('"App name: Jotter Notes"', out.text)  # harmonify's own line is still no quote


@pytest.mark.parametrize("cause", ["box-check", "credit", "ai-missing", "no-program"])
def test_a_check_that_refuses_before_a_pass_stops_the_run_with_no_try_used(tmp_path, monkeypatch, cause):
    """A check that refuses before a pass stops the run as a round's would, its try kept for the continued run."""
    from harmonify.system.box import selfcheck

    m, starts = _inventory_env(tmp_path, monkeypatch, answers=[{**ROWS, "main": [M1]}])
    _failed_earlier(m)
    Tool = type(inventory.ai.get("claude"))
    fixed, found = Tool.inventory_command, Tool.program
    credit = json.dumps({"type": "assistant", "error": "billing_error",
                         "message": {"content": [{"type": "text", "text": "Credit balance is too low"}]}})

    def broken(self, m, model, effort, prompt, **_):
        if cause == "ai-missing":  # Codex's: its command is built from the program found
            raise config.ConfigError.keyed("ai.missing", tool="Claude Code")
        if cause == "no-program":  # Claude Code's: its command names `claude`, which isn't there
            return [str(tmp_path / "no-such-claude")]
        starts.append("maker")
        return [sys.executable, "-c", "import sys; print(sys.argv[1]); sys.exit(1)", credit]

    if cause == "box-check":
        monkeypatch.setattr(selfcheck, "run", lambda scratch: "this computer's network (loopback)")
    else:
        monkeypatch.setattr(Tool, "inventory_command", broken)
    monkeypatch.setattr(Tool, "program", lambda self: None if cause == "no-program" else Path(sys.executable))
    inv = _inventory(m)
    if cause in ("ai-missing", "no-program"):  # as a round's start: the run ends on it
        with pytest.raises(config.ConfigError) as e:
            inv.wait(State(m))
        assert e.value.key == "ai.missing" and starts == []
    else:
        inv.wait(State(m))
        assert not inv.running() and inv.run_end is not None
        reason, text = inv.run_end
        assert (reason, starts) == ("codex-check", []) and "this computer's network (loopback)" in text \
            if cause == "box-check" else (reason, starts) == ("credit", ["maker"]) and "Credit balance" in text
    lst = features.load(m.data)["list"]
    assert lst["maker"]["state"] not in ("done", "failed") and lst["maker"].get("tries", 0) == 0
    assert lst["missing"]["state"] == "waiting"
    if cause == "box-check":
        assert _ends(m) == [("codex-check", "stopped")]
    starts.clear()
    monkeypatch.setattr(selfcheck, "run", lambda scratch: "")  # the continued run, its cause fixed
    monkeypatch.setattr(Tool, "inventory_command", fixed)
    monkeypatch.setattr(Tool, "program", found)
    _inventory(m).wait(State(m))
    d = features.load(m.data)
    assert starts == ["maker", "missing"] and [d["list"][p]["state"] for p in features.PASSES] == ["done", "done"]


@pytest.mark.parametrize("cause", ["temp-folder", "folder-gone", "not-folder"])
def test_a_list_files_error_uses_a_try_and_never_ends_the_run(tmp_path, monkeypatch, cause):
    """A list file's error uses a try and never ends the run; only what a round's own start fails on does."""
    m, starts = _inventory_env(tmp_path, monkeypatch, answers=[ROWS])
    monkeypatch.setattr(type(inventory.ai.get("claude")), "program", lambda self: Path(sys.executable))
    remove = inventory.files.remove_tree

    def refused(folder, rel):
        if folder == m.inventory:
            raise PermissionError(13, "Permission denied", str(folder / rel))
        return remove(folder, rel)

    def not_folder(self, m, model, effort, prompt, **_):
        raise config.ConfigError.keyed("config.not_folder", path=tmp_path / "box-check-inventory")

    if cause == "temp-folder":
        monkeypatch.setattr(inventory.files, "remove_tree", refused)
    elif cause == "not-folder":
        monkeypatch.setattr(type(inventory.ai.get("claude")), "inventory_command", not_folder)
    inv = _inventory(m, _FolderGone if cause == "folder-gone" else _Run)
    inv.tick(True)
    assert inv.run_end is None and not inv.running()
    assert features.load(m.data)["list"]["maker"]["state"] == "retry" and _ends(m) == [("crash", "retry")]


def test_a_pass_whose_sandbox_couldnt_start_ends_at_once_and_stops_the_run(tmp_path, monkeypatch):
    """A pass whose sandbox couldn't start is ended at once, its try kept, and the run stops with Claude's words."""
    m, starts = _inventory_env(tmp_path, monkeypatch, answers=[ROWS])
    failed = json.dumps({"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "t1",
                         "is_error": True, "content": "Sandbox is required but failed to initialize: socat missing"}]}})
    Tool = type(inventory.ai.get("claude"))
    monkeypatch.setattr(sys.modules[ClaudeCode.__module__], "OWN_SANDBOX", True)  # where its events() reads it

    def command(self, m, model, effort, prompt, **_):
        starts.append("maker")
        return [sys.executable, "-c", "import sys, time; print(sys.argv[1], flush=True); time.sleep(3600)", failed]

    monkeypatch.setattr(Tool, "inventory_command", command)
    inv = _inventory(m)
    inv.tick(True)
    _until_idle(inv)
    assert inv.run_end[0] == "codex-check" and "sandbox couldn't start" in inv.run_end[1] \
        and "socat missing" in inv.run_end[1]
    d = features.load(m.data)
    assert d["list"]["maker"]["state"] == "running" and d["list"]["maker"].get("tries", 0) == 0 and not d["rows"]
    assert [(r["ending"], r["outcome"]) for r in records.read(m) if r["type"] == "inventory"] == \
        [("codex-check", "stopped")]
    inv.tick(True)
    assert starts == ["maker"] and not inv.running()  # nothing after it: the run stops



def test_the_list_goal_asks_for_the_migrations_language(tmp_path, monkeypatch):
    """A migration started in Chinese asks the list-maker for Chinese names and steps; others get today's goal."""
    goals = {}
    for name, extra in (("Old_20261028-100000", {}), ("En_20261028-100001", {"language": "en"}),
                        ("Zh_20261028-100002", {"language": "zh"})):
        m, _ = _inventory_env(tmp_path, monkeypatch, answers=[{"rows": [_row("Add a city")]}])
        layout.write_record(m, json.loads(m.record_file.read_text()) | extra)
        (m.work / "source").mkdir(parents=True)
        inv = _inventory(m)
        inv.tick(True)
        goals[name[:2]] = (m.inventory / "INVENTORY-GOAL.md").read_text().replace(str(m.work), "")
        _until_idle(inv)  # Windows keeps a running pass's files locked
        shutil.rmtree(m.folder, onerror=lambda f, p, e: (Path(p).chmod(0o700), f(p)))
    assert goals["Ol"] == goals["En"] and goals["Zh"].startswith(goals["En"]) and len(goals["Zh"]) > len(goals["En"])
