import json
import re
import subprocess
import sys

import pytest

from harmonify.agent.hmfy import verdicts
from harmonify.migration import features


def test_duplicate_drop_rules():
    d = features.empty()
    f = features.add(d, "Search", "ai", 1)
    lst = features.add(d, "Search notes", "list", 1)
    assert (f, lst) == ("F001", "L001")
    with pytest.raises(ValueError, match="drop your own row"):  # the independent list is the canonical grain
        features.verdict(d, [lst], "dropped", f"duplicate of {f}", {}, 1)
    with pytest.raises(ValueError, match="F999"):
        features.verdict(d, [f], "dropped", "duplicate of F999", {}, 1)
    features.verdict(d, [f], "dropped", f"duplicate of {lst}", {}, 1)
    g = features.add(d, "Search again", "ai", 1)
    with pytest.raises(ValueError, match="dropped"):  # never a duplicate of a dropped row
        features.verdict(d, [g], "dropped", f"duplicate of {f}", {}, 1)
    with pytest.raises(ValueError):  # one unknown id: nothing changes
        features.verdict(d, [g, "L404"], "works", "", {}, 1)
    assert [r["state"] for r in d["rows"]] == ["dropped", "open", "open"]
    # PowerShell 5.1 splits "L001,F002" into two arguments: the same ids either way
    assert verdicts.split_ids(["L001,", "F002", "differs:", "a", "b"]) == (["L001", "F002"], ["differs:", "a", "b"])
    assert verdicts.split_ids(["L001,F002", "works"]) == (["L001", "F002"], ["works"])


def test_list_rows_leave_the_score_only_as_true_duplicates():
    d = features.empty()
    m1 = features.add(d, "Add", "list", 1, main="M1")
    det, det2 = features.add(d, "Toast", "list", 1), features.add(d, "Toast 2", "list", 1)
    f = features.add(d, "Mine", "ai", 1)
    for ids, reason in (([m1], f"duplicate of {det}"), ([det], "not needed")):
        with pytest.raises(ValueError):
            features.verdict(d, ids, "dropped", reason, {}, 1)
    features.verdict(d, [det2], "platform", "no haptics", {}, 1)
    with pytest.raises(ValueError, match="already had a differs result"):
        features.verdict(d, [det2], "dropped", f"duplicate of {det}", {}, 1)
    features.verdict(d, [det], "dropped", f"duplicate of {m1}", {}, 1)
    features.verdict(d, [f], "dropped", "not needed", {}, 1)
    assert features._row(d, m1)["main"] == "M1"


def test_parallel_writers_lose_nothing(tmp_path):
    code = ("import sys; from pathlib import Path; from harmonify.migration import features\n"
            "for i in range(25):\n"
            "    with features.edit(Path(sys.argv[1])) as d: features.add(d, sys.argv[2] + str(i), 'ai', 1)\n")
    ps = [subprocess.Popen([sys.executable, "-c", code, str(tmp_path), w]) for w in "ab"]
    assert [p.wait(120) for p in ps] == [0, 0]
    rows = features.load(tmp_path)["rows"]
    assert len(rows) == 50 and len({r["id"] for r in rows}) == 50


def test_a_damaged_list_starts_over(tmp_path):
    (tmp_path / features.FILE).write_text("{not json", encoding="utf-8")
    assert features.load(tmp_path) == features.empty()
    with features.edit(tmp_path) as d:
        features.add(d, "x", "ai", 1)
    assert (tmp_path / "features.json.bad").read_text(encoding="utf-8") == "{not json"
    assert [r["id"] for r in features.load(tmp_path)["rows"]] == ["F001"]
    (tmp_path / features.FILE).write_text(json.dumps({**features.empty(), "rows": [{"id": "F001", "name": "x"}]}),
                                          encoding="utf-8")
    assert features.load(tmp_path) == features.empty()  # valid JSON, a row without state: damaged too


def test_a_row_whose_main_is_not_text_counts_as_detail(tmp_path):
    from harmonify.migration import inspection

    d = features.empty()
    d["list"]["maker"]["state"] = "done"
    d["main"] = [{"id": "M1", "name": "Add", "source": "x", "path": "p"}]
    features.verdict(d, [features.add(d, "a", "list", 1, main="M1")], "works", "", {}, 1)
    features.verdict(d, [b := features.add(d, "b", "list", 1)], "blocked", "phone: no sim", {}, 1)
    d["rows"][1]["main"] = ["M1"]  # tampered: unhashable
    (tmp_path / features.FILE).write_text(json.dumps(d), encoding="utf-8")
    d = features.load(tmp_path)
    assert d["rows"][1]["main"] == "detail" and features.score(d, {}).main[0].rows == ("L001",)
    assert inspection.targets(d, "s").rest == [b]


