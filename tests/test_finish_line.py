import shutil
import sys
from pathlib import Path

import pytest

from harmonify.agent.hmfy import resources, settings
from harmonify.cli import migrate
from harmonify.migration import agent_loop, endings, features, finish, layout, talk
from harmonify.report import facts

from test_endings import OK, _rejected
from test_finish import Loop
from test_records import NoList

REAL_BLOCKER, REAL_SETTLED = agent_loop._finish_blocker, agent_loop._list_settled  # before any test swaps them


def _ready(m, *closed):
    with features.edit(m.data) as d:
        for p in features.PASSES:
            d["list"][p]["state"] = "done"
        for name in closed:
            row = features.add(d, name, "list", 1)
            features.verdict(d, [row], "works", "", {}, 1)


def test_backstop_counts_only_first_time_closes_in_normal_rounds():
    p = endings.Progress()
    assert p.after("normal", True, 0, True) is None
    assert p.after("usage-limit", False, 0, True) is None  # a wait neither counts nor resets
    assert p.after("normal", True, 1, True) is None  # a first-time close starts the count again
    assert p.after("normal", True, 0, True) is None
    assert p.after("crash", True, 0, True) is None
    assert p.after("normal", True, 0, True) is None
    assert p.after("normal", True, 0, True) == "no-progress" and p.rule == "backstop"


def test_no_ending_while_the_list_is_open():
    p = endings.Progress()
    assert all(p.after("normal", False, 0, False) is None for _ in range(10))
    assert p.after("normal", False, 0, True) is None
    assert p.after("normal", False, 0, True) == "no-progress" and p.rule == "quiet"


def test_first_time_closes_skip_drops_and_recloses():
    d = features.empty()
    a, b = features.add(d, "A", "ai", 1), features.add(d, "B", "ai", 1)
    features.verdict(d, [a], "blocked", "login", {}, 1)
    before = features.counted_ever(d)
    features.verdict(d, [a], "differs", "x", {}, 2)
    features.verdict(d, [a], "works", "", {}, 2)
    features.verdict(d, [b], "dropped", "not a feature", {}, 2)
    assert features.counted_ever(d) - before == set()


def test_the_ais_done_never_ends_a_run_with_an_open_row(monkeypatch):
    lp = Loop(monkeypatch)
    (lp.m.work / "migrated/broken.ets").unlink()
    monkeypatch.setattr(agent_loop, "_finish_blocker", REAL_BLOCKER)
    monkeypatch.setattr(agent_loop, "_list_settled", REAL_SETTLED)
    _ready(lp.m)
    with features.edit(lp.m.data) as d:
        assert features.add(d, "Search", "list", 1) == "L001"
    seen = f"head -1 JOURNAL.md > ../seen.txt; echo '{OK}'"
    assert lp.run([f"echo DONE > JOURNAL.md; echo '{OK}'", seen])[0] != "done"
    assert (lp.m.data / "seen.txt").read_text(encoding="utf-8").strip() == "NOT DONE: open: L001"
    # nor past what the customer wrote that no round gave the AI yet, with every row closed
    with features.edit(lp.m.data) as d:
        features.verdict(d, ["L001"], "works", "", {}, 1)
    assert REAL_BLOCKER(lp.m) == ""
    talk.say(lp.m, "and the widget")
    assert REAL_BLOCKER(lp.m) == talk.WAITS
    talk.given(lp.m, 3, talk.waiting(lp.m))
    assert REAL_BLOCKER(lp.m) == ""


def test_a_list_that_settles_closed_in_the_wait_ends_without_an_empty_round(monkeypatch):
    lp = Loop(monkeypatch)
    (lp.m.work / "migrated/broken.ets").unlink()
    monkeypatch.setattr(agent_loop, "_finish_blocker", REAL_BLOCKER)
    monkeypatch.setattr(agent_loop, "_list_settled", REAL_SETTLED)
    with features.edit(lp.m.data) as d:
        d["list"]["maker"]["state"] = "done"  # the missing pass still runs
        features.verdict(d, [features.add(d, "Search", "list", 1)], "works", "", {}, 1)

    class Wait(NoList):
        def wait(self, state):  # the missing pass ends with no new row
            with features.edit(lp.m.data) as d:
                d["list"]["missing"]["state"] = "done"

    assert lp.run([f"echo '{OK}'", f"touch ../second.txt; echo '{OK}'"], inventory=Wait()) == ("done", "")
    assert not (lp.m.data / "second.txt").exists()
    assert (lp.m.work / "JOURNAL.md").read_text(encoding="utf-8").startswith("DONE\n")


