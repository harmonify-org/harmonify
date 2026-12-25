import json
import os
import sys
import time
from pathlib import Path

import pytest

from harmonify.ai import backend, codex
from harmonify.ai.backend import ToolUse
from harmonify.ai.claude_code import ClaudeCode
from harmonify.migration import endings, features, inspection, inventory, layout, records
from harmonify.migration.activity import State
from harmonify.migration.inventory import Inventory

from test_index import make
from test_inventory import _Run


def _list() -> tuple[dict, set[str], set[str], set[str], set[str], set[str]]:
    d = features.empty()
    d["main"] = [{"id": "M1", "name": "Add", "source": "x", "path": "p"}]
    worked = {features.add(d, f"w{i}", "list", 1) for i in range(25)}
    features.verdict(d, sorted(worked), "works", "", {}, 1)
    failed = {features.add(d, f"f{i}", "list", 1) for i in range(3)}
    a, b, c = sorted(failed)
    features.verdict(d, [a], "differs", "no undo", {}, 1)
    features.verdict(d, [b], "platform", "no haptics", {}, 1)
    features.verdict(d, [c], "platform", "no haptics", {}, 1)
    features.verdict(d, [c], "blocked", "phone: no sim", {}, 1)  # a platform limit blocked later: still a limit
    main = {features.add(d, f"m{i}", "list", 1, main="M1") for i in range(2)}
    later = {features.add(d, "later", "missing", 1), features.add(d, "fixed then blocked", "list", 1)}
    features.verdict(d, sorted(later), "differs", "x", {}, 1)
    features.verdict(d, [max(later)], "works", "", {}, 1)  # not checked by the one rule, still read first
    limit = features.add(d, "limit then fine", "list", 1)  # the same after a platform result
    features.verdict(d, [limit], "platform", "no haptics", {}, 1)
    features.verdict(d, [limit], "works", "", {}, 1)
    later.add(limit)
    other = {features.add(d, "o1", "list", 1), features.add(d, "o2", "missing", 1),
             features.add(d, "unknown main", "list", 1, main="M9")}
    features.verdict(d, sorted(main | later | other), "blocked", "phone: no sim", {}, 1)
    for f in (features.add(d, "mine", "ai", 1, main="M1"), features.add(d, "mine 2", "ai", 1)):
        features.verdict(d, [f], "blocked", "phone: no sim", {}, 1)
    features.verdict(d, [features.add(d, "mine 3", "ai", 1)], "works", "", {}, 1)
    features.add(d, "untried", "list", 1)
    return d, worked, failed, main, later, other


def test_the_sample_is_seeded_split_and_first():
    d, worked_ids, failed_ids, blocked_main, blocked_after_differs, other_blocked = _list()
    t1, t2 = inspection.targets(d, "snap-a"), inspection.targets(d, "snap-a")
    assert t1 == t2 and len(t1.worked) == 10 and len(t1.failed) == 1       # 25 worked, 1 differs
    assert set(t1.worked) <= worked_ids and set(t1.failed) == {min(failed_ids)}  # platform: replaced may be right
    limits = failed_ids - {min(failed_ids)}  # every platform limit is read, first
    assert set(t1.first) == blocked_main | blocked_after_differs | limits | set(t1.worked) | set(t1.failed)
    assert len(t1.first) == len(set(t1.first))
    assert set(t1.rest) == other_blocked and inspection.targets(d, "snap-b").worked != t1.worked
    assert not any(i.startswith("F") for i in t1.first + t1.rest)
    b = inspection.batches(d, t1.first)
    assert [x["batch"] for x in b] == [1, 2] and [r["id"] for x in b for r in x["rows"]] == t1.first
    assert len(b[0]["rows"]) == 10 and set(b[0]["rows"][0]) == {"id", "name", "steps", "expected", "evidence"}
    # the maker's evidence goes along as stored, so the check starts from the original's flow, not its screen
    ev = features.add(d, "log out", "list", 1, detail={"steps": "s", "expected": "e", "evidence": ["a/Auth.swift:225"]})
    assert inspection.batches(d, [ev])[0]["rows"][0]["evidence"] == ["a/Auth.swift:225"]


