import shutil

from harmonify.migration import agent_loop, layout, log
from harmonify.migration.app_identity import template_values_left

TEMPLATE = agent_loop.PKG / "templates/harmonyos-app"


def _set_identity(app):
    for f in ("AppScope/resources/base/element/string.json", "entry/src/main/resources/base/element/string.json"):
        p = app / f
        p.write_text(p.read_text().replace("HARMONIFY_SET_THIS", "Notes"))
    p = app / "AppScope/app.json5"
    p.write_text(p.read_text().replace('"versionCode": 0', '"versionCode": 152').replace('"0.0.0"', '"1.5.2"'))


def test_template_values_are_found_until_the_app_has_its_own(tmp_path):
    app = tmp_path / "migrated"
    shutil.copytree(TEMPLATE, app)
    assert len(template_values_left(app)) == 3
    _set_identity(app)
    assert template_values_left(app) == []
    (app / "entry/src/main/resources/base/element/string.json").unlink()  # moved strings: not a template value
    assert template_values_left(app) == []


def test_done_is_refused_while_template_values_are_left(tmp_path, monkeypatch):
    monkeypatch.setattr(agent_loop, "_finish_blocker", lambda m: "")
    m = layout.Migration(tmp_path)
    work = m.work
    shutil.copytree(TEMPLATE, work / "migrated")
    m.sessions.mkdir(parents=True)
    (work / "JOURNAL.md").write_text("DONE — every feature verified\n\n- list: verified on phone\n")
    with log.opened(m):
        assert not agent_loop._done(m)
    lines = (work / "JOURNAL.md").read_text().splitlines()
    assert lines[0].startswith("NOT DONE: still the template's: app name") and "versionCode" in lines[0]
    assert lines[2] == "- list: verified on phone"  # the agent's journal is kept
    assert "DONE refused" in (m.logs / "harmonify-001.log").read_text()
    _set_identity(work / "migrated")
    (work / "JOURNAL.md").write_text("DONE\n")
    assert agent_loop._done(m)


def test_done_refusal_survives_a_journal_that_cannot_be_rewritten(tmp_path, monkeypatch):
    m = layout.Migration(tmp_path)
    shutil.copytree(TEMPLATE, m.work / "migrated")
    m.sessions.mkdir(parents=True)
    (m.work / "JOURNAL.md").write_text("DONE\n")
    monkeypatch.setattr(agent_loop, "_finish_blocker", lambda m: "")
    monkeypatch.setattr(agent_loop, "_not_done", lambda *a: (_ for _ in ()).throw(OSError("disk full")))
    with log.opened(m):
        assert not agent_loop._done(m)
