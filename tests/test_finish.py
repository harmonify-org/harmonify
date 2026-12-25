"""Steps 7 and 8 (harmonify.migration.finish): the final build sends a failing project back to the AI, a passing one
is installed, and a run stopped anywhere in them finishes from its records without a round."""

import errno
import json
import shlex
import shutil
import os
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from harmonify import config, messages, signing
from harmonify.ai import backend as ai
from harmonify.cli import migrate
from harmonify.cli import start as start_questions
from harmonify.migration import (agent_loop, endings, features, finish, fix, hap_install, in_place, index, inspection, issues,
                                 layout, log, own_project, pause, project_signing, records, scaffold, translation)
from harmonify.report import facts, render
from harmonify.messages import t
from harmonify.migration.activity import State
from harmonify.migration.phones import Phones
from harmonify.system import files, secret_store
from harmonify.toolchain import formatter, hvigor, json5

from test_app_identity import TEMPLATE, _set_identity
from test_endings import OK, QUIET, _clock
from test_formatter import CLEAN, HOME, reformat
from test_index import make
from test_records import FakeRun, _loop_fakes
from test_signing_material import read as read_password
from test_signing_store import put_key, put_profile

SIGNER = SimpleNamespace(key_pwd="throwaway-1", keystore_pwd="throwaway-2")
FIX = f"rm migrated/broken.ets; echo DONE > JOURNAL.md; echo '{OK}'"
ORIGINAL_BUILD = finish.build
FINISH_BLOCKER = agent_loop._finish_blocker  # the real ones: _loop_fakes puts stand-ins in their place
WRITE_AGENT_FILES = agent_loop.write_agent_files


class Loop:
    """A migration with a template app holding `broken.ets` (the final build fails while it is there), the real
    loop with a fake session per round (no script left: a stop), and the build and installer as stand-ins."""

    def __init__(self, monkeypatch, installs=()):
        self.m = make("Cool_20261024-150000")
        self.m.sessions.mkdir(parents=True)
        records.append(self.m, "run-start", sync=True)
        shutil.copytree(TEMPLATE, self.m.work / "migrated")
        _set_identity(self.m.work / "migrated")
        (self.m.work / "migrated/broken.ets").write_text("x", encoding="utf-8")
        _loop_fakes(monkeypatch)
        self.slept = _clock(monkeypatch)
        self.builds, self.installs, self.outs = [], [], iter(installs)
        self.state = State(self.m)
        self.phones = Phones("hm1", "emulator")
        self.phones.m, self.phones.state = self.m, self.state
        monkeypatch.setattr(finish, "build", self.build)
        monkeypatch.setattr(finish.hap_install, "install", self.install)
        monkeypatch.setattr(agent_loop, "_write_report", lambda m, state=None: None)

    def build(self, run, project):
        self.builds.append(project)
        if (project / "broken.ets").exists():
            return hvigor.Result(False, errors=["ArkTS:ERROR File: broken.ets"])
        hap = project / "entry/build/default/outputs/default/entry-default-unsigned.hap"
        hap.parent.mkdir(parents=True, exist_ok=True)
        hap.write_bytes(b"hap")
        return hvigor.Result(True, hap=hap.resolve())

    def install(self, hap, **k):
        self.installs.append(k["serial"])
        return next(self.outs, hap_install.Outcome(True, ""))

    def run(self, rounds, left=None, inventory=None, steps=None):
        scripts = iter(rounds)

        class Run(FakeRun):
            def start(self, name, argv, **popen):
                if (script := next(scripts, None)) is None:
                    raise agent_loop.Stopped("stopped", "SIGINT")
                self.script = script
                return super().start(name, argv, **popen)

        with log.opened(self.m):
            return agent_loop._until_finished(Run(self.m.work), self.m, "m", (1, "t", "b"), "hm1", [], self.state,
                                              self.phones, None, ai.get("claude"), "medium", SIGNER, "b", left,
                                              inventory, *([steps] if steps is not None else []))

    def recs(self, kind):
        return [r for r in records.read(self.m) if r["type"] == kind]


def test_a_failing_final_build_goes_back_to_the_ai(monkeypatch):
    """After DONE a failing build puts the NOT DONE line first and a round follows; DONE again with a passing build
    installs. Without it a broken project would be called done, or the agent never told."""
    lp = Loop(monkeypatch)
    seen = f"head -1 JOURNAL.md > ../seen.txt; {FIX}"
    assert lp.run([f"echo DONE > JOURNAL.md; echo '{OK}'", seen]) == ("done", "")
    assert (lp.m.data / "seen.txt").read_text(encoding="utf-8").strip() == "NOT DONE: " + finish.NOT_DONE
    assert [r["ok"] for r in lp.recs("final-build")] == [False, True] and lp.installs == ["hm1"]
    assert [r["ok"] for r in lp.recs("final-install")] == [True] and lp.recs("finishing")[0]["ending"] == "done"
    assert records.last_round(lp.m) == 2
    assert not any("final build failed" in x for x in lp.state.notices)  # a passing build takes the line away


def test_only_a_passing_final_build_formats_the_code(monkeypatch):
    """After a failing build the AI goes on with its own code; after a passing one the project is
    formatted, and the `final-build` record has the formatted project's snapshot (the install is checked against
    it) and, as `unformatted`, that of the code before (the report counts a feature checked on either as checked)."""
    lp = Loop(monkeypatch)
    monkeypatch.setattr(formatter, "_run", reformat)  # the formatter program's stand-in: no HarmonyOS tools here
    (lp.m.work / "migrated" / HOME).write_text(CLEAN, encoding="utf-8")
    seen = f"cp migrated/{HOME} ../seen.ets; {FIX}"
    assert lp.run([f"echo DONE > JOURNAL.md; echo '{OK}'", seen]) == ("done", "")
    assert (lp.m.data / "seen.ets").read_text(encoding="utf-8") == CLEAN
    project = finish.project_dir(lp.m)
    assert (project / HOME).read_text(encoding="utf-8") == CLEAN.replace(" ", "\n")
    build = lp.recs("final-build")[-1]
    assert build["snapshot"] == endings.project_snapshot(project)
    (project / HOME).write_text(CLEAN, encoding="utf-8")  # as the AI left it
    assert build["unformatted"] == endings.project_snapshot(project)


def test_no_progress_gets_one_more_try_even_across_a_stop(monkeypatch):
    """No progress with a failing build goes back once (counts reset), recorded so a continue keeps it: the second
    no-progress ends "done (final build failed)" with nothing installed."""
    lp = Loop(monkeypatch)
    with pytest.raises(agent_loop.Stopped):  # back once, then the user stops it during the next round's start
        lp.run([QUIET, QUIET])
    assert len(lp.builds) == 1 and lp.recs("final-build")[0]["after"] == "no-progress"
    assert lp.state.notices[-1] == "The final build failed; the AI gets the errors and one more try."
    assert lp.run([QUIET, QUIET]) == ("final-build-failed", "")  # a new run: no second try
    assert lp.installs == [] and lp.recs("finishing")[-1]["ending"] == "final-build-failed"
    outcome = agent_loop._end(FakeRun(lp.m), None, lp.m, [], ("final-build-failed", ""), lp.state)
    assert outcome == ("final-build-failed", "")
    v = index.view(index.find(lp.m.name)[0])
    assert (v.state, v.detail) == ("done", "final-build-failed")
    assert (lp.m.folder / "Cool-HarmonyOS/broken.ets").is_file() and not (lp.m.work / "migrated").exists()


def test_a_full_phone_waits_then_installs(monkeypatch):
    lp = Loop(monkeypatch, [hap_install.Outcome(False, "insufficient disk memory", "storage")])
    (lp.m.work / "migrated/broken.ets").unlink()
    assert lp.run([f"echo DONE > JOURNAL.md; echo '{OK}'"]) == ("done", "")
    assert [r["cause"] for r in lp.recs("pause")] == ["storage"] and sum(lp.slept) == 30  # Windows: in slices
    assert [r["ok"] for r in lp.recs("final-install")] == [False, True]


def test_ctrl_c_in_a_step_7_pause_then_continue_installs(monkeypatch):
    """A stop while the phone is missing after a passing build leaves no install recorded: the continue runs no
    round and no rebuild, installs, and ends done."""
    lp = Loop(monkeypatch, [hap_install.Outcome(False, "couldn't read the phone's app list", "missing")])
    (lp.m.work / "migrated/broken.ets").unlink()
    monkeypatch.setattr(finish.matching, "listed", lambda *a, **k: [])
    lp.phones._wait_for = lambda kind: pause.wait(lp.m, "phone-missing", {"serial": "hm1"}, lambda: False, [5],
                                                  lp.state)

    def ctrl_c(seconds):
        raise agent_loop.Stopped("stopped", "SIGINT")

    monkeypatch.setattr(pause, "_nap", ctrl_c)
    with pytest.raises(agent_loop.Stopped):
        lp.run([f"echo DONE > JOURNAL.md; echo '{OK}'"])
    left = finish.pending(lp.m)
    assert left == finish.Pending("install", "done")
    assert lp.run([], left) == ("done", "")  # no script: a round would be a stop
    assert len(lp.builds) == 1 and lp.installs == ["hm1", "hm1"] and records.last_round(lp.m) == 1


STUB = SimpleNamespace(tick=lambda boundary: None, wait=lambda state: None, cut=lambda: None, running=lambda: False,
                       stop=lambda: {}, run_end=None)
STOP_WHY = "the run stopped before the code check"


@pytest.mark.parametrize("language, written", [("zh", ""), ("en", ""), ("zh", "zh"), ("zh", "en")])
def test_the_code_check_runs_once_after_the_install_and_before_finishing(monkeypatch, language, written):
    lp = Loop(monkeypatch)
    monkeypatch.setattr(agent_loop.messages, "language", lambda: language)
    if written:  # the AI wrote the report's texts in the migration's language: nothing to translate
        layout.write_record(lp.m, {"format": layout.FORMAT, "id": "0" * 32, "app": "Cool",
                                   "created": "2026-10-24T12:00:00Z", "language": written})
    (lp.m.work / "migrated/broken.ets").unlink()
    calls = []
    monkeypatch.setattr(inspection, "run", lambda m, inv, state, snap: calls.append(
        ([r["type"] for r in records.read(m)][-1], snap)))
    monkeypatch.setattr(translation, "run", lambda m, inv, state: calls.append("translation"))
    assert lp.run([f"echo DONE > JOURNAL.md; echo '{OK}'"], inventory=STUB) == ("done", "")
    # then, for a Chinese-language user, the report's translation, its list final, before step 8 stops listening to
    # Ctrl+C
    assert calls == [("final-install", lp.recs("final-build")[-1]["snapshot"])] + ["translation"] * (
        language == "zh" and not written)
    assert lp.recs("finishing")


@pytest.mark.parametrize("provider, platform, first", [("gpt", "android", inspection.WAITED),
                                                       ("claude", "ios", "stopped"), ("gpt", "android", None)])
def test_a_check_cut_off_runs_on_the_continue(monkeypatch, provider, platform, first):
    """A code check cut off (in a usage-limit wait, stopped or killed) runs on the continue, which builds and installs
    nothing again."""
    lp = Loop(monkeypatch)
    layout.write_record(lp.m, layout.open(lp.m.folder)[1] | {"run": {"ai": provider}, "source_platform": platform})
    (lp.m.work / "migrated/broken.ets").unlink()
    calls = []

    def check(m, inv, state, snap):
        calls.append(snap)
        if len(calls) == 1:
            if first == inspection.WAITED:
                records.append(m, "inspect", snapshot=snap, state=first)
            elif first == "stopped":
                records.append(m, "inspect", snapshot=snap, state=first, why=inspection.STOPPED)
            else:  # what a kill leaves: the list as it was before, and the session's copy
                (m.data / inspection.BEFORE).write_text(
                    json.dumps({"snapshot": snap, "features": features.load(m.data)}), encoding="utf-8")
                (m.inventory / inspection.COPY).mkdir(parents=True)
            raise agent_loop.Stopped("stopped", "SIGINT")
        records.append(m, "inspect", snapshot=snap, state="done", answers={"L001": {"result": "matches"}})

    monkeypatch.setattr(inspection, "run", check)
    with pytest.raises(agent_loop.Stopped):
        lp.run([f"echo DONE > JOURNAL.md; echo '{OK}'"], inventory=STUB)
    snap = lp.recs("final-build")[-1]["snapshot"]
    left = finish.pending(lp.m)
    assert left == finish.Pending("check", "done", snap) and not lp.recs("finishing")
    def tool(ai=None, starting=False):
        assert ai == provider
        return []

    doctor = migrate.doctor
    monkeypatch.setattr(doctor, "_ai", tool)
    monkeypatch.setattr(doctor, "CHECKS", [
        doctor.Check("AI tool", "blocking", tool),
        doctor.Check("HarmonyOS tools", "blocking", lambda: [doctor.Line("fail", "HarmonyOS tools missing")]),
    ])
    acknowledged = []
    monkeypatch.setattr(migrate, "_danger", lambda *a, **k: None)
    monkeypatch.setattr(migrate, "_acknowledged", lambda b: acknowledged.append(b.name))
    assert migrate._opened(index.find(str(lp.m.folder))[0], {})[-1] == left
    assert acknowledged == [provider]
    builds, installs = len(lp.builds), len(lp.installs)
    shutil.rmtree(lp.m.work / "migrated/entry/build")
    (lp.m.data / inspection.BEFORE).write_text(
        json.dumps({"snapshot": snap, "features": features.load(lp.m.data)}), encoding="utf-8")
    (lp.m.inventory / inspection.COPY).mkdir(parents=True, exist_ok=True)
    assert lp.run([], left, inventory=STUB) == ("done", "")
    assert not (lp.m.data / inspection.BEFORE).exists()
    assert not (lp.m.inventory / inspection.COPY).exists()
    assert calls == [snap, snap] and (len(lp.builds), len(lp.installs)) == (builds, installs) == (1, 1)
    assert lp.recs("inspect")[-1]["state"] == "done" and STOP_WHY not in [r["why"] for r in lp.recs("inspect")
                                                                          if "why" in r]
    assert lp.recs("finishing") and finish.pending(lp.m) == finish.Pending("step8", "done")


