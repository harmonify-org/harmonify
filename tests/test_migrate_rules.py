import contextlib
import functools
import json
import os
import re
import shutil
from dataclasses import replace
from pathlib import Path

import pytest

from harmonify import masking


from harmonify import config, terminal
from harmonify.system import files
from harmonify.ai import backend, codex
from harmonify.android import project as project_reader
from harmonify.android.project import HIDDEN, MAC, Project, Variant
from harmonify.cli import migrate as migrate_cli
from harmonify.cli import migrations
from harmonify.cli import start
from harmonify.ios import project as ios_project
from harmonify.messages import t
from harmonify.migration import agent_loop, features, fix, index, layout, records, rules, scaffold

from test_index import make
from test_migrate import Harness, _ios_app, _kmp, project
from test_migrate import zipped as zip_of
from test_own_project import harmony

FAST_PROBE = codex.fast_probe  # the real one
ENV_KEY = backend.Login(True, "api_key_env", source="env", name="ANTHROPIC_API_KEY")

APP = Variant(":app", "debug", "com.example.cool", "", "1.0")
FP = ("new", {"app/Main.kt": "2", "app/New.kt": "3", "settings.gradle": "1"})
NOW = {"ai": "claude", "login": "subscription", "model": "claude-opus-5-5", "effort": "medium", "tools_version": "6.1.2", "bundle": "com.x"}


def made(name, *, fp="", variant="debug", project_dir="/p/Cool", **record):
    """A migration as earlier runs leave it: its record, a run that stopped, and the per-file hashes when it has a
    fingerprint."""
    m = make(name, created=f"2026-10-{name[11:13]}T{name[14:16]}:00:00Z")
    layout.write_record(m, json.loads(m.record_file.read_text()) | {
        "project": project_dir, "app_id": "com.example.cool", "module": ":app", "variant": variant,
        **({"fingerprint": fp} if fp else {}), **record})
    if fp:
        (m.records / rules.SOURCE_FILES).write_text(json.dumps({"app/Main.kt": "1", "Old.kt": "0",
                                                                "settings.gradle": "1"}))
    records.append(m, "run-start", sync=True, harmonify=agent_loop._version(), model="claude-opus-5-5",
                   effort="medium")
    records.append(m, "run-end", sync=True, reason="cap", n=1)
    return m


def finish(m):
    records.append(m, "run-start", sync=True, harmonify=agent_loop._version(), model="claude-opus-5-5",
                   effort="medium")
    records.append(m, "run-end", sync=True, reason="done", n=2)


def decide(project_dir="/p/Cool", fp=FP, **k):
    return rules.decide(project_dir, APP, fp, views=index.views(), **({"cont": True} | k))


def test_rule_matrix():
    """A wrong rule starts a migration silently or continues the wrong one."""
    config.config_dir()
    assert decide() == rules.Nothing() and decide(cont=False) == rules.New()  # nothing to continue; a plain start: new
    old = made("Cool_20261020-100000", fp="new")
    made("Cool_20261021-100000", fp="new", variant="releaseDebug")  # another variant: another app
    newer = made("Cool_20261022-100000", fp="new")
    assert decide() == rules.Continue(index.view(index.find(newer.name)[0]))  # the newest
    assert decide(project_dir="/moved/Cool") == rules.Continue(index.view(index.find(newer.name)[0]))  # by app ID

    copy = newer.folder.parent / "Cool_20261022-100001"
    shutil.copytree(str(newer.folder), str(copy), symlinks=True)
    # a plain start names the newest one that could be continued instead, never a copy or another variant
    assert decide(cont=False) == rules.New(index.view(index.find(old.name)[0]))

    d = decide()  # two copies of one migration: blocked
    assert isinstance(d, rules.Blocked) and d.view.entry.folder in (newer.folder, copy)
    shutil.rmtree(str(copy))
    assert index.find(str(copy)) == []  # the removed copy: its entry healed away
    newer.folder.rename(newer.folder.parent.parent / "away")  # the newest is missing: never the older one in its place
    d = decide()
    assert isinstance(d, rules.Blocked) and d.view.entry.name == newer.name and d.view.state == "missing"
    # a plain start names the older one: the missing one's command would refuse
    assert decide(cont=False) == rules.New(index.view(index.find(old.name)[0]))
    index.forget(index.find(newer.name)[0])

    odd = old.folder.with_name("Cool‮_20261020-100000")  # a name harmonify refuses, so it is never opened
    old.folder.rename(odd)
    for fp in (FP, ("changed", FP[1])):  # neither continued nor asked about
        d = decide(fp=fp)
        assert isinstance(d, rules.Blocked) and d.view.entry.folder == odd
        assert decide(fp=fp, cont=False) == rules.New()  # nor named on a plain start: its command would refuse
    other = made("Cool_20261023-100000", fp="other")  # a newer one is asked about: never the refused one continued
    d = decide()  # for its matching fingerprint
    assert isinstance(d, rules.Ask) and d.view.entry.name == other.name
    shutil.rmtree(str(other.folder))
    index.forget(index.find(other.name)[0])
    odd.rename(old.folder)

    d = decide(fp=("changed", FP[1]))  # changed: asked, with the files that differ from the recorded ones
    assert d == rules.Ask(index.view(index.find(old.name)[0]), ["Old.kt", "app/Main.kt", "app/New.kt"])
    assert decide(fp=("changed", FP[1]), cont=False).unfinished.entry.name == old.name
    finish(old)
    unknown = made("Cool_20261023-100000")  # made before fingerprints: asked, never decided on a guess
    assert decide() == rules.Ask(index.view(index.find(unknown.name)[0]), None)

    finish(unknown)  # only finished ones: nothing to continue, and a new one starts without a question
    assert decide() == rules.Nothing() and decide(cont=False) == rules.New()


def test_a_continue_on_tools_with_a_lower_api_says_guarded_code_may_not_build(tmp_path):
    m = make("Cool_20261024-110000")
    record = json.loads(m.record_file.read_text()) | {"run": NOW | {"tools_version": "6.1.1", "tools_api": 24}}
    lines = rules.reconcile(m, record, NOW | {"tools_version": "6.0.1", "tools_api": 21})
    assert lines[-1] == t("rules.tools_api_lower") and len(lines) == 2  # beside rules.reconcile_tools
    m2 = make("Cool_20261024-120000")
    old = json.loads(m2.record_file.read_text()) | {"run": NOW | {"tools_version": "6.1.1"}}  # built on 6.1.1's API
    lines = rules.reconcile(m2, old, NOW | {"tools_version": "6.0.1", "tools_api": 21})
    assert lines.count(t("rules.tools_api_lower")) == 1
    m3 = make("Cool_20261024-121000")  # made before tools_api on 26.0.0 tools, whose guards may name API 26
    old = json.loads(m3.record_file.read_text()) | {"run": NOW | {"tools_version": "26.0.0"}}
    lines = rules.reconcile(m3, old, NOW | {"tools_version": "6.1.1", "tools_api": 24})
    assert lines.count(t("rules.tools_api_lower")) == 1
    rules.reconcile(m, layout.open(m.folder)[1], NOW | {"tools_version": "26.0.0"})  # today's API unreadable
    assert "tools_api" not in layout.open(m.folder)[1]["run"]


def test_a_continue_names_the_tools_by_their_own_version_when_both_runs_have_one():
    today = NOW | {"tools_version": "26.0.0", "tools_api": 26, "tools_own_version": "26.0.0.865"}
    m = make("Cool_20261024-122000")  # a Beta to its Release: the same platform version
    record = json.loads(m.record_file.read_text()) | {"run": today | {"tools_own_version": "26.0.0.621"}}
    assert rules.reconcile(m, record, today) == [t("rules.reconcile_tools", name=m.name, old="26.0.0.621",
                                                   new="26.0.0.865")]
    m2 = make("Cool_20261024-123000")  # recorded before the own version: the same platform version is no change
    record = json.loads(m2.record_file.read_text()) | {"run": NOW | {"tools_version": "26.0.0", "tools_api": 26}}
    assert rules.reconcile(m2, record, today) == []
    m3 = make("Cool_20261024-124000")  # an older harmonify changed the tools and left the own version: not trusted
    record = json.loads(m3.record_file.read_text()) | {"run": NOW | {"tools_version": "6.0.1", "tools_api": 21,
                                                                     "tools_own_version": "26.0.0.621"}}
    assert rules.reconcile(m3, record, NOW | {"tools_version": "6.0.1", "tools_api": 21,
                                              "tools_own_version": "6.0.1.268"}) == []


def test_a_continue_that_only_finishes_says_the_lower_api_before_it_builds(monkeypatch):
    """A finish-only continue says a lower API before its final build and records today's tools, keeping AI and Java."""
    from harmonify import signing
    from harmonify.cli import start as start_questions
    from harmonify.migration import finish
    m = make("Cool_20261024-130000")
    layout.write_record(m, json.loads(m.record_file.read_text()) | {
        "run": NOW | {"tools_version": "26.0.0", "tools_api": 26, "tools_own_version": "26.0.0.621",
                      "model": "claude-opus-5-1", "java_version": 17}})
    monkeypatch.setattr(finish, "pending", lambda m: finish.Pending("install", "done"))
    monkeypatch.setattr(migrate_cli, "_signing", lambda run, record, provider: signing.Ready(None, None, None))
    monkeypatch.setattr(start_questions, "finish_accounts", lambda m: [])
    start = migrate_cli._opened(index.find(str(m.folder))[0], NOW | {"tools_version": "6.0.1", "tools_api": 21,
                                                                     "java_version": 21})
    assert start[3] is not None and t("rules.tools_api_lower") in start[3]()
    run = layout.open(m.folder)[1]["run"]
    assert (run["tools_api"], run["model"], run["java_version"]) == (21, "claude-opus-5-1", 17)
    assert "tools_own_version" not in run