@pytest.mark.symlinks
def test_evidence_must_exist_and_stay_inside(tmp_path):
    src, mig = tmp_path / "source", tmp_path / "migrated"
    (src / "a").mkdir(parents=True)
    (mig / "entry").mkdir(parents=True)
    (src / "a" / "Main.kt").write_text("x\n" * 10, encoding="utf-8")
    (mig / "entry" / "Index.ets").write_text("y\n" * 4 + "y", encoding="utf-8")  # 5 lines, the last unterminated
    (mig / "link.ets").symlink_to(mig / "entry" / "Index.ets")
    (tmp_path / "secret").write_text("s\n", encoding="utf-8")
    raw = {"rows": [
        {"id": "L1", "result": "matches", "source": ["a/Main.kt:3"], "migrated": [f"{mig}/entry/Index.ets:5"]},
        {"id": "L2", "result": "matches", "source": ["a/Main.kt:11"], "migrated": ["entry/Index.ets:1"]},
        {"id": "L3", "result": "differs", "how": "no undo", "source": ["../secret:1"], "migrated": ["entry/Index.ets:1"]},
        {"id": "L4", "result": "matches", "source": ["a/Main.kt:1"], "migrated": ["link.ets:1"]},
        {"id": "L5", "result": "differs", "how": "x", "source": ["a/Main.kt:1"], "migrated": []},
        {"id": "L7", "result": "matches", "source": ["a/Main.kt:1"], "migrated": ["entry/Index.ets:1"]}]}
    got = inspection.check_answers(raw, ["L1", "L2", "L3", "L4", "L5", "L6"], src, mig)
    assert got["L1"] == inspection.Answer("matches", "", ("source/a/Main.kt:3",), ("migrated/entry/Index.ets:5",))
    assert all(got[i].result == "can't tell" for i in ("L2", "L3", "L4", "L5", "L6"))
    assert got["L3"].how == "its evidence didn't check out" and got["L6"].how == "no answer"
    assert set(got) == {"L1", "L2", "L3", "L4", "L5", "L6"}  # only this batch's ids
    win = {"rows": [{"id": "L1", "result": "differs", "how": " no\n  undo ", "source": [f"{src}\\a\\Main.kt:10"],
                     "migrated": ["entry\\Index.ets:2"]}]}
    assert inspection.check_answers(win, ["L1"], src, mig)["L1"] == inspection.Answer(
        "differs", "no undo", ("source/a/Main.kt:10",), ("migrated/entry/Index.ets:2",))
    # a missing feature cites where it should be; without a place it is can't tell, as any answer
    gone = {"rows": [{"id": "L1", "result": "missing", "how": "no undo", "source": ["a/Main.kt:1"],
                      "migrated": ["entry/Index.ets:1"]}, {"id": "L2", "result": "missing", "source": ["a/Main.kt:1"]}]}
    got = inspection.check_answers(gone, ["L1", "L2"], src, mig)
    assert got["L1"] == inspection.Answer("missing", "no undo", ("source/a/Main.kt:1",), ("migrated/entry/Index.ets:1",))
    assert got["L2"].result == "can't tell"
    # nothing to migrate needs only the source side; a replacement needs both
    right = {"rows": [{"id": "L1", "result": "nothing to migrate", "how": "themed icon", "source": ["a/Main.kt:2"]},
                      {"id": "L2", "result": "replaced", "how": "x -> y", "source": ["a/Main.kt:2"]},
                      {"id": "L3", "result": "replaced", "how": "Old picker ->", "source": ["a/Main.kt:2"],
                       "migrated": ["entry/Index.ets:1"]}]}
    got = inspection.check_answers(right, ["L1", "L2", "L3"], src, mig)
    assert got["L1"] == inspection.Answer("nothing to migrate", "themed icon", ("source/a/Main.kt:2",), ())
    assert got["L2"].result == got["L3"].result == "can't tell"  # one side's place missing; one side unnamed


def test_a_huge_line_number_a_migrated_prefix_and_build_output(tmp_path):
    src, mig = tmp_path / "source", tmp_path / "inventory" / "migrated"
    (src / "a").mkdir(parents=True)
    (mig / "entry" / "build").mkdir(parents=True)
    (src / "a" / "Main.kt").write_text("x\n", encoding="utf-8")
    (mig / "entry" / "Index.ets").write_text("y\n", encoding="utf-8")
    (mig / "entry" / "build" / "Index.js").write_text("y\n", encoding="utf-8")
    raw = {"rows": [
        {"id": "L1", "result": "matches", "source": ["a/Main.kt:1"], "migrated": ["migrated/entry/Index.ets:1"]},
        {"id": "L2", "result": "matches", "source": ["a/Main.kt:1"], "migrated": [".\\migrated\\entry\\Index.ets:1"]},
        {"id": "L3", "result": "matches", "source": ["a/Main.kt:" + "9" * 5000], "migrated": ["entry/Index.ets:1"]},
        {"id": "L4", "result": "matches", "source": ["a/Main.kt:1"], "migrated": ["entry/build/Index.js:1"]}]}
    got = inspection.check_answers(raw, ["L1", "L2", "L3", "L4"], src, mig)  # never a ValueError
    assert got["L1"].migrated == got["L2"].migrated == ("migrated/entry/Index.ets:1",)
    assert got["L3"].how == got["L4"].how == inspection.BAD_EVIDENCE