@pytest.mark.parametrize("protection", [False, True])
def test_code_check_errors_are_optional_except_protection_failures(monkeypatch, protection):
    lp = Loop(monkeypatch)
    (lp.m.work / "migrated/broken.ets").unlink()

    def boom(m, inv, state, snap):
        if protection:
            raise config.ConfigError.keyed("ai.codex_sandbox_failed", what="outside sentinel changed")
        raise RuntimeError("boom")

    monkeypatch.setattr(inspection, "run", boom)
    if protection:
        with pytest.raises(config.ConfigError, match="outside sentinel"):
            lp.run([f"echo DONE > JOURNAL.md; echo '{OK}'"], inventory=STUB)
        assert not lp.recs("finishing")
        return
    translated = []
    monkeypatch.setattr(translation, "run", lambda *a: translated.append(a))
    monkeypatch.setattr(agent_loop.messages, "language", lambda: "zh")
    assert lp.run([f"echo DONE > JOURNAL.md; echo '{OK}'"], inventory=STUB) == ("done", "")
    assert lp.recs("finishing") and translated  # a failed code check doesn't cost the report its translation


def test_a_resumed_step_7_never_runs_the_code_check_and_says_why(monkeypatch):
    lp = Loop(monkeypatch, [hap_install.Outcome(False, "couldn't read the phone's app list", "missing")])
    (lp.m.work / "migrated/broken.ets").unlink()
    monkeypatch.setattr(finish.matching, "listed", lambda *a, **k: [])
    lp.phones._wait_for = lambda kind: pause.wait(lp.m, "phone-missing", {"serial": "hm1"}, lambda: False, [5],
                                                  lp.state)
    calls = []
    monkeypatch.setattr(inspection, "run", lambda *a: calls.append(a))

    def ctrl_c(seconds):
        raise agent_loop.Stopped("stopped", "SIGINT")

    monkeypatch.setattr(pause, "_nap", ctrl_c)
    with pytest.raises(agent_loop.Stopped):
        lp.run([f"echo DONE > JOURNAL.md; echo '{OK}'"], inventory=STUB)
    left = finish.pending(lp.m)
    assert left == finish.Pending("install", "done")
    assert lp.run([], left, inventory=STUB) == ("done", "")
    assert calls == [] and lp.recs("inspect")[-1]["why"] == STOP_WHY
    assert lp.recs("inspect")[-1]["snapshot"] == lp.recs("final-build")[-1]["snapshot"]


def test_a_step8_resume_recovers_and_records_skipped(monkeypatch):
    """A step 8 continue still puts a killed check's older list back (recorded discarded) and removes its leftover
    copy, and the skipped record never hides it. (A kill during the check itself continues with the check.)"""
    lp = Loop(monkeypatch)
    records.append(lp.m, "final-build", ok=True, after="done", errors=0, snapshot="S1")
    records.append(lp.m, "final-install", ok=True, snapshot="S1")
    older = features.load(lp.m.data)
    with features.edit(lp.m.data) as d:
        features.add(d, "changed by the pass", "list", 1)
    (lp.m.data / inspection.BEFORE).write_text(json.dumps({"snapshot": "S1", "features": older}), encoding="utf-8")
    (lp.m.inventory / "migrated/entry").mkdir(parents=True)
    assert lp.run([], finish.Pending("step8", "done"), inventory=STUB) == ("done", "")
    assert features.load(lp.m.data) == older and not (lp.m.data / inspection.BEFORE).exists()
    assert not (lp.m.inventory / "migrated").exists() and lp.recs("inspect")[-1]["changed"] == "list"
    assert len(lp.recs("inspect")) == 1


@pytest.mark.symlinks
def test_a_linked_project_is_never_cleaned_hashed_or_built_through(monkeypatch, tmp_path):
    """An agent that swaps work/migrated for a link (it can write work/ under GPT) gets a failed build: harmonify
    deletes nothing in the link's target, builds nothing and reads no app package there."""
    lp = Loop(monkeypatch)
    outside = tmp_path / "SomeProject"
    shutil.copytree(TEMPLATE, outside)
    for rel in ("build", "entry/build/default/outputs/default", "oh_modules"):
        (outside / rel).mkdir(parents=True)
    (outside / "entry/build/default/outputs/default/entry-default-unsigned.hap").write_bytes(b"theirs")
    shutil.rmtree(lp.m.work / "migrated")
    (lp.m.work / "migrated").symlink_to(outside, target_is_directory=True)
    got = finish.final_build(FakeRun(lp.m), lp.m, lp.state, lp.phones, SIGNER, "b", "done")
    assert got == "back" and lp.builds == [] and lp.installs == []
    assert all((outside / rel).is_dir() for rel in ("build", "entry/build", "oh_modules"))
    assert [r["ok"] for r in lp.recs("final-build")] == [False] and finish.pending(lp.m) is None


def test_a_module_folder_outside_the_project_is_never_one_to_clean(tmp_path):
    paths = ["./entry", "..\\outside", "../outside", "a/../../outside"]
    (tmp_path / "build-profile.json5").write_text(json.dumps({"modules": [{"name": "m", "srcPath": p} for p in paths]}))
    assert finish.modules(tmp_path) == ["entry"]


def test_a_busy_file_or_a_build_with_no_result_stops_and_the_continue_finishes(monkeypatch):
    """Windows: a program holding a file in step 7's clean ends the run finish-failed with the close-it text; a build
    lock still busy (no result) does too, never as compile errors sent to the AI. Each continue goes on with step 7
    without a round, and the last one installs and ends done."""
    lp = Loop(monkeypatch)
    (lp.m.work / "migrated/broken.ets").unlink()
    remove_tree = finish.files.remove_tree

    def held(root, rel=""):
        if Path(rel).name not in finish.GENERATED:
            return remove_tree(root, rel)
        e = PermissionError(13, "The process cannot access the file", str(root / rel))
        e.winerror = 32
        raise e

    def end(e):
        agent_loop._end(FakeRun(lp.m), None, lp.m, [], ("finish-failed", str(e)), lp.state, e)
        return [r for r in records.read(lp.m) if r["type"] == "run-end"][-1]

    monkeypatch.setattr(finish.files, "remove_tree", held)
    with pytest.raises(finish.FinishError) as busy:
        lp.run([f"echo DONE > JOURNAL.md; echo '{OK}'"])
    assert busy.value.key == "finish.in_use" and "Close DevEco Studio" in busy.value.text("Cool")
    assert end(busy.value)["after"] == "done" and finish.pending(lp.m) == finish.Pending("install", "done")
    monkeypatch.setattr(finish.files, "remove_tree", remove_tree)
    monkeypatch.setattr(finish, "build", ORIGINAL_BUILD)
    monkeypatch.setattr(finish, "_build_here", lambda run, project: hvigor.result_of(
        "BUSY: harmonify-build.lock is held by another user (harmonify hmfy build, pid 7); try later", "BUSY ..."))
    with pytest.raises(finish.FinishError) as no_result:
        lp.run([], finish.pending(lp.m))
    assert "BUSY" in no_result.value.why and lp.recs("final-build") == []
    assert records.journal(lp.m.work)[0] == "DONE"  # no NOT DONE: the code isn't at fault
    end(no_result.value)
    monkeypatch.setattr(finish, "build", lp.build)
    assert lp.run([], finish.pending(lp.m)) == ("done", "")  # no script: a round would be a stop
    assert lp.installs == ["hm1"] and records.last_round(lp.m) == 1


def test_a_finish_only_continue_whose_rebuild_fails_stops_for_the_ai(monkeypatch):
    """A finish-only continue set up no AI: a rebuild there that fails stops (no round without a key or checks), and
    the next continue is a full one where the AI gets the errors."""
    lp = Loop(monkeypatch)
    assert lp.run([], finish.Pending("install", "done")) == ("stopped", "")
    assert lp.state.notices[-1] == "The final build failed; the AI gets the errors when you continue the migration."
    assert records.last_round(lp.m) == 0 and finish.pending(lp.m) is None


def test_a_build_with_no_result_stops_once_then_goes_back_to_the_ai(monkeypatch):
    """A cause in the project can give no result too (an hvigorfile that hangs, a file it made unreadable): the run
    stops once, the finish-only continue that fails the same way records a failed build, and the next continue gives
    the AI a round with the NOT DONE line. Without the cap every continue would stop again and the AI never see it."""
    lp = Loop(monkeypatch)
    (lp.m.work / "migrated/broken.ets").unlink()
    monkeypatch.setattr(finish, "build", ORIGINAL_BUILD)
    monkeypatch.setattr(finish, "_build_here", lambda run, project: hvigor.result_of(
        "PermissionError: [Errno 13] Permission denied: 'entry/src/main/ets/x.ts'", "PermissionError ..."))
    finish.notice(lp.state, "final.back")
    with pytest.raises(finish.FinishError) as stop:
        lp.run([f"echo DONE > JOURNAL.md; echo '{OK}'"])
    assert stop.value.build and not any("final build failed" in x for x in lp.state.notices)
    agent_loop._end(FakeRun(lp.m), None, lp.m, [], ("finish-failed", str(stop.value)), lp.state, stop.value)
    assert lp.run([], finish.pending(lp.m)) == ("stopped", "")  # the same failure again: no second stop
    assert [(r["ok"], "no result" in r["why"]) for r in lp.recs("final-build")] == [(False, True)]
    assert lp.state.notices[-1] == "The final build failed; the AI gets the errors when you continue the migration."
    assert finish.pending(lp.m) is None
    monkeypatch.setattr(finish, "build", lp.build)
    assert lp.run([f"head -1 JOURNAL.md > ../seen.txt; echo DONE > JOURNAL.md; echo '{OK}'"]) == ("done", "")
    assert (lp.m.data / "seen.txt").read_text(encoding="utf-8").strip() == "NOT DONE: " + finish.NOT_DONE
    assert records.last_round(lp.m) == 2 and lp.installs == ["hm1"]


def _no_result(monkeypatch, then=lambda project: None):
    monkeypatch.setattr(finish, "build", ORIGINAL_BUILD)

    def build_here(run, project):
        then(project)
        return hvigor.result_of("Traceback (most recent call last): ... TimeoutExpired", "TimeoutExpired ...")

    monkeypatch.setattr(finish, "_build_here", build_here)


def _stop(lp, rounds, left=None):
    """A run whose final build stops it (FinishError), ended as _run ends it."""
    with pytest.raises(finish.FinishError) as stop:
        lp.run(rounds, left)
    agent_loop._end(FakeRun(lp.m), None, lp.m, [], ("finish-failed", str(stop.value)), lp.state, stop.value)


def test_a_project_renamed_away_and_back_during_step_7_never_builds_the_users_folder(monkeypatch):
    """A process left by an earlier sandboxed build renames work/migrated away and back while step 7 starts: step 7
    builds work/migrated itself, never the user's Cool-HarmonyOS, and never records that folder's hash."""
    lp = Loop(monkeypatch)
    (lp.m.work / "migrated/broken.ets").unlink()
    mine = finish.target(lp.m)
    shutil.copytree(TEMPLATE, mine)
    (lp.m.work / "migrated").rename(lp.m.work / "away")
    since_done = finish._since_done

    def back_again(recs):
        if (lp.m.work / "away").exists():
            (lp.m.work / "away").rename(lp.m.work / "migrated")
        return since_done(recs)

    monkeypatch.setattr(finish, "_since_done", back_again)
    finish.final_build(FakeRun(lp.m), lp.m, lp.state, lp.phones, SIGNER, "b", "done")
    assert lp.builds == [lp.m.work / "migrated"]
    assert endings.project_snapshot(mine) not in [r["snapshot"] for r in lp.recs("final-build")]


@pytest.mark.posix  # Unix modes; Windows reads access denied as a held file (files.BUSY): the busy-file test below
def test_a_folder_the_project_made_unreadable_stops_once_then_goes_back(monkeypatch):
    """A mode-000 module folder makes step 7's clean fail with EACCES: not a busy file the user closes, so it stops
    once (build=True) and the finish-only continue that fails the same way gives the AI the next round."""
    lp = Loop(monkeypatch)
    (lp.m.work / "migrated/broken.ets").unlink()
    entry = lp.m.work / "migrated/entry"
    entry.chmod(0)
    try:
        with pytest.raises(finish.FinishError) as stop:
            lp.run([f"echo DONE > JOURNAL.md; echo '{OK}'"])
        assert stop.value.build and stop.value.key == "finish.failed"
        agent_loop._end(FakeRun(lp.m), None, lp.m, [], ("finish-failed", str(stop.value)), lp.state,
                        stop.value)
        assert lp.run([], finish.pending(lp.m)) == ("stopped", "")
        assert [r["ok"] for r in lp.recs("final-build")] == [False] and finish.pending(lp.m) is None
    finally:
        entry.chmod(0o755)


def test_build_code_that_removes_the_project_never_hands_over_the_users_folder(monkeypatch):
    """The second no-result build also removes work/migrated, and the user has a Cool-HarmonyOS folder: its hash is
    never recorded as what was built, so no continue or step 8 takes it."""
    lp = Loop(monkeypatch)
    (lp.m.work / "migrated/broken.ets").unlink()
    mine = finish.target(lp.m)
    shutil.copytree(TEMPLATE, mine)
    (mine / "entry/build").mkdir(parents=True)
    _no_result(monkeypatch)
    _stop(lp, [f"echo DONE > JOURNAL.md; echo '{OK}'"])
    _no_result(monkeypatch, lambda project: shutil.rmtree(project))
    assert lp.run([], finish.pending(lp.m)) == ("stopped", "")
    assert lp.recs("final-build")[-1]["snapshot"] == "" and finish.pending(lp.m) is None
    records.append(lp.m, "finishing", sync=True, ending="final-build-failed")
    with pytest.raises(finish.FinishError):
        finish.finish(lp.m)
    assert (mine / "entry/build").is_dir() and lp.recs("finish") == []


def test_no_result_after_no_progress_keeps_the_once_rule(monkeypatch):
    """No progress with a compile failure goes back once; the next run's no-progress build gives no result twice:
    the run ends "done (final build failed)", never another AI try."""
    lp = Loop(monkeypatch)
    with pytest.raises(agent_loop.Stopped):  # back once, then stopped during the next round's start
        lp.run([QUIET, QUIET])
    (lp.m.work / "migrated/broken.ets").unlink()
    _no_result(monkeypatch)
    _stop(lp, [QUIET, QUIET])
    left = finish.pending(lp.m)
    assert left == finish.Pending("install", "no-progress")
    assert lp.run([], left) == ("final-build-failed", "")
    assert lp.recs("finishing")[-1]["ending"] == "final-build-failed"