def test_reconcile_by_name_and_apk(tmp_path, monkeypatch, capsys):
    """A tools change is said once; --apk reopens a migration whose APK never installed, and is ignored once installed."""
    migrate = Harness(tmp_path, monkeypatch, capsys)
    m = make("Cool_20261024-100000")
    record = json.loads(m.record_file.read_text()) | {"run": NOW | {"tools_version": "6.1.1"}}
    assert rules.reconcile(m, record, NOW) == [
        f"{m.name} used HarmonyOS tools 6.1.1; they are gone or changed, so it continues with 6.1.2."]
    assert layout.open(m.folder)[1]["run"]["tools_version"] == "6.1.2"
    assert rules.reconcile(m, layout.open(m.folder)[1], NOW) == []

    fixture = Path(__file__).parent / "fixtures/minimal.apk"
    root = project(tmp_path / "Cool", app_id="org.harmonify.fixture")
    assert migrate(root)[0] == 0
    [(m, _)] = migrate.runs
    before = sorted(os.listdir(migrate.top))
    code, out = migrate(m.name, "--apk", fixture)
    assert code == 1 and "--app can't be used when continuing a migration by its name" in out
    assert sorted(os.listdir(migrate.top)) == before and len(migrate.runs) == 1
    # --into starts a new migration only: never with --continue or a fix, nor on a migration by its name
    own = harmony(tmp_path / "MyHarmonyApp")
    for given, cont, fixing in ((root, True, False), (root, False, True), (m.name, False, False), (m.folder, False, False)):
        with pytest.raises(config.ConfigError) as e:
            migrate_cli._start(str(given), None, cont, None, fixing, str(own))
        assert e.value.key == "migrate.into_new_only", (given, cont, fixing)
    # and never a HarmonyOS project inside the app's own folder: the source copy would carry it, signing settings too
    other = project(tmp_path / "Other", app_id="org.harmonify.other")
    with pytest.raises(config.ConfigError) as e:
        migrate_cli._start(str(other), None, False, None, False, str(harmony(other / "harmony")))
    assert e.value.key == "migrate.into_inside"
    # nor the app's zip inside the HarmonyOS project: the project's copy would carry it
    inside = zip_of(own / "Other.zip", {f"Other/{p.relative_to(other).as_posix()}": p.read_text()
                                        for p in other.rglob("*") if p.is_file() and "harmony" not in p.parts})
    migrate.answer = True  # unpack the zip
    with pytest.raises(config.ConfigError) as e:
        migrate_cli._start(str(inside), None, False, None, False, str(own))
    migrate.answer = False
    assert e.value.key == "migrate.into_inside"
    assert sorted(os.listdir(migrate.top)) == before and len(migrate.runs) == 1

    (m.records / "original-app.apk").write_bytes(b"an APK that can't run here")
    (m.records / "original-app-tmp-x.apk").write_bytes(b"a killed save's copy")
    layout.write_record(m, layout.open(m.folder)[1] | {"source_apk_failed": "abi"})
    code, out = migrate(root, "--apk", fixture, "--continue")
    assert code == 0 and f"{m.name}'s saved APK never installed" in out and migrate.runs[-1][0] == m
    assert (m.records / "original-app.apk").read_bytes() == fixture.read_bytes()
    assert not list(m.records.glob("original-app-tmp-*")) and "source_apk_failed" not in layout.open(m.folder)[1]

    layout.write_record(m, layout.open(m.folder)[1] | {"source_apk": True})
    code, out = migrate(root, "--continue", "--apk", tmp_path / "Cool/missing.apk")
    assert code == 1 and "No such file" in out  # checked before anything
    (m.records / "original-app.apk").write_bytes(b"installed")
    code, out = migrate(root, "--continue", "--apk", fixture)
    assert code == 0 and f"The APK is ignored: {m.name} already has its original app." in out
    assert (m.records / "original-app.apk").read_bytes() == b"installed"

    records.append(m, "run-start", sync=True)
    records.append(m, "run-end", sync=True, reason="done", n=1)
    code, out = migrate(m.name)
    assert code == 1 and f"{m.name} is finished" in out

    # harmonify chat: only on a migration with a feature list, never on a project, a zip or a finish half done; the
    # two options it took the place of say so
    (tmp_path / "Cool.zip").write_bytes(b"PK")
    for given in (root, tmp_path / "Cool.zip"):
        code, out = migrate.fix(given)
        assert code == 1 and "harmonify chat works on a migration you already have" in out
    for old in ("--fix", "--fix-interactive"):
        code, out = migrate(m.name, old)
        assert code == 1 and f"{old} is now its own command: harmonify chat <NAME>" in out
    code, out = migrate.fix(m.name)
    assert code == 1 and f"{m.name} has no feature list" in out
    with features.edit(m.data) as d:
        features.verdict(d, [features.add(d, "Search", "list", 1)], "works", "", {}, 1)
    code, out = migrate(m.name)
    assert code == 1 and "harmonify chat" not in out  # the finished line offers it only with something to fix
    code, out = migrate.fix(m.name)
    assert code == 1 and f"{m.name} has no open features" in out
    with features.edit(m.data) as d:
        for name, reason in (("Sync", "account: login"), ("Scroll", "tool: none: too far"),
                             ("Notes", "existing: found in the app as given"),  # a fix leaves it closed
                             ("Weather", "agc: Weather Service Kit: error 1011900001"),  # open on a yes
                             ("SMS", "real: sends an SMS code to a real phone")):  # never reopened
            features.verdict(d, [features.add(d, name, "list", 1)], "blocked", reason, {}, 1)
        # the AI's own row, its service name holding a login variable's value: never printed
        features.verdict(d, [features.add(d, "Push", "ai", 1)], "blocked", "agc: Push Kit sk-test: 470-secret: off", {}, 1)
    monkeypatch.setenv(next(iter(backend.LOGIN_VARS)), "sk-test: 470-secret")  # it holds the ": " a name ends at

    # not finished (stopped): harmonify chat asks whether to continue it (the default, no fix) or fix the open rows now; a fix
    # already on, stopped, asks nothing and goes on as a fix
    def states():
        return {r["id"]: r["state"] for r in features.load(m.data)["rows"]}

    question = t("fix.unfinished", name=m.name)
    records.append(m, "run-start", sync=True)
    records.append(m, "run-end", sync=True, reason="stopped", n=1)
    code, out = migrate.fix(m.name)
    assert code == 0 and migrate.asked[-1] == question and fix.active(m) is None, out
    assert states() == {"L001": "works", "L002": "blocked", "L003": "blocked", "L004": "blocked", "L005": "blocked",
                        "L006": "blocked", "F001": "blocked"}
    # asked, naming every service a yes reopens, and those rows checked again only on a yes
    with monkeypatch.context() as now:
        now.setattr(terminal, "menu", lambda title, options, **k: migrate.asked.append(title) or (
            1 if title == question else k["default"]))
        defaults = []  # no unless the customer says yes: a timeout answers the default
        now.setattr(terminal, "confirm", lambda q, **k: migrate.asked.append(q) or defaults.append(k["default"])
                    or "AppGallery Connect" in q)
        code, out = migrate.fix(m.name)
    assert code == 0 and fix.active(m) is not None and states()["L003"] == "open", out
    setup = next(q for q in migrate.asked if "AppGallery Connect" in q)
    assert "Weather Service Kit, Push Kit" in setup and "470-secret" not in setup and "sk-test" not in setup
    assert defaults == [False]
    assert states()["L005"] == states()["F001"] == "open" and states()["L002"] == states()["L006"] == "blocked"
    records.append(m, "run-start", sync=True)
    records.append(m, "run-end", sync=True, reason="stopped", n=1)
    asked = migrate.asked.count(question)
    code, out = migrate.fix(m.name)
    assert code == 0 and migrate.asked.count(question) == asked and fix.active(m) is not None, out
    records.append(m, "run-start", sync=True)
    records.append(m, "run-end", sync=True, reason="done", n=1)
    assert fix.active(m) is None
    records.append(m, "finishing", sync=True, ending="done")
    code, out = migrate.fix(m.name)
    assert code == 1 and f"{m.name} is still finishing" in out and len(migrate.runs) == 6
    records.append(m, "run-end", sync=True, reason="done", n=1)
    # a finished migration opened by its name asks what to do with what is left; left as it is, the line
    # with its commands; the interactive mode opens its list first, which alone changes nothing
    asked, opened = [], []
    with monkeypatch.context() as now:
        now.setattr(terminal, "menu", lambda title, options, **k: asked.append((title, list(options), k["about"]))
                    or len(options) - 1)
        code, out = migrate(m.name)
        assert code == 1 and f"harmonify chat {m.name}" in out and "5 of its features are still open" in out
        assert f"harmonify install {m.name}" in out  # it is only about the open issues: installing is a line under it
        assert asked == [(t("migrate.work.ask_open"),
                          [t("migrate.work.interactive"), t("migrate.work.auto"), t("migrate.work.leave")],
                          [t("migrate.work.interactive.about"), t("migrate.work.auto.about"), ""])]
        now.setattr(terminal, "menu", lambda title, options, **k: 0)
        masks, outside = [], masking.active()
        now.setattr(migrate_cli.issues_screen, "browse", lambda m, app, **k: (opened.append(m),
                                                                               masks.append(masking.active()))[2:] or None)
        code, out = migrate(m.name)
        assert code == 0 and opened == [m] and fix.active(m) is None and t("issues.nothing_changed") in out
        assert masks[0] is not outside  # the list runs under the mask of the migration's known secrets
        # interactive work that was left open goes on by the plain command: no question, no flag
        now.setattr(fix, "interactive", lambda m: True)
        now.setattr(terminal, "menu", lambda title, *a, **k: pytest.fail(f"asked: {title}"))
        code, out = migrate(m.name)
        assert code == 0 and opened == [m, m], out
        # while it is open, `harmonify install` installs nothing: the project may hold part of a fix
        from harmonify.cli import install

        now.undo()
        now.setattr(fix, "interactive", lambda m: True)
        now.setattr(install, "built", lambda *a, **k: pytest.fail("built for an install during open interactive work"))
        migrate.capsys.readouterr()
        assert install._install(str(m.folder), None) == 1
        assert "interactive work that is still open" in migrate.capsys.readouterr().err

    # its first step names what only the user can unblock, asking once for the test account (here never answered);
    # the original app harmonify built and deleted at done is built again, or the run says why it can't be
    asked = []
    monkeypatch.setattr(start, "ask_account", lambda provider: asked.append(provider) or ("none", None))
    layout.write_record(m, layout.open(m.folder)[1] | {"answers": {"test_account": "default"},
                                                       "android_build": {"outcome": "built", "variant": "debug"}})
    files.remove_tree(m.data, "original")  # step 8's
    (m.records / "original-app.apk").unlink()  # at_done's
    gone = root.with_name("Moved")
    root.rename(gone)
    code, out = migrate.fix(m.name)
    assert code == 0 and migrate.runs[-1][0] == m and "need a test account to be checked: Sync" in out, out
    assert len(asked) == 1 and "no longer where" in out and not migrate.builds[-1]
    assert layout.open(m.folder)[1]["android_build"]["why"] == "fix_no_project"
    assert {r["id"]: r["state"] for r in features.load(m.data)["rows"]} == {
        "L001": "works", "L002": "blocked", "L003": "open", "L004": "blocked", "L005": "open", "L006": "blocked",
        "F001": "open"}
    fixes = len([r for r in records.read(m) if r["type"] == "fix"])
    code, out = migrate.fix(m.name)  # a fix already on continues as it is: nothing asked or reopened again
    assert code == 0 and "need a test account" not in out and len([r for r in records.read(m) if r["type"] == "fix"]) == fixes

    def finished():  # the fix run ends done: step 8 and at_done delete original/ and the app step 3 built from it
        records.append(m, "run-start", sync=True)
        records.append(m, "run-end", sync=True, reason="done", n=1)
        files.remove_tree(m.data, "original")
        layout.write_record(m, layout.open(m.folder)[1] | {"android_build": {"outcome": "built", "variant": "debug"}})

    def built():
        return layout.open(m.folder)[1]["android_build"]

    # the project back where it was: built again even after a run that found it gone; a fix stopped at its question
    # finds the copy it made and builds it, never taken for a built original
    gone.rename(root)
    records.append(m, "run-start", sync=True)
    records.append(m, "run-end", sync=True, reason="done", n=1)

    def stop(provider):
        raise KeyboardInterrupt

    monkeypatch.setattr(start, "ask_account", stop)
    with contextlib.suppress(KeyboardInterrupt):
        migrate.fix(m.name)
    migrate.capsys.readouterr()
    assert m.original.is_dir() and built()["why"] == "fix_no_project" and fix.active(m) is None
    monkeypatch.setattr(start, "ask_account", lambda provider: asked.append(provider) or ("none", None))
    code, out = migrate.fix(m.name)
    assert code == 0 and "Copying your project" not in out and migrate.builds[-1] and m.original.is_dir(), out
    assert built() == {"outcome": "", "reopen": True}  # step 3 builds it again
    finished()
    code, out = migrate.fix(m.name)
    assert code == 0 and "Copying your project" in out and migrate.builds[-1] and built().get("reopen"), out

    # a project changed since the start isn't the original: the source code only, said
    finished()
    (root / "app/build.gradle").write_text((root / "app/build.gradle").read_text() + "\n// changed\n")
    code, out = migrate.fix(m.name)
    assert code == 0 and "has changed since" in out and not migrate.builds[-1] and not m.original.exists(), out
    assert built()["why"] == "fix_project_changed"

    # changed, then put back: built again from it
    (root / "app/build.gradle").write_text((root / "app/build.gradle").read_text().replace("\n// changed\n", ""))
    records.append(m, "run-start", sync=True)
    records.append(m, "run-end", sync=True, reason="done", n=1)
    code, out = migrate.fix(m.name)
    assert code == 0 and "Copying your project" in out and migrate.builds[-1] and built().get("reopen"), out

    # too little space for the copy: said before anything is copied
    finished()
    (m.data / fix.COPY).mkdir()  # a stopped try's copy: its space is freed before this one's is counted
    (m.data / fix.COPY / "Main.kt").write_text("x")
    with monkeypatch.context() as small:
        small.setattr(scaffold, "_tree", lambda root: (10 ** 18, []))
        code, out = migrate.fix(m.name)
    assert code == 1 and "There isn't enough free space" in out and "Copying your project" not in out, out
    assert not m.original.exists() and not (m.data / fix.COPY).exists()

    # a migration started from a zip: unpacked again
    zipped = Path(shutil.make_archive(str(tmp_path / "Zipped"), "zip", root.parent, root.name))
    layout.write_record(m, layout.open(m.folder)[1] | {"project": str(zipped)})
    finished()
    code, out = migrate.fix(m.name)
    assert code == 0 and "Copying your project" in out and migrate.builds[-1] and m.original.is_dir(), out
    assert not (m.data / fix.UNZIP).exists() and not (m.data / fix.COPY).exists()

    # a full disk during the copy back: said, nothing of the copy left
    layout.write_record(m, layout.open(m.folder)[1] | {"project": str(root)})
    finished()

    def full(project, dest, *a, **k):  # stops halfway
        dest.mkdir()
        (dest / "half").write_text("x")
        raise scaffold._NoSpace

    monkeypatch.setattr(scaffold, "_copy", full)
    code, out = migrate.fix(m.name)
    assert code == 1 and "There isn't enough free space" in out and not (m.data / fix.COPY).exists(), out

    # interactive work left open by a stop goes on through its own screen by the project folder with --continue too,
    # never in the plain round loop (which would finish with whatever a cut-off fix left)
    finished()
    records.append(m, "fix", sync=True, interactive=True, round=1)
    records.append(m, "run-start", sync=True)
    records.append(m, "run-end", sync=True, reason="stopped", n=1)
    opened, runs = [], len(migrate.runs)
    monkeypatch.setattr(migrate_cli.issues_screen, "browse", lambda m, app, **k: opened.append((m, k["resumed"])))
    code, out = migrate(root, "--continue")
    assert code == 0 and opened == [(m, True)] and len(migrate.runs) == runs, out
    # and with it the project's new place and the APK given: the sitting's start records them, as any continue does
    from harmonify.migration.activity import State

    moved = root.rename(tmp_path / "CoolMoved")
    layout.write_record(m, layout.open(m.folder)[1] | {"source_apk_failed": "abi", "source_apk": False})
    (m.records / "original-app.apk").unlink(missing_ok=True)
    monkeypatch.setattr(migrate_cli.issues_screen, "browse",
                        lambda m, app, **k: migrate_cli.issues_screen.View(m, State(m, app)))
    code, out = migrate(moved, "--continue", "--apk", fixture)
    assert code == 0 and len(migrate.runs) == runs + 1, out
    assert layout.open(m.folder)[1]["project"] == str(moved)
    assert (m.records / "original-app.apk").read_bytes() == fixture.read_bytes()


