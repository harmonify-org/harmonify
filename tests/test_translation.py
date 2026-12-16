import html
import json
import os
import re
import socket
import sys

import pytest

from harmonify.ai.claude_code import ClaudeCode
from harmonify import masking, messages
from harmonify.migration import agent_loop, features, inspection, inventory, layout, records, translation
from harmonify.migration.activity import State
from harmonify.migration.inventory import Inventory
from harmonify.report import render

from test_inventory import _Run
from test_records import mig
from test_report_facts import ACCOUNT, _feature_list, _inspected
from test_report_render import _before_round_1

# the stand-in AI tool: one answer file per batch, every text back as `zh` (an expression of `t`)
ANSWER = ("import json\nd = json.load(open('TRANSLATE-TEXTS.json', encoding='utf-8'))\n"
          "for b in d['batches']:\n"
          "    json.dump({{'texts': [{{'id': t['id'], 'zh': {zh}}} for t in b['texts']]}},"
          " open(f\"answer-{{b['batch']}}.json\", 'w', encoding='utf-8'))\n")
TRANSLATES = ANSWER.format(zh="'译:' + t['en']")


def _tool(script):
    class Tool(ClaudeCode):
        def prepare_round(self, m, kind="migrate"):
            pass

        def env(self, m, kind="migrate"):
            # SYSTEMROOT: without it a Windows child can't open a socket (WinError 10106)
            return {k: os.environ[k] for k in ("PATH", "SYSTEMROOT") if k in os.environ}

        def login_kind(self, m):
            return "subscription"

        def after_round(self, m, started, stream, kind="migrate", code=None):
            pass

        def inventory_command(self, m, model, effort, prompt, goal="", answers="", unit=""):
            assert not self.checking  # the code check's sandbox alone hides box.CHECK_HIDDEN
            return [sys.executable, "-c", script]

    return Tool()


def _env(monkeypatch, tmp_path, script, *, check="done", kind="new"):
    m = mig(tmp_path / "app")
    _feature_list(m, [("M1", "works", ""), ("M2", "blocked", ACCOUNT), ("detail", "differs", "no icon")],
                  mains=("Cart", "Login"), kind=kind)
    _inspected(m, check, {"L002": "matches"} if check == "done" else None,
               why="" if check == "done" else inspection.STOPPED)

    monkeypatch.setattr(inventory.ai, "get", lambda name: _tool(script))
    return m, Inventory(m, _Run(), "claude", "m", "medium")


def _page(monkeypatch, m, language="zh"):
    """The report as a user with `language` chosen gets it."""
    monkeypatch.setattr(messages, "language", lambda: language)
    return render.render(m)


def _english_left(copy):
    """What of the Chinese page is still English words, outside code and the AI's untranslated texts' places."""
    title = re.search(r"<title>(.*?)</title>", copy)[1]
    copy = copy[copy.index('<div class="wrap"'):]
    shown = html.unescape(re.sub(r"<code>.*?</code>|<[^>]+>", "\n", copy))
    labels = re.findall(r"<(?:h2|h3|dt|th|span class=\"chip[^\"]*\")[^>]*>([^<]+)<", copy)
    return (re.findall(r"[A-Za-z]{2,} [a-z]{2,}", shown) + ["<title>"] * ("Migration report" in title)
            + [x for x in labels if not re.search(r"[一-鿿]", x) and x != "AI"])


def test_an_answer_keeps_only_translations_of_the_texts_sent():
    sent = {"t1": "Cart", "t2": "Login", "t3": "Pay"}
    raw = {"texts": [{"id": ["t1"], "zh": "x"}, {"id": "t1", "zh": "\ud800"}, {"id": "t1", "zh": " 购物‮车\n"}, {"id": "t9", "zh": "x"},
                     {"id": "t2", "zh": "登" * 200}, {"id": "t3", "zh": 5}, {"id": "t1", "zh": "again"}]}
    # a bidi character can't reorder the shown line, and a lone surrogate can't be stored
    assert translation.check(raw, sent) == {"t1": "购物车"}
    assert translation.check(None, sent) == translation.check({"texts": "t1"}, sent) == {}