# ohpm 6.1.1's own output (trimmed): a package that doesn't exist, and the same project with the registry unresolvable
MISSING = """ohpm WARN: fetch meta info of package '@ohos/nope' failed - GET https://ohpm.openharmony.cn/ohpm/@ohos/nope 404( undefined )
ohpm ERROR: Run install command failed
Error: 00617101 Fetch Pkg Info Failed
  Original Error: NOTFOUND package '@ohos/nope@^1.0.0' not found from all the registries https://ohpm.openharmony.cn/ohpm/"""
NO_DNS = """ohpm WARN: ENOTFOUND exception found while fetch package "@ohos/nope" from "https://ohpm.openharmony.cn/ohpm/", exception: getaddrinfo ENOTFOUND ohpm.openharmony.cn
ohpm ERROR: Run install command failed
Error: 00617101 Fetch Pkg Info Failed
  Original Error: NOTFOUND package '@ohos/nope@^1.0.0' not found from all the registries https://ohpm.openharmony.cn/ohpm/"""


def test_a_package_that_doesnt_exist_goes_back_to_the_ai(monkeypatch):
    """AIs often add a wrong ohpm dependency: that is a failed build the AI fixes, never a stop."""
    lp = Loop(monkeypatch)
    monkeypatch.setattr(finish, "build", ORIGINAL_BUILD)
    monkeypatch.setattr(finish, "_build_here", lambda run, project: hvigor.Result(False, errors=[
        hvigor.OHPM_FAILED, MISSING]))
    got = finish.final_build(FakeRun(lp.m), lp.m, lp.state, lp.phones, SIGNER, "b", "done")
    assert got == "back" and [r["ok"] for r in lp.recs("final-build")] == [False]
    assert records.journal(lp.m.work)[0] == "NOT DONE: " + finish.NOT_DONE


def test_no_network_for_ohpm_stops_without_blaming_the_code(monkeypatch):
    """The same failure with the registry unresolvable stops the run (finish-failed): no failed build recorded."""
    lp = Loop(monkeypatch)
    monkeypatch.setattr(finish, "build", ORIGINAL_BUILD)
    monkeypatch.setattr(finish, "_build_here", lambda run, project: hvigor.Result(False, errors=[
        hvigor.OHPM_FAILED, NO_DNS]))
    with pytest.raises(finish.FinishError) as e:
        finish.final_build(FakeRun(lp.m), lp.m, lp.state, lp.phones, SIGNER, "b", "done")
    assert "ENOTFOUND" in e.value.why and lp.recs("final-build") == []


def test_a_removed_project_never_takes_the_users_folder_of_that_name(monkeypatch):
    """The agent removed work/migrated and the user has a Cool-HarmonyOS folder of their own: step 7 is a failed
    build the AI can fix, and nothing in that folder is cleaned, built or read; a continue never takes it for the
    project, and step 8 refuses to finish with it."""
    lp = Loop(monkeypatch)
    mine = finish.target(lp.m)
    shutil.copytree(TEMPLATE, mine)
    (mine / "entry/build/default/outputs/default").mkdir(parents=True)
    (mine / "entry/build/default/outputs/default/entry-default-unsigned.hap").write_bytes(b"mine")
    shutil.rmtree(lp.m.work / "migrated")
    got = finish.final_build(FakeRun(lp.m), lp.m, lp.state, lp.phones, SIGNER, "b", "done")
    assert got == "back" and lp.builds == [] and lp.installs == []
    assert (mine / "entry/build/default/outputs/default/entry-default-unsigned.hap").read_bytes() == b"mine"
    assert [r["ok"] for r in lp.recs("final-build")] == [False] and finish.pending(lp.m) is None
    records.append(lp.m, "finishing", sync=True, ending="final-build-failed")  # the no-progress route's second failure
    with pytest.raises(finish.FinishError):
        finish.finish(lp.m)
    assert (mine / "entry/build").is_dir() and lp.recs("finish") == []


def test_a_users_own_top_folder_is_never_named_as_the_project(monkeypatch):
    """No work/migrated (the agent removed it) and no finish record, with a Cool-HarmonyOS folder of the user's: status,
    remove's warning and the report never name that folder as the migrated project."""
    from harmonify.cli import migrations, remove
    from harmonify.report import render

    m = make("Cool_20261024-150000")
    m.sessions.mkdir(parents=True)
    mine = finish.target(m)
    shutil.copytree(TEMPLATE, mine)
    for r in ({"type": "run-start"}, {"type": "round", "n": 1}, {"type": "run-end", "reason": "no-progress", "n": 1}):
        records.append(m, r.pop("type"), sync=True, **r)
    assert finish.project_dir(m) != mine and not remove._project(m)
    assert not any(str(mine) in line for line in migrations.detail(index.view(index.find(m.name)[0])))
    assert str(mine) not in render.render(m)
    killed = _killed_after_rename("Cool_20261024-150009", "done")  # renamed, stopped before the finish record
    records.append(killed, "round", sync=True, n=1)
    assert finish.project_dir(killed) == finish.target(killed) and remove._project(killed)  # remove still warns
    windows = make("Cool_20261024-150010")  # finished on Windows, opened here: its record names it with backslashes
    shutil.copytree(TEMPLATE, finish.target(windows))
    records.append(windows, "finish", sync=True,
                   project=f"C:\\Harmonify\\Projects\\{windows.name}\\{finish.target(windows).name}")
    assert finish.project_dir(windows) == finish.target(windows)


class StandInRun:
    def __init__(self, work):
        pass

    def open(self):
        pass

    def stop(self, name, grace):
        pass

    def running(self, name):
        return False

    def close(self):
        pass


class StandInRelay:
    token, signing_problem, mailbox = "t", None, None

    def open_hm_build(self, build):
        pass

    def __init__(self, *a, **k):
        pass

    def start(self):
        return 1

    def refuse(self):
        pass

    def wait(self):
        pass


def _killed_after_rename(name, ending):
    """A migration as a SIGKILL right after step 8's rename leaves it: the `finishing` record, the project at the top
    (with build output a later build left), no run-end, the copies of the project still there."""
    m = make(name)
    (m.work / "migrated").mkdir(parents=True)
    top = finish.target(m)
    shutil.copytree(TEMPLATE, top)
    (top / "entry/build").mkdir(parents=True)
    for copy in (m.original, m.build_copy, m.history, m.data / "agent-git"):  # the Git history and the agent's .git
        (copy / "app").mkdir(parents=True)  # a build set aside go with the copies
    snap = endings.project_snapshot(top)  # what the final build built: the project as it moved
    records.append(m, "run-start", sync=True)
    records.append(m, "final-build", ok=ending != "final-build-failed", after=ending, errors=0, snapshot=snap)
    if ending != "final-build-failed":
        records.append(m, "final-install", ok=True, serial="hm1", why="", snapshot=snap)
    records.append(m, "finishing", sync=True, ending=ending)
    (m.work / "migrated").rmdir()  # the rename
    return m