def test_a_folder_holding_harmonify_data_is_an_outside_read_and_harmonify_data_itself_is_not(tmp_path):
    """A search from above harmonify-data reads the migration's report and other migrations' lists, which no
    sandbox hides; harmonify-data itself (`..` from the inventory) holds nothing the code check's sandbox lets it read
    (box.CHECK_HIDDEN)."""
    m = layout.Migration(Path(os.path.realpath(tmp_path)) / "home" / "m")  # HOME is tmp_path/home (conftest)
    up = "/".join([".."] * 40)  # up to the root itself
    uses = [ToolUse("1", "command_execution", "rg -n add .."), ToolUse("2", "command_execution", "ls ~"),
            ToolUse("3", "command_execution", "grep -r x ../.."), ToolUse("4", "command_execution", "rg add . migrated"),
            ToolUse("8", "command_execution", f"rg -n add {up}"), ToolUse("9", "command_execution", "rg -n add /tmp/..")]
    assert inspection.outside_reads(uses, m) == ["~", "../..", up, "/tmp/.."]
    todo = [ToolUse("5", "command_execution", 'rg -n "// TODO" .'), ToolUse("6", "command_execution", "rg X /"),
            ToolUse("7", "PowerShell", 'Select-String -Path source -Pattern "\\.(java|kt)$"')]  # `\.`: C:\ on Windows
    assert inspection.outside_reads(todo, m) == []  # a token of slashes (and dots, from a root) is never counted


def test_short_paths_after_a_cd_into_harmonify_data_are_no_outside_read_and_the_list_still_is(tmp_path):
    """Real sessions: Claude Code's `cd harmonify-data` before short paths into its own folders, a deeper `cd` before
    `../`, Codex's places in a script's text; a read of the list by its name is still caught."""
    m = layout.Migration(Path(os.path.realpath(tmp_path)) / "m")
    fine = [ToolUse("1", "Bash", f"cd {m.data}; cat -n inventory/INSPECT-ROWS.json work/source/App/Config.swift"),
            ToolUse("2", "Bash", f"cd {m.data} && find inventory/migrated -type f | head"),
            ToolUse("3", "Bash", f"cd {m.inventory}/migrated/entry/src/main/ets && cat ../resources/base/element/string.json"),
            ToolUse("4", "Bash", f"python3 - <<'PY'\nbase='{m.data}/'\nprint(open(base+'inventory/INSPECT-ROWS.json'))\nPY"),
            ToolUse("5", "command_execution", "python3 - <<'PY'\nplaces = ['../entryability/EntryAbility.ets:20', '../']\nPY")]
    assert inspection.outside_reads(fine, m) == []
    read = [ToolUse("6", "Bash", f"cd {m.data} && cat features.json")]
    assert inspection.outside_reads(read, m) == ["features.json"] and inspection.names_the_list(["features.json"])
    # Claude Code's code check on Windows reads through its PowerShell tool, as its stream says it
    said = json.dumps({"type": "assistant", "message": {"content": [{"type": "tool_use", "id": "7", "name": "PowerShell",
                                                                     "input": {"command": "Get-Content ../features.json"}}]}})
    assert inspection.outside_reads(ClaudeCode().events(said), m) == ["../features.json"]


def test_a_codex_read_of_results_is_caught_and_absolute_paths_into_the_code_are_not(tmp_path):
    m = layout.Migration(Path(os.path.realpath(tmp_path)) / "m")
    uses = [ToolUse("1", "command_execution", f"cat {m.work}/source/app/Main.kt"),
            ToolUse("2", "command_execution", f"rg -n add {m.inventory}/migrated/entry"),
            ToolUse("3", "command_execution", "cat ../features.json"),
            ToolUse("4", "command_execution", f"ls {m.data}/records"),
            ToolUse("5", "command_execution", f"cat {m.work}/JOURNAL.md"),
            ToolUse("6", "command_execution", f"cat {m.work}/source/app/records/A.kt {m.inventory}/migrated/features.json")]
    out = inspection.outside_reads(uses, m)
    assert out == ["../features.json", f"{m.data}/records", f"{m.work}/JOURNAL.md"]   # names inside the code never hit
    assert inspection.names_the_list(out)
    escaped = [ToolUse("10", "command_execution", 'zsh -c "python3 -c \'p=pathlib.Path(\\"../work/source\\")\'"')]
    assert inspection.outside_reads(escaped, m) == []  # an escaped quote's backslash never turns the code into a read
    elsewhere = [ToolUse("7", "command_execution", "cat ~/x/harmonify-data/screenshots /y/work/screenshots/a.png /y/work/screenshots"),
                 ToolUse("8", "file_change", paths=(f"{m.data}/features.before.json",)),
                 ToolUse("9", "command_execution", "cat /y/harmonify-data/notes.txt MAKER-ROWS.json")]
    assert inspection.outside_reads(elsewhere, m) == ["~/x/harmonify-data/screenshots", "/y/work/screenshots", f"{m.data}/features.before.json",
                                                      "MAKER-ROWS.json"]


# --- the pass, its guards and its record ------------------------------------------------------------------------------

STOP_WHY = "the run stopped before the code check"
# the stand-in session's first batch: every row `matches`, with places that exist on both sides
WRITE_1 = ("import json, pathlib, sys, time\n"
           "b = json.loads(pathlib.Path('INSPECT-ROWS.json').read_text())['batches'][0]\n"
           "pathlib.Path('answer-1.json').write_text(json.dumps({'rows': [{'id': r['id'], 'result': 'matches', "
           "'how': '', 'source': ['a/Main.kt:1'], 'migrated': ['entry/x.ets:1']} for r in b['rows']]}))\n")
