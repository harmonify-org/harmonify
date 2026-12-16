import base64
import os
import html
import json
import re
import time
from urllib.parse import quote, quote_plus

import pytest

from harmonify import masking
from harmonify.cli import start
from harmonify.migration import agent_loop, records, stream
from harmonify.migration.secrets import Account

from conftest import denied
from test_migrate import Harness, project
from test_records import FakeRun, mig

USER, PASSWORD = "tester@example.com", 'p@ss w"rd/é\\x'


def every_form(user=USER, password=PASSWORD):
    return {f for v in (user, password) for f in (v, json.dumps(v)[1:-1], json.dumps(v, ensure_ascii=False)[1:-1],
                                                  quote(v, safe=""), quote_plus(v), html.escape(v))} | {
        base64.b64encode(f"{user}:{password}".encode()).decode()}


def account_mask():
    mask = masking.Mask()
    mask.pair(USER, PASSWORD, "secret.what.account", "store")
    return mask


def test_every_form_is_masked_and_short_values_are_not(tmp_path):
    """A form left out leaks the value in that encoding; a short value masked hides ordinary words everywhere."""
    mask = account_mask()
    for f in every_form():
        assert mask.text(f"x {f} y") == "x ****** y", f
    for short in ("abc12", "android", "androiddebugkey"):
        mask.add("secret.what.project", short, "project-readable", entry="k", file="f")
    assert mask.text("abc12 android androiddebugkey") == "abc12 android androiddebugkey"
    mask.add("secret.what.project", "LONG-" + PASSWORD + "-KEY", "project-readable", entry="k", file="f")
    assert mask.text("LONG-" + PASSWORD + "-KEY") == "******"  # the longer value first: no half of it left

    m = mig(tmp_path / "m")
    with masking.activate(mask):
        records.append(m, "run-end", reason="round-failed", text=f"login failed: {USER} / {PASSWORD}",
                       extra={"said": [PASSWORD]})
    line = (m.records / records.RECORDS).read_text()
    assert not any(f in line for f in every_form()) and line.count("******") == 3


def test_java_spellings_of_a_non_ascii_secret_are_masked(tmp_path):
    """Every Java spelling of a non-ASCII secret (upper-case hex escapes, ? for a lone surrogate) is masked."""
    from harmonify.android import withhold

    (tmp_path / "local.properties").write_text("storePassword=lone-\\uD800-secret\n", encoding="latin-1")
    mask = masking.Mask()
    mask.add("secret.what.project", "pässwörd-\U0001f600", "project-readable", entry="k", file="f")
    for k in withhold.values(tmp_path, allow_service=False):
        mask.add(k.what, k.value, k.origin, **k.params)
    for leak in ("p\\u00E4ssw\\u00F6rd-\\uD83D\\uDE00", "lone-?-secret", "lone-\\uD800-secret", "lone-\\ud800-secret"):
        assert mask.text(f"x {leak} y") == "x ****** y", leak


def test_the_end_screen_masks_what_the_ai_echoed(tmp_path, monkeypatch, capsys):
    """The end screen masks a test account the AI's failing result echoed."""
    migrate = Harness(tmp_path, monkeypatch, capsys)
    monkeypatch.setattr(start, "ask_account", lambda provider: ("given", [Account(USER, PASSWORD)]))
    echo = f"the login with {USER} and {PASSWORD} was refused"
    monkeypatch.setattr(agent_loop, "run", lambda *a, **k: ("error", echo))
    code, out = migrate(project(tmp_path / "CoolMall"))
    assert code == 1 and "the login with ****** and ****** was refused" in out
    assert not any(f in out for f in every_form())