def test_a_finish_killed_after_the_move_completes_without_a_round(monkeypatch):
    """A finish killed after the move completes on the continue without a round, ending as the run was ending."""
    for attr, value in (("Run", StandInRun), ("Relay", StandInRelay)):
        monkeypatch.setattr(agent_loop, attr, value)
    monkeypatch.setattr(agent_loop, "start_servers", lambda *a: None)
    monkeypatch.setattr(agent_loop, "_write_report", lambda m, state=None: None)
    for name in ("_session_loop", "_original"):
        monkeypatch.setattr(agent_loop, name, lambda *a, **k: pytest.fail("a round or the Android side"))
    for name in ("ask_continue",):
        monkeypatch.setattr(start_questions, name, lambda *a, **k: pytest.fail("a start question"))
    monkeypatch.setattr(migrate, "_checks", lambda *a, **k: pytest.fail("the AI and Android checks"))
    monkeypatch.setattr(Phones, "keep_awake", lambda self: pytest.fail("a screen kept on for a finish"))
    for i, ending in enumerate(("no-progress", "final-build-failed")):
        m = _killed_after_rename(f"Cool_20261024-15000{i}", ending)
        start = migrate._opened(index.find(str(m.folder))[0], {})
        assert start[3] is None and start[-1] == finish.Pending("step8", ending)
        out = agent_loop.run(m, layout.open(m.folder)[1], None, "", phones=Phones("", "standin-android"),
                             left=start[-1])
        assert out == (ending, "")
        top = finish.target(m)
        assert top.is_dir() and not (top / "entry/build").exists() and not (m.work / "migrated").exists()
        assert not m.original.exists() and not m.build_copy.exists()
        assert not m.history.exists() and not (m.data / "agent-git").exists()
        assert len([r for r in records.read(m) if r["type"] == "finish"]) == 1
        assert [r["reason"] for r in records.read(m) if r["type"] == "run-end"] == [ending]
        assert finish.pending(m) is None and finish.project_dir(m) == top

    m = _killed_after_rename("Twice_20261024-150000", "done")  # killed later: after step 8's own `finish` record,
    top = finish.finish(m)  # with the project changed since its final build (project signing writes to it last)
    (top / "build-profile.json5").write_text("{}\n", encoding="utf-8")
    start = migrate._opened(index.find(str(m.folder))[0], {})
    assert start[-1] == finish.Pending("step8", "done")
    out = agent_loop.run(m, layout.open(m.folder)[1], None, "", phones=Phones("", "standin-android"), left=start[-1])
    assert out == ("done", "") and finish.project_dir(m) == top and finish.pending(m) is None
    assert len([r for r in records.read(m) if r["type"] == "finish"]) == 1

    m = make("Mine_20261024-150000")  # step 8 pending, and the user's own folder of that name at the top
    shutil.copytree(TEMPLATE, m.work / "migrated")
    finish.target(m).mkdir()
    (finish.target(m) / "notes.txt").write_text("mine", encoding="utf-8")
    records.append(m, "run-start", sync=True)
    records.append(m, "finishing", sync=True, ending="done")
    assert finish.project_dir(m) == m.work / "migrated"  # never the user's folder
    out = agent_loop.run(m, layout.open(m.folder)[1], None, "", phones=Phones("", "standin-android"))
    end = [r for r in records.read(m) if r["type"] == "run-end"][-1]
    assert out[0] == end["reason"] == "finish-failed" and end["key"] == "finish.target_exists"
    assert (m.work / "migrated/AppScope").is_dir() and (finish.target(m) / "notes.txt").read_text() == "mine"
    assert finish.pending(m) == finish.Pending("step8", "done")

    # a fix run: the AI worked on a copy while the customer kept the project open and changed it too. Step 8
    # updates the files inside the folder, never moves it: each side's own changes land, a file both changed keeps
    # the customer's version in a folder of its own, and what the copy left out is never touched
    m = _killed_after_rename("Back_20261024-150000", "done")
    top = finish.finish(m)
    records.append(m, "run-end", sync=True, reason="done")
    (top / "entry/src/main/ets/pages/Old.ets").write_text("old", encoding="utf-8")  # before the fix: in its copy
    (top / "entry/src/main/ets/old/deep").mkdir(parents=True)
    (top / "entry/src/main/ets/old/deep/Thing.ets").write_text("old", encoding="utf-8")
    (top / "entry/src/main/ets/build").mkdir()  # source code: only a module folder's build is build output
    (top / "entry/src/main/ets/build/Tool.ets").write_text("old", encoding="utf-8")
    (top / "oh-package-lock.json5").write_text("{}", encoding="utf-8")
    fix.start(m, account=False)
    ai, pages, element, profile = (m.work / "migrated", "entry/src/main/ets/pages", "AppScope/resources/base/element",
                                   "entry/src/main/resources/base/profile")
    (ai / pages / "Index.ets").write_text("the AI's page", encoding="utf-8")
    (ai / pages / "New.ets").write_text("the AI's new page", encoding="utf-8")
    (ai / "entry/src/main/ets/model/parts").mkdir(parents=True)  # a new folder under a read-only one
    (ai / "entry/src/main/ets/model/parts/Card.ets").write_text("the AI's card", encoding="utf-8")
    (ai / pages / "Old.ets").unlink()
    (ai / "AppScope/app.json5").write_text("the AI's app", encoding="utf-8")
    shutil.rmtree(ai / element)  # a folder that became a file
    (ai / element).write_text("the AI's file", encoding="utf-8")
    shutil.rmtree(ai / profile)  # a folder the AI emptied
    shutil.rmtree(ai / "entry/src/main/ets/old")  # a folder tree that became a file
    (ai / "entry/src/main/ets/old").write_text("the AI's old", encoding="utf-8")
    (ai / "hvigorw").write_text("#!/bin/sh\n", encoding="utf-8")
    (ai / "hvigorw").chmod(0o755)
    (ai / "entry/src/main/ets/build/Tool.ets").write_text("the AI's tool", encoding="utf-8")
    (ai / "oh-package-lock.json5").write_text("the AI's lock", encoding="utf-8")
    (top / "oh-package-lock.json5").write_text("DevEco Studio's sync", encoding="utf-8")  # not the customer's own
    (top / "AppScope/app.json5").write_text("the customer's app", encoding="utf-8")
    (top / "oh-package.json5").write_text("the customer's package", encoding="utf-8")
    (top / "notes.txt").write_text("the customer's notes", encoding="utf-8")
    (top / ".idea").mkdir()
    (top / ".idea/workspace.xml").write_text("<project/>", encoding="utf-8")
    (top / "entry/build").mkdir()
    (top / "entry/build/app.hap").write_bytes(b"hap")
    if os.name != "nt":  # a copy of the read-only source/ the first run delivered as it was
        (top / pages).chmod(0o555)
        (top / "entry/src/main/ets/model").mkdir()
        (top / "entry/src/main/ets/model").chmod(0o555)
    snap = endings.project_snapshot(ai)
    records.append(m, "run-start", sync=True)
    records.append(m, "final-build", ok=True, after="done", errors=0, snapshot=snap)
    records.append(m, "final-install", ok=True, serial="hm1", why="", snapshot=snap)
    records.append(m, "finishing", sync=True, ending="done")
    write, refused = finish.files.replace_beneath, []

    def held(root, rel, *a, **k):  # Index.ets: first a stop, then DevEco Studio reading it (winerror 5 on Windows)
        if Path(rel).name == "Index.ets" and len(refused) < 2:
            refused.append(rel)
            e = PermissionError(13, "Access is denied", str(rel))
            e.winerror = 5 if len(refused) == 2 else None
            raise e
        return write(root, rel, *a, **k)

    monkeypatch.setattr(finish.files, "replace_beneath", held)
    (top / element / "string.json").unlink()  # a stopped run deleted the last file of a folder that became a file
    (top / element / ".DS_Store").write_text("Finder's", encoding="utf-8")  # all that is left there: no stop
    (top / element / ".DS_Store").chmod(0o444)  # Windows deletes no read-only file
    (top / profile / "._assets").mkdir()  # the customer's own folder, though named like Finder's files: it stays
    (top / profile / "._assets/a.png").write_bytes(b"png")
    shutil.rmtree(top / "entry/src/main/ets/old/deep")  # and the inner folder of a tree that became a file
    (top / "entry/src/main/ets/old/mine").mkdir()  # where the customer added a file: kept aside for the AI's file
    (top / "entry/src/main/ets/old/mine/Note.ets").write_text("the customer's note", encoding="utf-8")
    with pytest.raises(PermissionError) as stop:  # step 8 stopped after the customer's version was kept: said already
        in_place.update(m, top)
    assert stop.value.filename == str(top / pages / "Index.ets")  # the customer's file, never a helper's name for it
    [kept] = [p for p in m.folder.iterdir() if p.name.startswith(top.name + "-your-changes-")]
    assert in_place.kept(m) == kept.name and (top / "AppScope/app.json5").read_text(encoding="utf-8") == "the AI's app"
    # told to close DevEco Studio, the customer saves it again: kept beside the first save, never over it
    (top / "AppScope/app.json5").write_text("the customer's second save", encoding="utf-8")
    out = agent_loop.run(m, layout.open(m.folder)[1], None, "", phones=Phones("", "standin-android"),
                         left=finish.pending(m))
    assert out == ("done", "") and finish.project_dir(m) == top and finish.pending(m) is None and len(refused) == 2
    assert not ai.exists() and in_place.base(m) is None
    assert (top / pages / "Index.ets").read_text(encoding="utf-8") == "the AI's page"
    assert (top / pages / "New.ets").read_text(encoding="utf-8") == "the AI's new page"
    assert (top / "entry/src/main/ets/model/parts/Card.ets").read_text(encoding="utf-8") == "the AI's card"
    assert not (top / pages / "Old.ets").exists() and os.listdir(top / profile) == ["._assets"]
    assert (top / element).read_text(encoding="utf-8") == "the AI's file"
    assert (top / "entry/src/main/ets/old").read_text(encoding="utf-8") == "the AI's old"
    assert (top / "AppScope/app.json5").read_text(encoding="utf-8") == "the AI's app"
    assert os.name == "nt" or os.stat(top / "hvigorw").st_mode & 0o100  # still a program the build can run
    assert (top / "entry/src/main/ets/build/Tool.ets").read_text(encoding="utf-8") == "the AI's tool"
    assert (top / "oh-package-lock.json5").read_text(encoding="utf-8") == "the AI's lock"
    assert in_place.own(m)  # oh-package.json5 and notes.txt: the customer's, never built
    assert (top / "oh-package.json5").read_text(encoding="utf-8") == "the customer's package"
    assert (top / "notes.txt").read_text(encoding="utf-8") == "the customer's notes"
    assert (top / ".idea/workspace.xml").is_file() and (top / "entry/build/app.hap").is_file()
    assert [p for p in m.folder.iterdir() if p.name.startswith(top.name + "-")] == [kept]  # the rerun kept no more
    assert in_place.kept(m) == kept.name and sorted(p.name for p in kept.rglob("*") if p.is_file()) == [
        "Note.ets", "app.json5", "app.json5.2"]
    assert (kept / "entry/src/main/ets/old/mine/Note.ets").read_text(encoding="utf-8") == "the customer's note"
    assert (kept / "AppScope/app.json5").read_text(encoding="utf-8") == "the customer's app"
    assert (kept / "AppScope/app.json5.2").read_text(encoding="utf-8") == "the customer's second save"

    m = _killed_after_rename("Half_20261024-150000", "done")  # step 8 stopped while it deleted the AI's copy: the
    top = finish.finish(m)  # continue finishes the cleanup and never takes the deleted files for the AI's deletions
    records.append(m, "run-end", sync=True, reason="done")
    fix.start(m, account=False)
    (top / "notes.txt").write_text("the customer's own file", encoding="utf-8")  # all they did: never built
    records.append(m, "finishing", sync=True, ending="done")
    if os.name != "nt" and os.geteuid() != 0:  # a folder of the AI's copy it can't read: its files never count as
        (m.work / "migrated/AppScope").chmod(0)  # deleted, the step stops instead
        with pytest.raises(finish.FinishError):
            finish.finish(m)
        (m.work / "migrated/AppScope").chmod(0o755)
        assert (top / "AppScope/app.json5").is_file()
    done = in_place.done

    def cut_off(m):
        shutil.rmtree(m.work / "migrated/AppScope")
        raise OSError(errno.EIO, "cut off", str(m.work / "migrated"))

    monkeypatch.setattr(finish.in_place, "done", cut_off)
    with pytest.raises(finish.FinishError):
        finish.finish(m)
    monkeypatch.setattr(finish.in_place, "done", done)
    (top / "entry/build").mkdir(exist_ok=True)  # DevEco Studio built it meanwhile: never cleaned away
    assert finish.finish(m) == top and (top / "AppScope/app.json5").is_file() and (top / "entry/build").is_dir()
    assert not (m.work / "migrated").exists() and in_place.base(m) is None and in_place.own(m)

    m = _killed_after_rename("Gone_20261024-150000", "done")  # the customer deleted the project during the fix:
    top = finish.finish(m)  # step 8 moves the AI's copy up as a first finish does
    records.append(m, "run-end", sync=True, reason="done")
    fix.start(m, account=False)
    shutil.rmtree(top)
    records.append(m, "finishing", sync=True, ending="done")
    assert finish.finish(m) == top and (top / "AppScope").is_dir() and not (m.work / "migrated").exists()
    assert in_place.base(m) is None and in_place.kept(m) == ""

    # the report shows the record's text later, in any shell: a command for each where they read the name differently;
    # where those don't fit in the record's 300 characters, main's one command, whole (test_migrate)
    for lang, name, command in [
        ("en", "Late's$x_20261024-150000", "harmonify migrate 'Late''s$x_20261024-150000' in PowerShell, harmonify migrate "
         "\"Late's$x_20261024-150000\" in cmd.exe or harmonify migrate 'Late'\"'\"'s$x_20261024-150000' in Git Bash"
         if os.name == "nt" else "harmonify migrate 'Late'\"'\"'s$x_20261024-150000'"),
        ("en", "Bob's $5 Long Application Name_20261024-150000",
         "harmonify migrate 'Bob'\"'\"'s $5 Long Application Name_20261024-150000'"),
        # the record keeps the English text, which doesn't fit here though the shorter Chinese one would
        ("zh", "Rob's $5 Application Name_20261024-150000",
         "harmonify migrate 'Rob'\"'\"'s $5 Application Name_20261024-150000'"),
    ]:
        monkeypatch.setenv("LANGUAGE", lang)
        messages.language.cache_clear()
        m = make(name)  # set up for step 8 alone, and the project changed before the run decided
        shutil.copytree(TEMPLATE, m.work / "migrated")
        snap = endings.project_snapshot(m.work / "migrated")
        records.append(m, "run-start", sync=True)
        records.append(m, "final-build", ok=True, after="done", errors=0, snapshot=snap)
        records.append(m, "final-install", ok=True, serial="hm1", why="", snapshot=snap)

        def saved_late():
            (m.work / "migrated/edited.ets").write_text("x", encoding="utf-8")
            return []

        out = agent_loop.run(m, layout.open(m.folder)[1], None, "", saved_late, phones=Phones("", "standin-android"),
                             left=finish.pending(m))
        said = f"{m.name} changed while harmonify was starting. Continue it again: {command}"
        assert out == ("error", said if lang == "en" else f"{m.name} 在 harmonify 启动期间发生了变化。请再次继续：{command}")
        assert not finish.target(m).exists() and (m.work / "migrated/edited.ets").is_file()  # nothing delivered
        ran = [r for r in records.read(m) if r["type"] in ("run-start", "run-end")]  # the refused run has its own records
        assert [(r["type"], r.get("reason")) for r in ran] == [("run-start", None), ("run-start", None), ("run-end", "error")]
        assert ran[-1]["text"] == said


@pytest.mark.symlinks
def test_a_fix_s_cleanup_never_goes_through_a_link_the_ai_made():
    """The AI made a folder a link to elsewhere and step 8 stopped after writing it: the continue's cleanup of
    emptied folders never goes through it, and the project, the AI's as built, gets no own-changes note."""
    m = _killed_after_rename("Link_20261024-150000", "done")
    top = finish.finish(m)
    records.append(m, "run-end", sync=True, reason="done")
    fix.start(m, account=False)
    outside = m.folder / "elsewhere"  # where the AI's relative link leads from the project, not from its copy
    (outside / "element").mkdir(parents=True)
    shutil.rmtree(m.work / "migrated/AppScope/resources/base")
    (m.work / "migrated/AppScope/resources/base").symlink_to("../../../elsewhere", target_is_directory=True)
    shutil.rmtree(top / "AppScope/resources/base")  # the stopped update's work, its link written
    (top / "AppScope/resources/base").symlink_to("../../../elsewhere", target_is_directory=True)
    (top / "oh-package-lock.json5").write_text("DevEco Studio's sync", encoding="utf-8")
    for junk in (".DS_Store", "entry/._Index.ets", "entry/.preview/default/x.abc"):  # Finder's, DevEco's previewer's
        (top / junk).parent.mkdir(parents=True, exist_ok=True)
        (top / junk).write_text("x", encoding="utf-8")
    records.append(m, "finishing", sync=True, ending="done")
    assert finish.finish(m) == top and (outside / "element").is_dir()
    assert not in_place.own(m)  # the project is the AI's, as built: no note


def test_a_save_during_step_8_is_kept_before_the_ais_version_replaces_it(monkeypatch):
    """A DevEco Studio save during step 8 is kept beside the project before the AI's version replaces it."""
    m = _killed_after_rename("Saved_20261024-150000", "done")
    top = finish.finish(m)
    records.append(m, "run-end", sync=True, reason="done")
    big, widgets = "entry/src/main/resources/rawfile/intro.mp4", "entry/src/main/ets/widgets"
    (top / big).parent.mkdir(parents=True, exist_ok=True)
    (top / big).write_bytes(b"0" * 8)
    fix.start(m, account=False)
    page, gone = "entry/src/main/ets/pages/Index.ets", "AppScope/app.json5"
    (m.work / "migrated" / page).write_text("the AI's page", encoding="utf-8")
    (m.work / "migrated" / gone).unlink()
    (m.work / "migrated" / big).write_bytes(b"1" * 48)  # over LIMIT below too: copied in pieces
    strings = "AppScope/resources/base/element/string.json"
    (m.work / "migrated" / strings).write_text("the AI's strings", encoding="utf-8")
    (m.work / "migrated" / widgets).mkdir()
    (m.work / "migrated" / widgets / "Card.ets").write_text("the AI's card", encoding="utf-8")
    (top / big).write_bytes(b"2" * 64)  # over LIMIT below: never read whole, moved aside
    (top / widgets).write_text("the customer's widgets", encoding="utf-8")
    monkeypatch.setattr(in_place, "LIMIT", 32)
    records.append(m, "finishing", sync=True, ending="done")
    scan, read, open_, swap, first = in_place.hashes, files.read_beneath, files.open_beneath, os.replace, set()

    def then_saved(root):
        out = scan(root)
        if root == top and "scan" not in first:
            first.add("scan")
            (top / gone).write_text("the customer's save", encoding="utf-8")
        return out

    def saved_meanwhile(root, rel, *a, **k):  # while step 8 reads the AI's page to put it in place
        if Path(rel).as_posix() == f"migrated/{page}":
            (top / page).write_text("the customer's save", encoding="utf-8")
        return open_(root, rel, *a, **k)

    def changed_while_read(root, rel, *a, **k):  # the check just before the swap reads a save half-written
        if root == top and Path(rel).as_posix() == page and "read" not in first:
            first.add("read")
            return None
        return read(root, rel, *a, **k)

    def busy(src, dst):  # Windows: DevEco Studio holds the file; the customer saves it between two tries
        if Path(dst).name == "string.json" and "swap" not in first:
            first.add("swap")
            (top / strings).write_text("the customer's strings", encoding="utf-8")
            e = PermissionError(13, "in use", str(dst))
            e.winerror = 32
            raise e
        return swap(src, dst)

    monkeypatch.setattr(in_place, "hashes", then_saved)
    monkeypatch.setattr(files, "open_beneath", saved_meanwhile)
    monkeypatch.setattr(files, "read_beneath", changed_while_read)
    if os.name == "nt":
        monkeypatch.setattr(os, "replace", busy)
    with pytest.raises(finish.FinishError):
        finish.finish(m)
    assert (top / page).read_text(encoding="utf-8") == "the customer's save"
    assert finish.finish(m) == top and (top / page).read_text(encoding="utf-8") == "the AI's page"
    assert not (top / gone).exists()
    [kept] = [p for p in m.folder.iterdir() if p.name.startswith(top.name + "-your-changes-")]
    assert all((kept / rel).read_text(encoding="utf-8") == "the customer's save" for rel in (page, gone))
    assert (top / big).read_bytes() == b"1" * 48 and (kept / big).read_bytes() == b"2" * 64
    assert (top / strings).read_text(encoding="utf-8") == "the AI's strings"
    assert os.name != "nt" or (kept / strings).read_text(encoding="utf-8") == "the customer's strings"
    assert (top / widgets / "Card.ets").read_text(encoding="utf-8") == "the AI's card"
    assert (kept / widgets).read_text(encoding="utf-8") == "the customer's widgets"