def test_a_new_migration_deletes_nothing_and_says_how_to_continue(tmp_path, monkeypatch, capsys):
    """A plain start deletes nothing and names the newest unfinished migration with the command that continues it."""
    migrate = Harness(tmp_path, monkeypatch, capsys)
    root = project(tmp_path / "Cool")
    code, out = migrate(root)
    assert code == 0 and "This starts a new migration" not in out, out
    for _ in range(2):
        newest = migrate.runs[-1][0]
        code, out = migrate(root)
        assert code == 0 and migrate.runs[-1][0] != newest
        assert t("rules.new_beside", name=newest.name, command=f"harmonify migrate {newest.name}") in out, out
    assert not any("Delete" in q for q in migrate.asked) and all(m.folder.is_dir() for m, _ in migrate.runs)
    assert len(index.views()) == 3


def test_texts_from_the_project(tmp_path, monkeypatch, capsys):
    """A recorded fingerprint whose file list is gone is said as such, not as made before fingerprints."""
    migrate = Harness(tmp_path, monkeypatch, capsys)
    root = project(tmp_path / "Cool")
    assert migrate(root)[0] == 0
    m = migrate.runs[-1][0]
    (m.records / rules.SOURCE_FILES).unlink()
    (root / "app/src/main/java/Main.kt").write_text("class Main { }")
    assert migrate(root, "--continue")[0] == 0 and migrate.runs[-1][0] == m
    assert any("its record of your project's files is missing or damaged" in q for q in migrate.asked)


def test_newer_kept_and_finished_pair_not_the_default(tmp_path, monkeypatch, capsys):
    """A new migration keeps this app's unfinished ones and names one to continue; a finished copied pair never leads."""
    migrate = Harness(tmp_path, monkeypatch, capsys)
    migrate.answer = True
    flavors = "productFlavors { free { applicationIdSuffix '.free' }\npaid { } }"
    root = project(tmp_path / "Cool", flavors=flavors)
    app = {"project": str(root), "module": ":app"}
    paid = made("Cool_20261020-100000", project_dir=str(root), variant="paidDebug")
    free = made("Cool_20261021-100000", project_dir=str(root), variant="freeDebug", app_id="com.example.cool.free")
    finish(free)
    shutil.copytree(str(free.folder), str(free.folder.parent / "Cool_20261021-100001"), symlinks=True)
    variants = project_reader.read(root).variants
    assert index.unfinished_variant(root, variants).name == "paidDebug"  # not the finished pair's freeDebug

    newer = make("Cool_20261022-100000", created="2026-10-22T10:00:00Z")  # the newest, from a newer harmonify
    layout.write_record(newer, json.loads(newer.record_file.read_text()) | app | {
        "format": layout.FORMAT + 1, "harmonify": "9.0", "app_id": "com.example.cool", "variant": "paidDebug"})
    runs = len(migrate.runs)
    code, out = migrate(root)  # the default variant: paidDebug
    assert code == 0 and len(migrate.runs) == runs + 1 and paid.folder.is_dir() and newer.folder.is_dir()
    assert t("rules.new_beside", name=paid.name, command=f"harmonify migrate {paid.name}") in out, out
    assert f"To continue {newer.name}" not in out


def _cool_with_wear(root, made_already=False):
    if not made_already:
        project(root)
    (root / "settings.gradle").write_text("include ':app', ':wear'\n")
    (root / "wear/src/main").mkdir(parents=True)
    (root / "wear/build.gradle").write_text("apply plugin: 'com.android.application'\n"
                                            "android { defaultConfig { applicationId 'com.example.cool.wear' } }\n")
    (root / "wear/src/main/AndroidManifest.xml").write_text(WATCH)
    return root