def test_results_and_reopen():
    assert features.parse_result("differs: platform: no NFC") == ("platform", "no NFC")
    assert features.parse_result("blocked: needs login") == ("blocked", "needs login")
    # an AI writing Chinese types the full-width colon after a keyword; one in its own words stays
    assert features.parse_result("works：native：A -> B") == ("works", "native: A -> B")
    assert features.parse_result("blocked：tool：none：无法切换语言") == ("blocked", "tool: none: 无法切换语言")
    assert features.parse_result("blocked: phone: 原因：没有耳机") == ("blocked", "phone: 原因：没有耳机")
    # a service's or server's name may hold spaces and colons of its own: the first full-width colon after it cuts
    assert features.parse_result("blocked：agc：Map Kit：请开启：地图服务") == ("blocked", "agc: Map Kit: 请开启：地图服务")
    assert features.parse_result("blocked: backend: https://host:8443：无响应") == ("blocked", "backend: https://host:8443: 无响应")
    assert features.parse_result("blocked: agc: Map Kit: 原因：x") == ("blocked", "agc: Map Kit: 原因：x")
    key = features.parse_result("blocked：account：key：OAuth Client ID：请提供")
    assert key == ("blocked", "account: key: OAuth Client ID: 请提供")
    assert features.blocked_category(key[1], new=True) == ("account", "key")
    for bad in ("differs:", "maybe", "dropped"):
        with pytest.raises(ValueError):
            features.parse_result(bad)
    d = features.empty()
    f = features.add(d, "Search", "ai", 1)
    features.verdict(d, [f], "works", "", {}, 1)
    features.verdict(d, [f], "differs", "overlaps", {}, 2)
    assert d["rows"][0]["state"] == "differs" and d["rows"][0]["history"][-1]["reopened"] == "works"
    assert features.open_ids(d) == [f]
    features.verdict(d, [f], "works", "", {}, 3)
    # a fix run starting after round 3 counts a close only from its own rounds, so closing rows again is progress
    assert features.counted_ever(d) == {f} and features.counted_ever(d, since=3) == set()
    features.verdict(d, [f], "works", "", {}, 4)
    assert features.counted_ever(d, since=3) == {f}
    own = features.add(d, "Notes", "ai", 5)  # the customer's own HarmonyOS app already had it
    features.verdict(d, [own], *features.parse_result("works: existing: opened the note list"), {}, 5)
    assert d["rows"][1]["state"] == "works" and features.existing(d["rows"][1]) == "opened the note list"
    assert features.existing(d["rows"][0]) == ""
    features.verdict(d, [own], "works", "", {}, 6)  # closed again without the word: still the app's own
    assert features.existing(d["rows"][1]) == "opened the note list"
    features.verdict(d, [own], "differs", "the list is empty", {}, 7)
    features.verdict(d, [own], "works", "", {}, 8)  # reopened and closed: the migration's work now
    assert d["rows"][1]["state"] == "works" and features.existing(d["rows"][1]) == ""


def test_a_built_row_stays_open_and_counts_as_in_progress(tmp_path, monkeypatch, capsys):
    """`hmfy feature built` marks open rows as built and not checked yet, once the app was installed: they stay open
    for the finish and count as in progress, until a result takes over. A row with a result can't take the mark."""
    data = tmp_path / "harmonify-data"
    (data / "records").mkdir(parents=True)
    monkeypatch.setattr(verdicts, "DATA", data)
    with features.edit(data) as d:
        a, b, c = (features.add(d, name, "list", 1) for name in ("Search", "播放", "Share"))
        d["list"] = {p: {"state": "done", "why": "", "tries": 0, "rows": 3} for p in features.PASSES}
    with pytest.raises(SystemExit, match="no install"):
        verdicts.feature_cmd(["built", f"{a},{b}"])
    assert features.counts(features.load(data)) == (0, 0, 0, 3, 0)
    (data / "records" / "run.jsonl").write_text(json.dumps({"type": "install", "ok": True}), encoding="utf-8")
    verdicts.feature_cmd(["built", f"{a},{b} {a}"])  # comma or space, one id twice
    d = features.load(data)
    assert features.counts(d) == (0, 0, 2, 1, 0)
    assert features.open_ids(d) == [a, b, c] and features.ready(d).startswith("open")
    assert features.counted_ever(d) == set() and all(not r["verdicts"] for r in d["rows"])
    capsys.readouterr()
    verdicts.features_cmd(["all"])
    shown = {line.split()[0]: line for line in capsys.readouterr().out.splitlines()[1:]}
    assert "built" in shown[a] and "built" in shown[b] and "built" not in shown[c]
    # room for both rows in characters, for one in bytes (a Chinese character is 3): the rest are counted, not printed
    monkeypatch.setattr(verdicts, "BYTES", len(shown[a]) + len(shown[b]) + 2)
    verdicts.features_cmd(["all"])
    assert capsys.readouterr().out.splitlines()[1:] == [shown[a], "... 2 more: add TEXT to filter"]
    monkeypatch.undo()
    monkeypatch.setattr(verdicts, "DATA", data)
    with features.edit(data) as d:
        features.verdict(d, [a], "works", "", {}, 1)
    assert features.counts(features.load(data)) == (1, 0, 1, 1, 0)  # the result took over
    for bad in ("L999", "", "soon"):
        with pytest.raises(SystemExit, match="refused|usage"):
            verdicts.feature_cmd(["built", bad])
    assert verdicts._logged_args("feature", ["built", f"{a},{b}"]) == ["built", a, b]  # ids are no free text
    assert verdicts._logged_args("resource", ["close", "image/logo", "the key is hunter2"]) == ["close", "image/logo", "<text>"]
    assert verdicts._logged_args("resource", ["map", "icon/bird", "app.media.bird", "why"]) == \
        ["map", "icon/bird", "app.media.bird", "<text>"]


def test_works_needs_a_look_since_the_last_install():
    log = [{"cmd": "install", "phone": "harmonyos", "ok": True}]
    assert "HarmonyOS screen" in verdicts.works_refusal(log, original_installed=False)
    log.append({"cmd": "gestures", "args": ["tap 1 2"], "phone": "harmonyos", "ok": True})  # no burst: no look
    assert "HarmonyOS screen" in verdicts.works_refusal(log, original_installed=False)
    log.append({"cmd": "gestures", "args": ["--burst", "screenshots/g", "tap 1 2"], "phone": "harmonyos", "ok": True})
    assert verdicts.works_refusal(log, original_installed=False) is None
    assert "original" in verdicts.works_refusal(log, original_installed=True)
    log.append({"cmd": "src-ui", "phone": "android", "ok": True})
    assert verdicts.works_refusal(log, original_installed=True) is None
    # works: native: needs screenshots: a ui dump shows no icons or colours
    assert "doesn't have" in verdicts.works_refusal(log, original_installed=False, native=True)
    assert "original" in verdicts.works_refusal(log, original_installed=True, native=True)
    log.append({"cmd": "src-screenshot", "args": ["screenshots/s.png"], "phone": "android", "ok": True})
    assert verdicts.works_refusal(log, original_installed=True, native=True) is None
    rebuilt = [*log, {"cmd": "install", "ok": True}, {"cmd": "ui", "ok": True}, {"cmd": "src-ui", "ok": True}]
    assert "HarmonyOS screenshot" in verdicts.works_refusal(rebuilt, original_installed=True, native=True)
    log.append({"cmd": "verdict", "args": ["L001", "<text>"], "ok": True})  # the next one lists new commands: new looks
    assert "HarmonyOS screenshot" in verdicts.works_refusal(log, original_installed=True, native=True)
    one_side = [*log, {"cmd": "screenshot", "args": ["screenshots/b.png"], "ok": True}]
    assert "screenshot of the original" in verdicts.works_refusal(one_side, original_installed=True, native=True)
    assert verdicts.works_refusal(log, original_installed=True) is None
    ui_only = [{"cmd": "install", "phone": "harmonyos", "ok": True}, {"cmd": "ui", "phone": "harmonyos", "ok": True},
               {"cmd": "src-ui", "phone": "android", "ok": True}]
    assert "HarmonyOS screenshot" in verdicts.works_refusal(ui_only, original_installed=True, native=True)
    bursts = [ui_only[0], {"cmd": "gestures", "args": ["--burst", "g", "tap 1 2"], "ok": True},
              {"cmd": "src-gestures", "args": ["--burst", "g", "tap 1 2"], "ok": True}]
    assert verdicts.works_refusal(bursts, original_installed=True, native=True) is None
    log.append({"cmd": "install", "phone": "harmonyos", "ok": True})  # a new build needs a new look
    assert verdicts.works_refusal(log, original_installed=True) is not None
    assert "install" in verdicts.works_refusal([], original_installed=False)