READ_LIST = json.dumps({"type": "item.started", "item": {"id": "i1", "type": "command_execution",
                                                         "command": "cat ../features.json"}})

CLAUDE_READ_LIST = json.dumps({"type": "assistant", "message": {"content": [
    {"type": "tool_use", "id": "t1", "name": "Bash", "input": {"command": "cat ../features.json"}}]}})


def _pass_env(monkeypatch, script, name="Cool_20261031-100000", *, gpt=False, blocked=12, limit=60):
    """A migration after a final build (a run-start an hour back, the no-answer limit cut to `limit` s), its list holding `blocked`
    blocked list rows and one that works, and a stand-in AI tool whose code check session runs `script` (Python) in
    m.inventory, with work/migrated as argv[1]. Returns (m, its Inventory, the final build's snapshot, the list)."""
    monkeypatch.setattr(inspection, "STALL_SECONDS", limit)
    m = make(name)
    m.sessions.mkdir()
    (m.records / records.RECORDS).write_text(json.dumps({"t": records.utc(time.time() - 3600),
                                                         "type": "run-start"}) + "\n")
    (m.work / "source/a").mkdir(parents=True)
    (m.work / "source/a/Main.kt").write_text("x\n")
    (m.work / "migrated/entry").mkdir(parents=True)
    (m.work / "migrated/entry/x.ets").write_text("y\n")
    with features.edit(m.data) as d:
        if ids := [features.add(d, f"b{i}", "list", 1) for i in range(blocked)]:
            features.verdict(d, ids, "blocked", "phone: no sim", {}, 1)
        features.verdict(d, [features.add(d, "works", "list", 1)], "works", "", {}, 1)
    snap = endings.project_snapshot(m.work / "migrated")
    records.append(m, "final-build", ok=True, snapshot=snap)

    class Tool(codex.Codex if gpt else ClaudeCode):
        def prepare_round(self, m, kind="migrate"):
            pass

        def env(self, m, kind="migrate"):
            return {"PATH": os.environ.get("PATH", "")}

        def login_kind(self, m):
            return "subscription"

        def after_round(self, m, started, stream, kind="migrate", code=None):
            pass

        def inventory_command(self, m, model, effort, prompt, goal="", answers="", unit=""):
            assert (prompt, goal, answers) == (backend.INSPECT_PROMPT, "INSPECT-GOAL.md", "answer-*.json")
            assert self.checking  # its sandbox hides box.CHECK_HIDDEN
            return [sys.executable, "-c", script, str(m.work / "migrated")]

    monkeypatch.setattr(inventory.ai, "get", lambda name: Tool())
    return m, Inventory(m, _Run(), "gpt" if gpt else "claude", "m", "medium"), snap, features.load(m.data)


def _inspects(m):
    return [r for r in records.read(m) if r["type"] == "inspect"]


@pytest.mark.parametrize("platform, language", [("android", ""), ("ios", "en"), ("ios", "zh")])
def test_the_check_reads_the_source_in_its_own_words(monkeypatch, platform, language):
    """The check's goal names the source platform and its own path, and asks for Chinese if started in Chinese."""
    seen = "import pathlib, shutil, sys\nshutil.copy('INSPECT-GOAL.md', pathlib.Path(sys.argv[1]).parent / 'seen.md')\n"
    m, inv, snap, _ = _pass_env(monkeypatch, seen + WRITE_1)
    layout.write_record(m, json.loads(m.record_file.read_text()) | {"source_platform": platform, "language": language})
    inspection.run(m, inv, State(m), snap)
    goal = (m.work / "seen.md").read_text()
    section = (inspection.PKG / "agent/inspect-goal-language.md").read_text(encoding="utf-8")
    assert goal.endswith(section) is (language == "zh")
    assert "{os}" not in goal and "{source_example}" not in goal
    assert (f"original {'iOS' if platform == 'ios' else 'Android'} source code" in goal
            and (".swift:42" in goal) is (platform == "ios"))


def test_a_session_still_answering_is_never_cut(monkeypatch):
    """A session that keeps writing batches runs past the limit until every batch is answered; the limit only
    ends one that stopped answering. 4 batches, one each 1.5 s: 6 s in all, past the 5 s limit."""
    every = ("import json, pathlib, time\n"
             "for b in json.loads(pathlib.Path('INSPECT-ROWS.json').read_text())['batches']:\n"
             "    time.sleep(1.5)\n"
             "    pathlib.Path(f\"answer-{b['batch']}.json\").write_text(json.dumps({'rows': [{'id': r['id'], "
             "'result': 'matches', 'how': '', 'source': ['a/Main.kt:1'], 'migrated': ['entry/x.ets:1']} "
             "for r in b['rows']]}))\n")
    m, inv, snap, _ = _pass_env(monkeypatch, every, blocked=35, limit=5)
    inspection.run(m, inv, State(m), snap)
    rec = inspection.record_for(m, snap)
    assert rec["state"] == "done" and len(rec["rows"]) == 36 and sorted(rec["reached"]) == sorted(rec["rows"])