WATCH = ('<manifest xmlns:android="http://schemas.android.com/apk/res/android">'
         '<uses-feature android:name="android.hardware.type.watch"/><application android:label="W"/></manifest>')


def _said(out, key, **params):
    return " ".join(t(key, **params).split()) in " ".join(out.split())


def test_a_watch_apps_unfinished_migration_is_never_continued_and_a_phone_app_migrated(tmp_path, monkeypatch,
                                                                                       capsys):
    """A watch, TV or car app's older migration is never continued, said before any question; the phone app migrates."""
    migrate = Harness(tmp_path, monkeypatch, capsys)
    menus = []
    monkeypatch.setattr(terminal, "menu", lambda title, options, **k: title == t("migrate.pick") and menus.append(
        (options, list(k["disabled"]), k["note"])) or k["default"])
    root = _cool_with_wear(tmp_path / "Cool")
    wear = made("Cool_20261020-100000", project_dir=str(root), module=":wear", app_id="com.example.cool.wear")
    shutil.copytree(root, wear.original)  # its copy of the project, as scaffold made it
    unsupported = {"name": wear.name, "remove": f"harmonify remove {wear.name}"}
    for given in (root, wear.name):
        code, out = migrate(given, "--continue")
        assert code != 0 and not migrate.runs and _said(out, "migrate.unsupported_unfinished", **unsupported), out
    assert menus == []  # refused before the which-app question
    status = "\n".join(migrations.detail(index.view(index.find(wear.name)[0])))  # nor offered as a continue
    bare = "\n".join(migrations.unfinished())
    assert migrations.continue_command(wear.folder) not in status + bare, status + bare
    assert _said(status, "migrate.unsupported_unfinished", **unsupported) and _said(bare, "bare.unsupported",
                                                                                     **unsupported), status + bare
    code, out = migrate(root)
    new = migrate.runs[-1][0]
    assert code == 0 and new != wear and layout.open(new.folder)[1]["module"] == ":app" and wear.folder.exists()
    assert f"To continue {wear.name}" not in out
    assert menus[-1] == ([":app (debug)", ":wear (debug)"], [1], t("migrate.pick_phones"))
    with pytest.raises(config.ConfigError) as e:  # the watch app's APK: the project's phone app needs its own
        migrate_cli._variant(project_reader.read(root), root, migrate_cli.Apk(tmp_path / "w.apk", "com.example.cool.wear"), "Cool")
    assert e.value.key == "migrate.apk_not_phone"

    only = project(tmp_path / "Watch", app_id="com.example.watch")  # another app: none of its migrations unfinished
    (only / "app/src/main/AndroidManifest.xml").write_text(WATCH)
    code, out = migrate(only)
    assert code != 0 and _said(out, "migrate.no_phone_app", path=only), out
    with pytest.raises(config.ConfigError) as e:  # its own APK: the project has no phone app at all
        migrate_cli._variant(project_reader.read(only), only, migrate_cli.Apk(tmp_path / "w.apk", "com.example.watch"), "Watch")
    assert e.value.key == "migrate.no_phone_app"

    # the phone app's ID computed in code and the project moved since: the APK tells its migration, which continues
    moved = _cool_with_wear(tmp_path / "Moved")
    (moved / "app/build.gradle").write_text("apply plugin: 'com.android.application'\n"
                                            "android { defaultConfig { applicationId computedId() } }\n")
    phone = made("Moved_20261019-100000", project_dir="/before/Moved", app_id="org.harmonify.fixture")
    made("Moved_20261020-100000", project_dir=str(moved), module=":wear", app_id="com.example.cool.wear")
    code, out = migrate(moved, "--continue", "--apk", Path(__file__).parent / "fixtures/minimal.apk")
    assert code == 0 and migrate.runs[-1][0] == phone, out

    # its copy of the project can't be read (refused, or files the reader can't take: 600 nested TOML arrays):
    # not known to be a watch app's, so listed and continued by name as before, and bare harmonify never fails
    for error in (PermissionError(13, "denied"), RecursionError("nested")):
        monkeypatch.setattr(project_reader, "read", lambda r, error=error: (_ for _ in ()).throw(error))
        assert migrations.continue_command(wear.folder) in "\n".join(migrations.unfinished())
    assert migrate(wear.name)[0] == 0 and migrate.runs[-1][0] == wear


def test_a_watch_apps_newer_migration_leaves_the_phone_apps_own_the_default(tmp_path, monkeypatch, capsys):
    """The phone app's own unfinished migration is the menu's default though the watch app's is newer."""
    Harness(tmp_path, monkeypatch, capsys)
    root = _cool_with_wear(tmp_path / "Cool")
    (root / "app/build.gradle").write_text((root / "app/build.gradle").read_text().replace(
        "android {", "android { flavorDimensions 'tier'\nproductFlavors { free { dimension 'tier' }\n"
        "paid { dimension 'tier' } }", 1))
    cool = project_reader.read(root)
    paid = next(v for v in cool.variants if v.name == "paidDebug")
    made("Cool_20261019-100000", project_dir=str(root), module=":app", variant="paidDebug", app_id=paid.app_id)
    made("Cool_20261020-100000", project_dir=str(root), module=":wear", app_id="com.example.cool.wear")
    assert migrate_cli._variant(cool, root, None, "Cool") == paid


def test_an_apks_default_is_its_own_variants_unfinished_migration(tmp_path, monkeypatch, capsys):
    """With --apk the menu's default is the newest unfinished migration among the APK's variants."""
    Harness(tmp_path, monkeypatch, capsys)
    defaults = []
    monkeypatch.setattr(terminal, "menu", lambda title, options, **k: defaults.append(options[k["default"]])
                        or k["default"])
    root = project(tmp_path / "Cool", flavors="productFlavors { free { }\npaid { } }")
    (root / "settings.gradle").write_text("include ':app', ':wear'\n")
    (root / "wear/src/main").mkdir(parents=True)
    (root / "wear/build.gradle").write_text("apply plugin: 'com.android.application'\n"
                                            "android { defaultConfig { applicationId 'com.example.cool.wear' } }\n")
    (root / "wear/src/main/AndroidManifest.xml").write_text(
        '<manifest xmlns:android="http://schemas.android.com/apk/res/android"><application/></manifest>')
    made("Cool_20261020-100000", project_dir=str(root), variant="paidDebug")
    made("Cool_20261021-100000", project_dir=str(root), module=":wear", app_id="com.example.cool.wear")  # newer
    got = migrate_cli._variant(project_reader.read(root), root, migrate_cli.Apk(tmp_path / "a.apk", "com.example.cool"), "Cool")
    assert got.name == "paidDebug" and defaults == [":app (paidDebug)"]


def test_a_watch_apps_migration_never_keeps_its_kind_unasked(tmp_path, monkeypatch, capsys):
    """With --continue, a watch app's lone unfinished migration can't answer for its kind, so which app is asked."""
    migrate = Harness(tmp_path, monkeypatch, capsys)
    _ios_app(monkeypatch, tmp_path)
    root = _cool_with_wear(_kmp(tmp_path / "Kmp"), made_already=True)
    which, rows, kind = t("migrate.which_app_ios", path=root), [], ["android"]
    monkeypatch.setattr(terminal, "menu", lambda title, options, **k: rows.append(title) or (
        ("android", "ios").index(kind[0]) if title == which else k["default"]))
    made("Kmp_20261020-100000", project_dir=str(root), module=":wear", app_id="com.example.cool.wear")
    assert migrate(root, "--continue")[0] != 0 and which in rows and not migrate.runs  # nothing of the phone app's
    kind[0] = "ios"
    assert migrate(root)[0] == 0 and rows.count(which) == 2  # the iOS app's, new
    ios = migrate.runs[-1][0]
    assert migrate(root, "--continue")[0] == 0 and rows.count(which) == 2 and migrate.runs[-1][0] == ios  # unasked


def test_an_old_record_naming_no_app_keeps_its_kind_unasked(tmp_path, monkeypatch, capsys):
    """An old record naming no module is the app's own, so --continue on a both-kinds folder doesn't ask which app."""
    migrate = Harness(tmp_path, monkeypatch, capsys)
    _ios_app(monkeypatch, tmp_path)
    root = _kmp(tmp_path / "Kmp")
    rows = []
    monkeypatch.setattr(terminal, "menu", lambda title, options, **k: rows.append(title) or k["default"])
    old = made("Kmp_20261020-100000", project_dir=str(root), module="", variant="", app_id="com.example.cool")
    assert migrate(root, "--continue")[0] == 0 and t("migrate.which_app_ios", path=root) not in rows
    assert migrate.runs[-1][0] == old

def test_a_watch_apps_migration_on_a_mac_set_up_for_ios_apps_is_refused_before_the_menu(tmp_path, monkeypatch, capsys):
    """On a Mac set up for iOS apps, an Android project with only a watch app's migration is refused before the menu."""
    migrate = Harness(tmp_path, monkeypatch, capsys)
    monkeypatch.setattr(config, "source_apps", lambda: "ios")
    root = _cool_with_wear(tmp_path / "Cool")
    made("Cool_20261020-100000", project_dir=str(root), module=":wear", app_id="com.example.cool.wear")
    code, _ = migrate(root, "--continue")
    assert code != 0 and t("migrate.pick") not in migrate.asked and not migrate.runs

def test_a_mac_apps_unfinished_migration_is_never_picked(tmp_path, monkeypatch, capsys):
    """An iOS project's Mac app migration is never continued; the iOS app is picked with no menu."""
    Harness(tmp_path, monkeypatch, capsys)
    menus = []
    monkeypatch.setattr(terminal, "menu", lambda title, options, **k: menus.append(options) or k["default"])
    xc = "NetNewsWire.xcodeproj"
    app = Variant(xc, "NetNewsWire-iOS", "com.ranchero.NetNewsWire.iOS", "", "6.1", title="NetNewsWire")
    mac = Variant(xc, "NetNewsWire", "com.ranchero.NetNewsWire-Evergreen", "", "6.1", title="NetNewsWire", offer=MAC)
    nnw = Project(tmp_path, (app, mac), "NetNewsWire")
    old = made("NetNewsWire_20261020-100000", project_dir=str(tmp_path), module=xc, variant="NetNewsWire",
               app_id="com.ranchero.NetNewsWire-Evergreen")
    assert migrate_cli._variant(nnw, tmp_path, None, "NetNewsWire") == app and menus == [] and old.folder.exists()