def test_the_ai_words_are_translated_once_and_shown_in_the_chinese_copy(monkeypatch, tmp_path):
    usage = {"type": "result", "num_turns": 2, "result": "ok", "modelUsage": {"opus": {
        "inputTokens": 7_000_000, "cacheCreationInputTokens": 0, "cacheReadInputTokens": 0, "outputTokens": 1_000_000}}}
    seen = "import shutil\nshutil.copy('TRANSLATE-TEXTS.json', '../sent.json')\n"
    m, inv = _env(monkeypatch, tmp_path, seen + TRANSLATES + f"print({json.dumps(json.dumps(usage))})\n")
    texts = render.ai_texts(m)
    assert {"Cart", "Login", "row 3", "does 3", "no icon"} <= set(texts)
    mask = masking.Mask()
    mask.add("secret.what.project", "does 3", "project-withheld")  # a secret value in the AI's words
    with masking.activate(mask):
        translation.run(m, inv, State(m))
    assert "does 3" not in (m.data / "sent.json").read_text(encoding="utf-8")  # never sent to the AI as it is
    en, zh = html.unescape(_page(monkeypatch, m, "en")), html.unescape(_page(monkeypatch, m))
    assert all(f"译:{t}" in zh for t in ("Cart", "Login", "row 3", "no icon")) and "译:" not in en
    assert "Cart" in en and 'class="untranslated"' not in zh
    assert "8.00\u00a0M" in en  # the hero's tokens are the translation's, the only session here
    rec = [r for r in records.read(m) if r["type"] == "translate"]
    assert [(r["state"], r["sent"], r["translated"]) for r in rec] == [("done", len(texts), len(texts))]
    translation.run(m, inv, State(m))  # nothing new to translate: no second session
    assert [p.name for p in m.sessions.glob("translate-*.jsonl")] == ["translate-1.jsonl"]


def test_a_fully_translated_report_has_no_english_left_in_its_chinese_copy(monkeypatch, tmp_path):
    # a stopped code check and a failed list pass: harmonify's own reasons, in its records
    m, inv = _env(monkeypatch, tmp_path, ANSWER.format(zh="'中文'"), check="stopped", kind="maker_failed")
    with features.edit(m.data) as d:
        d["list"]["maker"]["why"] = d["list"]["missing"]["why"] = "the list-maker failed"
        d["list"]["missing"]["state"] = "failed"
    translation.run(m, inv, State(m))
    zh = _page(monkeypatch, m)
    assert _english_left(zh) == [] and 'class="untranslated"' not in zh
    ios = mig(tmp_path / "ios")  # an iOS migration with nothing run yet
    layout.write_record(ios, {"format": layout.FORMAT, "id": "x", "app": "a", "created": "2026-10-24T10:00:00Z",
                              "source_platform": "ios"})
    assert _english_left(_page(monkeypatch, ios)) == []
    # the short report of a run stopped in the build fix, and of one stopped after it, before round 1
    for platform, outcome in (("android", ""), ("ios", ""), ("android", "built"), ("ios", "source-only")):
        early = mig(tmp_path / f"early-{platform}-{outcome}")
        _before_round_1(early, platform, outcome)
        records.append(early, "original-app", installed=True, clean=True)
        assert _english_left(_page(monkeypatch, early)) == [], (platform, outcome)


@pytest.mark.parametrize("made_in, chosen_now", [("zh", "en"), ("en", "zh")])
def test_the_report_is_in_the_migrations_own_language_only(monkeypatch, tmp_path, made_in, chosen_now):
    """The report is in the migration's own language only, whatever harmonify's language is now."""
    m, _ = _env(monkeypatch, tmp_path, "")
    layout.write_record(m, {"format": layout.FORMAT, "id": "x", "app": "a", "created": "2026-10-24T10:00:00Z",
                            "language": made_in})
    page = _page(monkeypatch, m, chosen_now)
    assert re.findall(r'<div class="wrap" lang="([^"]+)"', page) == [render.LANGS[made_in]]
    assert "Cart" in page and 'class="untranslated"' not in page


def test_harmonifys_own_code_check_reasons_are_in_a_chinese_migrations_report(monkeypatch, tmp_path):
    """In a Chinese migration's report, harmonify's own fixed texts among the AI's words are shown in Chinese."""
    from test_report_facts import _anchor, _anchors_json
    from harmonify.report import zh

    m = mig(tmp_path / "app")
    existing = f"{features.EXISTING}: the code check found it in the app as given"
    _feature_list(m, [("M1", "blocked", "phone: 无法断网"), ("M2", "blocked", existing), ("detail", "blocked", "phone: 无法断网"),
                      ("M1", "blocked", "other: not in the original app"),
                      ("M1", "blocked", "account: login (no test account)")], mains=("购物车", "登录"))
    _inspected(m, "done", {"L001": "can't tell", "L003": "can't tell", "L004": "can't tell"},
               how={"L001": inspection.NO_ANSWER, "L003": inspection.BAD_EVIDENCE, "L004": inspection.NO_SIDES})
    _anchors_json(m, 4)
    _anchor(m, {"L001": ["A001"]}, units=4, not_user_facing={"A002": "debug", "A003": "dead", "A004": "other:调试用的隐藏页面"})
    layout.write_record(m, {"format": layout.FORMAT, "id": "x", "app": "a", "created": "2026-10-24T10:00:00Z",
                            "language": "zh"})
    stored = (m.data / features.FILE).read_bytes()
    fixed = (inspection.NO_ANSWER, inspection.BAD_EVIDENCE, inspection.NO_SIDES, existing.partition(": ")[2],
             "not in the original app", "no test account")
    page = html.unescape(_page(monkeypatch, m, "en"))
    assert [t for t in fixed if t in page] == []
    assert [c for c in ("debug", "dead", "other:") if f'<div class="hn">{c}' in page] == []
    assert "调试用的隐藏页面" in page
    assert (m.data / features.FILE).read_bytes() == stored
    monkeypatch.setattr(messages, "language", lambda: "zh")  # the --fix screen's lines: the same lookup
    shown = translation.shown(m)
    assert [shown(t) for t in fixed] == [zh.TEXT[t] for t in fixed]