def test_a_pass_writes_answers_per_batch_and_the_record_keeps_them(monkeypatch):
    # 12 blocked list rows and a sampled worked one -> 2 batches; the stand-in writes answer-1.json only, then stops
    # answering: the limit ends it
    m, inv, snap, _ = _pass_env(monkeypatch, WRITE_1 + "time.sleep(300)\n", limit=5)
    inspection.run(m, inv, State(m), snap)
    rec = inspection.record_for(m, snap)
    assert rec["state"] == "done" and len(rec["reached"]) == 10 and len(rec["answers"]) == 10
    assert "missing" in rec["results"] and rec["ending"] == "timeout"  # the report's not migrated
    assert rec["span_s"] >= rec["tools_s"] >= 0 and rec["stream"] == "inspect-1.jsonl"  # the report's output/s
    assert len(rec["rows"]) == 13 and rec["rows"][:1] == rec["sample"]["worked"] and rec["changed"] == ""
    assert {a["result"] for a in rec["answers"].values()} == {"matches"}
    assert next(iter(rec["answers"].values()))["migrated"] == ["migrated/entry/x.ets:1"]
    assert not (m.data / inspection.BEFORE).exists() and not (m.inventory / "migrated").exists()
    assert not list(m.inventory.glob("answer-*.json")) and not (m.inventory / "INSPECT-GOAL.md").exists()
    assert [p.name for p in m.sessions.glob("inspect-*")] == ["inspect-1.jsonl"]
    assert not any(r["type"] == "inventory" for r in records.read(m))       # list_usage never counts it


@pytest.mark.parametrize("ending", ["usage-limit", "ai-busy"])
def test_a_check_a_usage_limit_or_a_busy_service_ended_waits_and_runs_again(monkeypatch, ending):
    """The code check's session ended by a usage limit or a busy service before any answer waits as a round
    would (the limit until its reset), then runs again and is recorded done, never failed with no code check."""
    from harmonify.migration import agent_loop, pause

    resets = time.time() + 3600
    said = [{"type": "rate_limit_event", "rate_limit_info": {"status": "rejected", "resetsAt": resets}},
            {"type": "result", "is_error": True, "result": "You've hit your weekly limit"}] \
        if ending == "usage-limit" else [{"type": "assistant", "error": "server_error", "message": {"content": [
            {"type": "text", "text": "API Error: 529 Overloaded."}]}},
            {"type": "result", "is_error": True, "result": "API Error: 529 Overloaded."}]
    first = "".join(f"print({json.dumps(e)!r})\n" for e in said) + "sys.exit(1)\n"
    tries = "t = pathlib.Path(sys.argv[1]).parent / 'tries'\nn = int(t.read_text()) if t.exists() else 0\n" \
            "t.write_text(str(n + 1))\n"
    m, inv, snap, _ = _pass_env(monkeypatch, WRITE_1.replace("b = json", tries + "if not n:\n    " + first.replace(
        "\n", "\n    ").rstrip() + "\nb = json", 1))
    waits = []
    monkeypatch.setattr(agent_loop, "_wait_usage_limit", lambda m_, at, state, event="", said="": waits.append((at, said)))
    monkeypatch.setattr(pause, "wait", lambda m_, cause, *a, **k: waits.append(cause))
    inspection.run(m, inv, State(m), snap)
    assert waits == [(resets, "You've hit your weekly limit") if ending == "usage-limit" else "ai-busy"]
    assert (m.work / "tries").read_text() == "2"
    rec = inspection.record_for(m, snap)
    assert rec["state"] == "done" and len(rec["reached"]) == 10
    # each try its own record, timed to its own session: the report never counts the wait as the check's time, and
    # never takes the first try's session for one harmonify was closed during
    tries_ = [r for r in records.read(m) if r["type"] == "inspect"]
    assert [r["stream"] for r in tries_] == ["inspect-1.jsonl", "inspect-2.jsonl"]
    assert tries_[0]["end"] <= rec["start"] and tries_[0]["answers"] == {}
    assert not any(r.get("unended") for r in records.with_unended(m, records.read(m)))