def test_a_tv_flavors_migration_never_keeps_the_kind_of_its_modules_phone_flavor(tmp_path, monkeypatch, capsys):
    """A module with a grey tv flavor still answers for its kind, so beside an iOS migration which app is asked."""
    migrate = Harness(tmp_path, monkeypatch, capsys)
    _ios_app(monkeypatch, tmp_path)
    root = _kmp(tmp_path / "Kmp")
    (root / "app/build.gradle").write_text((root / "app/build.gradle").read_text().replace(
        "android {", "android { flavorDimensions 'form'\nproductFlavors { phone { dimension 'form' }\n"
        "tv { dimension 'form' } }", 1))
    (root / "app/src/tv").mkdir(parents=True)
    (root / "app/src/tv/AndroidManifest.xml").write_text(
        '<manifest xmlns:android="http://schemas.android.com/apk/res/android"><uses-feature '
        'android:name="android.software.leanback" android:required="true"/></manifest>')
    which, rows, kind = t("migrate.which_app_ios", path=root), [], ["ios"]
    monkeypatch.setattr(terminal, "menu", lambda title, options, **k: rows.append(title) or (
        ("android", "ios").index(kind[0]) if title == which else k["default"]))
    assert migrate(root)[0] == 0  # the iOS app's, unfinished
    kind[0] = "android"
    assert migrate(root)[0] == 0 and layout.open(migrate.runs[-1][0].folder)[1]["variant"] == "phoneDebug"
    asked = rows.count(which)
    assert migrate(root, "--continue")[0] == 0 and rows.count(which) == asked + 1


def test_an_extension_schemes_unfinished_migration_continues(tmp_path, monkeypatch, capsys):
    """An iOS extension scheme's older migration is picked, named by its scheme beside the app's own."""
    migrate = Harness(tmp_path, monkeypatch, capsys)
    menus = []
    monkeypatch.setattr(terminal, "menu", lambda title, options, **k: menus.append(options) or k["default"])
    xc = "IceCubes.xcodeproj"
    app = Variant(xc, "IceCubes", "com.ice", "", "1.0", title="Ice Cubes")
    share = Variant(xc, "Share Extension", "com.ice", "", "1.0", title="Ice Cubes", offer=HIDDEN)
    ice = Project(tmp_path, (app, share), "Ice Cubes")
    assert migrate_cli._variant(ice, tmp_path, None, "IceCubes") == app and menus == []  # the app alone: no question
    made("IceCubes_20261020-100000", project_dir=str(tmp_path), module=xc, variant="Share Extension", app_id="com.ice")
    assert migrate_cli._variant(ice, tmp_path, None, "IceCubes") == share
    assert menus == [["Ice Cubes (com.ice)", "Share Extension (com.ice)"]]
    # a new migration: the app itself, with no menu; the extension's scheme isn't offered as a grey row
    assert migrate_cli._variant(ice, tmp_path, None, "IceCubes", new=True) == app and len(menus) == 1
    # and its start names that migration, which --continue would take
    root = _ios_app(monkeypatch, tmp_path)
    xc = "ios/Weather.xcodeproj"
    monkeypatch.setattr(ios_project, "read", lambda r, marker, device="simulator": Project(r, (
        replace(app, module=xc), replace(share, module=xc)), "Ice Cubes"))
    ext = made("Cool_20261021-100000", project_dir=str(root), module=xc, variant="Share Extension", app_id="com.ice")
    code, out = migrate(root)
    assert code == 0 and migrate.runs[-1][0] != ext, out
    assert _said(out, "rules.new_beside", name=ext.name, command=f"harmonify migrate {ext.name}"), out


def test_codexs_fast_tier_is_asked_once_a_new_gpt_migration_is_to_start(tmp_path, monkeypatch, capsys):
    """The fast tier is asked once at a new GPT migration's start, never on a continue; while on, every start says so."""
    migrate = Harness(tmp_path, monkeypatch, capsys)
    monkeypatch.setattr(codex, "fast_probe", lambda: True)
    config.set_value("ai", "gpt")
    fast = t("start.fast.ask")
    root = project(tmp_path / "Cool")
    assert migrate(root)[0] == 0 and migrate.asked.count(fast) == 1  # new: asked once ("Not this time")
    m = migrate.runs[-1][0]
    migrate.asked.clear()
    assert migrate(root, "--continue")[0] == 0 and migrate.runs[-1][0] == m and fast not in migrate.asked  # never
    migrate.asked.clear()
    assert migrate(root)[0] == 0 and migrate.runs[-1][0] != m and migrate.asked.count(fast) == 1  # beside it: new
    migrate.asked.clear()
    config.set_value("gpt_fast", "on")
    code, out = migrate(root)
    assert re.search(r"Codex fast mode\s+On", re.sub(r"\x1b\[[0-9;]*m", "", out)) and fast not in migrate.asked
    # Codex updated to one without the tier: turned off once, said in place of the line, then nothing
    monkeypatch.setattr(codex, "fast_probe", functools.cache(FAST_PROBE.__wrapped__))
    monkeypatch.setattr(type(backend.get("gpt")), "program", lambda self: Path("/bin/codex"))
    monkeypatch.setattr(codex, "features_list", lambda program, env: {})
    code, out = migrate(root)
    assert t("start.fast.turned_off") in out and not re.search(r"Codex fast mode\s+On", re.sub(r"\x1b\[[0-9;]*m", "", out))
    assert config.get("gpt_fast")[0] == "off"
    code, out = migrate(root)
    assert t("start.fast.turned_off") not in out


def test_a_migration_keeps_its_ai(tmp_path, monkeypatch, capsys):
    """A migration keeps its AI, model and effort; a model the AI tool refused is all a continue replaces."""
    migrate = Harness(tmp_path, monkeypatch, capsys)
    monkeypatch.setitem(backend._LIVE, "claude", ENV_KEY)
    m = make("Cool_20261024-100000")
    layout.write_record(m, json.loads(m.record_file.read_text()) | {"run": NOW | {"model": "claude-retired-1"}})
    records.append(m, "run-end", sync=True, reason="model-unavailable", n=3)
    config.set_value("claude_model", "claude-next-2")
    settings = rules.current()
    assert rules.reconcile(m, layout.open(m.folder)[1], settings) == [
        f"{m.name} used the model claude-retired-1, which Claude Code can't use any more, so it continues with "
        "claude-next-2."]
    run = layout.open(m.folder)[1]["run"]
    assert (run["ai"], run["model"], run["effort"]) == ("claude", "claude-next-2", "medium")
    assert rules.reconcile(m, layout.open(m.folder)[1], settings) == []

    before = sorted(os.listdir(migrate.top))
    code, out = migrate(m.name, "--ai", "claude")  # its own AI: a plain continue (here up to the key question)
    assert f"Continuing {m.name}" in out and "ran on" not in out and layout.open(m.folder)[1]["run"]["ai"] == "claude"
    assert sorted(os.listdir(migrate.top)) == before


@pytest.mark.parametrize("ended,now,model", [
    ("cap", ("https://b.example.com/v1", "responses", "glm-new"), "glm-old"),  # a continue keeps its own service
    ("model-unavailable", ("https://a.example.com/v1", "responses", "glm-new"), "glm-new"),  # its name put right
    ("model-unavailable", ("https://b.example.com/v1", "responses", "glm-new"), "glm-old"),  # never another host
    ("model-unavailable", ("https://a.example.com/v2", "responses", "glm-new"), "glm-old"),  # nor another address
    ("model-unavailable", ("https://a.example.com/v1", "anthropic", "glm-new"), "glm-old"),  # nor another AI tool
])
def test_a_custom_migration_keeps_its_service(ended, now, model):
    """A custom service's continue keeps its address, format and model; an unknown model changes only on its host."""
    from harmonify.ai import custom

    run = {"ai": "custom", "login": "api_key", "model": "glm-old", "effort": "",
           "custom": {"url": "https://a.example.com/v1", "format": "responses", "key": False, "images": True}}
    m = make("Cool_20261024-100000")
    records.append(m, "run-end", sync=True, reason=ended, n=3)
    custom.save(custom.Service(*now), "")
    kept = rules.kept_ai(m, run)[0]
    service = backend.of({"run": kept}).service
    assert (kept["ai"], kept["model"]) == ("custom", model)
    assert (service.host, service.format, service.model) == ("a.example.com", "responses", model)
    assert rules.ai_change(run, dict(run)) is None  # the same service is no change to say
    keyed = run | {"custom": run["custom"] | {"key": True}}
    assert rules.ai_change(run, keyed) is None  # nor is a key added for it since
    said = [run | {"custom": run["custom"] | {"reported": level}} for level in ("low", "max")]
    assert rules.ai_change(*said) is None  # nor is another level the service reported at setup
    other = run | {"custom": run["custom"] | {"format": "anthropic"}}
    assert rules.ai_change(run, other) is not None  # another format on the same host and model is one
    moved = run | {"custom": run["custom"] | {"url": "https://b.example.com/v1"}}
    assert rules.ai_change(run, moved) is not None  # the same model's name on another host is one


def test_no_progress_offers_the_next_effort(tmp_path):
    from harmonify.migration.activity import State

    config.config_dir()
    m = make("Cool_20261024-120000")
    for effort, want in (("medium", "harmonify config claude_effort high, then"), ("max", None)):
        layout.write_record(m, json.loads(m.record_file.read_text()) | {"project": "/p/Cool",
                                                                        "run": NOW | {"effort": effort}})
        text = "\n".join(migrate_cli.end_screen(State(m), ("no-progress", "")))
        assert (want in text) if want else "higher effort" not in text, text