def test_an_unreadable_list_never_drops_a_log_line(tmp_path, monkeypatch):
    data = tmp_path / "harmonify-data"
    (data / "records").mkdir(parents=True)
    (data / features.FILE).mkdir()  # reading it raises OSError
    monkeypatch.setattr(verdicts, "DATA", data)
    assert verdicts.log_command("install", [], [], True) == 0
    assert '"cmd": "install"' in (data / "records" / verdicts.LOG).read_text(encoding="utf-8")


def test_the_log_keeps_no_text_and_a_verdict_carries_its_evidence(tmp_path, monkeypatch, capsys):
    import json

    data = tmp_path / "harmonify-data"
    (data / "records").mkdir(parents=True)
    monkeypatch.setattr(verdicts, "DATA", data)
    with features.edit(data) as d:
        features.add(d, "Search", "list", 1)
        d["announce"] = 3
    run = [{"type": "run-start"}, {"type": "install", "ok": True, "hap": "ab" * 32, "n": 2, "built": "cd" * 32}]
    (data / "records" / "run.jsonl").write_text("\n".join(map(json.dumps, run)), encoding="utf-8")
    assert verdicts.log_command("type", ["5", "6", "hunter2"], [], True) == 3
    assert verdicts.log_command("screenshot", ["screenshots/a.png"], ["screenshots/a.png"], True) == 0
    log = [json.loads(x) for x in (data / "records" / "hmfy.jsonl").read_text(encoding="utf-8").splitlines()]
    assert log[0]["args"] == ["5", "6", "<text>"] and "hunter2" not in json.dumps(log) and "refused" not in log[1]
    assert features.load(data)["announce"] == 0
    verdicts.verdict_cmd(["L001,L001", "differs:", "x"])  # one id twice: one verdict
    v = features.load(data)["rows"][0]["verdicts"]
    assert len(v) == 1 and v[0]["hap"] == "ab" * 32 and v[0]["install_round"] == 2
    assert v[0]["built"] == "cd" * 32
    assert v[0]["commands"] == ["type 5 6 <text>", "screenshot screenshots/a.png"] and v[0]["phone_commands"] == 2
    verdicts.log_command("src-gestures", ["fingers 1 2 3 4 5 6 7 8"], [], False, refused=True)
    assert json.loads((data / "records" / "hmfy.jsonl").read_text(encoding="utf-8").splitlines()[-1])["refused"] == "fingers"
    verdicts.log_command("verdict", ["L001", "x"], [], True)
    verdicts.verdict_cmd(["L001", "differs: y"])
    assert features.load(data)["rows"][0]["verdicts"][1]["commands"] == []
    capsys.readouterr()
    verdicts.features_cmd(["all"])
    shown = capsys.readouterr().out
    assert "round 0 differs: x\nround 0 differs: y\n" in shown
    assert '"hap"' not in shown and '"commands"' not in shown  # the audit fields stay in features.json
    with pytest.raises(SystemExit, match="no install"):
        verdicts.verdict_cmd(["L001", "works"])
    native = "works: native: Android AlertDialog -> HarmonyOS AlertDialog"
    for cmd in ("install", "ui", "src-ui"):
        verdicts.log_command(cmd, [], [], True)
    with pytest.raises(SystemExit, match="doesn't have"):
        verdicts.verdict_cmd(["L001", native])
    verdicts.log_command("verdict", ["L001", native], [], False)  # a refusal is logged and leaves the window open
    run.insert(1, {"type": "original-app", "installed": True})
    (data / "records" / "run.jsonl").write_text("\n".join(map(json.dumps, run)), encoding="utf-8")
    with pytest.raises(SystemExit, match="HarmonyOS screenshot"):
        verdicts.verdict_cmd(["L001", native])
    verdicts.log_command("verdict", ["L001", native], [], False)
    work = tmp_path / "work"
    monkeypatch.setattr("harmonify.agent.hmfy.settings.WORK", work)
    (work / "screenshots").mkdir(parents=True)
    for name, text in (("a.png", "old"), ("s.png", "orig")):
        (work / "screenshots" / name).write_text(text, encoding="utf-8")
    verdicts.log_command("screenshot", ["screenshots/a.png"], ["screenshots/a.png"], True)
    verdicts.log_command("src-screenshot", ["screenshots/s.png"], ["screenshots/s.png"], True)
    (work / "screenshots" / "a.png").write_text("harmony", encoding="utf-8")  # retaken under the same name
    verdicts.log_command("screenshot", ["screenshots/a.png"], ["screenshots/a.png"], True)
    for _ in range(verdicts.MAX_COMMANDS):  # a long check after the screenshots keeps them in the evidence
        verdicts.log_command("ui", [], [], True)
    with pytest.raises(SystemExit, match="names both"):  # a retry after a refused form still finds the screenshots
        verdicts.verdict_cmd(["L001", "works: native: AlertDialog"])
    verdicts.log_command("verdict", ["L001", "works: native: AlertDialog"], [], False)
    verdicts.verdict_cmd(["L001", native])
    row = features.load(data)["rows"][0]
    assert row["state"] == "works"
    assert row["verdicts"][-1]["commands"][:2] == ["src-screenshot screenshots/s.png", "screenshot screenshots/a.png"]
    # the evidence keeps its own copies, so a later screenshot under the same name can't replace them
    shots = row["verdicts"][-1]["shots"]
    assert shots == ["screenshots/native/L001-harmonyos-1.png", "screenshots/native/L001-harmonyos-2.png",
                     "screenshots/native/L001-android-1.png"]
    (work / "screenshots" / "a.png").write_text("next row", encoding="utf-8")
    # the first a.png was overwritten before the verdict: its copy is the file as it was then
    assert [(work / s).read_text(encoding="utf-8") for s in shots] == ["harmony", "harmony", "orig"]
    assert "shots" not in row["verdicts"][0]  # only a native verdict keeps copies
    monkeypatch.setattr(verdicts, "DATA", tmp_path / "elsewhere")  # not a migration: no log, no file
    assert verdicts.log_command("ui", [], [], True) == 0 and not (tmp_path / "elsewhere").exists()