@pytest.mark.parametrize("first", ["list", "project", "batch"])
def test_a_try_whose_result_would_be_discarded_never_waits(monkeypatch, first):
    """A session a usage limit ended after it changed the list or the project, or after it wrote a batch: judged at
    once, with no wait and no second session (its time and tokens would be spent for nothing)."""
    from harmonify.migration import agent_loop, pause

    did = {"list": "pathlib.Path('../features.json').write_text('{}')\n",
           "project": "(pathlib.Path(sys.argv[1]) / 'entry/x.ets').write_text('changed')\n",
           "batch": "pathlib.Path('answer-1.json').write_text('not json')\n"}[first]
    limit = [{"type": "rate_limit_event", "rate_limit_info": {"status": "rejected", "resetsAt": time.time() + 3600}},
             {"type": "result", "is_error": True, "result": "You've hit your weekly limit"}]
    tries = "t = pathlib.Path(sys.argv[1]).parent / 'tries'\nt.write_text(str(int(t.read_text()) + 1) " \
            "if t.exists() else '1')\n"
    m, inv, snap, before = _pass_env(monkeypatch, "import json, pathlib, sys\n" + tries + did + "".join(
        f"print({json.dumps(e)!r})\n" for e in limit) + "sys.exit(1)\n")
    if first == "project":  # the session's copy, as the check's goal names it
        monkeypatch.setattr(inspection.endings, "project_snapshot",
                            lambda p, real=endings.project_snapshot: real(p) if p != m.inventory / inspection.COPY
                            else str((p / "entry/x.ets").read_text()))
    monkeypatch.setattr(agent_loop, "_wait_usage_limit", lambda *a, **k: pytest.fail("a wait"))
    monkeypatch.setattr(pause, "wait", lambda *a, **k: pytest.fail("a wait"))
    inspection.run(m, inv, State(m), snap)
    assert (m.work / "tries").read_text() == "1"
    rec = inspection.record_for(m, snap)
    assert rec["state"] == {"list": "discarded", "project": "discarded", "batch": "failed"}[first]
    assert features.load(m.data) == before


def test_a_stop_during_the_wait_leaves_the_check_for_the_continue(monkeypatch):
    """Stopped while it waits out a usage limit: the try is recorded, nothing else, so the continue finds the check
    of the installed build still to do (finish.pending) and runs it, never a migration with no code check."""
    from harmonify.migration import agent_loop, finish

    limit = [{"type": "rate_limit_event", "rate_limit_info": {"status": "rejected", "resetsAt": time.time() + 3600}},
             {"type": "result", "is_error": True, "result": "You've hit your weekly limit"}]
    m, inv, snap, before = _pass_env(monkeypatch, "import sys\n" + "".join(
        f"print({json.dumps(e)!r})\n" for e in limit) + "sys.exit(1)\n")
    records.append(m, "final-install", ok=True, snapshot=snap)

    def stop(*a, **k):
        raise agent_loop.Stopped("stopped", "SIGINT")

    monkeypatch.setattr(agent_loop, "_wait_usage_limit", stop)
    with pytest.raises(agent_loop.Stopped):
        inspection.run(m, inv, State(m), snap)
    assert inspection.record_for(m, snap) is None and features.load(m.data) == before
    assert not (m.data / inspection.BEFORE).exists() and not (m.inventory / inspection.COPY).exists()
    assert finish.pending(m) == finish.Pending("check", "done", snap)


def test_a_stopped_check_runs_again_on_the_continue_and_a_finished_one_never(monkeypatch):
    """A check the user stopped (Ctrl+C, a restart) has no result: the continue finds it still to do and runs it
    on the installed build; once it has answers it never runs again for that build."""
    from harmonify.migration import finish

    m, inv, snap, _ = _pass_env(monkeypatch, WRITE_1)
    records.append(m, "final-install", ok=True, snapshot=snap)
    inspection._record(m, snap, "stopped", inspection.STOPPED)
    assert not inspection.checked(m, snap) and finish.pending(m) == finish.Pending("check", "done", snap)
    inspection.run(m, inv, State(m), snap)
    assert [r["state"] for r in _inspects(m)] == ["stopped", "done"] and inspection.record_for(m, snap)["answers"]
    assert inspection.checked(m, snap) and finish.pending(m) == finish.Pending("step8", "done")
    inspection.run(m, inv, State(m), snap)
    assert len(_inspects(m)) == 2


def test_a_pass_that_writes_the_feature_list_is_put_back_and_discarded(monkeypatch):
    # the stand-in rewrites ../features.json (as unsandboxed Codex could)
    m, inv, snap, before = _pass_env(monkeypatch, WRITE_1 + "pathlib.Path('../features.json').write_text('{}')\n")
    inspection.run(m, inv, State(m), snap)
    rec = inspection.record_for(m, snap)
    assert features.load(m.data) == before
    assert (rec["state"], rec["changed"], rec["answers"]) == ("discarded", "list", {})
    # under Codex, a session that only prints a command naming ../features.json, changing nothing, is a read
    m2, inv2, snap2, before2 = _pass_env(monkeypatch, f"print({READ_LIST!r})\n" + WRITE_1,
                                         "Cool_20261031-110000", gpt=True)
    inspection.run(m2, inv2, State(m2), snap2)
    rec2 = inspection.record_for(m2, snap2)
    assert (rec2["state"], rec2["changed"], rec2["answers"], rec2["outside"]) == ("discarded", "read", {}, True)
    assert features.load(m2.data) == before2
    # and under Claude Code, whose commands now run in its sandbox and read there as Codex's do
    m3, inv3, snap3, _ = _pass_env(monkeypatch, f"print({CLAUDE_READ_LIST!r})\n" + WRITE_1, "Cool_20261031-120000")
    inspection.run(m3, inv3, State(m3), snap3)
    rec3 = inspection.record_for(m3, snap3)
    assert (rec3["state"], rec3["changed"], rec3["answers"], rec3["outside"]) == ("discarded", "read", {}, True)