def test_a_continue_by_project_keeps_its_ai_and_says_so(tmp_path, monkeypatch, capsys):
    """Continuing by project takes --ai as the name form does and names a changed AI setting."""
    migrate = Harness(tmp_path, monkeypatch, capsys)
    root = project(tmp_path / "Cool")
    code, out = migrate(root, "--ai", "bogus")  # the argument's own why, never a settings fix
    assert code == 2 and "--ai can be one of:" in out and "config" not in out and not migrate.runs, out
    code, out = migrate(root, "--skip-existing")  # it goes with --into only
    assert code == 2 and not migrate.runs and not os.path.exists(migrate.top), out  # nothing made
    assert migrate(root)[0] == 0
    [(m, _)] = migrate.runs
    for change in (None, "app/src/main/java/Extra.kt"):  # unchanged, then a changed file: asked, continue
        if change:
            (root / change).parent.mkdir(parents=True, exist_ok=True)
            (root / change).write_text("class Extra")
        before = sorted(os.listdir(migrate.top))
        code, out = migrate(root, "--continue", "--ai", "claude")
        assert code == 0 and sorted(os.listdir(migrate.top)) == before and migrate.runs[-1][0] == m, out
        assert "ran on" not in out and layout.open(m.folder)[1]["run"]["ai"] == "claude", out
    # the customer signs Claude Code in with an environment key now: the continue says so, asks the danger question
    # (a kind change) and runs with the live kind, never the recorded subscription
    monkeypatch.setitem(backend._LIVE, "claude", ENV_KEY)
    migrate.answer, asked = True, len(migrate.asked)
    code, out = migrate(root, "--continue")
    assert code == 0 and migrate.runs[-1][0] == m
    assert "Last time: Claude (through Claude Code), claude-opus-5-5, effort medium. Now: Claude (through Claude " \
           "Code), an API key from your environment, ANTHROPIC_API_KEY, billed per use, claude-opus-5-5, effort " \
           "medium." in out, out
    assert t("ai.key_danger.ask") in migrate.asked[asked:]
    record = layout.open(m.folder)[1]
    assert record["run"]["login"] == "api_key_env" and record["key_ok"] == "claude:api_key_env"



def test_a_migrations_folder_inside_the_project_refuses_only_a_new_migration(tmp_path, monkeypatch, capsys):
    """A migrations folder inside the project refuses only a new migration; continuing by its folder goes on."""
    migrate = Harness(tmp_path, monkeypatch, capsys)
    root = project(tmp_path / "Cool")
    assert migrate(root)[0] == 0
    [(m, _)] = migrate.runs
    inside = root / "migrations"
    monkeypatch.setattr(config, "migrations_path", lambda: inside)  # the setting, or Windows' fixed folder
    config.private_dir(inside)  # made as harmonify makes it: private on Windows too
    (inside / "Other_20261115-100000").mkdir()  # harmonify's own there: never "your project changed"
    (inside / "Other_20261115-100000" / "record.json").write_text("{}")
    monkeypatch.setattr(terminal, "menu", lambda title, *a, **k: pytest.fail(f"asked: {title}"))

    code, out = migrate(root, "--continue")
    assert code == 0 and len(migrate.runs) == 2 and migrate.runs[-1][0] == m, out

    refused = t("migrate.contains_migrations" + (".windows" if os.name == "nt" else ""),
                folder=os.path.realpath(inside), path=os.path.realpath(root))
    menus = []
    monkeypatch.setattr(terminal, "menu", lambda title, options, **k: menus.append(title) or 1)  # "start a new one"
    for args, asked, change in (((root,), 0, None), ((root, "--continue"), 1, "app/src/main/java/Extra.kt")):
        if change:  # changed: asked, continue or new
            (root / change).write_text("class Extra")
        before, questions = sorted(os.listdir(root)), len(migrate.asked)  # refused before anything is asked
        code, out = migrate(*args)
        assert code == 1 and refused in out and len(migrate.runs) == 2 and len(menus) == asked, (args, out)
        assert sorted(os.listdir(root)) == before and m.folder.is_dir() and len(migrate.asked) == questions, args

    # a new one by default is refused before its app is asked for or its files are recorded
    two = _cool_with_wear(tmp_path / "Two")
    monkeypatch.setattr(config, "migrations_path", lambda: two / "migrations")
    monkeypatch.setattr(migrate_cli.android, "fingerprint", lambda *a, **k: pytest.fail("recorded"))
    code, out = migrate(two)
    assert code == 1 and "migrate.contains_migrations" not in out and len(menus) == 1 and len(migrate.runs) == 2, out
    assert t("migrate.contains_migrations" + (".windows" if os.name == "nt" else ""),
             folder=os.path.realpath(two / "migrations"), path=os.path.realpath(two)) in out, out


def test_a_continue_after_a_refused_model_says_only_what_it_keeps(tmp_path, monkeypatch, capsys):
    """After a refused model, the continue's line never says it keeps the refused one."""
    migrate = Harness(tmp_path, monkeypatch, capsys)
    root = project(tmp_path / "Cool")
    assert migrate(root)[0] == 0
    [(m, _)] = migrate.runs
    record = layout.open(m.folder)[1]
    layout.write_record(m, record | {"run": record["run"] | {"model": "claude-retired-1"}})
    records.append(m, "run-end", sync=True, reason="model-unavailable", n=1)
    config.set_value("claude_model", "claude-next-2")
    code, out = migrate(root, "--continue")
    assert code == 0 and migrate.runs[-1][0] == m
    assert "keeps the AI" not in out and "used the model claude-retired-1" in out and "claude-next-2" in out, out
    assert layout.open(m.folder)[1]["run"]["model"] == "claude-next-2"


AGC = "agc: Weather Service Kit: error 1011900001"


@pytest.mark.parametrize("reason, given, yes, starts, ended", [
    ("account: login", False, False, False, "done"), ("account: login", True, False, True, "done"),
    (AGC, False, False, False, "done"), (AGC, False, True, True, "done"),
    # an account given at the continue's question, with only AppGallery Connect rows: the ending forgets it only for
    # a finished migration; one that isn't (answered "fix now") keeps it in the store, as after a Ctrl+C there
    (AGC, True, False, False, "done"), (AGC, True, False, False, "stopped"),
    # finished, then a fix stopped inside its start left the build reopened: its original/ is the only copy, kept
    ("account: login", False, False, False, "reopened"),
    # a key's row is never opened by an account, given or not: the fix has nothing to do
    ("account: key: Maps API key: not given", True, False, False, "done")])
def test_a_fix_whose_answers_open_nothing_ends_before_its_run(tmp_path, monkeypatch, capsys, reason, given, yes,
                                                               starts, ended):
    """A fix whose answers open nothing ends with no record or round; an account or a yes opens rows and it runs."""
    from harmonify.migration import secrets
    from harmonify.migration.secrets import Account

    migrate = Harness(tmp_path, monkeypatch, capsys)
    assert migrate(project(tmp_path / "Cool"))[0] == 0
    [(m, _)] = migrate.runs
    records.append(m, "run-start", sync=True)
    records.append(m, "run-end", sync=True, reason="done" if ended == "reopened" else ended, n=1)
    monkeypatch.setattr(terminal, "menu", lambda title, options, **k: 1 if title == t("fix.unfinished", name=m.name)
                        else k["default"])  # not finished: fix its open features now
    record = layout.open(m.folder)[1]  # the test account question left unanswered: a continue asks it again
    built = {"done": {"android_build": {"outcome": "built", "variant": "debug"}},
             "reopened": {"android_build": {"outcome": "", "reopen": True}}}.get(ended, {})
    layout.write_record(m, record | {"answers": record["answers"] | {"test_account": "default"}} | built)
    if ended == "done":  # as the finish left it: a fix copies the project back before its questions
        files.remove_tree(m.data, "original")
    with features.edit(m.data) as d:
        features.verdict(d, [features.add(d, "Search", "list", 1)], "works", "", {}, 1)
        features.verdict(d, [features.add(d, "Sync", "list", 1)], "blocked", reason, {}, 1)
    monkeypatch.setattr(start, "ask_account", lambda provider: ("given", [Account("tester@example.com", "pw-secret")])
                        if given else ("none", []))
    monkeypatch.setattr(terminal, "confirm", lambda q, **k: yes and q == t("fix.setup_ask", names="Weather Service Kit"))
    code, out = migrate.fix(m.name)
    if starts:
        assert code == 0 and t("fix.started_one") in out and "1 open features" not in out, out
        assert {r["id"]: r["state"] for r in features.load(m.data)["rows"]} == {"L001": "works", "L002": "open"}
    else:
        assert code == 1 and t("migrate.fix_nothing", name=m.name) in out, out
        assert fix.last(m) is None and len(migrate.runs) == 1  # nothing recorded, no round
        assert bool(secrets.get_accounts(record["id"])) == (given and ended != "done")
        assert m.original.is_dir() == (ended != "done") and not (m.data / fix.COPY).exists()


def test_a_fix_finds_the_project_in_its_zip_as_the_start_did(tmp_path, monkeypatch):
    """A fix unpacks a migration's zip again and finds its project as the start did; a changed zip isn't it."""
    from harmonify.migration import source_platform

    monkeypatch.setattr(source_platform, "ios_host", lambda: True)
    (tmp_path / "ios/Weather/ios/Weather.xcodeproj").mkdir(parents=True)
    (tmp_path / "ios/Weather/ios/Weather/App.swift").parent.mkdir(parents=True)
    (tmp_path / "ios/Weather/ios/Weather/App.swift").write_text("@main struct App {}\n")
    assert migrate_cli._zip_root(tmp_path / "ios", {"source_platform": "ios"}) == tmp_path / "ios/Weather"
    assert migrate_cli._zip_root(tmp_path / "ios", {"source_platform": "android"}) is None
    root = project(tmp_path / "android/Cool")
    assert migrate_cli._zip_root(tmp_path / "android", {"source_platform": "android"}) == root
    project(tmp_path / "android/Other")
    assert migrate_cli._zip_root(tmp_path / "android", {"source_platform": "android"}) is None