@pytest.mark.windows
def test_a_file_another_program_holds_stops_a_fix_saying_what_to_close():
    """DevEco Studio or a virus scanner holding a project file without sharing: step 8 of a fix says what to
    close (finish.in_use), naming that file, and the continue after it is closed finishes. A file the account may
    not read is no program to close: finish.failed."""
    import subprocess

    from harmonify.system import win32

    m = _killed_after_rename("Held_20261024-150000", "done")
    top = finish.finish(m)
    records.append(m, "run-end", sync=True, reason="done")
    fix.start(m, account=False)
    records.append(m, "finishing", sync=True, ending="done")
    held = top / "AppScope/app.json5"
    deny = ["icacls", str(held), "/deny", f"*{win32.user_sid()}:(R)"]
    subprocess.run(deny, check=True, capture_output=True)
    try:
        with pytest.raises(finish.FinishError) as denied:
            finish.finish(m)
    finally:
        subprocess.run(["icacls", str(held), "/remove:d", f"*{win32.user_sid()}"], check=True, capture_output=True)
    assert denied.value.key == "finish.failed"
    h = win32._open(str(held), win32.GENERIC_READ, 0, win32.OPEN_EXISTING, 0)
    try:
        with pytest.raises(finish.FinishError) as stop:
            finish.finish(m)
    finally:
        win32.close(h)
    assert stop.value.key == "finish.in_use" and Path(stop.value.path) == held
    assert finish.finish(m) == top and not (m.work / "migrated").exists()


def test_a_finish_continue_keeps_no_screen_on(monkeypatch):
    """A continue that only has the final install left asks nothing about the phones' screens and keeps none on
    (that step is for the AI's rounds): a PIN question there would hold up an install that needs none."""
    class Devices:
        sign = None

        def start_screens(self):
            pytest.fail("the screens' step 0 for a finish")

        def set_back(self, record=True):
            return []

    seen = []
    monkeypatch.setattr(migrate.phones, "start", lambda *a, **k: Devices())
    monkeypatch.setattr(migrate, "_live", lambda *a: seen.append(a[-1]) or 0)
    m = make("Cool_20261024-150000")
    left = finish.Pending("install", "done")
    assert migrate._run(m, layout.open(m.folder)[1], signing.Ready(None, None, None), None, left=left) == 0
    assert seen == [left]


def test_windows_end_text_names_the_users_signing_files_only_while_all_are_there(tmp_path, monkeypatch):
    """A missing `from` or a moved file gives the text with harmonify's copies, never an error at a run's end."""
    m = make("Cool_20261024-150000")
    monkeypatch.setattr(sys, "platform", "win32")
    assert "copy harmonify's copies" in "\n".join(migrate.next_steps(m))
    given = {k: str(tmp_path / f"{k}.file") for k in ("cert", "keystore", "profile")}
    signing.config_path().parent.mkdir(parents=True, exist_ok=True)
    signing.config_path().write_text(json.dumps({"format": signing.FORMAT, "from": given}), encoding="utf-8")
    for p in list(given.values())[:2]:
        Path(p).write_text("throwaway", encoding="utf-8")
    assert "copy harmonify's copies" in "\n".join(migrate.next_steps(m))  # the profile is gone
    Path(given["profile"]).write_text("throwaway", encoding="utf-8")
    shown = "\n".join(migrate.next_steps(m))
    assert given["profile"] in shown and "copy harmonify's copies" not in shown


@pytest.mark.parametrize("platform", ["win32", "darwin"])
def test_the_end_text_says_whether_the_project_has_the_signing_files(monkeypatch, platform):
    """Where DevEco Studio runs, a project harmonify gave the signing files to is said to have them, and one it
    didn't gets the way to add them (on a Mac too). Linux keeps its one line."""
    m = make("Cool_20261024-150000")
    monkeypatch.setattr(sys, "platform", platform)
    add, has = t("end.next_windows"), t("end.next_signed")
    shown = "\n".join(migrate.next_steps(m))
    assert add in shown and has not in shown
    records.append(m, "project-signing", sync=True, written=True, why="")
    shown = "\n".join(migrate.next_steps(m))
    assert has in shown and add not in shown and f"harmonify install {m.name}" in shown
    records.append(m, "project-signing", sync=True, written=False, why="signing")  # a later fix run's finish couldn't
    assert add in "\n".join(migrate.next_steps(m))
    monkeypatch.setattr(sys, "platform", "linux")
    assert migrate.next_steps(m) == [t("end.change", command=f"harmonify install {m.name}")]


def test_a_continue_with_only_its_finish_left_needs_only_the_setup_steps_it_uses(monkeypatch):
    """A continue with only its finish left uses no AI and no Android device: an unfinished AI step doesn't send it
    to setup (install's steps 7, 8 and 11 alone gate it), while any other continue still goes to setup first."""
    from harmonify import cli, setup

    m = _killed_after_rename("Cool_20261024-150000", "done")
    other = make("Other_20261024-150000")
    checking = make("Check_20261024-150000")
    (checking.work / "migrated").mkdir(parents=True)
    snap = endings.project_snapshot(checking.work / "migrated")
    records.append(checking, "final-build", ok=True, snapshot=snap)
    records.append(checking, "final-install", ok=True, snapshot=snap)
    records.append(checking, "inspect", snapshot=snap, state=inspection.WAITED)
    monkeypatch.setattr(setup, "STEPS", [
        setup.Step(4, "setup.step.4", lambda ctx: "stop", check=lambda: False, required=True),
        setup.Step(7, "setup.step.7", lambda ctx: "done", required=True)])
    setup.mark(7)
    routed, started = [], []
    monkeypatch.setattr(setup, "run_setup", lambda start=None, from_command=None, only=None: routed.append(start) or 1)
    monkeypatch.setattr(migrate, "_start", lambda arg, *a: started.append(arg) or 0)
    monkeypatch.setattr(migrate.terminal, "is_interactive", lambda: True)
    assert cli.main(["migrate", str(m.folder)]) == 0 and routed == [] and started == [str(m.folder)]
    for given in ("Check", checking.name, str(checking.folder), str(checking.work)):
        assert cli.main(["migrate", given]) == 0 and routed == [] and started[-1] == given
    assert cli.main(["migrate", str(other.folder)]) == 1 and routed == [4] and len(started) == 5


def test_a_project_folder_named_like_a_finishing_migration_still_goes_to_setup(tmp_path, monkeypatch):
    """`harmonify migrate Cool` next to the project folder Cool/ makes a new migration (or, with --continue, continues one), whatever an existing
    Cool_<date> with only its finish left: the whole gate runs, so an unfinished AI step sends it to setup."""
    from harmonify import cli, setup

    _killed_after_rename("Cool_20261024-150000", "done")
    (tmp_path / "Cool" / "app").mkdir(parents=True)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(setup, "STEPS", [
        setup.Step(4, "setup.step.4", lambda ctx: "stop", check=lambda: False, required=True),
        setup.Step(7, "setup.step.7", lambda ctx: "done", required=True)])
    setup.mark(7)
    routed, new = [], []
    monkeypatch.setattr(setup, "run_setup", lambda start=None, from_command=None, only=None: routed.append(start) or 1)
    monkeypatch.setattr(migrate, "_new", lambda path, *a: new.append(str(path)) or 0)
    monkeypatch.setattr(migrate.terminal, "is_interactive", lambda: True)
    for args in (["Cool"], ["Cool", "--continue"]):
        assert cli.main(["migrate", *args]) == 1
    assert routed == [4, 4] and new == []


@pytest.mark.symlinks
def test_a_harmonify_data_the_agent_replaced_is_never_written_or_deleted_through(monkeypatch, tmp_path):
    """A pinned harmonify-data/ swapped for a link is never written or deleted through: the run ends on
    folders.replaced and the folder behind the link stays as it was."""
    for attr, value in (("Run", StandInRun), ("Relay", StandInRelay)):
        monkeypatch.setattr(agent_loop, attr, value)
    monkeypatch.setattr(agent_loop, "start_servers", lambda *a: None)
    monkeypatch.setattr(agent_loop, "_write_report", lambda m, state=None: None)
    m = make("Swap_20261024-150000")
    shutil.copytree(TEMPLATE, m.work / "migrated")
    for copy in (m.original, m.build_copy, m.data / "android-build"):
        (copy / "app").mkdir(parents=True)
        (copy / "app/keep.txt").write_text("the user's", encoding="utf-8")
    records.append(m, "run-start", sync=True)
    records.append(m, "finishing", sync=True, ending="done")
    outside = tmp_path / "outside"

    before: dict = {}

    def tree():
        return {str(p.relative_to(outside)): p.read_bytes() if p.is_file() else None for p in outside.rglob("*")}

    def swap(self):  # the agent's move, after the run's start pinned harmonify-data/
        shutil.copytree(m.data, outside, symlinks=True)
        if os.name == "nt":  # Windows renames no folder holding a file that is open (the run's log): no swap at all
            with pytest.raises(PermissionError):
                m.data.rename(m.folder / "aside")
            return
        m.data.rename(m.folder / "aside")
        m.data.symlink_to(outside, target_is_directory=True)
        before.update(tree())

    monkeypatch.setattr(Phones, "ensure", swap)
    out = agent_loop.run(m, layout.open(m.folder)[1], None, "", phones=Phones("", "standin-android"))
    if os.name == "nt":
        assert out[0] == "done" and not m.data.is_symlink() and not (m.folder / "aside").exists()
        return
    assert out == ("error", t("folders.replaced", path=m.data))
    assert before and tree() == before and (outside / "work/migrated/AppScope").is_dir()
    assert not finish.target(m).exists()


@pytest.mark.symlinks
@pytest.mark.skipif(sys.platform == "win32", reason="step 8's chmod is POSIX only")
def test_step_8s_chmod_never_follows_a_link_put_at_work_migrated(monkeypatch, tmp_path):
    """A link put at work/migrated after step 8's link check never gets its target's permissions changed."""
    m = make("Cool_20261024-150000")
    shutil.copytree(TEMPLATE, m.work / "migrated")
    outside = tmp_path / "outside"
    outside.mkdir(0o500)

    def swap(mig):
        shutil.rmtree(mig)
        mig.symlink_to(outside, target_is_directory=True)

    monkeypatch.setattr(finish, "clean", swap)
    with pytest.raises(finish.FinishError):
        finish.finish(m)
    assert (outside.stat().st_mode & 0o777) == 0o500


def test_finishing_counts_blocked_reasons_once_from_this_runs_log(tmp_path):
    """The record counts only the hmfy lines since the last run-start (an earlier run's refusals aren't this run's)."""
    from harmonify.migration import features
    from test_records import mig

    m = mig(tmp_path / "m")
    with features.edit(m.data) as d:
        features.verdict(d, [features.add(d, "A", "list", 1)], "blocked", "tool: put-file: a", {}, 1)
    (m.records / "run.jsonl").write_text(json.dumps({"t": "2026-10-29T10:00:00Z", "type": "run-start"}) + "\n",
                                         encoding="utf-8")
    fingers = {"phone": "android", "ok": False, "args": ["fingers 1 2 3 4"], "refused": "fingers"}
    (m.records / "hmfy.jsonl").write_text("".join(json.dumps({"t": t, **fingers}) + "\n" for t in
                                                  ("2026-10-29T09:59:59.900Z", "2026-10-29T10:00:00.400Z")),
                                          encoding="utf-8")
    finish.finishing(m, "done")
    finish.finishing(m, "done")
    got = [r for r in records.read(m) if r["type"] == "blocked-reasons"]
    assert len(got) == 1 and got[0]["commands"] == {"put-file": 1} and got[0]["android_fingers_refused"] == 1


REFUSED = hap_install.Outcome(False, "install failed due to grant request permissions failed.\nPermissionName: "
                              "ohos.permission.READ_CONTACTS \nAppMod finish", "project")


SAYS_DONE = f"echo DONE > JOURNAL.md; echo '{OK}'"


def test_an_install_refused_for_the_project_goes_back_to_the_ai(monkeypatch):
    """The phone refuses the final install for something in the project (a permission the profile lacks): the AI gets
    the reason in the next round, as for a failed build, and the app it fixed is built and installed."""
    lp = Loop(monkeypatch, [REFUSED])
    (lp.m.work / "migrated/broken.ets").unlink()
    with pytest.raises(agent_loop.Stopped):  # stopped as that round starts
        lp.run([SAYS_DONE])
    [said] = lp.state.notices
    assert "PermissionName: ohos.permission.READ_CONTACTS. The AI gets" in said and finish.pending(lp.m) is None
    with features.edit(lp.m.data) as data:
        row = features.add(data, "Invite", "list", 1)
        features.built(data, [row], 1)
        features.verdict(data, [row], "works", "", {}, 1)
    assert fix.refused(lp.m).key == "migrate.fix_finish_first"  # harmonify chat: not "nothing left to work on"
    issues.install_refused(lp.m, "refused", finish.refusal(lp.m), 0)
    assert lp.run([f"head -1 JOURNAL.md > ../seen.txt; echo x > migrated/fixed.ets; {SAYS_DONE}"]) == ("done", "")
    assert [x.state for x in issues.issues(features.load(lp.m.data), issues.read(lp.m))] == ["settled"]
    seen = (lp.m.data / "seen.txt").read_text(encoding="utf-8")
    assert seen.startswith("NOT DONE: ") and "PermissionName: ohos.permission.READ_CONTACTS" in seen  # on one line
    assert [r["ok"] for r in lp.recs("final-install")] == [False, True] and len(lp.builds) == 2
    assert lp.state.notices == []  # the install that worked takes the line away


def test_a_migration_stuck_on_a_refused_install_gets_a_round_again(monkeypatch):
    """One an older harmonify left with only its install to do, refused for the project: the continue that is refused
    again ends with the phone's words, never as the customer's stop, and the next one is the AI's."""
    lp = Loop(monkeypatch, [REFUSED._replace(why="other"), REFUSED])
    (lp.m.work / "migrated/broken.ets").unlink()
    for left in (None, finish.Pending("install", "done")):
        with pytest.raises(config.ConfigError, match="READ_CONTACTS"):
            lp.run([SAYS_DONE], left)
        assert finish.pending(lp.m) == (finish.Pending("install", "done") if left is None else None)
    assert records.last_round(lp.m) == 1 and records.journal(lp.m.work)[0].startswith("NOT DONE: ")


@pytest.mark.parametrize("rounds, installs", [([QUIET] * 4, 2), (
    # DONE every round with a changed file, no row closed: no-progress comes, the DONE wins over it, one more try
    [f"echo {n} > migrated/f.ets; {SAYS_DONE}" for n in range(12)], 6)])