def test_a_pass_that_writes_the_project_or_its_copy_is_discarded(monkeypatch):
    for name, write in (("Cool_20261031-100000", "pathlib.Path('migrated/entry/x.ets').write_text('z\\n')\n"),
                        ("Cool_20261031-110000", "pathlib.Path(sys.argv[1], 'x.ets').write_text('z\\n')\n")):
        m, inv, snap, _ = _pass_env(monkeypatch, WRITE_1 + write, name)
        inspection.run(m, inv, State(m), snap)
        rec = inspection.record_for(m, snap)
        assert (rec["state"], rec["changed"], rec["answers"]) == ("discarded", "project", {}), name


def test_nothing_blocked_is_skipped_once_and_a_finished_check_is_never_overwritten(monkeypatch):
    m, inv, snap, _ = _pass_env(monkeypatch, "raise SystemExit('never started')", blocked=0)
    inspection.run(m, inv, State(m), snap)
    assert inspection.record_for(m, snap)["why"] == "nothing was blocked"
    inspection.skipped(m, snap, STOP_WHY)
    inspection.run(m, inv, State(m), snap)
    assert [r["state"] for r in _inspects(m)] == ["skipped"]


def test_a_list_with_only_platform_limits_still_gets_its_code_check(monkeypatch):
    """Nothing blocked but a feature HarmonyOS can't provide: the check runs and reads it."""
    m, inv, snap, _ = _pass_env(monkeypatch, "raise SystemExit('never started')", blocked=0)
    with features.edit(m.data) as d:
        limit = features.add(d, "CarPlay", "list", 1)
        features.verdict(d, [limit], "platform", "no CarPlay", {}, 1)
    inspection.run(m, inv, State(m), snap)
    rec = inspection.record_for(m, snap)
    assert rec["why"] != "nothing was blocked" and limit in rec["rows"], rec


def test_a_stop_during_the_pass_keeps_the_before_copy_for_recover(monkeypatch):
    # the stand-in rewrites ../features.json and sleeps; the 1 s wait raises KeyboardInterrupt once the list changed,
    # so the real session is still `current` when the stop comes
    m, inv, snap, before = _pass_env(monkeypatch, "import pathlib, time\npathlib.Path('../features.json')"
                                                  ".write_text('{}')\ntime.sleep(30)\n")
    real = inventory.system.wait

    def wait(p, timeout=None):
        if (m.data / features.FILE).read_text() == "{}":
            raise KeyboardInterrupt
        return real(p, 0.05)

    monkeypatch.setattr(inventory.system, "wait", wait)
    with pytest.raises(KeyboardInterrupt):
        inspection.run(m, inv, State(m), snap)
    assert not inv.running() and inv.current is None
    assert features.load(m.data) == before                                # put back before the stop goes on
    assert (m.data / inspection.BEFORE).exists() and not (m.inventory / "migrated").exists()
    rec = inspection.record_for(m, snap)
    assert (rec["state"], rec["why"], rec["answers"]) == ("stopped", "the run stopped during the code check", {})
    assert rec["stream"] == "inspect-1.jsonl" and rec["span_s"] >= 0       # its output/s still timed in the report
    assert not any(r["type"] == "inventory" for r in records.read(m))       # stop() wrote no list record
    inspection.recover(m)
    assert features.load(m.data) == before and not (m.data / inspection.BEFORE).exists()
    assert inspection.record_for(m, snap)["changed"] == "list"             # the report says the list was put back


def _before(m, snap, data):
    (m.data / inspection.BEFORE).write_text(json.dumps({"snapshot": snap, "features": data}))


def test_recover_restores_only_for_the_last_final_build_and_always_deletes(monkeypatch):
    m, _, snap, _ = _pass_env(monkeypatch, "")
    old_list = features.empty()
    _before(m, snap, old_list)
    (m.inventory / "migrated/entry").mkdir(parents=True)                  # a killed pass's copy
    inspection.recover(m)
    assert features.load(m.data) == old_list and not (m.data / inspection.BEFORE).exists()
    assert not (m.inventory / "migrated").exists()                       # a leftover copy goes too
    rec = inspection.record_for(m, snap)
    assert (rec["state"], rec["changed"]) == ("discarded", "list")
    assert rec["why"] == "the code check changed the feature list"
    inspection.skipped(m, None, STOP_WHY)                                 # the discarded record stands
    assert [r["state"] for r in _inspects(m)] == ["discarded"]
    with features.edit(m.data) as d:
        features.verdict(d, [features.add(d, "later", "list", 2)], "works", "", {}, 2)
    later_verdicts = features.load(m.data)
    _before(m, "an older build", old_list)
    inspection.recover(m)
    assert features.load(m.data) == later_verdicts                       # never overwrites later verdicts
    assert not (m.data / inspection.BEFORE).exists() and len(_inspects(m)) == 1
    _before(m, snap, later_verdicts)                                     # unchanged: nothing to put back or say
    inspection.recover(m)
    assert not (m.data / inspection.BEFORE).exists() and len(_inspects(m)) == 1