def test_a_fix_can_run_on_another_ai(tmp_path, monkeypatch, capsys):
    """--ai runs a continue or fix on that AI with its model and effort, says so, keeps it, and asks consent first."""
    migrate = Harness(tmp_path, monkeypatch, capsys)
    root = project(tmp_path / "Cool")
    assert migrate(root)[0] == 0
    [(m, _)] = migrate.runs
    records.append(m, "run-start", sync=True, ai="claude")
    records.append(m, "run-end", sync=True, reason="done", n=1)
    with features.edit(m.data) as d:
        features.verdict(d, [features.add(d, "Search", "list", 1)], "works", "", {}, 1)
        features.verdict(d, [features.add(d, "Sync", "list", 1)], "blocked", "tool: none: too far", {}, 1)
    config.set_value("gpt_model", "gpt-test-1")

    # the new AI's company is asked first, never the migration's own; a "no" leaves the migration on its AI
    from harmonify import consent

    openai = consent.provider_of("gpt")
    data = json.loads(consent._file().read_text(encoding="utf-8"))
    del data["providers"][openai]
    consent._file().write_text(json.dumps(data), encoding="utf-8")
    asked = []
    with monkeypatch.context() as no:
        for ask in ("ask", "ask_merged"):
            no.setattr(consent, ask, lambda provider, *a, **k: asked.append((provider, a[0] if a else "merged")) and False)
        code, out = migrate.fix(m.name, "--ai", "gpt")
    assert code == 1 and asked == [(openai, "merged")] and layout.open(m.folder)[1]["run"]["ai"] == "claude", out
    assert fix.active(m) is None
    consent.record(openai, "consent")
    consent.record(openai, "ack")
    before = layout.open(m.folder)[1]["run"]
    code, out = migrate.fix(m.name, "--ai", "gpt")
    run = layout.open(m.folder)[1]["run"]
    assert code == 0 and (run["ai"], run["model"]) == ("gpt", "gpt-test-1"), out
    assert t("rules.reconcile_ai", name=m.name, old=rules.ai_words(before), new=rules.ai_words(run)) in out, out
    assert fix.active(m) is not None
    # from the customer's own AI service to GPT: the service goes, the signing choice stays
    record = layout.open(m.folder)[1]
    service = {"url": "https://a.example.com/v1", "format": "responses", "key": False, "images": True}
    layout.write_record(m, record | {"run": record["run"] | {"ai": "custom", "model": "glm-x", "effort": "",
                                                             "custom": service}})
    code, out = migrate.fix(m.name, "--ai", "gpt")
    run = layout.open(m.folder)[1]["run"]
    assert code == 0 and run["ai"] == "gpt" and "custom" not in run and run["signing"] == record["run"]["signing"], out

    records.append(m, "run-start", sync=True, ai="gpt")
    records.append(m, "run-end", sync=True, reason="stopped", n=2)
    code, out = migrate.fix(m.name, "--ai", "gpt")  # the AI it now has: no switch to say
    assert code == 0 and "ran on" not in out and layout.open(m.folder)[1]["run"]["ai"] == "gpt", out
    before = layout.open(m.folder)[1]["run"]
    code, out = migrate.fix(m.name, "--ai", "claude")  # a stopped fix goes on, back on Claude
    run = layout.open(m.folder)[1]["run"]
    assert code == 0 and run["ai"] == "claude", out
    assert t("rules.reconcile_ai", name=m.name, old=rules.ai_words(before), new=rules.ai_words(run)) in out, out

    # an unfinished migration: answering "Continue the migration" (the default) runs on the AI --ai names too
    assert migrate(project(tmp_path / "Other"))[0] == 0
    other = migrate.runs[-1][0]
    records.append(other, "run-start", sync=True, ai="claude")
    records.append(other, "run-end", sync=True, reason="stopped", n=1)
    with features.edit(other.data) as d:
        features.verdict(d, [features.add(d, "Search", "list", 1)], "blocked", "tool: none: too far", {}, 1)
    code, out = migrate.fix(other.name, "--ai", "gpt")
    assert code == 0 and migrate.asked[-1] == t("fix.unfinished", name=other.name) and fix.active(other) is None, out
    assert layout.open(other.folder)[1]["run"]["ai"] == "gpt", out

    # a run stopped before its feature list (a usage limit early on): --ai alone continues it on another AI, by name
    # or by its project, where a fix would find nothing to work on
    early = tmp_path / "Early"
    assert migrate(project(early))[0] == 0
    e = migrate.runs[-1][0]
    records.append(e, "run-start", sync=True, ai="claude")
    records.append(e, "run-end", sync=True, reason="stopped", n=1)
    before = layout.open(e.folder)[1]["run"]
    code, out = migrate(e.name, "--ai", "gpt")
    run = layout.open(e.folder)[1]["run"]
    assert code == 0 and run["ai"] == "gpt" and fix.active(e) is None, out
    assert t("rules.reconcile_ai", name=e.name, old=rules.ai_words(before), new=rules.ai_words(run)) in out, out
    records.append(e, "run-start", sync=True, ai="gpt")
    records.append(e, "run-end", sync=True, reason="stopped", n=2)
    code, out = migrate(str(early), "--continue", "--ai", "claude")
    assert code == 0 and migrate.runs[-1][0] == e and "ran on" in out, out
    assert layout.open(e.folder)[1]["run"]["ai"] == "claude", out
    # the project form asks the new company too, and a "no" keeps the migration on its AI
    data = json.loads(consent._file().read_text(encoding="utf-8"))
    del data["providers"][openai]
    consent._file().write_text(json.dumps(data), encoding="utf-8")
    asked.clear()
    records.append(e, "run-start", sync=True, ai="claude")
    records.append(e, "run-end", sync=True, reason="stopped", n=3)
    with monkeypatch.context() as no:
        for ask in ("ask", "ask_merged"):
            no.setattr(consent, ask, lambda provider, *a, **k: asked.append((provider, a[0] if a else "merged")) and False)
        code, out = migrate(str(early), "--continue", "--ai", "gpt")
    assert code == 1 and asked == [(openai, "merged")] and layout.open(e.folder)[1]["run"]["ai"] == "claude", out


def test_a_switch_bills_by_the_new_ais_login(tmp_path, monkeypatch, capsys):
    """After a switch, the billing line reads the new AI's login."""
    from harmonify import consent

    migrate = Harness(tmp_path, monkeypatch, capsys)
    assert migrate(project(tmp_path / "Cool"))[0] == 0
    m = migrate.runs[-1][0]
    record = layout.open(m.folder)[1]
    layout.write_record(m, record | {"run": record["run"] | {"login": "api_key"}})
    records.append(m, "run-start", sync=True, ai="claude")
    records.append(m, "run-end", sync=True, reason="stopped", n=1)
    monkeypatch.setitem(backend._LIVE, "gpt", backend.Login(True, "subscription"))
    for kind in ("consent", "ack"):
        consent.record(consent.provider_of("gpt"), kind)
    billed, run = [], agent_loop.run
    monkeypatch.setattr(agent_loop, "run", lambda *a, **k: billed.append(a[5].billing) or run(*a, **k))
    code, out = migrate(m.name, "--ai", "gpt")
    assert code == 0 and layout.open(m.folder)[1]["run"]["ai"] == "gpt" and billed == [""], (billed, out)


def test_a_switch_asks_again_for_the_service_settings_files_the_ai_may_read(tmp_path, monkeypatch, capsys):
    """A switch asks again for the service settings files for the new company; a no keeps the migration on its AI."""
    from harmonify import consent

    migrate = Harness(tmp_path, monkeypatch, capsys)
    for kind in ("consent", "ack"):
        consent.record(consent.provider_of("gpt"), kind)
    shared = project(tmp_path / "Shared")
    (shared / "app/google-services.json").write_text("{}")
    migrate.answer = True  # every question a yes: the service settings files are allowed
    assert migrate(shared)[0] == 0
    m = migrate.runs[-1][0]
    assert layout.open(m.folder)[1]["answers"]["service_configs"] == "allowed"
    assert (m.work / "source/app/google-services.json").is_file()
    records.append(m, "run-start", sync=True, ai="claude")
    records.append(m, "run-end", sync=True, reason="stopped", n=1)
    migrate.answer, migrate.asked[:] = False, []
    shown = []
    with monkeypatch.context() as no:
        no.setattr(terminal, "confirm", lambda q, **k: migrate.asked.append(q) or shown.append(k["answers"]) or False)
        code, out = migrate(m.name, "--ai", "gpt")
    assert code == 1 and migrate.asked == [t("start.service_ask")], (migrate.asked, out)
    assert shown == [(t("start.service_done.allowed"), t("start.service_done.not_switched"))]  # not "kept out of the copy"
    assert t("migrate.service_not_switched", name=m.name, provider=backend.get("gpt").provider,
             command=migrations.continue_command(m.folder)) in out, out
    assert layout.open(m.folder)[1]["run"]["ai"] == "claude"
    # a finished migration's fix: the command it gives does that fix, on the migration's own AI
    records.append(m, "run-start", sync=True, ai="claude")
    records.append(m, "run-end", sync=True, reason="done", n=2)
    with features.edit(m.data) as d:
        features.verdict(d, [features.add(d, "Sync", "list", 1)], "blocked", "tool: none: too far", {}, 2)
    code, out = migrate.fix(m.name, "--ai", "gpt")
    assert code == 1 and t("migrate.service_not_switched", name=m.name, provider=backend.get("gpt").provider,
                           command=f"harmonify chat {m.name}") in out, out
    migrate.answer, migrate.asked[:] = True, []
    code, out = migrate.fix(m.name, "--ai", "gpt")
    assert code == 0 and migrate.asked == [t("start.service_ask")] and layout.open(m.folder)[1]["run"]["ai"] == "gpt", out

    kept = project(tmp_path / "Kept")
    (kept / "app/google-services.json").write_text("{}")
    migrate.answer = False  # the files stay out of the AI's copy
    assert migrate(kept)[0] == 0
    k = migrate.runs[-1][0]
    records.append(k, "run-start", sync=True, ai="claude")
    records.append(k, "run-end", sync=True, reason="stopped", n=1)
    migrate.asked[:] = []
    code, out = migrate(k.name, "--ai", "gpt")
    assert code == 0 and t("start.service_ask") not in migrate.asked and layout.open(k.folder)[1]["run"]["ai"] == "gpt", out