def test_an_install_refused_again_and_again_ends_the_run_saying_why(monkeypatch, rounds, installs):
    """After no progress the AI gets one more try, as for a failed build; refused again, the run ends with the
    phone's words, and a continue gives the AI a round."""
    # each time another permission: the line with the last one goes away too
    lp = Loop(monkeypatch, [REFUSED._replace(text=f"{REFUSED.text}_{n}") for n in range(12)])
    monkeypatch.setattr(endings, "BACKSTOP", 3)
    said, notice = [], finish.notice

    def seen(state, *keys, **why):
        notice(state, *keys, **why)
        said.extend(keys)
        assert len(state.notices) == len(keys)

    monkeypatch.setattr(finish, "notice", seen)
    (lp.m.work / "migrated/broken.ets").unlink()
    with pytest.raises(config.ConfigError, match="READ_CONTACTS") as e:
        lp.run(rounds)
    assert e.value.key == "end.install_failed" and len(lp.installs) == installs
    assert "final.refused_once" in said and lp.state.notices == [] and lp.recs("finishing") == []
    assert finish.pending(lp.m) is None


def test_the_phones_own_error_after_a_refusal_leaves_the_install_to_do(monkeypatch):
    """The newest install decides: refused for the project it is the AI's; the phone's own error since, for the same
    project, leaves the install to try again."""
    lp = Loop(monkeypatch)
    snap = endings.project_snapshot(lp.m.work / "migrated")
    records.append(lp.m, "final-build", ok=True, after="done", errors=0, snapshot=snap)
    for why, left in (("project", None), ("other", finish.Pending("install", "done"))):
        records.append(lp.m, "final-install", ok=False, why=why, snapshot=snap)
        assert finish.pending(lp.m) == left


def test_a_refusal_the_ai_cant_be_told_ends_the_run(monkeypatch):
    """JOURNAL.md can't be rewritten: its DONE would install the same app again at once, without a round, for ever."""
    lp = Loop(monkeypatch, [REFUSED] * 3)
    (lp.m.work / "migrated/broken.ets").unlink()
    monkeypatch.setattr(agent_loop, "_first_line", lambda *a: (_ for _ in ()).throw(OSError(28, "full")))
    with pytest.raises(config.ConfigError, match="READ_CONTACTS"):
        lp.run([SAYS_DONE])
    assert len(lp.installs) == 1


def test_leaving_the_chat_on_a_refused_install_says_why(monkeypatch):
    """No round follows by itself there: the project stays inside, and the end says what the phone refused."""
    from harmonify.migration import interactive

    lp = Loop(monkeypatch, [REFUSED])
    (lp.m.work / "migrated/broken.ets").unlink()
    steps = interactive.Steps(lp.m)
    steps.leaving.set()
    reason, text = lp.run([], steps=steps)
    assert reason == "stopped" and "READ_CONTACTS" in text and lp.state.notices == []


def test_no_signer_at_the_install_ends_the_run_with_the_signing_failure(monkeypatch):
    """The final build passes but there is no signer to install it with: the run ends with the signing failure,
    never a crash; nothing is installed."""
    lp = Loop(monkeypatch)
    (lp.m.work / "migrated/broken.ets").unlink()
    with pytest.raises(config.ConfigError) as e:
        finish.final_build(FakeRun(lp.m), lp.m, lp.state, lp.phones, None, "b", "done")
    assert e.value.key == "end.signing_failed" and lp.installs == []


VERDICT = """import sys
from pathlib import Path
from harmonify.migration import features
data = Path(sys.argv[1])
with features.edit(data) as d:
    for spec in sys.argv[2:]:
        ids, _, result = spec.partition("=")
        features.verdict(d, ids.split(","), *features.parse_result(result), {}, features.round_now(data))
"""


def _gives(m):
    """A round's script that gives rows their results as hmfy verdict would, in that round."""
    script = m.folder.parent / "verdict.py"
    script.write_text(VERDICT, encoding="utf-8")
    return lambda *specs: f"{shlex.join([sys.executable, str(script), str(m.data), *specs])}; echo '{OK}'"


def test_a_fix_run_works_on_the_open_rows_and_finishes_again(monkeypatch):
    """--fix reopens the rows the run can get past, checks main features again and finishes at the top again."""
    lp = Loop(monkeypatch)
    end = lambda: agent_loop._end(FakeRun(lp.m), None, lp.m, [], ("done", ""), lp.state)  # noqa: E731  # step 8
    assert lp.run([FIX]) == ("done", "") and end() == ("done", "")
    top = lp.m.folder / "Cool-HarmonyOS"
    assert top.is_dir()
    with features.edit(lp.m.data) as d:
        for p in features.PASSES:
            d["list"][p]["state"] = "done"
        rows = [("Open a feed", "works", "", "M1"), ("Sort feeds", "works", "", "detail"),
                ("Scroll to the end", "blocked", "tool: none: no command scrolls that far", "detail"),
                ("Sync with Feedly", "blocked", "account: login", "detail"), ("Push", "blocked", "release", "detail"),
                ("Dark mode", "differs", "the background is white", "detail"),
                ("Widgets", "platform", "no home screen widgets", "detail"),
                ("Share by NFC", "blocked", "phone: no NFC on the emulator", "detail"),
                ("Mark all read", "works", "", "detail"), ("Add a feed", "works", "", "M2")]
        for name, kind, reason, main in rows:
            features.verdict(d, [features.add(d, name, "list", 1, main=main)], kind, reason, {}, 1)
    for name, text in (("release.jks", "the customer's own key store"), ("app/google-services.json", "{}"),
                       ("signing.properties", "storePassword=hunter22\n"),  # a value the first copy replaced
                       # the move takes the folders a copy leaves out: DevEco Studio makes .idea/ on opening it
                       (".idea/signing.properties", "storePassword=hunter22\n"), (".hvigor/release.jks", "key"),
                       (".gradle/release.jks", "key"), (".git/release.jks", "key"), ("oh_modules/x/release.jks", "key")):
        (top / name).parent.mkdir(parents=True, exist_ok=True)
        (top / name).write_text(text)
        refused = fix.refused(lp.m)
        assert refused is not None and refused.key == "migrate.fix_kept_out" and name in str(refused.params), name
        (top / name).unlink()  # never moved where the AI reads it
    (top / ".gradle/signing-data").write_text("key")
    (lp.m.folder.parent / "keys").mkdir()  # a key store folder kept elsewhere (a Windows junction's only form)
    (lp.m.folder.parent / "keys/upload-key").write_text("a key store kept elsewhere")
    for name, target in (("release.jks", top / ".gradle/signing-data"), ("app/signing", lp.m.folder.parent / "keys")):
        (top / name).symlink_to(target, target_is_directory=target.is_dir())  # by its own name, or leading outside
        refused = fix.refused(lp.m)
        assert refused is not None and refused.key == "migrate.fix_kept_out" and name in str(refused.params), name
        (top / name).rmdir() if os.name == "nt" and target.is_dir() else (top / name).unlink()  # Windows: a folder link
    (top / "app/res").symlink_to(top / "app")  # a link inside, named as nothing withheld: moves
    (top / "assets").mkdir()  # the AI's port of a properties file from source/: placeholders and short values
    (top / "assets/config.properties").write_text("api_key=<withheld>\nkeyAlias=upload\n")
    assert fix.refused(lp.m) is None
    goal = agent_loop.goal_text("android")
    WRITE_AGENT_FILES(lp.m.work, source_device="emulator", platform="android")
    assert (lp.m.work / "GOAL.md").read_bytes() == goal  # no fix on: the usual GOAL.md

    with monkeypatch.context() as lost:  # a full disk: records.append never raises
        lost.setattr(fix.records, "append", lambda *a, **k: None)
        with pytest.raises(OSError):
            fix.start(lp.m, account=False)
    assert not lp.recs("fix") and top.is_dir()

    (top / ".idea/workspace.xml").write_text("<project/>")  # DevEco Studio has the project open
    (top / "release.jks").write_text("added since --fix checked")  # the start scans again
    with pytest.raises(config.ConfigError) as kept:
        fix.start(lp.m, account=False)
    assert kept.value.key == "migrate.fix_kept_out" and top.is_dir() and not (lp.m.work / "migrated").exists()
    assert len(lp.recs("fix")) == 1  # the record first
    (top / "release.jks").unlink()
    assert fix.start(lp.m, account=False) == 3 and len(lp.recs("fix")) == 1  # the next start goes on from it
    # the AI gets a copy: the project stays where the customer has it open
    assert (top / "build-profile.json5").is_file() and (top / ".idea/workspace.xml").is_file()
    assert (lp.m.work / "migrated/build-profile.json5").is_file() and not (lp.m.work / "migrated/.idea").exists()
    assert in_place.base(lp.m) is not None
    assert {r["id"]: r["state"] for r in features.load(lp.m.data)["rows"]} == {
        "L001": "works", "L002": "works", "L003": "open", "L004": "blocked", "L005": "blocked", "L006": "differs",
        "L007": "platform", "L008": "open", "L009": "works", "L010": "works"}
    assert index.view(index.find(lp.m.name)[0]).state == "stopped"  # killed before its run: continued, never "done"
    assert fix.start(lp.m, account=False) == 3 and len(lp.recs("fix")) == 1  # a third start changes nothing
    WRITE_AGENT_FILES(lp.m.work, source_device="emulator", platform="android")
    fixing = (lp.m.work / "GOAL.md").read_bytes()
    assert fixing.startswith(goal) and len(fixing) > len(goal)  # the fix run's own part after the usual GOAL.md
    records.append(lp.m, "run-start", sync=True)  # the fix run's, as agent_loop.run records it

    monkeypatch.setattr(agent_loop, "_finish_blocker", FINISH_BLOCKER)
    monkeypatch.setattr(agent_loop.endings, "BACKSTOP", 2)
    give = _gives(lp.m)
    with pytest.raises(agent_loop.Stopped):  # neither rule ends it: each round before the quiet one moved
        lp.run([give("L003,L006=works", "L008=blocked: phone: no NFC on either phone",
                     "L002=differs: platform: HarmonyOS sorts by its own rule"),
                give("L001=works"),  # a main feature checked again: no row changes, yet it is the work left
                f"echo '{OK}'"])
    first = records.journal(lp.m.work)[0]  # every row closed: harmonify names the main feature left to check again
    assert first.startswith("NOT DONE: " + fix.CHECK_AGAIN) and first.endswith(" L010"), first
    both, source = "on both phones", "on the HarmonyOS phone, against the source code"
    assert (both if fix.original_app(lp.m) else source) in first
    with monkeypatch.context() as phones:  # the checks name the phones the run has
        for has, where, other in ((True, both, source), (False, source, both)):
            phones.setattr(fix, "original_app", lambda m, has=has: has)
            said = fix.blocker(lp.m, features.load(lp.m.data)), fix.goal(lp.m).decode()
            assert all(where in x and other not in x for x in said), (has, said)
    assert fix.start(lp.m, account=False) == 0  # the continue's start: L008, blocked by this fix, stays blocked
    assert {r["id"]: r["state"] for r in features.load(lp.m.data)["rows"]}["L008"] == "blocked"
    with features.edit(lp.m.data) as d:  # rows the AI added during the fix
        for name, kind in (("Pull to refresh", "works"), ("Open a feed twice", "dropped")):
            features.verdict(d, [features.add(d, name, "list", 2, main="detail")], kind, "duplicate of L001" * (kind == "dropped"),
                             {}, 2)
    assert lp.run([give("L010=works")]) == ("done", "") and end() == ("done", "")
    assert top.is_dir() and not (lp.m.work / "migrated").exists() and fix.active(lp.m) is None
    assert index.view(index.find(lp.m.name)[0]).state == "done"
    assert [[c.id for c in shown] for _, shown in facts.fix_view(lp.m)] == [
        ["L003", "L006", "L011"], ["L008"], ["L004", "L005"], ["L002"]]