def test_without_a_translation_the_chinese_report_says_the_ai_words_are_its_own(monkeypatch, tmp_path):
    m, inv = _env(monkeypatch, tmp_path, "import sys\nsys.exit(1)\n")
    translation.run(m, inv, State(m))  # the session failed: recorded, never raised
    assert [r["state"] for r in records.read(m) if r["type"] == "translate"] == ["failed"]
    zh, en = _page(monkeypatch, m), _page(monkeypatch, m, "en")
    assert "Cart" in html.unescape(zh) and 'class="untranslated"' in zh and 'class="untranslated"' not in en


def test_a_session_that_changes_the_feature_list_is_put_back_and_discarded(monkeypatch, tmp_path):
    m, inv = _env(monkeypatch, tmp_path, "open('../features.json', 'w').write('{}')\n" + TRANSLATES)
    before = (m.data / "features.json").read_bytes()
    translation.run(m, inv, State(m))
    assert json.loads((m.data / "features.json").read_bytes()) == json.loads(before)
    assert [r["state"] for r in records.read(m) if r["type"] == "translate"] == ["discarded"]
    assert translation.stored(m) == {} and 'class="untranslated"' in _page(monkeypatch, m)


def test_the_batches_a_session_answered_are_kept_when_it_ends(monkeypatch, tmp_path):
    monkeypatch.setattr(translation, "BATCH", 2)
    first = TRANSLATES.replace("for b in d['batches']:", "for b in d['batches'][:1]:")
    m, inv = _env(monkeypatch, tmp_path, first)  # ends after its first batch
    translation.run(m, inv, State(m))
    assert len(translation.stored(m)) == 2 and 'class="untranslated"' in _page(monkeypatch, m)


@pytest.mark.parametrize("changes_list", [False, True])
def test_a_stop_during_the_session_ends_it_and_keeps_only_unchanged_answers(monkeypatch, tmp_path, changes_list):
    monkeypatch.setattr(translation, "BATCH", 2)
    rewrite = "open('../features.json', 'w').write('{}')\n" if changes_list else ""
    with socket.socket() as listening:
        listening.bind(("127.0.0.1", 0))
        listening.listen()
        listening.settimeout(60)  # a stand-in that never answers fails the test
        # batch 1 answered, said so, then the session waits until it is ended
        script = (TRANSLATES.replace("for b in d['batches']:", "for b in d['batches'][:1]:") + rewrite
                  + f"import socket\nsocket.create_connection(('127.0.0.1', {listening.getsockname()[1]})).recv(1)\n")
        m, inv = _env(monkeypatch, tmp_path, script)
        before = (m.data / "features.json").read_bytes()
        real, sessions = inventory.system.wait, []

        def wait(p, seconds):  # Ctrl+C while harmonify waits for the session, once it has answered
            if sessions:
                return real(p, seconds)
            sessions.extend((p, listening.accept()[0]))
            raise agent_loop.Stopped("stopped", "SIGINT")

        monkeypatch.setattr(inventory.system, "wait", wait)
        try:
            with pytest.raises(agent_loop.Stopped):
                translation.run(m, inv, State(m))
            assert sessions[0].poll() is not None  # the session ended with the stop
        finally:
            if sessions:
                sessions[1].close()
                if sessions[0].poll() is None:
                    sessions[0].kill()
                    sessions[0].wait()
    assert [r["state"] for r in records.read(m) if r["type"] == "translate"] == ["stopped"]
    assert (m.data / "features.json").read_bytes() == before
    assert len(translation.stored(m)) == (0 if changes_list else 2)