def test_a_run_without_a_passing_final_build_gets_no_skipped_record(monkeypatch):
    m, _, _, _ = _pass_env(monkeypatch, "")
    records.append(m, "final-build", ok=False, snapshot="x")
    inspection.skipped(m, None, STOP_WHY)
    assert [r["snapshot"] for r in _inspects(m)] == [records.read(m)[1]["snapshot"]]  # the last ok one's
    m2 = make("Cool_20261031-120000")
    inspection.skipped(m2, None, STOP_WHY)
    assert _inspects(m2) == []


# --- before the first round of a migration into the customer's own project ---------------------------------

def _open(m, *names):
    with features.edit(m.data) as d:
        return [features.add(d, n, "list", 1) for n in names]


def test_rows_the_code_check_finds_in_the_app_as_given_are_closed_as_existing_once(monkeypatch):
    from harmonify.migration import agent_loop

    # the stand-in answers each row with its own name as the result, and counts its sessions; its first never answers
    by_name = ("import json, pathlib, sys, time\nt = pathlib.Path(sys.argv[1]).parent / 'tries'\n"
               "t.write_text(str(int(t.read_text()) + 1) if t.exists() else '1')\n"
               "if t.read_text() == '1':\n    time.sleep(30)\n"
               "b = json.loads(pathlib.Path('INSPECT-ROWS.json').read_text())['batches'][0]\n"
               "pathlib.Path('answer-1.json').write_text(json.dumps({'rows': [{'id': r['id'], 'result': r['name'], "
               "'how': 'x', 'source': ['a/Main.kt:1'], 'migrated': ['entry/x.ets:1']} for r in b['rows']]}))\n"
               "print(json.dumps({'type': 'result', 'subtype': 'success', 'is_error': False, 'result': ''}))\n")
    m, inv, _, _ = _pass_env(monkeypatch, by_name, blocked=0)
    has, differs, missing = _open(m, "matches", "differs", "missing")
    tries, real, stops = m.work / "tries", inventory.system.wait, []

    def wait(p, timeout=None):  # Ctrl+C once, when the first session runs
        if not stops and tries.exists() and tries.read_text():  # its count written, not only the file made
            stops.append(1)
            raise agent_loop.Stopped("stopped", "SIGINT")
        return real(p, 0.05)

    monkeypatch.setattr(inventory.system, "wait", wait)
    with pytest.raises(agent_loop.Stopped):
        inspection.skip_existing(m, inv, State(m))
    assert {r["state"] for r in features.load(m.data)["rows"]} == {"works", "open"}
    inspection.skip_existing(m, inv, State(m))  # the continue: the stopped check runs again
    rows = {r["id"]: r for r in features.load(m.data)["rows"]}
    assert rows[has]["state"] == "blocked" and features.blocked_category(rows[has]["reason"])[0] == "existing"
    assert rows[differs]["state"] == rows[missing]["state"] == "open"
    # once only: the AI's later work and a new row the stand-in would find start no other check
    (m.work / "migrated/entry/built.ets").write_text("z\n")
    _open(m, "matches")
    after = features.load(m.data)
    inspection.skip_existing(m, inv, State(m))
    assert tries.read_text() == "2" and features.load(m.data) == after
    # a final build of the project as it was given (the AI changed nothing): the final code check still runs
    (m.work / "migrated/entry/built.ets").unlink()
    snap = endings.project_snapshot(m.work / "migrated")
    records.append(m, "final-build", ok=True, snapshot=snap)
    inspection.run(m, inv, State(m), snap)
    assert tries.read_text() == "3" and inspection.record_for(m, snap)["state"] == "done"


def test_a_discarded_code_check_closes_no_row_as_existing(monkeypatch):
    m, inv, _, _ = _pass_env(monkeypatch, WRITE_1 + "pathlib.Path('../features.json').write_text('{}')\n", blocked=0)
    _open(m, "a", "b")
    before = features.load(m.data)
    inspection.skip_existing(m, inv, State(m))
    assert features.load(m.data) == before
    # nor one whose session answered "matches" and then ended as it shouldn't
    m2, inv2, _, _ = _pass_env(monkeypatch, WRITE_1 + "sys.exit(1)\n", "Cool_20261031-110000", blocked=0)
    _open(m2, "a", "b")
    before2 = features.load(m2.data)
    inspection.skip_existing(m2, inv2, State(m2))
    assert _inspects(m2)[-1]["ending"] == "crash" and features.load(m2.data) == before2