def test_the_interactive_mode_does_the_steps_asked_for_and_finishes_when_the_customer_leaves(monkeypatch):
    """The interactive mode runs only the steps the customer asked for, and leaving finishes as a run does."""
    from harmonify.migration import interactive, issues

    lp = Loop(monkeypatch)
    end = lambda reason="done": agent_loop._end(FakeRun(lp.m), None, lp.m, [], (reason, ""), lp.state)  # noqa: E731
    assert lp.run([FIX]) == ("done", "") and end() == ("done", "")
    top = lp.m.folder / "Cool-HarmonyOS"
    with features.edit(lp.m.data) as d:
        for p in features.PASSES:
            d["list"][p]["state"] = "done"
        for name, kind, reason in (("Open a feed", "works", ""), ("Dark mode", "differs", "the background is white"),
                                   ("Share by NFC", "blocked", "phone: no NFC on the emulator")):
            features.verdict(d, [features.add(d, name, "list", 1)], kind, reason, {}, 1)
    assert fix.refused(lp.m, interactive=True) is None
    assert fix.start(lp.m, account=False, interactive=True) == 1 and fix.interactive(lp.m)  # only the row that was open
    assert features.load(lp.m.data)["rows"][2]["state"] == "blocked" and (lp.m.work / "migrated").is_dir()
    assert fix.refused(lp.m).key == "migrate.fix_interactive_on"  # never the automatic kind beside it
    records.append(lp.m, "run-start", sync=True)
    WRITE_AGENT_FILES(lp.m.work, source_device="emulator", platform="android")
    assert b"interactive work on a finished migration" in (lp.m.work / "GOAL.md").read_bytes()

    class Steps(interactive.Steps):  # the customer leaves once what they asked for is done
        def next(self, wait=True):
            job = super().next(wait=False)
            if job is None:  # where the run would wait for the customer: nothing may be claimed as in progress
                waits.append(lp.state.activity.busy())
                self.leaving.set()
            return job

    waits = []

    steps = Steps(lp.m)
    dark = issues.take(lp.m, ["L002"])
    issues.ask(lp.m, dark, "fix", words="make the background black")
    seen = []
    command = ai.get("claude").command

    def prompts(m, model, effort, **k):
        seen.append(k.get("prompt"))
        return command(m, model, effort, **k)

    monkeypatch.setattr(type(ai.get("claude")), "command", lambda self, *a, **k: prompts(*a, **k))
    give = _gives(lp.m)
    answer = "echo '{\"summary\": \"black now\"}' > ISSUE-ANSWER.json; echo x > migrated/Dark.ets; "
    assert lp.run([answer + give("L002=works")], steps=steps) == ("done", "") and end() == ("done", "")
    assert seen == [interactive.PROMPT]
    assert top.is_dir() and (top / "Dark.ets").is_file() and fix.active(lp.m) is None
    [issue] = [i for i in issues.issues(features.load(lp.m.data), issues.read(lp.m)) if i.id == dark]
    assert issue.state == "settled" and issue.thread[-1]["changed"] == ["Dark.ets"]
    assert facts.fix_view(lp.m) == ()  # the Follow-up section says it, never the fix run's lists
    [sitting] = facts.follow_up(lp.m)
    assert [(i.name, i.chip[1], i.agreed) for i in sitting.issues] == \
        [("Dark mode", "Seen on the phone", "make the background black")]
    assert [r.n for r in facts.rounds(lp.m)] == [1]  # the migration's own rounds, as before the follow-up

    # the next sitting: the fix breaks the build, and the customer leaves
    fix.start(lp.m, account=False, interactive=True)
    records.append(lp.m, "run-start", sync=True)
    steps = Steps(lp.m)
    issues.ask(lp.m, issues.take(lp.m, ["L003"]), "fix", words="leave NFC out")
    broke = "echo '{\"summary\": \"x\"}' > ISSUE-ANSWER.json; echo x > migrated/broken.ets; echo '" + OK + "'"
    assert lp.run([broke], steps=steps) == ("stopped", "")
    # the AI's work stays inside; the customer's project stays as the last finish left it
    assert (lp.m.work / "migrated/broken.ets").is_file() and not (top / "broken.ets").exists() and fix.interactive(lp.m)
    # between taking a step and starting its session (the phones, the checks), the customer cancels it, or leaves:
    # no session starts (the run's script is empty: one would stop it), and a step left behind stays asked for
    # Nor is a phone's permissions read for it (no round end would set them back), and the screen claims no step
    read = []
    monkeypatch.setattr(lp.phones, "round_start", lambda apps: read.append(apps) or "")
    for leaves in (False, True):
        steps = Steps(lp.m)
        key = issues.take(lp.m, ["L003"])
        issues.ask(lp.m, key, "plan")
        monkeypatch.setattr(agent_loop, "_before_session", lambda *a, **k: steps.leaving.set() if leaves else
                            issues.append(lp.m, "cancelled", issue=key))
        del waits[:]
        assert lp.run([], steps=steps) == ("stopped", "")  # the build is still broken: kept inside
        assert bool(issues.jobs(issues.issues(features.load(lp.m.data), issues.read(lp.m)))) is leaves
        assert read == [] and waits == [False], (leaves, read, waits)
    # a cut-off step's change that can't be taken back when the customer leaves: nothing is built or delivered
    issues.append(lp.m, "cancelled", issue=key)
    monkeypatch.setattr(interactive.Steps, "close", lambda self: (_ for _ in ()).throw(OSError(13, "held")))
    built = len(lp.builds)
    assert lp.run([], steps=Steps(lp.m)) == ("stopped", t("issues.end.not_taken_back")) and len(lp.builds) == built
    said = "\n".join(migrate.end_screen(lp.state, ("stopped", t("issues.end.not_taken_back")), None, 100, "This time"))
    assert "couldn't take it back" in " ".join(said.split())  # the end screen says why, never only "You stopped"


def test_a_fix_copies_the_project_back_as_the_start_did(tmp_path):
    """--fix's original/: the project as the migration's start copied it, with its Git history for a
    build script that runs git, a link to outside dropped and every file read-only; a project changed since the start
    is never taken for the original (the AI reads source/ as it was), and nothing of it is left."""
    import subprocess

    from harmonify.android.project import fingerprint
    from harmonify.system import files

    proj = tmp_path / "Cool"
    (proj / "app").mkdir(parents=True)
    (proj / "app/build.gradle").write_text("android {}\n")
    (tmp_path / "outside.txt").write_text("not the project's\n")
    (proj / "notes.txt").symlink_to(tmp_path / "outside.txt")
    for args in (("init", "-q"), ("add", "."), ("commit", "-qm", "one")):
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "-C", str(proj), *args], check=True)
    m = make("Cool_20261024-100000")
    layout.write_record(m, layout.open(m.folder)[1] | {"fingerprint": fingerprint(proj)[0]})
    assert fix.restore_original(m, proj)
    assert (m.original / "app/build.gradle").read_text() == "android {}\n" and not (m.original / "notes.txt").exists()
    assert not os.access(m.original / "app/build.gradle", os.W_OK) and (m.history / "HEAD").is_file()
    assert not (m.data / fix.COPY).exists()
    # staged where no agent reads, other migrations' included: the customer's raw project, key stores and all
    assert {(m.data / f).parent for f in (fix.COPY, fix.UNZIP)} == {m.records}
    files.remove_tree(m.data, "original")  # a try stopped before its rename: the history it cloned is made again
    (m.history / "stale").write_text("x")
    assert fix.restore_original(m, proj) and (m.history / "HEAD").is_file() and not (m.history / "stale").exists()

    (proj / "app/build.gradle").write_text("android { namespace 'changed' }\n")
    files.remove_tree(m.data, "original")
    assert not fix.restore_original(m, proj)
    assert not m.original.exists() and not (m.data / fix.COPY).exists()

    # made on Windows, whose fingerprint folds names' case: never equal here, so the recorded file hashes decide
    unchanged = fingerprint(proj)[1]
    layout.write_record(m, layout.open(m.folder)[1] | {"fingerprint": "0" * 64})
    (m.records / "source-files.json").write_text(json.dumps(unchanged))
    assert fix.restore_original(m, proj) and m.original.is_dir()
    files.remove_tree(m.data, "original")
    (proj / "app/build.gradle").write_text("android { namespace 'changed again' }\n")
    assert not fix.restore_original(m, proj) and not m.original.exists()


KID, PID = "a" * 16, "b" * 16


@pytest.fixture
def offered(monkeypatch):
    """The setting as Windows and a Mac have it (Linux has no DevEco Studio and no setting)."""
    monkeypatch.setitem(config.SETTINGS, "project_signing", config.PROJECT_SIGNING_SETTING)


def _signed(name, setting="on"):
    """A migration with only step 8 left that signs with a saved key and profile; the user's answer in `setting`."""
    m = _killed_after_rename(name, "done")
    put_key(KID)
    put_profile(PID, "com.x")
    record = layout.open(m.folder)[1] | {"run": {"signing": {"key": KID, "profile": PID}}}
    layout.write_record(m, record)
    index.add(m, record)
    if setting:
        config.set_value("project_signing", setting)
    return m


def _app(profile):
    plain = "\n".join(x for x in profile.read_text(encoding="utf-8").splitlines() if not x.lstrip().startswith("//"))
    return json.loads(plain)["app"]


def _last(m):
    rec = [r for r in records.read(m) if r["type"] == "project-signing"][-1]
    return rec["written"], rec["why"]


def test_a_finished_project_gets_the_signing_files_the_user_said_yes_to(offered):
    """The project's build-profile.json5 points to harmonify's saved key store, certificate and profile, with
    the passwords as DevEco Studio's build reads them. No password and no key file reaches the migration folder, and
    a finish killed after the write and run again leaves the one config."""
    m = _signed("Sign_20261024-150000")
    top = finish.finish(m)
    keys, profile = signing.key_dir(KID), top / "build-profile.json5"
    (found,) = _app(profile)["signingConfigs"]
    material = found["material"]
    assert (found["name"], found["type"], material["keyAlias"]) == ("default", "HarmonyOS", "debugKey")
    assert material["storeFile"] == (keys / "keystore.p12").as_posix()
    assert material["certpath"] == (keys / "cert.cer").as_posix()
    assert material["profile"] == signing.profile_file(PID).as_posix()
    assert read_password(keys, material["storePassword"]) == "store-pass-1"
    assert read_password(keys, material["keyPassword"]) == "key-pass-1"
    assert [p["signingConfig"] for p in _app(profile)["products"]] == ["default"]
    assert project_signing.written(m) and _last(m) == (True, "")
    assert index.find(str(m.folder))[0].project_signing == "1"  # the sweep keeps its files
    for p in m.folder.rglob("*"):
        assert p.name != "material" and p.suffix not in (".p12", ".cer", ".p7b"), p
        if p.is_file():
            assert b"store-pass-1" not in p.read_bytes() and b"key-pass-1" not in p.read_bytes(), p

    text = profile.read_bytes()
    assert finish.finish(m) == top and profile.read_bytes() == text and project_signing.written(m)
    top.rename(m.folder / "moved-away")  # the finish's own record names a folder that is gone: nothing to finish
    with pytest.raises(finish.FinishError):
        finish.finish(m)


def _off(m, monkeypatch):
    config.set_value("project_signing", "off")


def _not_asked(m, monkeypatch):
    pass


def _linux(m, monkeypatch):
    monkeypatch.delitem(config.SETTINGS, "project_signing")


def _own_config(m, monkeypatch):
    profile = finish.target(m) / "build-profile.json5"
    profile.write_text(json5.add_signing(profile.read_text(encoding="utf-8"), {"storeFile": "/mine/key.p12"}),
                       encoding="utf-8")


def _not_json5(m, monkeypatch):
    (finish.target(m) / "build-profile.json5").write_text("{ not json5", encoding="utf-8")


def _a_link(m, monkeypatch):
    profile = finish.target(m) / "build-profile.json5"
    profile.rename(m.folder / "elsewhere.json5")
    profile.symlink_to(m.folder / "elsewhere.json5")


def _no_key(m, monkeypatch):
    record = layout.open(m.folder)[1] | {"run": {}}
    layout.write_record(m, record)
    index.add(m, record)


def _cert_gone(m, monkeypatch):
    (signing.key_dir(KID) / "cert.cer").unlink()  # its facts file still names it


def _store_closed(m, monkeypatch):
    def closed(name):
        raise secret_store.SecretStoreError("The password store is not available: Locked.")

    monkeypatch.setattr(secret_store, "get", closed)


@pytest.mark.parametrize("state,why", [(_off, "off"), (_not_asked, "not-asked"), (_linux, "not-offered"),
                                       (_own_config, "own-config"), (_not_json5, "unreadable"),
                                       pytest.param(_a_link, "unreadable", marks=pytest.mark.skipif(
                                           os.name == "nt", reason="a link needs Developer Mode there")),
                                       (_no_key, "signing"), (_cert_gone, "signing"),
                                       (_store_closed, "signing")])
def test_a_project_that_cant_get_the_signing_files_is_delivered_as_it_is(offered, monkeypatch, state, why):
    """The answer was no or never given, the project has signing settings of its own, its build profile can't be
    edited, or the signing files can't be used: the finish still delivers the project, its build profile untouched
    (a link never written through), and the record says why, so the end screen never says the files are there."""
    m = _signed("Plain_20261024-150000", setting="on" if state not in (_off, _not_asked) else "")
    state(m, monkeypatch)
    snap = endings.project_snapshot(finish.target(m))  # the project as its final build built it
    records.append(m, "final-build", ok=True, after="done", errors=0, snapshot=snap)
    profile = finish.target(m) / "build-profile.json5"
    before, link = profile.read_bytes(), profile.is_symlink()
    assert finish.finish(m) == finish.target(m)
    assert profile.read_bytes() == before and profile.is_symlink() == link
    assert _last(m) == (False, why) and not project_signing.written(m)
    assert index.find(str(m.folder))[0].project_signing == ""
    assert not (signing.key_dir(KID) / "material").exists()  # no password left its store for nothing