def test_a_list_a_killed_session_changed_is_put_back_by_recover(tmp_path):
    m = mig(tmp_path / "app")
    _feature_list(m, [("M1", "works", "")])
    _inspected(m, "done", {})  # the last final build, snapshot s1
    before = (m.data / "features.json").read_bytes()
    inspection.Guard(m, "s1", "translate")
    (m.data / "features.json").write_text("{}")  # then the process was killed
    inspection.recover(m)
    assert json.loads((m.data / "features.json").read_bytes()) == json.loads(before)
    assert [r["state"] for r in records.read(m) if r["type"] == "translate"] == ["discarded"]
    assert [r["state"] for r in records.read(m) if r["type"] == "inspect"] == ["done"]  # not the code check's


def test_a_list_the_code_check_left_changed_is_put_back_before_it_is_translated(monkeypatch, tmp_path):
    m, inv = _env(monkeypatch, tmp_path, TRANSLATES)
    before = json.loads((m.data / "features.json").read_bytes())
    inspection.Guard(m, "s1")  # the code check raised during its session, its list changed
    with features.edit(m.data) as d:
        d["rows"][0]["name"] = "changed by the code check"
    translation.run(m, inv, State(m))
    assert json.loads((m.data / "features.json").read_bytes()) == before
    assert [r["state"] for r in records.read(m) if r["type"] == "inspect"][-1] == "discarded"
    assert "changed by the code check" not in html.unescape(_page(monkeypatch, m))


def test_the_screens_show_the_ai_words_the_report_translated(monkeypatch, tmp_path):
    """With Chinese chosen, the screens show the AI's words through the report's translations, else as written."""
    from harmonify import messages
    from harmonify.cli import issues_screen, live, migrate

    m, inv = _env(monkeypatch, tmp_path, TRANSLATES)
    with features.edit(m.data) as d:
        i = features.add(d, "Push", "list", 1, {"expected": "pushes"}, main="M1")
        features.verdict(d, [i], "blocked", "agc: Push Kit: switch it on", {}, 1)
        j = features.add(d, "Alert", "list", 1, {"expected": "alerts"}, main="M1")
        features.verdict(d, [j], "works", "native: Dialog box -> Dialog", {}, 1)  # one side inside the other
        k = features.add(d, "Find", "list", 1, {"expected": "finds"}, main="M1")
        features.verdict(d, [k], "works", "better: finds as you type", {}, 1)
    _inspected(m, "done", {"L002": "missing"}, how={"L002": "no login screen"})  # the code check's own words
    translation.run(m, inv, State(m))
    rows = features.load(m.data)["rows"]
    blocked = next(r for r in rows if r["state"] == "blocked")
    monkeypatch.setattr(messages, "language", lambda: "zh")
    zh = translation.shown(m)
    assert migrate._row_names(m, rows).startswith("译:row 1, 译:row 2, 译:row 3, 译:Push, 译:Alert")
    assert migrate._waiting_names(m) == "译:Push Kit"  # the end screen's AppGallery Connect line
    asked = []
    monkeypatch.setattr(migrate.terminal, "confirm", lambda text, **k: asked.append(text))
    monkeypatch.setattr(migrate.layout, "open", lambda folder: (None, {}))  # a list made by hand: no record
    monkeypatch.setattr(migrate, "build_mask", lambda *a: masking.Mask())
    migrate._fix_asks(m, "claude", {"test_account": "none"}, None, None)
    assert "译:Push Kit" in asked[0]  # the --fix question whether they are set up
    assert zh("not the AI's words") == "not the AI's words"
    said = {r["name"]: translation.reason(zh, r) for r in rows}  # each part where it stands, as the report has them
    assert said["Alert"] == "native: 译:Dialog box -> 译:Dialog" and said["Find"] == "better: 译:finds as you type"
    assert said["Push"] == "译:Push Kit: 译:switch it on" and said["row 2"] == "译:needs a login"
    state = State(m, "Cool")
    state.recount()
    state.cursor = rows.index(blocked)
    page = "\n".join(live._feature_rows(state, 120, 40))
    assert "译:row 3" in page and "译:needs a login" in page
    view = issues_screen.View(m, State(m, "Cool"))
    shown = [e for e in view.entries(120) if e.row is not None and e.row["id"] == blocked["id"]]
    assert shown and "译:row 2" in shown[0].line
    thread = "\n".join(view.thread(shown[0], 120))
    assert "译:row 2" in thread and "译:needs a login" in thread and "译:no login screen" in thread
    (m.records / translation.FILE).write_text(json.dumps({"texts": {translation.key("row 1"): "新"}}), encoding="utf-8")
    assert translation.shown(m)("row 1") == "新"  # read again once the file changed
    monkeypatch.setattr(messages, "language", lambda: "en")
    assert migrate._row_names(m, rows).startswith("row 1, row 2, row 3, Push, Alert")
    assert translation.reason(translation.shown(m), blocked) == ACCOUNT