def test_ready_needs_a_settled_list_with_rows():
    d = features.empty()
    assert features.ready(d) == "the feature list is not done yet"
    features.add(d, "Search", "list", 1)
    assert features.ready(d) == "the feature list is not done yet"  # rows, but a pass still running
    d = features.empty()
    for p in features.PASSES:
        d["list"][p]["state"] = "done"
    assert features.ready(d) == "the feature list has no rows"


def test_harmonify_writes_done_only_after_a_normal_round(monkeypatch):
    lp = Loop(monkeypatch)
    (lp.m.work / "migrated/broken.ets").unlink()
    monkeypatch.setattr(agent_loop, "_finish_blocker", lambda m: features.ready(features.load(m.data)))
    monkeypatch.setattr(agent_loop, "_list_settled", lambda m: features.settled(features.load(m.data)))
    _ready(lp.m, "Search")
    limit = f"echo '{_rejected(0)}'; exit 1"  # usage limit: every row closed, but no DONE after a wait
    seen = f"head -1 JOURNAL.md > ../seen.txt 2>/dev/null; echo '{OK}'"
    assert lp.run([limit, seen]) == ("done", "")
    assert not (lp.m.data / "seen.txt").read_text(encoding="utf-8").startswith("DONE")
    assert (lp.m.work / "JOURNAL.md").read_text(encoding="utf-8").startswith("DONE\n")


def test_a_failed_final_build_reaches_the_ai(monkeypatch):
    lp = Loop(monkeypatch)  # migrated/broken.ets: the final build fails while it is there
    monkeypatch.setattr(agent_loop, "_finish_blocker", lambda m: features.ready(features.load(m.data)))
    _ready(lp.m, "Search")
    fix = f"head -1 JOURNAL.md > ../seen.txt; rm migrated/broken.ets; echo '{OK}'"
    assert lp.run([f"echo '{OK}'", fix]) == ("done", "")
    assert (lp.m.data / "seen.txt").read_text(encoding="utf-8").strip() == "NOT DONE: " + finish.NOT_DONE
    assert [r["ok"] for r in lp.recs("final-build")] == [False, True]


def test_a_refused_done_still_ends_on_the_backstop(monkeypatch):
    lp = Loop(monkeypatch)
    (lp.m.work / "migrated/broken.ets").unlink()
    app = lp.m.work / "migrated/AppScope/app.json5"  # versionCode 0: a template value the AI never sets
    app.write_text(app.read_text(encoding="utf-8").replace('"versionCode": 152', '"versionCode": 0'), encoding="utf-8")
    monkeypatch.setattr(agent_loop, "_finish_blocker", lambda m: features.ready(features.load(m.data)))
    monkeypatch.setattr(endings, "BACKSTOP", 3)
    _ready(lp.m, "Search")
    rounds = [f"echo {i} > migrated/n.txt; echo '{OK}'" for i in range(10)]  # a change every round: never quiet
    assert lp.run(rounds)[0] == "no-progress"
    assert [(r["rule"], r["n"]) for r in lp.recs("no-progress")] == [("backstop", 3)]


def test_a_final_build_that_keeps_failing_after_done_ends_the_run(monkeypatch):
    lp = Loop(monkeypatch)  # migrated/broken.ets stays: every final build fails
    monkeypatch.setattr(agent_loop, "_finish_blocker", lambda m: features.ready(features.load(m.data)))
    monkeypatch.setattr(endings, "BACKSTOP", 3)
    _ready(lp.m, "Search")
    rounds = [f"echo {i} > migrated/n.txt; echo '{OK}'" for i in range(20)]  # a change every round, never the fix
    assert lp.run(rounds) == ("final-build-failed", "")
    assert [(r["ok"], r.get("once", False)) for r in lp.recs("final-build")] == [
        (False, False), (False, False), (False, True), (False, False), (False, False), (False, True)]