@pytest.mark.symlinks
def test_a_native_verdicts_copies_never_go_through_a_link_nor_over_an_earlier_copy(tmp_path, monkeypatch):
    work, secret = tmp_path / "work", tmp_path / "secret.png"
    monkeypatch.setattr("harmonify.agent.hmfy.settings.WORK", work)
    (work / "screenshots").mkdir(parents=True)
    secret.write_bytes(b"hidden")
    (work / "screenshots/a.png").write_bytes(b"harmony")
    (work / "screenshots/s.png").write_bytes(b"orig")
    log = [{"cmd": "screenshot", "ok": True, "files": ["screenshots/a.png"]},
           {"cmd": "src-screenshot", "ok": True, "files": ["screenshots/s.png"]}]
    first = verdicts.keep_native_shots(log, ["L001", "L002"])
    assert first == ["screenshots/native/L001-harmonyos-1.png", "screenshots/native/L001-android-1.png"]
    (work / "screenshots/a.png").write_bytes(b"reopened")
    second = verdicts.keep_native_shots(log, ["L001"])  # a reopened row's second verdict
    assert second == ["screenshots/native/L001-harmonyos-2.png", "screenshots/native/L001-android-2.png"]
    assert (work / first[0]).read_bytes() == b"harmony"
    (work / "screenshots/a.png").write_bytes(b"x" * (11 << 20))  # an uncompressed screencap past put-file's 10 MB
    assert (work / verdicts.keep_native_shots(log, ["L006"])[0]).stat().st_size == 11 << 20
    (work / "screenshots/a.png").unlink()
    (work / "screenshots/a.png").symlink_to(secret)  # a file the sandbox hides
    with pytest.raises(SystemExit, match="is gone or not a plain file"):
        verdicts.keep_native_shots(log, ["L003"])
    (work / "screenshots/a.png").unlink()
    (work / "screenshots/a.png").write_bytes(b"agent text")
    (work / "screenshots/native/L004-harmonyos-1.png").symlink_to(secret)  # planted over the copy's name
    assert verdicts.keep_native_shots(log, ["L004"])[0] == "screenshots/native/L004-harmonyos-2.png"
    (work / "screenshots/native").rename(work / "kept")
    (work / "screenshots/native").symlink_to(tmp_path / "elsewhere", target_is_directory=True)
    with pytest.raises(SystemExit, match="can't be written"):
        verdicts.keep_native_shots(log, ["L005"])
    assert secret.read_bytes() == b"hidden" and not (tmp_path / "elsewhere").exists()
    assert not any(b"hidden" in p.read_bytes() for p in (work / "kept").iterdir() if not p.is_symlink())


@pytest.mark.parametrize("reason,want", [
    ("tool: put-file: names", ("tool", "put-file")), ("tool: none: no vibration dump", ("tool", "none")),
    ("phone: no Basque", ("phone", "")), ("account: login (no test account)", ("account", "login")),
    ("account: login", ("account", "login")), ("account: Login: needs Google sign-in", ("account", "login")),
    ("account: key: MAPS_API_KEY: the map stays blank", ("account", "key")),
    ("account: needs a login", ("account", "")),  # written before kinds, still read as account
    ("release", ("release", "")), ("failure: export to a full disk", ("failure", "")), ("other: x", ("other", "")),
    ("real: sends an SMS code to a real phone", ("real", "")),
    ("agc: Weather Service Kit: error 1011900001", ("agc", "")), ("backend: purchase server: no endpoint", ("backend", ""))])
def test_blocked_category_parses(reason, want):
    assert features.blocked_category(reason) == want


@pytest.mark.parametrize("bad", ["login", "tool: put-file", "phone:", "failure:", "nope: x", "tool: Put File: x",
                                 "agc: capability not configured", "agc: Weather Service Kit:", "agc: : x",
                                 "backend: " + "x" * 61 + ": why"])
def test_blocked_category_refuses(bad):
    with pytest.raises(ValueError, match="needs a category"):
        features.blocked_category(bad)


@pytest.mark.parametrize("bad", ["account: needs a login", "account: logins", "account: login-gated: x",
                                 "account: keystore: x", "account: key: Maps", "account: key: : x", "account",
                                 "account: key: " + "x" * 61 + ": why"])
def test_a_new_account_reason_names_its_kind(bad):
    """A new `account` block says whether it waits for a login or a key; one written before kinds is still read."""
    with pytest.raises(ValueError, match="needs a category"):
        features.blocked_category(bad, new=True)
    for good in ("account: login", "account: login (no test account)", "account: key: Ads slot ID: none given"):
        assert features.blocked_category(good, new=True)[0] == "account"