def test_ai_on_a_finish_switches_only_when_the_code_check_is_left(monkeypatch):
    """--ai on a finish switches only when the code check is left; otherwise it is ignored and nothing is asked."""
    from harmonify.cli import start as start_questions
    from harmonify.migration import finish

    m = make("Cool_20261024-130000")
    layout.write_record(m, json.loads(m.record_file.read_text()) | {"run": NOW | {"tools_api": 21, "java_version": 17}})
    monkeypatch.setattr(rules, "tools_today", lambda: {"tools_version": "6.1.1", "tools_api": 23})
    config.set_value("gpt_model", "gpt-test-1")
    for step in ("install", "step8"):
        monkeypatch.setattr(finish, "pending", lambda m, step=step: finish.Pending(step, "done"))
        assert migrate_cli._switch_to(m.folder, "gpt") is None
    monkeypatch.setattr(finish, "pending", lambda m: finish.Pending("check", "done"))
    assert migrate_cli._switch_to(m.folder, "gpt") == "gpt" and migrate_cli._switch_to(m.folder, "claude") is None
    for name in ("_checks", "_danger", "_acknowledged"):
        monkeypatch.setattr(migrate_cli, name, lambda *a, **k: None)
    monkeypatch.setattr(start_questions, "finish_accounts", lambda m: [])
    before = layout.open(m.folder)[1]["run"]
    start = migrate_cli._opened(index.find(str(m.folder))[0], NOW, switch="gpt")
    assert layout.open(m.folder)[1]["run"]["ai"] == "claude"  # nothing written before the run lock
    lines = start[3]()
    run = layout.open(m.folder)[1]["run"]
    assert (run["ai"], run["model"]) == ("gpt", "gpt-test-1")
    assert (run["tools_api"], run["java_version"]) == (21, 17)  # nothing is rebuilt: the tools stay as recorded
    assert lines == [t("rules.reconcile_ai", name=m.name, old=rules.ai_words(before), new=rules.ai_words(run))]


def test_a_fix_sorts_the_reasons_written_before_kinds_before_it_asks(tmp_path, monkeypatch, capsys):
    """A fix sorts old account rows first, so the account question names only rows behind a login."""
    migrate = Harness(tmp_path, monkeypatch, capsys)
    root = project(tmp_path / "Cool")
    assert migrate(root)[0] == 0
    [(m, _)] = migrate.runs
    records.append(m, "run-start", sync=True, ai="claude")
    records.append(m, "run-end", sync=True, reason="done", n=1)
    with features.edit(m.data) as d:
        for name, reason in (("Sync", "account: needs a Google login"), ("Ads", "account: Ads slot IDs aren't given"),
                             ("Scroll", "tool: none: too far")):
            features.verdict(d, [features.add(d, name, "list", 1)], "blocked", reason, {}, 1)
    migrate.sorts = {"account: needs a Google login": "account: login: needs a Google login",
                     "account: Ads slot IDs aren't given": "account: key: Ads slot ID: not given"}
    code, out = migrate.fix(m.name)
    assert code == 0 and migrate.sorted == [m] and "need a test account to be checked: Sync\n" in out, out
    rec = fix.active(m)
    assert rec["skipped"] == ["L001", "L002"] and rec["reopened"] == ["L003"]  # no account given: the login waits too
    code, out = migrate.fix(m.name)  # the fix on continues: nothing sorted or asked again
    assert code == 0 and migrate.sorted == [m] and "need a test account" not in out


def test_chat_marks_the_migration_as_this_versions_and_works_on_all_that_is_open_after_the_sitting(
        tmp_path, monkeypatch, capsys):
    """Chat marks the record as this version's before its list opens; "work on everything still open" with a step
    waiting runs the sitting first, then everything still open."""
    from harmonify.migration import issues
    from harmonify.migration.activity import State

    migrate = Harness(tmp_path, monkeypatch, capsys)
    assert migrate(project(tmp_path / "Cool"))[0] == 0
    [(m, _)] = migrate.runs
    records.append(m, "run-start", sync=True, ai="claude")
    records.append(m, "run-end", sync=True, reason="done", n=1)
    with features.edit(m.data) as d:
        features.verdict(d, [features.add(d, "Scroll", "list", 1)], "blocked", "tool: none: too far", {}, 1)
        features.verdict(d, [features.add(d, "Theme", "list", 1)], "differs", "wrong colours", {}, 1)
    assert layout.open(m.folder)[1]["format"] == layout.OPEN_FORMAT

    def asked_with_a_step_waiting(m, app, **k):
        assert layout.open(m.folder)[1]["format"] == layout.FORMAT  # before anything can be typed on the list
        issues.ask(m, issues.take(m, ["L002"]), "do", words="match the colours")
        view = migrate_cli.issues_screen.View(m, State(m, app))
        view.auto = True
        return view

    def sitting(m, record, *a, **k):  # the sitting ends in order, as a finished run; the run after it is cut short
        Harness.run(migrate, m, record, *a, **k)
        if len(migrate.runs) > 2:
            return "cap", ""
        records.append(m, "run-start", sync=True)
        records.append(m, "run-end", sync=True, reason="done", n=1)
        return "done", ""

    monkeypatch.setattr(migrate_cli.issues_screen, "browse", asked_with_a_step_waiting)
    monkeypatch.setattr(agent_loop, "run", sitting)
    code, out = migrate.chat(m.name)
    assert layout.open(m.folder)[1]["format"] == layout.FORMAT
    assert len(migrate.runs) == 3 and fix.active(m).get("interactive") is not True, out  # the sitting, then the fix


def test_the_interactive_fix_sorts_the_reasons_before_its_list_when_the_ai_was_agreed_to(tmp_path, monkeypatch, capsys):
    """With the AI's company agreed to, the re-sort runs before the interactive list opens; else nothing runs."""
    from harmonify import consent

    migrate = Harness(tmp_path, monkeypatch, capsys)
    root = project(tmp_path / "Cool")
    assert migrate(root)[0] == 0
    [(m, _)] = migrate.runs
    records.append(m, "run-start", sync=True, ai="claude")
    records.append(m, "run-end", sync=True, reason="done", n=1)
    with features.edit(m.data) as d:
        features.verdict(d, [features.add(d, "Ads", "list", 1)], "blocked", "account: Ads slot IDs aren't given", {}, 1)
    migrate.sorts = {"account: Ads slot IDs aren't given": "account: key: Ads slot ID: not given"}
    seen = []
    monkeypatch.setattr(migrate_cli.issues_screen, "browse", lambda m, name, resumed=False: seen.append(
        features.load(m.data)["rows"][0]["reason"]))  # None: nothing changed, the command ends
    data = json.loads(consent._file().read_text(encoding="utf-8"))
    agreed = data["providers"].pop(consent.provider_of("claude"))
    consent._file().write_text(json.dumps(data), encoding="utf-8")
    assert migrate.chat(m.name)[0] == 0
    assert migrate.sorted == [] and seen == ["account: Ads slot IDs aren't given"]
    data["providers"][consent.provider_of("claude")] = agreed
    consent._file().write_text(json.dumps(data), encoding="utf-8")
    assert migrate.chat(m.name)[0] == 0
    assert migrate.sorted == [m] and seen[-1] == "account: key: Ads slot ID: not given"


def test_the_sort_before_the_interactive_list_asks_nothing_and_never_keeps_the_list_shut(tmp_path, monkeypatch, capsys):
    """The sort before the interactive list runs only on the migration's own AI when nothing would be asked,
    and never keeps the list shut."""
    from harmonify import consent

    migrate = Harness(tmp_path, monkeypatch, capsys)
    root = project(tmp_path / "Cool")
    assert migrate(root)[0] == 0
    [(m, _)] = migrate.runs
    records.append(m, "run-start", sync=True, ai="claude")
    records.append(m, "run-end", sync=True, reason="done", n=1)
    with features.edit(m.data) as d:
        features.verdict(d, [features.add(d, "Ads", "list", 1)], "blocked", "account: Ads slot IDs aren't given", {}, 1)
    migrate.sorts = {"account: Ads slot IDs aren't given": "account: key: Ads slot ID: not given"}
    opened = []
    monkeypatch.setattr(migrate_cli.issues_screen, "browse", lambda m, name, resumed=False: opened.append(
        features.load(m.data)["rows"][0]["reason"]))  # None: nothing changed, the command ends
    given = consent.given

    def unreadable(provider, which=None):
        raise config.ConfigError.keyed("ai.login_changed", tool="Claude Code", old="a subscription", new="an API key")

    from harmonify.ai import backend as ai_backend

    live = ai_backend.get("claude").live()  # a key login this migration never agreed to bill: the danger question
    monkeypatch.setitem(ai_backend._LIVE, "claude", ai_backend.Login(True, "api_key_env", source="env", name="KEY"))
    consent.record(consent.provider_of("claude"), "ack")  # acknowledged for this key login: only billing can stop it
    assert consent.given(consent.provider_of("claude"))
    assert migrate.chat(m.name)[0] == 0 and migrate.sorted == [] and len(opened) == 1
    monkeypatch.setitem(ai_backend._LIVE, "claude", live)
    consent.record(consent.provider_of("claude"), "ack")  # back on the subscription it was acknowledged for
    monkeypatch.setattr(consent, "given", unreadable)
    assert migrate.chat(m.name)[0] == 0 and migrate.sorted == [] and len(opened) == 2
    monkeypatch.setattr(consent, "given", given)
    # --ai to another AI: its consent and service files question come after the list, so no sort before it
    assert migrate.chat(m.name, "--ai", "gpt")[0] == 0 and migrate.sorted == [] and len(opened) == 3
    assert migrate.chat(m.name, "--ai", "claude")[0] == 0  # its own AI named again: sorted on it
    assert migrate.sorted == [m] and migrate.sorted_on == ["claude"] and opened[-1] == "account: key: Ads slot ID: not given"
    monkeypatch.setattr(consent, "given", unreadable)  # nothing left to sort: no check, the list opens from files
    assert migrate.chat(m.name)[0] == 0 and len(opened) == 5 and migrate.sorted == [m]