def test_a_fix_run_never_gives_the_ai_harmonifys_signing_config(offered):
    """A fix run takes harmonify's and the user's own signing config out of the AI's copy and gives them back."""
    m = _signed("Fixed_20261024-150000")
    top = finish.finish(m)
    records.append(m, "run-end", sync=True, reason="done")
    material = _app(top / "build-profile.json5")["signingConfigs"][0]["material"]
    fix.start(m, account=False)
    back = m.work / "migrated/build-profile.json5"
    assert json5.has_signing(back.read_text(encoding="utf-8")) is False
    assert not project_signing.written(m)  # a fix run stopped here: nobody is told the project has them
    for p in m.work.rglob("*"):
        if p.is_file():
            assert material["storePassword"].encode() not in p.read_bytes(), p
            assert material["keyPassword"].encode() not in p.read_bytes(), p
    assert fix.start(m, account=False) is not None  # a continue of the fix run: nothing left to take out
    config.set_value("project_signing", "off")
    assert finish.finish(m) == top and project_signing.written(m)
    assert _app(top / "build-profile.json5")["signingConfigs"][0]["material"]["storeFile"] == material["storeFile"]

    # signing settings the user added beside harmonify's since (their release files), chosen for the product
    profile = top / "build-profile.json5"
    both = profile.read_text(encoding="utf-8").replace(
        '"signingConfigs": [', '"signingConfigs": [\n      {"name": "release", "material": {"storeFile": "/mine/r.p12"}},', 1
    ).replace('"signingConfig": "default"', '"signingConfig": "release"')
    profile.write_text(both, encoding="utf-8")
    for edits in (False, True):  # the AI leaves build-profile.json5 as it is, or changes it (a dependency's option)
        records.append(m, "run-end", sync=True, reason="done")
        fix.start(m, account=False)
        assert json5.has_signing(back.read_text(encoding="utf-8")) is False
        for p in m.work.rglob("*"):
            if p.is_file():
                assert material["storePassword"].encode() not in p.read_bytes(), p
                assert b"/mine/r.p12" not in p.read_bytes(), p
        if edits:
            back.write_text(back.read_text(encoding="utf-8").replace('"strictMode": {', '"strictMode": {\n'
                                                                      '            "caseSensitiveCheck": true,'),
                            encoding="utf-8")
        assert finish.finish(m) == top and project_signing.written(m)
        assert [c["name"] for c in _app(profile)["signingConfigs"]] == ["release", "default"]
        assert [p["signingConfig"] for p in _app(profile)["products"]] == ["release"]
        assert ("caseSensitiveCheck" in profile.read_text(encoding="utf-8")) is edits

    # a finish stopped after it updated the project, then run again: theirs still goes back
    records.append(m, "run-end", sync=True, reason="done")
    fix.start(m, account=False)
    back.write_text(back.read_text(encoding="utf-8").replace('"caseSensitiveCheck": true', '"caseSensitiveCheck": false'),
                    encoding="utf-8")
    in_place.update(m, top)
    assert finish.finish(m) == top
    assert [p["signingConfig"] for p in _app(profile)["products"]] == ["release"]

    # they took theirs out during the fix, and the AI left the file alone: it stays out
    records.append(m, "run-end", sync=True, reason="done")
    fix.start(m, account=False)
    profile.write_text(json5.drop_signing(profile.read_text(encoding="utf-8")), encoding="utf-8")
    assert finish.finish(m) == top and [c["name"] for c in _app(profile)["signingConfigs"]] == ["default"]

    # a start killed after it kept theirs, then theirs taken out before the next: never put back
    (m.records / own_project.FIXED).write_text(both, encoding="utf-8")
    records.append(m, "run-end", sync=True, reason="done")
    fix.start(m, account=False)
    back.write_text(back.read_text(encoding="utf-8").replace('"caseSensitiveCheck": false', '"caseSensitiveCheck": true'),
                    encoding="utf-8")
    assert finish.finish(m) == top and [c["name"] for c in _app(profile)["signingConfigs"]] == ["default"]

    # they changed theirs during the fix and so did the AI (DevEco Studio open): the AI's file is delivered and
    # theirs kept beside it, with their signing settings as they are now put back in; none when they took them out
    for path in ("/mine/r2.p12", None):
        profile.write_text(both, encoding="utf-8")
        records.append(m, "run-end", sync=True, reason="done")
        fix.start(m, account=False)
        back.write_text(back.read_text(encoding="utf-8").replace(
            '"strictMode": {', '"strictMode": {\n            "caseSensitiveCheck": true,'), encoding="utf-8")
        profile.write_text(both.replace("/mine/r.p12", path) if path else json5.drop_signing(both), encoding="utf-8")
        assert finish.finish(m) == top and in_place.kept(m) and "caseSensitiveCheck" in profile.read_text(encoding="utf-8")
        assert [c["material"]["storeFile"] for c in _app(profile)["signingConfigs"]][:-1] == ([path] if path else [])
        assert [p.get("signingConfig") for p in _app(profile)["products"]] == ["release" if path else "default"]
        assert own_project.kept_signing(m) == ""  # nothing set aside: theirs went back, or there was none to keep

    # the AI's file has signing settings of its own, so theirs can't go back: kept beside the project, where no fix's
    # start removes them, and the report says where
    profile.write_text(both, encoding="utf-8")
    records.append(m, "run-end", sync=True, reason="done")
    fix.start(m, account=False)
    back.write_text(json5.add_signing(back.read_text(encoding="utf-8"), {"storeFile": "/ai/own.p12"}), encoding="utf-8")
    assert finish.finish(m) == top and b"/mine/r.p12" not in profile.read_bytes()
    kept = own_project.kept_signing(m)
    assert b"/mine/r.p12" in (m.folder / kept).read_bytes() and kept in render.render(m)
    records.append(m, "run-end", sync=True, reason="done")
    fix.start(m, account=False)
    assert b"/mine/r.p12" in (m.folder / kept).read_bytes()
    assert finish.finish(m) == top

    # a member named twice that harmonify doesn't edit is DevEco Studio's to read (the last one): the fix starts
    twice = both.replace('"runtimeOS": "HarmonyOS",', '"runtimeOS": "HarmonyOS",\n        "runtimeOS": "HarmonyOS",', 1)
    profile.write_text(twice, encoding="utf-8")
    records.append(m, "run-end", sync=True, reason="done")
    fix.start(m, account=False)
    assert b"/mine/r.p12" not in back.read_bytes()
    assert finish.finish(m) == top and [p["signingConfig"] for p in _app(profile)["products"]] == ["release"]

    # signing members named twice, the first ones empty: harmonify reads the first, DevEco Studio the last (theirs),
    # so the AI never starts
    two = both.replace('"signingConfigs": [', '"signingConfigs": [],\n    "signingConfigs": [', 1).replace(
        '"products": [', '"products": [{"name": "default"}],\n    "products": [', 1)
    profile.write_text(two, encoding="utf-8")
    records.append(m, "run-end", sync=True, reason="done")
    with pytest.raises(config.ConfigError):
        fix.start(m, account=False)
    assert profile.read_text(encoding="utf-8") == two

    # and in harmonify's place: left as it is, and nobody is told harmonify's are there
    mine = json5.add_signing(json5.drop_signing(both), {"storeFile": "/mine/release.p12"})
    profile.write_text(mine, encoding="utf-8")
    (top / "build-profile-tmp-killed.json5").write_text(both, encoding="utf-8")  # a write killed before its rename
    records.append(m, "run-end", sync=True, reason="done")
    fix.start(m, account=False)
    assert back.read_text(encoding="utf-8") == json5.drop_signing(mine)
    assert not list(m.work.rglob("build-profile-tmp-*"))  # its sealed values never reach the AI either
    assert finish.finish(m) == top and profile.read_text(encoding="utf-8") == mine
    assert _last(m) == (False, "off")  # the user took harmonify's out and the setting is off: not put back

    gone = json5.drop_signing(mine)  # and with none at all
    profile.write_text(gone, encoding="utf-8")
    records.append(m, "run-end", sync=True, reason="done")
    fix.start(m, account=False)
    assert finish.finish(m) == top and profile.read_text(encoding="utf-8") == gone

    own = _killed_after_rename("Own_20261024-150000", "done")
    _own_config(own, None)
    records.append(own, "final-build", ok=True, after="done", errors=0,
                   snapshot=endings.project_snapshot(finish.target(own)))
    text = (finish.finish(own) / "build-profile.json5").read_bytes()
    records.append(own, "run-end", sync=True, reason="done")
    fix.start(own, account=False)
    assert (own.work / "migrated/build-profile.json5").read_bytes().decode() == json5.drop_signing(text.decode())
    assert finish.finish(own).joinpath("build-profile.json5").read_bytes() == text

    never = _killed_after_rename("Never_20261024-150000", "done")  # a project harmonify never wrote to, its build
    (finish.target(never) / "build-profile.json5").write_text("{ broken", encoding="utf-8")  # profile broken: a fix
    records.append(never, "final-build", ok=False, after="done", errors=1,  # run is how it gets repaired
                   snapshot=endings.project_snapshot(finish.target(never)))
    finish.finish(never)
    records.append(never, "run-end", sync=True, reason="final-build-failed")
    fix.start(never, account=False)
    assert (never.work / "migrated/build-profile.json5").read_text(encoding="utf-8") == "{ broken"


def test_a_fix_run_on_the_customers_own_project_never_hands_over_what_the_start_kept_out():
    """--fix on a finished --into migration: the signing files the delivered project names again and the
    files the start left out, put back by hand since, stop it; so does a build profile harmonify can't take the
    signing settings out of. The project stays where the customer has it."""
    m = _killed_after_rename("Own_20261024-160000", "done")
    layout.write_record(m, layout.open(m.folder)[1] | {
        "into": {"project": "/p/Notes", "bundle": "com.mine.notes", "withheld": ["keys/api.txt", "never/there.txt"]}})
    top = finish.finish(m)
    records.append(m, "run-end", sync=True, reason="done")
    profile = top / "build-profile.json5"
    good = profile.read_text(encoding="utf-8")
    named = json5.add_signing(good, {"storeFile": "sign/my.p12", "certpath": "sign/odd-name.cer"})
    profile.write_text(named, encoding="utf-8")
    for name in ("sign/odd-name.cer", "keys/api.txt"):
        (top / name).parent.mkdir(exist_ok=True)
        (top / name).write_text("x", encoding="utf-8")
    assert {"sign/odd-name.cer", "keys/api.txt"} <= set(fix.kept_out(m)) and "never/there.txt" not in fix.kept_out(m)
    shutil.rmtree(top / "sign")
    shutil.rmtree(top / "keys")

    for text in ('{ "app": { "products": [] }, "app": { "signingConfigs": [] }, "modules": [] }', "{ broken"):
        profile.write_text(text, encoding="utf-8")
        with pytest.raises(config.ConfigError):
            fix.start(m, account=False)
        assert profile.read_text(encoding="utf-8") == text and not (m.work / "migrated").exists(), text
    profile.write_text(named, encoding="utf-8")
    fix.start(m, account=False)
    assert json5.has_signing((m.work / "migrated/build-profile.json5").read_text(encoding="utf-8")) is False


def test_a_fix_run_on_the_customers_own_project_leaves_their_signing_settings_theirs():
    """--fix on an --into project with its own signing files keeps them out of the AI's copy and theirs untouched."""
    from harmonify.migration import own_project
    from test_install import CHOICE_FIRST, OWN  # here: test_install imports this module

    m = make("Notes_20261024-170000")
    app = m.work / "migrated"
    shutil.copytree(TEMPLATE, app)
    (app / "build-profile.json5").write_text(OWN % CHOICE_FIRST, encoding="utf-8", newline="")
    bundle = own_project.prepare(m.data, app, None)  # as the migration's start made the copy
    layout.write_record(m, layout.open(m.folder)[1] | {"into": {"project": "/p/Notes", "bundle": bundle, "withheld": []}})
    records.append(m, "run-start", sync=True)
    profile = finish.finish(m) / "build-profile.json5"
    assert profile.read_text(encoding="utf-8") == OWN % CHOICE_FIRST  # finished once: the settings are back

    for edit in (b"", b"// checked by me\n"):  # the customer's own edit during the fix
        records.append(m, "run-end", sync=True, reason="done")
        before = profile.read_bytes()
        fix.start(m, account=False)
        given = (m.work / "migrated/build-profile.json5").read_text(encoding="utf-8")
        assert json5.has_signing(given) is False and '"signingConfig"' not in given, given  # no product's choice
        for p in m.work.rglob("*"):  # nor a key store's name, in any file the AI reads
            assert not p.is_file() or b"C:/mine" not in p.read_bytes(), p
        assert profile.read_bytes() == before
        profile.write_bytes(edit + before)
        assert finish.finish(m) == profile.parent and profile.read_bytes() == edit + before
        assert not list(m.folder.glob("*-your-changes-*")), edit


def test_a_signing_config_whose_record_was_lost_still_never_reaches_the_ai(offered, monkeypatch):
    """The config is in the project and the note that harmonify put it there couldn't be saved (a full disk): the
    finish says it isn't set up, and a fix run still takes it out."""
    m = _signed("Lost_20261024-150000")

    def full(*a, **k):
        raise OSError(28, "No space left on device")

    with monkeypatch.context() as disk:
        disk.setattr(project_signing.layout, "write_record", full)
        top = finish.finish(m)
    sealed = _app(top / "build-profile.json5")["signingConfigs"][0]["material"]["storePassword"]
    assert not project_signing.written(m)
    records.append(m, "run-end", sync=True, reason="done")
    fix.start(m, account=False)
    assert all(sealed.encode() not in p.read_bytes() for p in m.work.rglob("*") if p.is_file())


def test_a_fix_run_starts_with_the_project_open_and_leaves_its_signing_files(offered, monkeypatch):
    """The project is open in DevEco Studio (Windows refuses to move a folder a program runs in): --fix starts
    anyway, on a copy, and the project stays where it was and as it was, signing files included; the AI's copy has
    none. A broken build profile stops it before the AI gets anything."""
    m = _signed("Busy_20261024-150000")
    top = finish.finish(m)
    records.append(m, "run-end", sync=True, reason="done")
    profile = top / "build-profile.json5"
    before = profile.read_bytes()
    profile.write_text("{ broken", encoding="utf-8")
    with pytest.raises(config.ConfigError):
        fix.start(m, account=False)
    assert top.is_dir() and not (m.work / "migrated").exists()  # refused while the user can still reach the file
    profile.write_bytes(before)
    for full in ("before", "during", "manifest"):  # a full disk: said as such, nothing of the copy left behind
        with monkeypatch.context() as disk:
            if full == "before":
                disk.setattr(in_place.shutil, "disk_usage", lambda p: SimpleNamespace(free=0, total=1, used=1))
            elif full == "manifest":
                disk.setattr(in_place.files, "atomic_write",
                             lambda *a, **k: (_ for _ in ()).throw(OSError(errno.ENOSPC, "No space left on device")))
            else:
                disk.setattr(scaffold, "_copy_file",
                             lambda *a: (_ for _ in ()).throw(OSError(errno.ENOSPC, "No space left on device")))
            with pytest.raises(config.ConfigError) as space:
                fix.start(m, account=False)
        assert space.value.key == "migrate.copy_space", full
        assert top.is_dir() and not (m.work / "migrated").exists() and not (m.work / in_place.COPYING).exists()
    copy = scaffold._copy

    def saved_meanwhile(root, dest, **k):  # DevEco Studio saves a file while the fix copies the project
        copy(root, dest, **k)
        (root / "AppScope/app.json5").write_text("saved during the copy", encoding="utf-8")

    with monkeypatch.context() as saving:
        saving.setattr(scaffold, "_copy", saved_meanwhile)
        fix.start(m, account=False)
    assert profile.read_bytes() == before
    assert json5.has_signing((m.work / "migrated/build-profile.json5").read_text(encoding="utf-8")) is False
    (m.work / "migrated/AppScope/app.json5").write_text("the AI's app", encoding="utf-8")
    kept = in_place.update(m, top)  # the save counts as the customer's: kept before the AI's replaces it
    assert (m.folder / kept / "AppScope/app.json5").read_text(encoding="utf-8") == "saved during the copy"


def test_a_test_account_reopens_the_rows_behind_a_login_never_those_waiting_for_a_key(tmp_path):
    """A fix with a test account reopens rows behind a login; a row waiting for a key stays skipped."""
    from test_records import mig

    for account in (True, False):
        m = mig(tmp_path / f"Cool_{account}")
        layout.write_record(m, {"format": layout.FORMAT, "id": "1", "app": "Cool"})
        with features.edit(m.data) as d:
            for name, reason in (("Sync", "account: login: needs Feedbin"), ("Map", "account: key: MAPS_API_KEY: blank"),
                                 ("Pay", "account: needs a login")):
                features.verdict(d, [features.add(d, name, "list", 1)], "blocked", reason, {}, 1)
        data = features.load(m.data)
        assert [r["name"] for r in fix.account_rows(data)] == ["Sync", "Pay"]
        fix.start(m, account=account)
        rec = fix.active(m)
        assert rec["reopened"] == (["L001", "L003"] if account else []) and "L002" in rec["skipped"]