def test_a_block_names_what_it_waits_for():
    """An `agc` or `backend` block names the service or server before its why; no other reason has a name."""
    reason = "agc: Weather Service Kit: error 1011900001: Capability is not configured"
    assert features.blocked_name(reason) == "Weather Service Kit"
    assert features.blocked_why(reason) == "error 1011900001: Capability is not configured"
    server = "backend: https://api.example.com:8443/v1: returns 404"  # a server's own colons stay in its name
    assert features.blocked_category(server) == ("backend", "")
    assert (features.blocked_name(server), features.blocked_why(server)) == ("https://api.example.com:8443/v1", "returns 404")
    for other in ("account: IAP: not configured", "tool: put-file: names", "login", "account: login: needs Feedbin"):
        assert features.blocked_name(other) == ""
    key = "account: key: Huawei Ads slot ID: the banner stays empty"  # a key is named like a service
    assert (features.blocked_name(key), features.blocked_why(key)) == ("Huawei Ads slot ID", "the banner stays empty")
    assert features.blocked_why("account: login: needs Feedbin") == "needs Feedbin"
    assert features.blocked_why("account: login (no test account)") == "no test account"
    assert features.blocked_why("account: IAP: not configured") == "IAP: not configured"  # before kinds: all words


def _blocked_setup(tmp_path, monkeypatch, log, original=True, built=True):
    """`original`: the run installed the original app (without it no src- command blocks a row). `built`: the row
    carries `hmfy feature built`'s mark (a block needs it)."""
    data = tmp_path / "harmonify-data"
    (data / "records").mkdir(parents=True)
    monkeypatch.setattr(verdicts, "DATA", data)
    with features.edit(data) as d:
        features.add(d, "Search", "list", 1)
        if built:
            features.built(d, ["L001"], 1)
    runs = [{"t": "2026-10-29T10:00:00Z", "type": "run-start"},
            *([{"t": "2026-10-29T10:00:00Z", "type": "original-app", "installed": True}] if original else [])]
    (data / "records" / "run.jsonl").write_text("\n".join(map(json.dumps, runs)), encoding="utf-8")
    (data / "records" / verdicts.LOG).write_text("".join(json.dumps(e) + "\n" for e in log), encoding="utf-8")
    return data


@pytest.mark.parametrize("command", ["src-launch", "src-ui"])
def test_no_src_command_blocks_a_row_in_a_run_without_the_original_app(command, tmp_path, monkeypatch):
    """A run that compares with the source code only refuses every src- command, so the refusal is no reason
    to block: the row is checked on the HarmonyOS phone against the source code. With the original, as before."""
    refused = {"t": "2026-10-29T10:00:01.000Z", "cmd": command, "args": [], "phone": "android", "ok": False}
    data = _blocked_setup(tmp_path, monkeypatch, [refused], original=False)
    reason = f"blocked: tool: {command}: this run has no iOS Simulator"
    with pytest.raises(SystemExit, match="^refused"):
        verdicts.verdict_cmd(["L001", reason])
    assert features.load(data)["rows"][0]["state"] == "open"
    verdicts.verdict_cmd(["L001", "blocked: phone: the phones lack NFC"])  # what the HarmonyOS phone can't check either still blocks
    data = _blocked_setup(tmp_path / "with", monkeypatch, [refused])
    verdicts.verdict_cmd(["L001", reason])
    assert features.load(data)["rows"][0]["state"] == "blocked"


def test_a_tool_reason_needs_that_command_this_run(tmp_path, monkeypatch):
    before = {"t": "2026-10-29T09:59:59.900Z", "cmd": "put-file", "ok": False}  # the run before this one
    data = _blocked_setup(tmp_path, monkeypatch, [before])
    with pytest.raises(SystemExit, match="wasn't run this run.*blocked: failure: <why>"):  # its own category
        verdicts.verdict_cmd(["L001", "blocked: tool: put-file: x"])
    with pytest.raises(SystemExit, match="needs a category"):
        verdicts.verdict_cmd(["L001", "blocked: no category"])
    with pytest.raises(SystemExit, match="needs a category"):  # a login or a key, never just "account"
        verdicts.verdict_cmd(["L001", "blocked: account: needs a login"])
    assert features.blocked_category("existing: x")[0] == "existing"  # harmonify's own: never the agent's
    with pytest.raises(SystemExit, match="^refused"):
        verdicts.verdict_cmd(["L001", "blocked: existing: it is there"])
    assert features.load(data)["rows"][0]["state"] == "open"
    verdicts.verdict_cmd(["L001", "blocked: failure: no full disk on the phones"])  # never needs a command first
    verdicts.verdict_cmd(["L001", "blocked: tool: none: x"])
    with open(data / "records" / verdicts.LOG, "a", encoding="utf-8") as f:
        f.write(json.dumps({"t": "2026-10-29T10:00:00.400Z", "cmd": "put-file", "ok": False}) + "\n")
    verdicts.verdict_cmd(["L001", "blocked: tool: put-file: x"])
    assert features.load(data)["rows"][0]["reason"] == "tool: put-file: x"


def test_an_account_reason_needs_a_test_account_typed_this_run(tmp_path, monkeypatch):
    """`blocked: account: login` waits for a test account typed this run; a key row doesn't."""
    before = {"t": "2026-10-29T09:59:59.900Z", "cmd": "type-account", "ok": True}  # the run before this one
    data = _blocked_setup(tmp_path, monkeypatch, [before])
    with pytest.raises(SystemExit, match="^refused: run hmfy type-account"):
        verdicts.verdict_cmd(["L001", "blocked: account: login (no test account)"])
    assert features.load(data)["rows"][0]["state"] == "open"
    key = _blocked_setup(tmp_path / "key", monkeypatch, [before])  # a key row, where no test account helps
    verdicts.verdict_cmd(["L001", "blocked: account: key: MAPS_API_KEY: the map stays blank"])
    assert features.load(key)["rows"][0]["state"] == "blocked"
    data = _blocked_setup(tmp_path / "login", monkeypatch, [before])
    with open(data / "records" / verdicts.LOG, "a", encoding="utf-8") as f:
        f.write(json.dumps({"t": "2026-10-29T10:00:00.400Z", "cmd": "src-type-account", "ok": False}) + "\n")
    verdicts.verdict_cmd(["L001", "blocked: account: login (no test account)"])
    assert features.load(data)["rows"][0]["reason"] == "account: login (no test account)"