def test_the_saved_stream_is_a_masked_copy(tmp_path):
    """The saved AI stream holds no form of a secret, every line still parses, and other lines stay byte for byte."""
    mask = account_mask()
    mask.add("secret.what.project", "content", "project-withheld", entry="k", file="f")
    use = {"type": "assistant", "message": {"id": "m1", "content": [
        {"type": "tool_use", "id": "t1", "name": "Bash", "input": {"command": "./hmfy grep x"}}]}}
    quoted = json.dumps({"api_key": PASSWORD})  # a JSON file the AI read: the value escaped twice in the line
    image = {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "AAcontentAA"}}
    lines = [json.dumps(use).encode(),
             json.dumps({"type": "user", "message": {"content": [
                 {"type": "tool_result", "tool_use_id": "t1", "content": f"user {USER} pass {PASSWORD}"}]}}).encode(),
             json.dumps({"type": "user", "tool_use_result": {"stdout": quoted}}).encode(),
             json.dumps({"type": "user", "message": {"content": [image]}}).encode(),
             f"stderr: login failed for {USER}".encode(),
             json.dumps({"type": "result", "num_turns": 7, "result": "stopped", "modelUsage": {
                 "opus": {"inputTokens": 1, "cacheCreationInputTokens": 2, "cacheReadInputTokens": 3,
                          "outputTokens": 4}}}).encode()]
    plain, masked = mig(tmp_path / "plain"), mig(tmp_path / "masked")
    (plain.sessions / "1.jsonl").write_bytes(b"\n".join(lines) + b"\n")
    with masking.activate(mask), open(plain.sessions / "1.jsonl", "rb") as pipe:
        agent_loop._copy_stream(pipe, open(masked.sessions / "1.jsonl", "wb"), lambda line: None)
    saved = (masked.sessions / "1.jsonl").read_bytes().splitlines()
    events = [json.loads(b) for b in saved if b.startswith(b"{")]
    assert len(events) == 5 and saved[-1] == lines[-1] and saved[4] == b"stderr: login failed for ******"
    assert events[3]["message"]["******"][0]["source"]["data"] == "AAcontentAA"  # the image: untouched
    text = b"\n".join(saved).decode().replace("AAcontentAA", "")
    escaped = {json.dumps(f)[1:-1] for f in every_form()}
    assert not any(f in text for f in every_form() | escaped | {"content"})
    from harmonify.report import facts
    assert [(r.input, r.output, r.turns) for r in facts.rounds(masked)] == \
        [(r.input, r.output, r.turns) for r in facts.rounds(plain)] == [(1, 4, 7)]


def test_a_crash_is_masked_on_the_terminal(tmp_path, monkeypatch, capsys):
    """A crash's traceback that holds the test account goes through the mask too."""
    migrate = Harness(tmp_path, monkeypatch, capsys)
    monkeypatch.setattr(start, "ask_account", lambda provider: ("given", [Account(USER, PASSWORD)]))

    def crash(*a, **k):
        raise RuntimeError(f"login refused for {USER} / {PASSWORD}")

    monkeypatch.setattr(agent_loop, "run", crash)
    code, out = migrate(project(tmp_path / "CoolMall"))
    assert code == 1 and "RuntimeError: login refused for ****** / ******" in out
    assert not any(f in out for f in every_form())


def test_the_session_cleanup_compares_the_raw_cwd(tmp_path, monkeypatch):
    """The session cleanup compares the raw cwd, so a masked user name in the path still finds the transcript."""
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    m = mig(tmp_path / USER / "m")
    sid = "00000000-0000-4000-8000-000000000001"
    folder = tmp_path / "home/.claude/projects" / re.sub(r"[^A-Za-z0-9]", "-", str(m.work))
    folder.mkdir(parents=True)
    (folder / f"{sid}.jsonl").write_text(json.dumps({"cwd": str(m.work)}) + "\n")
    (tmp_path / "pipe").write_text(json.dumps({"type": "system", "subtype": "init", "session_id": sid,
                                               "cwd": str(m.work)}) + "\n")
    streamlog = stream.StreamLog()
    with masking.activate(account_mask()), open(tmp_path / "pipe", "rb") as pipe:
        agent_loop._copy_stream(pipe, open(m.sessions / "1.jsonl", "wb"), streamlog.feed)
        agent_loop._end_session(FakeRun(m), m, 1, time.time(), 0, None, streamlog)
    assert USER not in (m.sessions / "1.jsonl").read_text() and not folder.exists()


