"""A fix's start sorts the account rows written before kinds in one short session; an invalid answer changes nothing."""

import html
import json
import re

from harmonify import masking
from harmonify.migration import features, inventory, records, resort
from harmonify.migration.inventory import Inventory
from harmonify.report import render

from test_inventory import _Run
from test_records import mig
from test_translation import _tool

# the stand-in: answers each reason sent with SORTS[its words], or copies what it was sent out first
ANSWER = ("import json, shutil\nshutil.copy('RESORT-ROWS.json', '../sent.json')\n"
          "sent = json.load(open('RESORT-ROWS.json', encoding='utf-8'))['reasons']\n"
          "json.dump({{'reasons': [{{'id': r['id'], 'sort': {sorts}.get(r['reason'], '')}} for r in sent]}},"
          " open('answer.json', 'w', encoding='utf-8'))\n")
SORTS = {"needs a Google login": "account: login", "Huawei Ads slot IDs are not provided": "account: key: Ads slot ID",
         "pays with a real card": "real", "the push needs a server key": "account"}  # the last: no kind, refused


def _env(monkeypatch, tmp_path, script, rows):
    m = mig(tmp_path / "app")
    with features.edit(m.data) as d:
        for name, reason in rows:
            features.verdict(d, [features.add(d, name, "list", 1)], "blocked", reason, {}, 1)
    monkeypatch.setattr(inventory.ai, "get", lambda name: _tool(script))
    return m, Inventory(m, _Run(), "claude", "m", "medium")


ROWS = [("Sign in", "account: needs a Google login"), ("Sync", "account: needs a Google login"),
        ("Ads", "account: Huawei Ads slot IDs are not provided"), ("Pay", "account: pays with a real card"),
        ("Push", "account: the push needs a server key"), ("Feeds", "account: login: needs Feedbin"),
        ("Map", "account: key: MAPS_API_KEY: blank")]


def test_rows_written_before_kinds_get_todays_category_once(monkeypatch, tmp_path):
    m, inv = _env(monkeypatch, tmp_path, ANSWER.format(sorts=SORTS), ROWS)
    resort.run(m, inv)
    reasons = {r["name"]: r["reason"] for r in features.load(m.data)["rows"]}
    assert reasons == {"Sign in": "account: login: needs a Google login", "Sync": "account: login: needs a Google login",
                       "Ads": "account: key: Ads slot ID: Huawei Ads slot IDs are not provided",
                       "Pay": "real: pays with a real card",
                       "Push": "account: the push needs a server key",  # no valid answer: as it was, sent again
                       "Feeds": "account: login: needs Feedbin", "Map": "account: key: MAPS_API_KEY: blank"}
    sent = json.loads((m.data / "sent.json").read_text(encoding="utf-8"))["reasons"]
    assert sorted(r["reason"] for r in sent) == sorted(  # each reason once, the rows with a kind never
        ["needs a Google login", "Huawei Ads slot IDs are not provided", "pays with a real card",
         "the push needs a server key"])
    rec = [r for r in records.read(m) if r["type"] == "resort"]
    assert [(r["state"], r["sent"], r["sorted"]) for r in rec] == [("done", 4, 3)]
    assert "Google" not in json.dumps(rec)  # what was sorted is no record
    page = html.unescape(render.render(m))  # its time and tokens are in the report, as the translation's are
    assert re.search(r">Re-sort</td>", page) and render.RESORT_NOTE in page
    resort.run(m, inv)  # only the row with no valid answer is left: sent again, alone
    sent = json.loads((m.data / "sent.json").read_text(encoding="utf-8"))["reasons"]
    assert [r["reason"] for r in sent] == ["the push needs a server key"]
    with features.edit(m.data) as d:  # once every row has a kind, a fix starts no session
        features.verdict(d, ["L005"], "blocked", "account: key: server key: the push needs one", {}, 1)
    resort.run(m, inv)
    assert len(list(m.sessions.glob("resort-*.jsonl"))) == 2