def test_a_row_is_blocked_only_once_it_is_built(tmp_path, monkeypatch):
    """`blocked` means built but not checkable here, so a row needs `hmfy feature built`'s mark before it can be
    blocked; the mark stays, so blocking it again needs none."""
    typed = {"t": "2026-10-29T10:00:00.400Z", "cmd": "type-account", "ok": True}  # account rows need it
    data = _blocked_setup(tmp_path, monkeypatch, [typed], built=False)
    for reason in ("blocked: account: login (no test account)", "blocked: release", "blocked: agc: Map Kit: off"):
        with pytest.raises(SystemExit, match="^refused"):
            verdicts.verdict_cmd(["L001", reason])
    assert features.load(data)["rows"][0]["state"] == "open"
    verdicts.verdict_cmd(["L001", "blocked: other: not in the original app"])
    assert features.load(data)["rows"][0]["state"] == "blocked"
    with features.edit(data) as d:  # a row with a result (a --fix checks it again) takes the mark, and can be blocked
        features.add(d, "Toast", "list", 1)
        features.verdict(d, ["L002"], "works", "", {}, 1)
        features.built(d, ["L002"], 2)
    _logged(data, {"t": "2026-10-29T10:00:02.000Z", "cmd": "ui", "args": [], "phone": "harmonyos", "ok": True})
    verdicts.verdict_cmd(["L002", "blocked: account: login: a second account"])
    assert features.load(data)["rows"][1]["state"] == "blocked"
    data = _blocked_setup(tmp_path / "built", monkeypatch, [typed])
    verdicts.verdict_cmd(["L001", "blocked: account: login (no test account)"])
    verdicts.verdict_cmd(["L001", "blocked: account: login: a second account"])  # a new one has its kind
    assert features.load(data)["rows"][0]["reason"] == "account: login: a second account"


def test_blocked_reasons_counts_categories_and_older():
    rows = [{"state": "blocked", "reason": r} for r in
            ("tool: put-file: a", "tool: put-file: b", "tool: none: c", "phone: d", "release", "failure: save fails",
             "existing: found in the app as given", "login (no test account)", "account: key: Maps key: blank",
             "account: needs a login")]
    rows.append({"state": "works", "reason": ""})
    log = [{"phone": "android", "ok": False, "args": ["fingers 1 2 3 4 5 6 7 8"], "refused": "fingers"},
           {"phone": "android", "ok": True, "args": ["tap 1 2"]},
           {"phone": "android", "ok": False, "args": ["burst", "screenshots/fingers"]},
           {"phone": "android", "ok": False, "args": ["tap 1 2; fingers 1 2 3 4 5 6 7 8"], "refused": "fingers"},
           {"phone": "android", "ok": False, "args": ["fingers 1 2 3 4 5 6 7 8"]},  # the emulator failed: no refusal
           {"phone": "android", "ok": False}]
    got = features.blocked_reasons(rows, log)
    assert got["tool"] == 3 and got["commands"] == {"put-file": 2, "none": 1}  # a key is no command
    assert got["account"] == 2  # a key's, and one written before kinds
    assert got["phone"] == 1 and got["release"] == 1 and got["older"] == 1 and got["android_fingers_refused"] == 2
    assert got["failure"] == 1  # a failure case is never a gap in harmonify's commands
    assert got["existing"] == 1  # already in the customer's app, by the code check


def _prescribed():
    from harmonify.migration import hap_install, relay

    return [(relay.UNPROVEN.format(why="x"), "src-fresh", []), (relay.NO_LOWER, "install", ["--as-update"]),
            (hap_install.NOT_CLEARED.format(command="fresh"), "fresh", []),
            (hap_install.NOT_CLEARED.format(command="install"), "install", ["--as-update"])]


@pytest.mark.parametrize("text,cmd,args", _prescribed())
def test_every_prescribed_tool_text_passes_after_its_own_command(text, cmd, args, tmp_path, monkeypatch):
    """A text that tells the AI to write `blocked: tool: <command>: ...` names the command the AI ran to get it: the
    verdict it prescribes passes the "tried this run" check with only that command in the log."""
    data = _blocked_setup(tmp_path, monkeypatch, [{"t": "2026-10-29T10:00:01.000Z", "cmd": cmd, "args": args,
                                                    "ok": False}])
    reason = text[text.index("blocked: "):].split('"')[0]
    verdicts.verdict_cmd(["L001", reason])
    assert features.load(data)["rows"][0]["state"] == "blocked"


@pytest.mark.parametrize("platform", ["android", "ios"])
def test_goal_md_blocked_texts_name_a_category(platform):
    from pathlib import Path

    from harmonify import agent
    from harmonify.migration import source_platform

    goal = source_platform.fill((Path(agent.__file__).parent / "goal.md").read_text(encoding="utf-8"), platform)
    texts = re.findall(r'"blocked: ([^"]*)"', goal)
    assert len(texts) >= 7
    for t in texts:
        features.blocked_category(t)
    for t in re.findall(r'"works: native: ([^"]*)"', goal):  # the report splits its stock parts at the arrow
        assert t.count("->") == 1, t