def test_done_waits_for_the_sources_resources(monkeypatch):
    lp = Loop(monkeypatch)
    (lp.m.work / "migrated/broken.ets").unlink()
    monkeypatch.setattr(agent_loop, "_finish_blocker", REAL_BLOCKER)
    _ready(lp.m, "Search")
    res = lp.m.work / "source/app/src/main/res/values"
    res.mkdir(parents=True)
    (res / "colors.xml").write_text('<resources><color name="brand">#123456</color><color name="edge">#654321</color></resources>',
                                    encoding="utf-8")
    (res.parent / "layout.xml").write_text('<View android:background="@color/brand" android:tint="@color/edge"/>', encoding="utf-8")
    assert REAL_BLOCKER(lp.m) == ""  # a migration made before harmonify converted resources: as before
    record = layout.open(lp.m.folder)[1]
    layout.write_record(lp.m, record | {"resources": {"colour": 1}})
    assert "hmfy resources" in REAL_BLOCKER(lp.m)
    # the AI's own way out, through its tool as harmonify runs it
    monkeypatch.setattr(settings, "APP", lp.m.work / "migrated")
    monkeypatch.setattr(settings, "DATA", lp.m.data)
    with pytest.raises(SystemExit):
        resources.resource_cmd(["map", "colour/brand", "app.color.accent"])  # ./migrated doesn't use that name
    with pytest.raises(SystemExit):
        resources.resource_cmd(["close", "colour/brand,colour/other", "the HarmonyOS app has no such screen"])  # one is no line
    assert REAL_BLOCKER(lp.m).startswith("2 ")
    resources.resource_cmd(["close", "colour/brand,colour/edge", "the HarmonyOS app has no such screen"])
    assert REAL_BLOCKER(lp.m) == ""


def test_the_customer_is_told_of_the_sf_symbols_drawn_into_the_project(monkeypatch):
    lp = Loop(monkeypatch)
    media = lp.m.work / "migrated/entry/src/main/resources/base/media"
    media.mkdir(parents=True, exist_ok=True)
    (media / "sf_bird.svg").write_bytes(b"<svg/>")
    (media / "sf_logo.svg").write_bytes(b"<svg/>")  # the app's own picture of that name: not one harmonify drew
    record = layout.open(lp.m.folder)[1]
    assert migrate._apple_icons(lp.m) == 0 and facts._apple_icons_row(lp.m) is None  # an Android app has none
    layout.write_record(lp.m, record | {"source_platform": "ios", "resources": {"icon": 2},
                                        "sf_symbols": [["bird", "0" * 64], ["star.fill", "1" * 64]]})
    assert migrate._apple_icons(lp.m) == 1  # the end screen's count: the one still in the project
    row = facts._apple_icons_row(lp.m)
    assert row is not None and "bird" in " ".join(row.lines) and "star.fill" not in " ".join(row.lines) and row.action


def test_what_the_libraries_bring_is_packed_once_and_kept_in_the_record(monkeypatch):
    lp = Loop(monkeypatch)
    m = lp.m
    (m.work / "source/app/src/main/java").mkdir(parents=True)
    (m.work / "source/app/src/main/java/Main.kt").write_text("val a = R.color.veil", encoding="utf-8")
    layout.write_record(m, layout.open(m.folder)[1] | {"resources": {"colour": 0}})
    agent_loop._library_resources(m)  # no built app yet: nothing to read
    assert "library_resources" not in layout.open(m.folder)[1]
    shutil.copyfile(Path(__file__).parent / "fixtures/resources.apk", m.records / agent_loop.ORIGINAL_APK)
    agent_loop._library_resources(m)
    record = layout.open(m.folder)[1]
    assert record["library_resources"] == [["colour", "veil", ""]] and record["resources"]["library"] == 1
    (m.records / agent_loop.ORIGINAL_APK).unlink()  # harmonify deletes the app it built when the run is done
    assert REAL_BLOCKER.__module__ and agent_loop._resources_open(m) == 1  # the line still stands, from the record


def test_a_round_that_only_settles_resources_made_progress(monkeypatch):
    lp = Loop(monkeypatch)
    m = lp.m
    (m.work / "migrated/broken.ets").unlink()
    monkeypatch.setattr(agent_loop, "_finish_blocker", REAL_BLOCKER)
    monkeypatch.setattr(agent_loop, "_list_settled", REAL_SETTLED)
    _ready(m, "Search")
    res = m.work / "source/app/src/main/res/values"
    res.mkdir(parents=True)
    names = ("one", "two", "three")
    (res / "colors.xml").write_text("<resources>" + "".join(f'<color name="{n}">#123456</color>' for n in names) + "</resources>",
                                    encoding="utf-8")
    (res.parent / "layout.xml").write_text("".join(f'<View android:background="@color/{n}"/>' for n in names), encoding="utf-8")
    layout.write_record(m, layout.open(m.folder)[1] | {"resources": {"colour": 3}})
    python = Path(sys.executable).as_posix()  # this Python, whatever the runner's PATH holds (Git Bash on Windows)
    close = (f'"{python}"' + " -c \"import json; p='../features.json'; d=json.load(open(p)); "
             "d.setdefault('resources', {{}})['colour/{n}']='the screen it tints is gone'; json.dump(d, open(p, 'w'))\"; echo '{ok}'")
    # three rounds that change no file of the app and close no feature row: without the count, the second ends the run
    assert lp.run([close.format(n=n, ok=OK) for n in names])[0] == "done"