@pytest.mark.symlinks
def test_the_done_scan_lists_what_the_agent_copied_into_the_project(tmp_path):
    """The done scan finds planted secrets in the project and JOURNAL.md in every masked form, and records no value."""
    from harmonify.cli import migrate
    from harmonify.migration import finish
    from harmonify.report import facts

    from test_index import make

    signing_pw, api_key = "sign-store-pw-1", "sk-test-0123456789abcdef"
    mask = account_mask()
    mask.add("secret.what.signing_keystore", signing_pw, "signing")
    mask.add("secret.what.api_key", api_key, "ai", provider="OpenAI")
    mask.add("secret.what.project", "abc12", "project-readable", entry="PIN", file="local.properties")
    m = make("Cool_20261024-150000")
    mig = m.work / "migrated"
    (mig / "entry/src/main/ets/common").mkdir(parents=True)
    (mig / "entry/src/main/ets/common/Config.ets").write_text(
        f"// config\nexport const KEY = '{api_key}'\n", encoding="utf-8")
    for n in (1, 2):  # compiled copies the final build left in a module step 8.1 doesn't know
        (mig / f"entry/build/out{n}").mkdir(parents=True)
        (mig / f"entry/build/out{n}/Config.js").write_text(f"k='{api_key}'", encoding="utf-8")
    (mig / "entry/src/main/resources/base/profile").mkdir(parents=True)
    (mig / "entry/src/main/resources/base/profile/login.json5").write_text(
        "{\n  user: 'x',\n  pw: \"" + json.dumps(PASSWORD)[1:-1] + "\"\n}\n", encoding="utf-8")
    basic = base64.b64encode(f"{USER}:{PASSWORD}".encode()).decode()
    (mig / "Notes.md").write_text(f"a\nb\nAuthorization: Basic {basic}\nPIN abc12\n", encoding="utf-8")
    (m.work / "JOURNAL.md").write_text(f"DONE\nkeystore password {signing_pw}\n", encoding="utf-8")
    outside = tmp_path / "outside.txt"
    outside.write_text(api_key, encoding="utf-8")
    (mig / "linked.txt").symlink_to(outside)
    m.original.mkdir(parents=True)
    records.append(m, "run-start", sync=True)

    with masking.activate(mask):
        top = finish.finish(m)
    rec = [r for r in records.read(m) if r["type"] == "secret-scan"]
    assert len(rec) == 1 and not m.original.exists()
    assert [(f["file"], f["line"], f["what"]) for f in rec[0]["found"]] == [
        ("entry/src/main/ets/common/Config.ets", 2, "secret.what.api_key"),
        ("entry/src/main/resources/base/profile/login.json5", 3, "secret.what.account_password"),
        ("Notes.md", 3, "secret.what.account_basic"),
        ("JOURNAL.md", 2, "secret.what.signing_keystore")]  # last: it is outside the project
    assert rec[0]["generated"] == 2 and rec[0]["build_folders"] == ["entry/build"] and rec[0]["unread"] == 0
    assert rec[0]["checked"] == 4  # user, password, signing, key (abc12 too short)
    line = (m.records / records.RECORDS).read_text()
    assert not any(v in line for v in (api_key, signing_pw, basic, *every_form()))

    finish.scan(m, top)  # step 8 again, the secrets gone: the first record stays
    assert len([r for r in records.read(m) if r["type"] == "secret-scan"]) == 1
    shown = migrate.secret_lines(m)
    journal = f"{m.work / 'JOURNAL.md'}, line 2: the signing key store's password"
    assert "Config.ets, line 2: the OpenAI API key" in shown[0] and journal in shown[0].split("\n")[4]
    assert "entry/build" in shown[1] and len(shown) == 4  # head with the 4, build, project advice, JOURNAL.md advice
    row = facts._secrets_row(m)
    assert row is not None and len(row.lines) == 5  # JOURNAL.md by its place in the migration folder
    assert row.lines[3] == "the AI's notes (harmonify-data/work/JOURNAL.md), line 2: the signing key store's password"
    assert not any(api_key in x for x in row.lines) and "`entry/build`" in row.lines[4]


@pytest.mark.skipif(os.name != "nt" and os.geteuid() == 0, reason="root reads a file mode 000")
def test_build_output_only_and_unreadable_files_are_said_as_they_are(tmp_path):
    """A key only in build output says to delete that folder; an unreadable file is counted and named, never "none"."""
    from harmonify.cli import migrate
    from harmonify.migration import finish
    from harmonify.report import facts

    from test_index import make

    mask = account_mask()
    m = make("Cool_20261024-150000")
    mig = m.work / "migrated"
    (mig / "lib/build/out").mkdir(parents=True)
    (mig / "lib/build/out/a.js").write_text(f"p='{PASSWORD}'", encoding="utf-8")
    journal = m.work / "JOURNAL.md"
    journal.write_text(PASSWORD, encoding="utf-8")
    records.append(m, "run-start", sync=True)
    with denied(journal, 0, "RD"), masking.activate(mask):
        finish.finish(m)
    shown = migrate.secret_lines(m)
    assert len(shown) == 2 and "lib/build" in shown[0] and "Delete those build folders" in shown[0]
    assert "couldn't read" in shown[1] and f": 1 (the first: {journal})" in shown[1]
    row = facts._secrets_row(m)
    assert row is not None and row.action is not None and "Delete those build folders" in row.action
    text = " ".join(row.lines)
    assert "`lib/build`" in text and f"`{journal}`" in text
    assert not any(w in text for w in ("Also", "fixing the code", "none found"))