def test_an_answer_keeps_only_a_category_of_today_for_a_reason_sent():
    sent = {"r1": "a", "r2": "b", "r3": "c", "r4": "d", "r5": "e", "r6": "f", "r7": "g", "r8": "h", "r9": "i"}
    raw = {"reasons": [{"id": "r1", "sort": "account: login"}, {"id": "r1", "sort": "real"},  # the first one counts
                       {"id": "r2", "sort": "account"}, {"id": "r3", "sort": "account: key"},  # no kind, no key name
                       {"id": "r4", "sort": "agc"}, {"id": "r5", "sort": "phone"},  # no service; not one of the six
                       {"id": "r6", "sort": "backend: " + "x" * 61}, {"id": "r7", "sort": 5},
                       {"id": "r8", "sort": "agc: Push Kit"}, {"id": "r9", "sort": "Other"}, {"id": "r0", "sort": "real"}]}
    assert resort.check(raw, sent) == {"r1": "account: login: a", "r8": "agc: Push Kit: h", "r9": "other: i"}
    extra = {"reasons": [{"id": i, "sort": s} for i, s in (  # only the category and its name: no words of its own
        ("r1", "real: as I think"), ("r2", "agc: Push Kit: switch it on"), ("r3", "account: key: K: more"),
        ("r4", "account: login: needs Google"), ("r5", "account: login"))]}
    assert resort.check(extra, sent | {"r5": "(no test account)"}) == {"r5": "account: login: (no test account)"}
    assert resort.check(None, sent) == resort.check({"reasons": "r1"}, sent) == {}
    # a kit only Huawei's system apps get is taken as named, never sent again: read as needing another service
    kit = {"reasons": [{"id": "r1", "sort": "agc: Weather Service Kit"}]}
    assert resort.check(kit, sent) == {"r1": "agc: Weather Service Kit: a"}
    assert features.system_only(resort.check(kit, sent)["r1"])


def test_a_failed_session_changes_nothing_and_a_secret_is_never_sent(monkeypatch, tmp_path):
    rows = [("Sign in", "account: needs a login with hunter2pass")]
    m, inv = _env(monkeypatch, tmp_path, "import shutil, sys\nshutil.copy('RESORT-ROWS.json', '../sent.json')\n"
                                         "sys.exit(1)\n", rows)
    before = (m.data / features.FILE).read_bytes()
    mask = masking.Mask()
    mask.add("secret.what.project", "hunter2pass", "project-withheld")
    with masking.activate(mask):
        resort.run(m, inv)
    assert "hunter2pass" not in (m.data / "sent.json").read_text(encoding="utf-8")
    assert (m.data / features.FILE).read_bytes() == before
    assert [r["state"] for r in records.read(m) if r["type"] == "resort"] == ["failed"]
    # answered: the row keeps its own words as saved, never as sent, and its last try says the same
    monkeypatch.setattr(inventory.ai, "get", lambda name: _tool(ANSWER.format(sorts={
        mask.text("needs a login with hunter2pass"): "account: login"})))
    with masking.activate(mask):
        resort.run(m, Inventory(m, _Run(), "claude", "m", "medium"))
    row = features.load(m.data)["rows"][0]
    assert row["reason"] == row["verdicts"][-1]["reason"] == "account: login: needs a login with hunter2pass"


def test_a_sort_rewrites_the_report_even_when_no_run_follows(monkeypatch, tmp_path):
    """A sort that leaves nothing to work on still writes the report with the rows' new words and its Re-sort row."""
    from harmonify import ai
    from harmonify.cli import migrate as migrate_cli
    from harmonify.system import processes

    class Units(_Run):  # a real Run needs a systemd user session on Linux, which CI runners don't have
        def open(self):
            pass

        def close(self):
            pass

    m, _ = _env(monkeypatch, tmp_path, ANSWER.format(sorts=SORTS), [])
    monkeypatch.setattr(processes, "Run", lambda work: Units())
    monkeypatch.setattr(migrate_cli, "build_mask", lambda *a: masking.Mask())  # no record or secrets in this stand-in
    monkeypatch.setattr(migrate_cli.layout, "open", lambda folder: (None, {}))
    b = ai.backend.get("claude")
    migrate_cli._resort(m, b, {}, None, None)
    assert not m.report.exists()  # nothing to sort
    with features.edit(m.data) as d:
        features.verdict(d, [features.add(d, "Sync", "list", 1)], "blocked", "account: needs a Google login", {}, 1)
    migrate_cli._resort(m, b, {}, None, None)
    page = html.unescape(m.report.read_text(encoding="utf-8"))
    assert "it needs a login" in page and "needs a Google login" in page  # the sorted row, in the report's words
    assert re.search(r">Re-sort</td>", page)