def test_tampered_anchors_read_as_none(tmp_path):
    from harmonify.migration import inventory

    stored = {"screens": [], "units": [{"id": f"A00{i}", "screen": "shared"} for i in (1, 2, 3)]}
    with features.edit(tmp_path) as d:
        for cited in ("A001", ["A002", 2], None, ["A001"]):
            features._row(d, features.add(d, "x", "list", 1))["anchors"] = cited
        d["list"]["anchors"] = {"version": 1, "units": 3, "cut": False}
    d = features.load(tmp_path)
    assert [r["anchors"] for r in d["rows"]] == [[], [], [], ["A001"]]
    assert inventory.coverage(d, stored)[0] == {"A001"}
    for tampered in ({"units": "3"}, {"units": True}, [3], "x"):
        d["list"]["anchors"] = tampered
        assert inventory.coverage(d, stored) == (set(), set(), {"A001", "A002", "A003"})
        features.score(d, {})


def test_hmfy_features_never_prints_anchors(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(verdicts, "DATA", tmp_path)
    with features.edit(tmp_path) as d:
        features.add(d, "Search", "list", 1, {"steps": "tap search"}, anchors=["A001"])
    verdicts.features_cmd(["all"])
    shown = capsys.readouterr().out
    assert '"steps": "tap search"' in shown and "A001" not in shown


def _stored(per_screen: list[int], shared: int = 0) -> dict:
    """A stored anchor set: screen i holds per_screen[i] units, then `shared` units on no screen."""
    sizes = per_screen + [shared]
    n = sum(sizes)
    width = max(3, len(str(n)))
    screens = [{"id": f"S{i + 1:03d}", "name": f"S{i}", "file": f"a/S{i}.kt"} for i in range(len(per_screen))]
    units, k = [], 0
    for i, size in enumerate(sizes):
        for _ in range(size):
            k += 1
            units.append({"id": f"A{k:0{width}d}", "screen": screens[i]["id"] if i < len(per_screen) else "shared",
                          "kind": "handler", "name": "f", "label": "", "file": "a/S.kt", "line": k})
    return {"version": 1, "screens": screens, "units": units, "dropped": {}, "cut": False}


def test_the_grain_stays_three_unless_three_cannot_fit():
    """3 places a row whenever the screens' rows fit in half a pass; a coarser grain only for an app that can't
    fit, capped where coarser checks stop buying rows."""
    assert features.rows_needed(_stored([7, 3], shared=50), 3) == 3 + 1  # shared places ride on screen rows
    assert features.grain(None) == 3 and features.grain(_stored([4, 2], shared=1)) == 3
    assert features.grain(_stored([9] * 157)) == 3  # 471 rows at 3: an app of 468 fits
    imagetoolbox = _stored([60] * 40 + [3] * 71, shared=2000)  # few busy screens
    assert features.rows_needed(imagetoolbox, 3) > features.MAX_ROWS // 2
    assert 3 < features.grain(imagetoolbox) <= features.MAX_GRAIN
    assert features.rows_needed(imagetoolbox, features.grain(imagetoolbox)) <= features.MAX_ROWS // 2
    assert features.grain(_stored([3] * 572)) == features.MAX_GRAIN  # many small screens: no grain fits
    assert 3 < features.grain_after(imagetoolbox, 3, 1500) <= features.MAX_GRAIN
    assert features.grain_after(imagetoolbox, features.MAX_GRAIN, 5000) == features.MAX_GRAIN
    screen_of = features.screens(_stored([8]))
    ids = sorted(screen_of)
    assert features.cite(ids, screen_of)[0] == ids[:3] and features.cite(ids, screen_of, 6)[0] == ids[:6]


def _listed(rows=2):
    d = features.empty()
    for p in features.PASSES:
        d["list"][p]["state"] = "done"
    ids = [features.add(d, f"row {i}", "list", 1) for i in range(rows)]
    return d, ids


def test_only_a_row_a_lost_tool_blocked_waits_for_a_later_round():
    """A row blocked by a command that lost its tool (tool_lost: WebDriverAgent stopped answering) stays open,
    so the run doesn't end on it, until a later round blocks it again; blocked again in the same round, it still
    waits. A refusal, a command that can't do it, `tool: none` and other categories close at once."""
    lost = {"tool_lost": True}
    d, (a, b) = _listed()
    features.verdict(d, [b], "works", "", {}, 1)
    features.verdict(d, [a], "blocked", "tool: src-tap: WebDriverAgent reset the connection", lost, 9)
    assert features.open_ids(d) == [a] and features.waiting(d["rows"][0]) == 9
    assert features.ready(d).startswith(f"open: {a}")  # the run can't end on it
    features.verdict(d, [a], "blocked", "tool: src-ui: reset again", lost, 9)
    assert features.open_ids(d) == [a] and features.counts(d)[3:] == (1, 0)  # the live screen: to do, not blocked
    features.verdict(d, [a], "blocked", "tool: src-tap: still reset after the restart", lost, 10)
    assert features.open_ids(d) == [] and features.ready(d) == "" and features.counts(d)[3:] == (0, 1)
    features.verdict(d, [a], "differs", "works now, but the title differs", {}, 11)
    features.verdict(d, [a], "blocked", "tool: src-tap: reset once more", lost | {"phone_looks": 2}, 12)
    assert features.waiting(d["rows"][0]) == 12  # an older run of lost-tool blocks never counts: this one is one round
    features.verdict(d, [a], "differs", "the title differs", {}, 13)
    reopened = [h["reopened"] for h in d["rows"][0]["history"] if "reopened" in h]
    assert reopened == ["blocked"]  # round 11's, of the row two rounds closed: a waiting row was never closed
    for reason in ("tool: src-fresh: refused, the app has no data to clear", "tool: ui: settings unreadable",
                   "tool: none: no command can shake the phone", "account: no second account", "failure: x"):
        d, (c, _) = _listed()
        features.verdict(d, [c], "blocked", reason, {}, 1)
        assert c not in features.open_ids(d) and not features.waiting(d["rows"][0]), reason


def test_a_row_a_lost_tool_blocked_counts_as_closed_only_once_it_closes():
    """A waiting row is no first-time close (the loop's progress) and no closing time (time left) until
    it closes, so checking it in a later round is progress."""
    d, (a, b) = _listed()
    features.verdict(d, [a, b], "blocked", "tool: src-ui: WebDriverAgent reset", {"tool_lost": True}, 9)
    assert features.counted_ever(d) == set() and features.closed_at(d) == []
    features.verdict(d, [a], "works", "", {}, 10)
    features.verdict(d, [b], "blocked", "tool: src-ui: reset again", {"tool_lost": True}, 10)
    assert features.counted_ever(d) == {a, b} and len(features.closed_at(d)) == 2
    features.verdict(d, [b], "differs", "it opens now, but the title differs", {}, 11)
    assert features.counted_ever(d) == {a, b}  # reopened: closing it again is no first-time close
    features.verdict(d, [b], "blocked", "tool: src-ui: reset once more", {"tool_lost": True}, 12)
    assert features.counted_ever(d) == {a, b} and features.open_ids(d) == [b]


def test_a_row_with_a_difference_is_blocked_only_after_a_new_look_on_the_phone():
    """A row the AI found different can't become blocked without a phone command since the last verdict that
    succeeded and saw a screen (a batch of verdicts has none, nor has one failed command): it keeps its differs, or is
    checked again first."""
    d, (a, b) = _listed()
    features.verdict(d, [a], "differs", "the toast is missing", {}, 1)
    with pytest.raises(ValueError, match=f"{a} had a difference"):
        features.verdict(d, [a, b], "blocked", "tool: src-tap: reset", {"phone_commands": 1, "phone_looks": 0}, 1)
    assert d["rows"][0]["state"] == "differs" and d["rows"][1]["state"] == "open"
    features.verdict(d, [b], "blocked", "account: none", {"phone_looks": 0}, 1)  # no difference: as before
    features.verdict(d, [a], "blocked", "account: needs a second account", {"phone_looks": 3}, 1)
    assert d["rows"][0]["state"] == "blocked"


def _round(data, n, t):
    (data / "records" / "sessions").mkdir(exist_ok=True)
    (data / "records" / "sessions" / f"{n}.jsonl").write_text("", encoding="utf-8")
    with open(data / "records" / "run.jsonl", "a", encoding="utf-8") as f:
        f.write("\n" + json.dumps({"t": t, "type": "session-start", "kind": "round", "stream": f"{n}.jsonl", "n": n}))


def _logged(data, *lines):
    with open(data / "records" / verdicts.LOG, "a", encoding="utf-8") as f:
        f.writelines(json.dumps(e) + "\n" for e in lines)


def test_hmfy_keeps_a_row_a_lost_tool_blocked_open_until_its_command_runs_again_in_a_later_round(tmp_path,
                                                                                                monkeypatch, capsys):
    """After a command whose log line says it lost its tool (tests/test_hmfy_ios.py: which ones do), the
    verdict's answer and `hmfy features` say the row stays open and until when, and a later round's block needs that
    command run again in it; a block by a command that failed with its tool there closes at once."""
    lost = {"cmd": "src-ui", "args": [], "phone": "android", "ok": False, "lost": "WebDriverAgent"}
    data = _blocked_setup(tmp_path, monkeypatch, [
        {"t": "2026-10-29T10:00:01.000Z", **lost},
        {"t": "2026-10-29T10:00:01.000Z", "cmd": "src-tap", "args": ["1", "2"], "phone": "android", "ok": False}])
    _round(data, 9, "2026-10-29T10:00:00Z")
    verdicts.verdict_cmd(["L001", "blocked: tool: src-ui: WebDriverAgent reset the connection"])
    assert "still open: a lost harmonify tool blocked it in round 9" in capsys.readouterr().out
    assert features.load(data)["rows"][0]["verdicts"][-1]["tool_lost"] is True
    verdicts.verdict_cmd(["L001", "blocked: tool: src-ui: reset again"])  # the same round: no new try needed
    assert "still open" in capsys.readouterr().out
    verdicts.features_cmd([])
    assert re.search(r"1 open\b.* 0 blocked.*\nL001 \[.*still open.*round 9", capsys.readouterr().out)
    _round(data, 10, "2026-10-29T11:00:00Z")
    verdicts.features_cmd([])
    assert "again now" in capsys.readouterr().out
    with pytest.raises(SystemExit, match="run hmfy src-ui again in this round first"):
        verdicts.verdict_cmd(["L001", "blocked: tool: src-ui: still reset"])
    _logged(data, {"t": "2026-10-29T11:00:05.000Z", **lost})
    verdicts.verdict_cmd(["L001", "blocked: tool: src-ui: still reset"])
    assert "still open" not in capsys.readouterr().out and not features.open_ids(features.load(data))
    with features.edit(data) as d:
        features.add(d, "Tap", "list", 10)
        features.built(d, ["L002"], 10)
    verdicts.verdict_cmd(["L002", "blocked: tool: src-tap: it can't tap there"])  # not lost: closed at once
    assert features.open_ids(features.load(data)) == []
    with features.edit(data) as d:
        features.add(d, "Toast", "list", 10)
        features.built(d, ["L003"], 10)
    verdicts.verdict_cmd(["L003", "differs: the toast is missing"])
    _logged(data, {"t": "2026-10-29T11:00:09.000Z", "cmd": "src-tap", "args": ["1", "2"], "phone": "android",
                   "ok": False},
            {"t": "2026-10-29T11:00:10.000Z", "cmd": "src-key", "args": [], "phone": "android", "ok": True},
            {"t": "2026-10-29T11:00:11.000Z", "cmd": "tap", "args": ["1", "2"], "phone": "harmonyos", "ok": True})
    with pytest.raises(SystemExit, match="L003 had a difference"):  # a failed command, and two that saw no screen
        verdicts.verdict_cmd(["L003", "blocked: tool: src-tap: reset"])
    _logged(data, {"t": "2026-10-29T11:00:12.000Z", "cmd": "ui", "args": [], "phone": "harmonyos", "ok": True})
    _logged(data, {"t": "2026-10-29T11:00:13.000Z", "cmd": "type-account", "args": ["user", "1", "2"],
                   "phone": "harmonyos", "ok": True})
    verdicts.verdict_cmd(["L003", "blocked: account: login: needs a second account"])  # after a look that succeeded
    assert features.load(data)["rows"][2]["state"] == "blocked"
