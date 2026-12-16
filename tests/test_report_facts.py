import html
import json
import os
import re
import shutil
from pathlib import Path

import pytest

from harmonify import config
from harmonify.ai import codex
from harmonify.migration.layout import Migration as M
from harmonify.report import facts, render
from test_app_identity import TEMPLATE, _set_identity

INIT_API = {"type": "system", "subtype": "init", "apiKeySource": "ANTHROPIC_API_KEY", "model": "m-init",
            "claude_code_version": "2.1.304"}
INIT_SUB = INIT_API | {"apiKeySource": "none"}
ROOT = os.path.abspath(os.sep)  # "/", or this drive's root on Windows: the agent names absolute paths in its OS's form



def FIGS(migrated, match, seen, missing=None):  # noqa: N802
    """The hero's row: each a (value, the count under it)."""
    labels = ((facts.MIGRATED[0], "migrated"), (facts.MATCH[0], "match"), (facts.SEEN_WORKING[0], "seen"),
              (facts.NOT_MIGRATED[0], "missing"))
    return tuple(facts.Figure(fig[0], label, fig[1], key)
                 for fig, (label, key) in zip((migrated, match, seen, missing), labels) if fig)

def native(p):
    return os.path.normpath(ROOT + p)


def _lines(path, *items):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a") as f:
        for i in items:
            f.write((i if isinstance(i, str) else json.dumps(i)) + "\n")


def _stream(m, n, *events):
    _lines(m.sessions / f"{n}.jsonl", *events)


def _records(m, *recs):
    _lines(m.records / "run.jsonl", *({"t": "2026-10-23T10:00:00Z"} | r for r in recs))


def _usage(i, cw, cr, o):
    return {"inputTokens": i, "cacheCreationInputTokens": cw, "cacheReadInputTokens": cr, "outputTokens": o}


def _assistant(mid, i, cw, cr, o, content=()):
    return {"type": "assistant", "message": {"id": mid, "content": list(content), "usage": {
        "input_tokens": i, "cache_creation_input_tokens": cw, "cache_read_input_tokens": cr, "output_tokens": o}}}


def test_turns_summed_tokens_from_last_model_usage(tmp_path):
    _stream(M(tmp_path), 1, INIT_API,
            {"type": "result", "num_turns": 3, "total_cost_usd": 1.0, "modelUsage": {"opus": _usage(5, 5, 5, 5)}},
            _assistant("m1", 100, 100, 100, 100),  # already in the next cumulative modelUsage
            {"type": "result", "num_turns": 2, "total_cost_usd": 1.5,
             "modelUsage": {"opus": _usage(10, 20, 30, 40), "haiku": _usage(1, 2, 3, 4)}})
    [r] = facts.rounds(M(tmp_path))
    assert (r.n, r.turns, r.input, r.cache_write, r.cache_read, r.output) == (1, 5, 11, 22, 33, 44)
    assert (r.cost, r.api_key, r.counted) == (1.5, True, "full")
    assert set(r.models) == {"opus", "haiku"} and r.cc_versions == ["2.1.304"]


def test_subscription_round_has_no_cost(tmp_path):
    _stream(M(tmp_path), 1, INIT_SUB,
            {"type": "result", "num_turns": 1, "total_cost_usd": 2.0, "modelUsage": {"opus": _usage(1, 1, 1, 1)}})
    [r] = facts.rounds(M(tmp_path))
    assert (r.api_key, r.cost) == (False, None)


def test_a_full_claude_result_outcounts_its_transcript_and_stays_full(tmp_path):
    """A Claude result's higher modelUsage count stays, full, over its transcript's; the transcript gives the turns."""
    m = M(tmp_path)
    _stream(m, 1, INIT_SUB, {"type": "result", "num_turns": 9, "modelUsage": {"opus": _usage(10, 20, 30, 40),
                                                                              "haiku": _usage(5, 0, 0, 5)}})
    (m.sessions / "1.usage.json").write_text(json.dumps({"requests": 2, "input": 40, "cached": 30, "cache_write": 20,
                                                         "output": 40, "batches": 2, "unread": 0, "turns": 2,
                                                         "exited": True}))
    [r] = facts.rounds(m)
    assert (r.counted, r.input, r.cache_write, r.cache_read, r.output, r.turns) == ("full", 15, 20, 30, 45, 2)


def test_a_tool_that_crashed_by_itself_is_never_said_to_be_stopped(tmp_path):
    """An AI tool that exited by itself is said to have ended the round, not stopped; harmonify ending it is a stop."""
    m = M(tmp_path)
    _stream(m, 1, INIT_SUB, _assistant("a", 5, 6, 7, 8))
    counts = {"requests": 1, "input": 5, "cached": 7, "cache_write": 6, "output": 8, "batches": 1, "unread": 0}
    (m.sessions / "1.usage.json").write_text(json.dumps(counts | {"exited": True}))
    page = html.unescape(render.render(m))
    assert render.WHY_CRASHED.format(tool="Claude Code", unit="round 1") in page  # the log's own gap still said
    assert render.WHY_LOG_GAP.format(running="") in page
    assert render.WHY_CUT_CLAUDE.format(Unit="Round 1") not in page
    (m.sessions / "1.usage.json").write_text(json.dumps(counts | {"exited": False}))
    page = html.unescape(render.render(m))
    assert render.WHY_CUT_CLAUDE.format(Unit="Round 1") in page and "by itself" not in page
    gpt = M(tmp_path / "gpt")  # Codex's log has every finished request: no gap said under a Codex round
    gpt.record_file.parent.mkdir(parents=True, exist_ok=True)
    gpt.record_file.write_text(json.dumps({"run": {"ai": "gpt"}}))
    _stream(gpt, 1, {"type": "thread.started", "thread_id": "t"},
            {"type": "item.completed", "item": {"id": "a", "type": "agent_message", "text": "Cart works."}})
    (gpt.sessions / "1.usage.json").write_text(json.dumps(counts | {"exited": True}))
    page = html.unescape(render.render(gpt))
    assert render.WHY_CRASHED.format(tool="Codex", unit="round 1") in page
    assert render.WHY_LOG_GAP.format(running="") not in page


def test_turns_from_claude_codes_end_count_are_named_as_such(tmp_path):
    """A round whose log wasn't read takes its turns from num_turns, and the note names only those rounds."""
    m = M(tmp_path)
    for n in (1, 2):
        _stream(m, n, INIT_SUB, {"type": "result", "num_turns": 9, "modelUsage": {"opus": _usage(10, 20, 30, 40)}})
    (m.sessions / "2.usage.json").write_text(json.dumps({"requests": 2, "input": 40, "cached": 30, "cache_write": 20,
                                                         "output": 40, "batches": 2, "unread": 0, "turns": 8,
                                                         "exited": True}))
    assert [(r.turns, r.turns_result) for r in facts.rounds(m)] == [(9, True), (8, False)]
    assert render.TURNS_RESULT.format(rounds="round 1") in html.unescape(render.render(m))


def test_claude_round_without_its_log_counts_input_only(tmp_path):
    """A Claude session ended without its log counts input and cache from its replies once, never its output."""
    sub = _assistant("s", 2, 0, 0, 3) | {"parent_tool_use_id": "toolu_1"}
    _stream(M(tmp_path), 1, INIT_SUB, _assistant("a", 5, 6, 7, 8), _assistant("a", 5, 6, 7, 9),
            _assistant("b", 1, 1, 1, 1), sub, "not json", "[" * 100_000, '{"type":"assi')
    [r] = facts.rounds(M(tmp_path))
    assert (r.counted, r.source, r.turns, r.output, r.speed_basis) == ("partly", "replies", None, None, None)
    assert (r.input, r.cache_write, r.cache_read) == (8, 7, 8)
    _stream(M(tmp_path), 2, INIT_SUB, _assistant("c0", 50, 50, 50, 50),
            {"type": "result", "num_turns": 4, "modelUsage": {"opus": _usage(1, 2, 3, 4)}},
            _assistant("c0", 50, 50, 50, 50), _assistant("c", 10, 10, 10, 10))
    r2 = facts.rounds(M(tmp_path))[1]
    assert (r2.counted, r2.turns, r2.input, r2.cache_read, r2.output) == ("partly", 4, 11, 13, None)
    page = html.unescape(render.render(M(tmp_path)))
    assert "The output of round 1 isn't included: Claude Code's log of it couldn't be read." in page
    assert re.search(r"<tr><td[^>]*>1</td>.*?</tr>", page)[0].count(render.NOT_COUNTED) == 3  # turns, output, output/s
    assert "See Time and tokens." not in page
    # its log read at the end, no request finished in it: no "couldn't be read", the cut request said
    (M(tmp_path).sessions / "1.usage.json").write_text(json.dumps(
        {"requests": 0, "input": 0, "cached": 0, "cache_write": 0, "output": 0, "batches": 0, "unread": 0, "turns": 0,
         "exited": False}))
    page = html.unescape(render.render(M(tmp_path)))
    assert render.WHY_CUT_CLAUDE.format(Unit="Round 1") in page and "The output of round 1 isn't included" not in page


def test_a_closed_sessions_made_up_end_never_passes_the_next_run(tmp_path):
    """A killed session's made-up end is capped at the next run's start, never stretched over later runs."""
    import calendar

    m = M(tmp_path)
    _stream(m, 1, INIT_SUB, _assistant("a", 1, 1, 1, 1))
    os.utime(m.sessions / "1.jsonl", (0, calendar.timegm((2026, 11, 9, 12, 0, 0))))  # the copy's time
    _records(m, {"type": "run-start", "t": "2026-10-23T10:00:00Z"},
             {"type": "session-start", "kind": "round", "n": 1, "stream": "1.jsonl", "t": "2026-10-23T10:00:00Z"},
             {"type": "run-start", "t": "2026-10-23T11:00:00Z"}, {"type": "run-end", "t": "2026-10-23T11:30:00Z"})
    [r] = facts.rounds(m)
    assert (r.seconds, r.unended) == (3600, True)


def test_a_pause_stamped_before_its_run_never_counts(tmp_path):
    """A pause stamped before its run waits only from the run's start, and one without a readable time doesn't count."""
    m = M(tmp_path)
    _records(m, {"type": "run-start", "t": "2026-10-23T10:00:00Z"},
             {"type": "pause", "id": "p1", "cause": "network", "params": {}, "t": "2026-10-23T09:00:00Z"},
             {"type": "resume", "id": "p1", "t": "2026-10-23T10:02:00Z"},
             {"type": "pause", "id": "p2", "cause": "network", "params": {}, "t": "?"},
             {"type": "run-end", "t": "2026-10-23T10:10:00Z"})
    assert facts.run_time(m) == (600, 120)


def test_closed_harmonify_keeps_session_time_and_waiting_is_split_out(tmp_path):
    """With harmonify killed in round 1, the round, pass and run are timed to their streams' last change, waits apart."""
    import calendar

    m = M(tmp_path)
    _stream(m, 1, INIT_SUB, _assistant("a", 1, 1, 1, 1))
    _lines(m.sessions / "inventory-maker-1.jsonl", INIT_SUB)
    for name, at in (("1.jsonl", "10:40"), ("inventory-maker-1.jsonl", "10:30")):
        os.utime(m.sessions / name, (0, calendar.timegm((2026, 10, 23, *map(int, at.split(":")), 0))))

    def at(hm):
        return f"2026-10-23T{hm}:00Z"

    _records(m, {"type": "run-start", "t": at("10:00")},
             {"type": "session-start", "kind": "round", "n": 1, "stream": "1.jsonl", "t": at("10:00")},
             {"type": "session-start", "kind": "inventory", "pass": "maker", "try": 1,
              "stream": "inventory-maker-1.jsonl", "t": at("10:05")},
             {"type": "pause", "id": "p1", "cause": "network", "params": {}, "t": at("10:10")},
             {"type": "pause", "id": "p2", "cause": "network", "params": {}, "t": at("10:15")},
             {"type": "resume", "id": "p2", "t": at("10:18")}, {"type": "resume", "id": "p1", "t": at("10:20")},
             {"type": "run-start", "t": at("11:00")},
             {"type": "pause", "id": "p3", "cause": "network", "params": {}, "t": at("11:05")},
             {"type": "run-end", "t": at("11:30")})
    [r] = facts.rounds(m)
    assert (r.seconds, r.unended) == (2400, True)
    assert (facts.list_usage(m).seconds, facts.list_usage(m).unended) == (1500, True)
    assert facts.run_time(m) == (2400 + 1800, 600 + 1500)
    page = html.unescape(render.render(m))
    # the run time leaves the waiting out; the rows under it give the waiting and the total with it
    assert '<div class="v">35 min</div><div class="k">run time, 1 <span class="nb">round<' in page
    assert "<dt>Waiting</dt><dd>35 min</dd><dt>Total time</dt><dd>1 h 10 min</dd>" in page
    assert render.UNENDED.format(rounds="round 1 and the feature list") in page and render.WAITING in page
    assert ", 25 min: " in page and "(the run ended during the pause)." in page
    _records(m, {"type": "run-start", "t": at("12:00")},
             {"type": "pause", "id": "p4", "cause": "network", "params": {}, "t": at("12:05")})  # killed in it
    assert re.search(r"Oct 23 \d\d:\d\d: [^<]*\(the run ended during the pause\)\.", html.unescape(render.render(m)))


def test_round_time_from_last_record(tmp_path):
    _stream(M(tmp_path), 1, INIT_SUB)
    _stream(M(tmp_path), 2, INIT_SUB)
    _records(M(tmp_path), {"type": "round", "n": 1, "start": "2026-10-23T10:00:00Z", "end": "2026-10-23T10:05:00Z"},
             {"type": "round", "n": 1, "start": "2026-10-23T10:00:00Z", "end": "2026-10-23T10:06:40Z"},
             {"type": "round", "n": [2], "start": "2026-10-23T10:00:00Z"})  # not a round number: ignored
    r1, r2 = facts.rounds(M(tmp_path))
    assert r1.seconds == 400 and r1.start.isoformat() == "2026-10-23T10:00:00+00:00"
    assert (r2.start, r2.seconds) == (None, None)


def test_ending_reasons(tmp_path):
    expected = {
        "done": "The AI marked the migration done in round 3.",
        "cap": "This run reached its limit of 8 rounds.",
        "usage-limit": "The Claude Code usage limit was reached.",
        "round-failed": "Round 3 ended with an error: boom",
        "no-change": "Round 3 changed nothing, so harmonify stopped.",
        "stopped": "It was stopped.",
        "error": "harmonify stopped on an error: boom",
        "no-progress": "The AI stopped making progress: two rounds in a row changed nothing, or three in a row "
                       "closed no new feature, so the run ended.",
        "crash-loop": "The AI tool failed several rounds in a row: boom",
        "logged-out": "Claude Code was logged out.",
        "plan-limit": "Anthropic refused: boom",
    }
    for reason, sentence in expected.items():
        work = M(tmp_path / reason)
        _records(work, {"type": "run-start", "max_rounds": 8}, {"type": "run-end", "reason": reason, "n": 3,
                                                                 "text": "boom"})
        assert facts.ending(work).why == sentence
    work = M(tmp_path / "killed")
    shutil.copytree(TEMPLATE, work.work / "migrated")
    _set_identity(work.work / "migrated")
    (work.work / "JOURNAL.md").write_text("DONE\n")
    _records(work, {"type": "run-start", "max_rounds": 8}, {"type": "run-end", "reason": "cap", "n": 1, "text": ""},
             {"type": "install", "ok": True, "t": "2026-10-23T11:00:00Z"}, {"type": "install", "ok": False},
             {"type": "run-start", "max_rounds": 8})
    long = "word  \n " * 200
    _stream(work, 1, {"type": "result", "result": "first round"})
    _stream(work, 2, {"type": "result", "result": long})
    _stream(work, 3, INIT_SUB)  # killed: no result
    e = facts.ending(work)
    assert e.why == "harmonify didn't record how the last run ended: it was stopped from outside."
    # a DONE in JOURNAL.md alone isn't finished: done is recorded only after step 8
    assert not e.finished
    row = facts.install_row(work)
    assert row.label == "Last install" and facts.when(facts._time("2026-10-23T11:00:00Z")) in row.lines[0]
    assert "serial ending" not in row.lines[0]  # the run-start names no phone: no serial clause, no placeholder
    assert e.summary == long  # raw: the report cuts it when it shows it
    work = M(tmp_path / "final")
    _records(work, {"type": "run-start"}, {"type": "final-build", "ok": False, "errors": 3},
             {"type": "run-end", "reason": "final-build-failed", "n": 4})
    e = facts.ending(work)
    assert not e.finished and e.final_build == "failed (3 errors)" and facts.install_row(work) is None
    assert e.why == "The final build failed after the AI stopped making progress, so nothing was installed."


def test_tool_use_skips_denials(tmp_path, monkeypatch):
    m, tools = M(tmp_path / "w"), tmp_path / "home/hmos-tools"
    work = m.work
    work.mkdir(parents=True)
    monkeypatch.setattr(config, "harmonyos_tools_dir", lambda: tools)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    saved = tmp_path / "home/.claude/projects" / re.sub(r"[^A-Za-z0-9]", "-", str(work.resolve())) / "s1/tool-results/x.txt"
    uses = [("f0", "WebFetch", {"url": "https://developer.huawei.com/denied"}),
            ("f1", "WebFetch", {"url": "https://developer.huawei.com/a"}),
            ("f2", "WebFetch", {"url": "https://developer.huawei.com/b"}),
            ("f3", "WebFetch", {"url": "https://github.com/c"}),
            ("s1", "WebSearch", {"query": "q"}),
            ("h1", "mcp__hulistmi__searchHarmonyOSDocumentation", {"query": "q"}),
            ("r1", "Read", {"file_path": f"{tools}/sdk/default/api/a.d.ts"}),
            ("g1", "Grep", {"pattern": "x", "path": f"{tools}/sdk/default/api"}),
            ("r5", "Read", {"file_path": "~/hmos-tools/sdk/default/api/b.d.ts"}),
            ("o1", "Glob", {"pattern": f"{ROOT}opt/secret/**/*.key"}),
            ("r2", "Read", {"file_path": str(saved)}),
            ("r3", "Read", {"file_path": f"{ROOT}etc/hosts"}),
            ("r4", "Read", {"file_path": f"{work.resolve()}/source/Main.kt"}),
            ("g2", "Grep", {"pattern": "x", "path": "source"})]
    _stream(m, 1, {"type": "assistant", "message": {"id": "m", "content": [
        {"type": "tool_use", "id": i, "name": n, "input": a} for i, n, a in uses]}},
            {"type": "user", "message": {"content": [
                {"type": "tool_result", "tool_use_id": i, "is_error": i == "f0", "content": DENIED if i == "f0" else ""}
                for i, _, _ in uses]}})
    u = facts.tool_use(m)
    assert u.fetch_hosts == {"developer.huawei.com": 2, "github.com": 1}
    assert (u.web_searches, u.hulistmi) == (1, 1)
    assert u.outside == [native("etc/hosts"), native("opt/secret")]


def test_identity_json5_and_fallback(tmp_path):
    work = M(tmp_path / "MyWork")
    shutil.copytree(TEMPLATE, work.work / "migrated")
    assert facts.identity(work) == ("MyWork", None)
    _set_identity(work.work / "migrated")
    app = work.work / "migrated/AppScope/app.json5"
    app.write_text("// the app\n{ app: { versionCode: 152, 'versionName': '1.5.2', }, }\n")
    assert facts.identity(work) == ("Notes", "1.5.2")


def _uses(work, uses, results):
    """One assistant event with `uses` (id, name, input), then one user event with a result per id: (is_error, text)."""
    _stream(work, 1, {"type": "assistant", "message": {"id": "m", "content": [
        {"type": "tool_use", "id": i, "name": n, "input": a} for i, n, a in uses]}},
            {"type": "user", "message": {"content": [
                {"type": "tool_result", "tool_use_id": i, "is_error": e, "content": t} for i, (e, t) in results.items()]}})


DENIED = ("Permission to use WebFetch has been denied because Claude Code is running in don't ask mode. IMPORTANT: "
          "You *may* attempt to accomplish this action using other tools")


def test_network_attempts_count_unless_denied(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "harmonyos_tools_dir", lambda: tmp_path / "tools")
    _uses(M(tmp_path), [("f1", "WebFetch", {"url": "https://a.example/x"}),
                     ("f2", "WebFetch", {"url": "https://a.example/y"}),
                     ("h1", "mcp__hulistmi__fetchHarmonyOSDocumentation", {}),
                     ("h2", "mcp__hulistmi__searchHarmonyOSDocumentation", {"query": "q"}),
                     ("s1", "WebSearch", {"query": "q"})],
          {"f1": (True, "timeout of 60000ms exceeded"),  # the request left the computer
           "f2": (True, DENIED),
           "h1": (True, [{"type": "text", "text": "MCP error -32602: Input validation error"}]),
           "h2": (True, "Claude requested permissions to use mcp__hulistmi__searchHarmonyOSDocumentation, but you "
                        "haven't granted it yet."),
           "s1": (None, "results")})
    u = facts.tool_use(M(tmp_path))
    assert (u.fetch_hosts, u.hulistmi, u.web_searches) == ({"a.example": 1}, 1, 1)


def test_glob_patterns_that_leave_the_work_folder(tmp_path, monkeypatch):
    m = M(tmp_path / "w")
    m.work.mkdir(parents=True)
    monkeypatch.setattr(config, "harmonyos_tools_dir", lambda: tmp_path / "tools")
    _uses(m, [("g1", "Glob", {"pattern": "../../**/*.pem"}),
              ("g2", "Glob", {"pattern": f"{ROOT}opt/keys/*.jks", "path": str(m.work)}),
              ("g3", "Glob", {"pattern": "src/**/*.kt", "path": "source"}),
              ("r4", "Read", {"file_path": str(m.build_root / "app/keys.properties")})],  # a round's copy is the work folder
          {i: (None, "") for i in ("g1", "g2", "g3", "r4")})
    assert facts.tool_use(m).outside == sorted([str(m.folder), native("opt/keys"),  # tmp_path sorts either side of /opt
                                                str(m.build_root / "app/keys.properties")])


@pytest.mark.symlinks
def test_link_inside_that_points_outside_is_listed(tmp_path, monkeypatch):
    m, secret = M(tmp_path / "w"), tmp_path / "secret"
    work = m.work
    (work / "source").mkdir(parents=True)
    secret.mkdir()
    (work / "source/keys").symlink_to(secret)
    monkeypatch.setattr(config, "harmonyos_tools_dir", lambda: tmp_path / "tools")
    _uses(m, [("r1", "Read", {"file_path": str(work / "source/keys/id_rsa")}),
              ("r2", "Read", {"file_path": str(work / "source/Main.kt")})],
          {"r1": (None, ""), "r2": (None, "")})
    uses = facts.tool_use(m)
    assert uses.outside == [f"{work / 'source/keys/id_rsa'} (a link to {secret / 'id_rsa'})"]
    assert uses.outside[0] in next(r for r in facts.data_rows(m, uses) if r.label.startswith("Sent to")).lines


def test_round_without_init_is_unknown_billing(tmp_path):
    _stream(M(tmp_path), 1, {"type": "result", "num_turns": 1, "total_cost_usd": 2.0,
                             "modelUsage": {"opus": _usage(1, 1, 1, 1)}})
    [r] = facts.rounds(M(tmp_path))
    assert (r.api_key, r.cost) == (None, None)


def test_source_only_line_only_when_known(tmp_path):
    from harmonify.report import facts

    m = M(tmp_path)
    m.records.mkdir(parents=True)

    def said(v):
        m.record_file.write_text(json.dumps({"source_apk": v}))
        return any("source code only" in l for l in facts.limits(m))

    assert said(False) and not said(None) and not said(True)
    # macOS: a build that ran an Intel-only program; the report names it (its text needs the tool)
    m.record_file.write_text(json.dumps({"android_build": {"outcome": "source-only", "why": "intel_macos",
                                                           "tool": "aapt2"}}))
    assert any(l.startswith("Not built: aapt2 is built for Intel Macs only") for l in facts.limits(m))


def test_an_ios_builds_error_is_xcodes(tmp_path):
    """A failed iOS build's error lines are Xcode's; an Android build's stay Gradle's."""
    from harmonify.report import facts

    m = M(tmp_path)
    m.records.mkdir(parents=True)
    ab = {"outcome": "source-only", "why": "failed", "error": "ContentView.swift:12:5: error: no BindableObject"}
    m.record_file.write_text(json.dumps({"android_build": ab, "source_platform": "ios"}))
    lines = facts.limits(m)
    assert "Xcode's error: ContentView.swift:12:5: error: no BindableObject" in lines
    assert "Not built: the iOS build failed (the report shows Xcode's error). The migration was compared with the " \
        "source code only." in lines
    m.record_file.write_text(json.dumps({"android_build": ab}))
    lines = facts.limits(m)
    assert "Gradle's error: ContentView.swift:12:5: error: no BindableObject" in lines
    assert "Not built: the Android build failed (the report shows Gradle's error). The migration was compared with " \
        "the source code only." in lines


def test_codex_rounds_and_tool_use(tmp_path):
    """A GPT migration's report sums tokens per turn, reads model and version from the record, and counts its tool use."""
    m = M(tmp_path)
    elsewhere = str(Path(tmp_path.anchor) / "elsewhere/x.txt")  # an absolute path on this OS
    _records(m, {"type": "run-start", "model": "gpt-5.5", "tool_version": "0.164.0"},
             {"type": "round", "n": 1, "start": "2026-10-23T10:00:00Z", "end": "2026-10-23T10:10:00Z"})
    turn = {"type": "turn.completed", "usage": {"input_tokens": 100, "cached_input_tokens": 60, "output_tokens": 5}}
    _stream(m, 1, {"type": "thread.started", "thread_id": "t"},
            {"type": "item.started", "item": {"id": "w", "type": "web_search", "query": "ArkUI"}},
            {"type": "item.started", "item": {"id": "h", "type": "mcp_tool_call", "server": codex.MCP, "tool": "s"}},
            {"type": "item.completed", "item": {"id": "w", "type": "web_search", "query": "ArkUI"}},  # counted once
            {"type": "item.completed", "item": {"id": "v", "type": "web_search", "query": "Navigation"}},  # end only
            {"type": "item.completed", "item": {"id": "f", "type": "file_change",
                                                "changes": [{"path": elsewhere, "kind": "add"}]}},
            {"type": "item.completed", "item": {"id": "a", "type": "agent_message", "text": "Cart works."}},
            turn, turn)
    [r] = facts.rounds(m)
    assert (r.input, r.cache_read, r.output, r.turns, r.counted) == (80, 120, 10, None, "full")  # turns: its log's
    assert (r.models, r.cc_versions, r.api_key, r.cost) == (["gpt-5.5"], ["0.164.0"], None, None)
    uses = facts.tool_use(m)
    assert (uses.web_searches, uses.hulistmi, uses.outside) == (2, 1, [elsewhere])
    assert facts.ending(m).summary == "Cart works."


def test_the_finish_fact_counts_rows_and_checks(tmp_path):
    from harmonify.migration import features
    from test_records import mig

    m = mig(tmp_path)
    assert facts.features_row(m) is None  # an older run: no feature list
    with features.edit(m.data) as d:
        d["list"]["maker"] |= {"state": "done", "rows": 4}
        d["list"]["missing"] |= {"state": "failed", "why": "no rows"}
        a, b, c, _ = (features.add(d, x, "list", 1) for x in "ABCE")
        features.verdict(d, [a], "works", "", {}, 1)
        features.verdict(d, [b], "blocked", "login", {}, 1)
        features.verdict(d, [c], "differs", "no icon", {}, 1)
    row = facts.features_row(m)
    assert row.label == "Features"
    assert row.lines[0] == ("The AI's results for the 4 features on its list: 1 works, 1 couldn't be checked, 1 "
                            "doesn't work like the original yet, 1 not tried yet.")
    assert "The second look for missing features failed: no rows" in row.lines


def _quiet_rows_migration(folder, log: bool):
    from harmonify.migration import features, records
    from test_records import mig

    m = mig(folder)
    with features.edit(m.data) as d:
        a, b, c = (features.add(d, x, "list", 1) for x in "ABC")
        dropped = features.add(d, "D", "ai", 1)
        for i, snap in ((a, "old"), (b, "old"), (c, "new")):
            features.verdict(d, [i], "works", "", {"snapshot": snap} if log else {}, 1)
        features.verdict(d, [dropped], "dropped", "dup", {}, 1)
    if log:
        _lines(m.records / "hmfy.jsonl", {"cmd": "screenshot", "phone": True}, {"cmd": "screenshot", "phone": True},
               {"cmd": "verdict", "ok": True, "args": [f"{a},{b},{c}", "works", "x"]},
               {"cmd": "verdict", "ok": True, "args": [b, "works", "again"]},
               {"cmd": "verdict", "ok": True, "args": [dropped, "dropped", "dup"]})
    records.append(m, "final-build", ok=True, errors=0, snapshot="new")
    return m


def test_quiet_rows_and_older_code_count_per_feature(tmp_path):
    m = _quiet_rows_migration(tmp_path / "new", log=True)
    text = "\n".join(facts.features_row(m).lines)
    assert "For 1 of 3 features, the AI gave its last result without using a phone since its previous result" in text
    assert "2 of 3 features the AI marked as working were checked before its last code changes" in text
    assert "It was a feature the AI had added itself." in text  # the one dropped row was AI-added
    # an older run: no hmfy.jsonl and no snapshot in any verdict's evidence, so both lines are left out
    old = "\n".join(facts.features_row(_quiet_rows_migration(tmp_path / "old", log=False)).lines)
    assert "For " not in old and "marked as working" not in old
    # code never hashed: the final build's snapshot is "", so the check can't be made and the line is left out
    from harmonify.migration import records

    unhashed = _quiet_rows_migration(tmp_path / "unhashed", log=True)
    records.append(unhashed, "final-build", ok=True, errors=0, snapshot="")
    assert "marked as working" not in "\n".join(facts.features_row(unhashed).lines)


def test_one_feature_reads_in_the_singular(tmp_path):
    from harmonify.migration import features, records
    from test_records import mig

    m = mig(tmp_path)
    with features.edit(m.data) as d:
        features.verdict(d, [features.add(d, "A", "list", 1)], "works", "", {"snapshot": "old"}, 1)
    records.append(m, "final-build", ok=True, errors=0, snapshot="new")
    lines = facts.features_row(m).lines
    assert lines[0] == "The AI's result for the one feature on its list: 1 works."
    assert ("The one feature the AI marked as working was checked before its last code changes and wasn't checked "
            "again on the final version.") in lines


def test_done_with_a_feature_list_says_harmonify_marked_it(tmp_path):
    from harmonify.migration import features

    m = M(tmp_path)
    _records(m, {"type": "run-start", "max_rounds": 8}, {"type": "run-end", "reason": "done", "n": 3})
    with features.edit(m.data) as d:
        a = features.add(d, "A", "ai", 1)
        features.verdict(d, [a], "blocked", "login", {}, 1)
    assert facts.ending(m).why == ("The AI gave a result for every feature on its list (1 of them couldn't be "
                                   "checked), so harmonify ended the run after round 3.")


def test_codex_failed_round_counts_from_its_requests_and_says_why(tmp_path):
    """A failed Codex round counts from its finished requests, is never full when cut short, and names the error."""
    m = M(tmp_path)
    m.record_file.parent.mkdir(parents=True, exist_ok=True)
    m.record_file.write_text(json.dumps({"run": {"ai": "gpt"}}))
    cmd = {"id": "c1", "type": "command_execution", "command": "ls"}
    _stream(m, 1, {"type": "thread.started", "thread_id": "t1"},
            {"type": "item.started", "item": cmd}, {"type": "item.completed", "item": cmd},
            {"type": "item.completed", "item": {"id": "a1", "type": "agent_message", "text": "Done."}},
            {"type": "turn.completed", "usage": {"input_tokens": 1000, "cached_input_tokens": 600,
                                                 "cache_write_input_tokens": 50, "output_tokens": 70}})
    _stream(m, 2, {"type": "thread.started", "thread_id": "t2"},
            {"type": "item.started", "item": cmd}, {"type": "item.completed", "item": cmd},
            {"type": "error", "message": "Reconnecting... 1/5"},
            {"type": "turn.failed", "error": {"message": "Selected model is at capacity. Please try a different model."}})
    _records(m, {"type": "run-start"}, {"type": "round", "n": 1}, {"type": "round", "n": 2},
             {"type": "pause", "id": "p1", "cause": "ai-busy", "params": {}, "t": "2026-10-23T10:20:00Z"},
             {"type": "resume", "id": "p1", "t": "2026-10-23T10:20:30Z"},
             {"type": "pause", "id": "p2", "cause": "network", "params": {}, "t": "2026-10-23T10:30:00Z"})
    ERR = "Selected model is at capacity. Please try a different model."
    WAIT = " harmonify waited 30 s and went on with round 3."
    r1 = facts.rounds(m)[0]
    assert (r1.counted, r1.cache_write, r1.turns) == ("full", 50, None)
    # a session goes on after a turn (a message's own turn): one that began and never ended is never "full"
    side = {"requests": 1, "input": 1000, "cached": 600, "cache_write": 50, "output": 70, "batches": 1, "unread": 0,
            "exited": True}
    for more, counted in (({"type": "turn.started"}, "partly"), ({"type": "turn.completed", "usage": {}}, "full")):
        with open(m.sessions / "1.jsonl", "a", encoding="utf-8") as f:
            f.write(json.dumps(more) + "\n")
        assert facts.rounds(m)[0].counted == counted
        (m.sessions / "1.usage.json").write_text(json.dumps(side))  # nor with the tool's log read to its end
        assert facts.rounds(m)[0].counted == counted
        (m.sessions / "1.usage.json").unlink()
    # its requests read more than the turn's usage says (a compaction's request outside it): never counted less
    (m.sessions / "1.usage.json").write_text(json.dumps({"requests": 2, "input": 1500, "cached": 600, "cache_write": 50,
                                                         "output": 90, "batches": 1, "unread": 0, "exited": True}))
    assert (lambda r: (r.counted, r.input + r.cache_read, r.output))(facts.rounds(m)[0]) == ("full", 1500, 90)
    (m.sessions / "1.usage.json").unlink()
    side = m.sessions / "2.usage.json"
    counts = {"requests": 3, "input": 3_000_000, "cached": 1_000_000, "cache_write": 10_000, "output": 200_000,
              "batches": 4, "unread": 0, "turns": 3}
    side.write_text(json.dumps(counts | {"exited": True}))
    r2 = facts.rounds(m)[1]
    assert (r2.counted, r2.source, r2.turns, r2.failed_text) == ("full", "requests", 3, ERR)
    side.write_text(json.dumps(counts | {"exited": True, "inputs": [250_000] * 1000}))  # a long round's series
    assert facts.rounds(m)[1].counted == "full"
    side.write_text(json.dumps(counts | {"exited": True}))
    assert (r2.input, r2.cache_write, r2.cache_read, r2.output) == (2_000_000, 10_000, 1_000_000, 200_000)
    page = html.unescape(render.render(m))
    assert ("Round 2 ended with an error from the AI service; the request that failed isn't included. The error: " + ERR + WAIT) in page
    assert "see Time and tokens" not in page  # no pointer to the time table
    assert "not counted" not in re.search(r"<tr><td[^>]*>2</td>.*?</tr>", page)[0]
    assert "3.21\u00a0M" in page and "3.21\u00a0M" in html.unescape(render.render(m))  # a second render adds nothing
    side.write_text(json.dumps(counts | {"exited": False}))
    assert facts.rounds(m)[1].counted == "partly"
    cut = render.WHY_CUT.format(Unit="Round 2")
    assert (cut + " Round 2 ended with an error from the AI service; the request that failed isn't included. The error: "
            + ERR + WAIT) \
        in html.unescape(render.render(m))
    side.write_text(json.dumps(counts | {"exited": False, "unread": 4}))  # cut and lost batches: both said, never one
    page = html.unescape(render.render(m))
    assert (cut + " Part of Codex's log of round 2 couldn't be read, so some of its requests may be missing.") in page and "Partly counted:" not in page
    side.write_text(json.dumps(counts | {"exited": True, "unread": 1}))  # a lost batch is never "full"
    assert facts.rounds(m)[1].counted == "partly"
    assert ("Part of Codex's log of round 2 couldn't be read, so some of its requests may be missing. Round 2 ended with an error "
            "from the AI service; the request that failed isn't included. The error: " + ERR
            + WAIT) in html.unescape(render.render(m))
    for broken in ("", json.dumps(counts | {"exited": True, "output": "200000"})):  # an empty or hand-edited sidecar
        side.write_text(broken)
        assert facts.rounds(m)[1].counted == "none"
    side.unlink()
    page = html.unescape(render.render(m))
    assert re.search(r"<tr><td[^>]*>2</td>.*?</tr>", page)[0].count("not counted") == 4  # Turns, Input, Output, Output/s
    assert ("Round 2 isn't included: it ended with an error from the AI service before Codex reported its token use. "
            "The error: " + ERR + WAIT) in page
    assert "See Time and tokens." not in page and "Build fix" not in page
    assert "(the run ended during the pause)." in page
    assert "at least" not in page and "Feature list" not in page
    _lines(m.sessions / "build-1.jsonl", {"type": "thread.started", "thread_id": "b1"},
           {"type": "item.started", "item": cmd})  # stopped before any turn end, no sidecar
    _records(m, {"type": "build-fix-round", "n": 1})
    page = html.unescape(render.render(m))
    row = re.search(r"<tr><td[^>]*>Build fix</td>.*?</tr>", page)[0]
    assert row.count(render.NOT_COUNTED) == 4  # Turns, Input, Output and Output/s
    assert ("Build fix round 1 isn't included: it was stopped before Codex reported its token use, and Codex's log of it "
            "couldn't be read.") in page
    assert "See Time and tokens." not in page
    assert render.BUILD_NOTE in page


def test_build_fix_row_sits_before_total_and_is_counted(tmp_path):
    """Claude Code's build-fix rounds are a row between the feature list and Total, counted in totals and time."""
    m = M(tmp_path)
    _stream(m, 1, INIT_SUB, {"type": "result", "num_turns": 3, "modelUsage": {"opus": _usage(10, 20, 30, 40)}})
    _lines(m.sessions / "inventory-maker-1.jsonl", INIT_SUB,
           {"type": "result", "num_turns": 5, "modelUsage": {"opus": _usage(5, 5, 5, 5)}})
    _lines(m.sessions / "build-1.jsonl", INIT_SUB,
           {"type": "result", "num_turns": 4, "modelUsage": {"opus": _usage(1_000_000, 0, 0, 0)}})
    page = html.unescape(render.render(m))
    assert re.findall(r'<td data-label="">(Feature list|Build fix|Total)</td>', page) == \
        ["Feature list", "Build fix", "Total"]  # the rounds table's label-less rows, in order
    assert "1.00 M" in page  # hero: 100 + 20 + 1,000,000 tokens
    assert re.search(r'<tr class="total"><td[^>]*>Total</td>.*?>12<', page)  # turns 3 + 5 + 4
    assert render.TOTAL_TIME_BUILD in page and render.BUILD_NOTE in page


def test_build_fix_time_is_never_a_partial_sum(tmp_path):
    """An empty build-fix stream with no record is no round; a round with no record leaves the row's time unknown."""
    m = M(tmp_path)
    _stream(m, 1, INIT_SUB, {"type": "result", "num_turns": 1, "modelUsage": {"opus": _usage(1, 1, 1, 1)}})
    _lines(m.sessions / "build-1.jsonl")
    assert "Build fix" not in html.unescape(render.render(m))
    result = {"type": "result", "num_turns": 1, "modelUsage": {"opus": _usage(1, 1, 1, 1)}}
    _lines(m.sessions / "build-1.jsonl", INIT_SUB, result)
    _lines(m.sessions / "build-2.jsonl", INIT_SUB, result)
    _records(m, {"type": "build-fix-round", "n": 1, "start": "2026-10-23T10:00:00Z", "end": "2026-10-23T10:05:00Z"})
    row = re.search(r"<tr><td[^>]*>Build fix</td>.*?</tr>", html.unescape(render.render(m)))[0]
    assert re.search(r"<td[^>]*>Build fix</td><td[^>]*>[^<]*</td><td[^>]*>" + render.NOT_RECORDED + "<", row)


def test_claude_list_pass_without_its_log_leaves_its_output_out(tmp_path):
    """A list pass ended without its log counts input, never output; the row's output/s uses only the other passes."""
    m = M(tmp_path)
    _stream(m, 1, INIT_SUB, {"type": "result", "num_turns": 3, "modelUsage": {"opus": _usage(10, 20, 30, 40)}})
    _lines(m.sessions / "inventory-maker-1.jsonl", INIT_SUB,
           {"type": "result", "num_turns": 5, "modelUsage": {"opus": _usage(5, 5, 5, 5)}})
    _lines(m.sessions / "inventory-missing-1.jsonl", INIT_SUB, _assistant("x", 9, 9, 9, 900))
    _records(m, *({"type": "inventory", "pass": k, "try": 1, "stream": f"inventory-{k}-1.jsonl", "span_s": s,
                   "tools_s": 0, "start": "2026-10-23T10:00:00Z", "end": "2026-10-23T10:05:00Z"}
                  for k, s in (("maker", 60), ("missing", 180))))
    lu = facts.list_usage(m)
    assert (lu.counted, lu.turns, lu.tokens, lu.no_output) == ("partly", 5, [14, 14, 14, 5], False)
    assert (lu.speed_output, lu.speed_basis) == (5, 60)  # never the stopped pass's time
    assert [(p.name, p.tried, p.counted, p.source) for p in lu.short] == [("missing", 1, "partly", "replies")]
    page = html.unescape(render.render(m))
    assert re.search(r"<tr><td[^>]*>Feature list</td>.*?</tr>", page)[0].count(render.NOT_COUNTED) == 0
    assert re.search(r'<tr class="total"><td[^>]*>Total</td>.*?>8<', page)  # turns 3 + 5
    (m.sessions / "inventory-maker-1.jsonl").unlink()  # only the stopped pass: its row's output isn't counted
    assert facts.list_usage(m).no_output is True
    page = html.unescape(render.render(m))
    assert re.search(r"<tr><td[^>]*>Feature list</td>.*?</tr>", page)[0].count(render.NOT_COUNTED) == 3  # turns, output, /s
    assert "See Time and tokens." not in page


def test_an_untimed_rows_output_s_never_counts_a_session_with_no_count(tmp_path):
    """An untimed row's output/s is never computed over a session with no count."""
    m = M(tmp_path)
    _stream(m, 1, INIT_SUB, {"type": "result", "num_turns": 3, "modelUsage": {"opus": _usage(10, 20, 30, 40)}})
    _lines(m.sessions / "inventory-maker-1.jsonl", INIT_SUB,
           {"type": "result", "num_turns": 5, "modelUsage": {"opus": _usage(5, 5, 5, 600)}})
    _lines(m.sessions / "inventory-missing-1.jsonl", INIT_SUB)
    _records(m, {"type": "inventory", "start": "2026-10-23T10:00:00Z", "end": "2026-10-23T10:04:00Z"})
    lu = facts.list_usage(m)
    assert (lu.whole, lu.tokens[3], lu.speed_basis) == (True, 600, None)
    (m.sessions / "inventory-missing-1.jsonl").unlink()
    assert facts.list_usage(m).speed_basis == 240

def test_pauses_show_only_a_serials_last_digits(tmp_path):
    """A pause's cause names its phone: the report never prints a whole serial or device ID (UDID)."""
    m = M(tmp_path)
    serial, udid = "ABC0000A00001234", "7A3F9C0E5B21D84466F0A1B2C3D4E5F60718293A4B5C6D7E8F90A1B2C3D45678"
    _records(m, {"type": "run-start"}, {"type": "round", "n": 1},
             {"type": "pause", "id": "p1", "cause": "phone-missing", "params": {"serial": serial},
              "t": "2026-10-23T10:20:00Z"},
             {"type": "resume", "id": "p1", "t": "2026-10-23T10:21:00Z"},
             {"type": "pause", "id": "p2", "cause": "signing.phone", "params": {"udid": udid},
              "t": "2026-10-23T10:30:00Z"})
    page = html.unescape(render.render(m))
    assert "serial ending 1234" in page and "device ID ending 5678" in page
    assert serial not in page and udid not in page


def test_the_built_code_decides_whether_a_works_verdict_saw_older_code(tmp_path):
    from harmonify.migration import features, records
    from test_records import mig

    m = mig(tmp_path)
    with features.edit(m.data) as d:
        features.verdict(d, [features.add(d, "A", "list", 1)], "works", "", {"snapshot": "new", "built": "old"}, 1)
    def older():
        return any("checked before its last code changes" in line for line in facts.features_row(m).lines)

    records.append(m, "final-build", ok=True, errors=0, snapshot="new")
    assert older()
    # the final build formatted the code the AI checked: the same code, so checked on the final version
    records.append(m, "final-build", ok=True, errors=0, snapshot="formatted", unformatted="old")
    assert not older()
    records.append(m, "final-build", ok=True, errors=0, snapshot="formatted", unformatted="other")  # neither one
    assert older()


def test_the_report_counts_rows_blocked_on_harmonifys_tools_and_failure_cases_apart(tmp_path):
    """A failure case is read in the code, never counted as something harmonify's phone commands couldn't do."""
    from test_records import mig

    m = mig(tmp_path)
    reasons = ("tool: put-file: a", "tool: none: b", "phone: no Basque", "failure: export to a full disk",
               "login (no test account)", "account: key: MAPS_API_KEY: blank map", "account: login: needs Feedbin",
               "account: needs a login")
    _feature_list(m, [("detail", "blocked", r) for r in reasons], kind="old")
    _inspected(m, "done", {"L004": "matches"})
    lines = facts.features_row(m).lines
    assert facts.BLOCKED_TOOL.format(t=2) in lines
    assert not any("put-file" in line for line in lines)  # the commands stay in run.jsonl
    # the failure texts, in the categories' order
    outside = next(line for line in lines if line.startswith("Not checked on the phone"))
    reasons = [facts.SCORE_OUT_REASONS["tool"][0].format(2), facts.SCORE_OUT_REASONS["phone"][1],
               facts.SCORE_OUT_REASONS["account"][0].format(3)] + [facts.SCORE_OUT_REASONS[c][1] for c in ("failure", "other")]
    assert "; ".join(reasons) in outside
    notes = {c.id: c.note for _, rows in facts.features_view(m).groups for c in rows}
    assert notes["L004"] == (facts.ROW_CODE_MATCHES + " " + facts.ROW_BLOCKED_REASON.format(
        blocked=facts.ROW_BLOCKED_WHY["failure"], why="export to a full disk"))
    # each row says the AI's own reason, never the hmfy command; a reason from before the categories is all reason
    assert notes["L001"] == facts.ROW_BLOCKED_REASON.format(blocked=facts.ROW_BLOCKED_WHY["tool"], why="a")
    assert notes["L005"] == "Not run on the phone because of something else: login (no test account)."
    # a key is named, a login said, and one written before kinds keeps today's words
    assert notes["L006"] == facts.ROW_BLOCKED_REASON.format(
        blocked=facts.ROW_BLOCKED_WHY["key"].format(name="MAPS_API_KEY"), why="blank map")
    assert notes["L007"] == facts.ROW_BLOCKED_REASON.format(blocked=facts.ROW_BLOCKED_WHY["login"], why="needs Feedbin")
    assert notes["L008"] == facts.ROW_BLOCKED_REASON.format(blocked=facts.ROW_BLOCKED_WHY["account"], why="needs a login")
    # a key's name the mask took whole with the ": " it ends at: hidden, never an empty name or a guess
    from harmonify import masking

    mask = masking.Mask()
    mask.add("secret.what.project", "pa: ss489word", "project-readable", entry="k0", file="f")
    with masking.activate(mask):
        words = facts._blocked_words({"state": "blocked", "reason": "account: key: KEY pa: ss489word"})
    assert words == facts.ROW_BLOCKED_WHY["key"].format(name="******") and "ss489" not in words


def test_run_ended_in_build_fix_has_no_zero_rounds_line(tmp_path):
    """A run that ended during the build fix, before round 1: the hero line names only the build fix (no "0 of 0")."""
    m = M(tmp_path)
    m.record_file.parent.mkdir(parents=True, exist_ok=True)
    m.record_file.write_text(json.dumps({"run": {"ai": "gpt"}}))
    _lines(m.sessions / "build-1.jsonl", {"type": "thread.started", "thread_id": "b1"},
           {"type": "item.started", "item": {"id": "c1", "type": "command_execution", "command": "ls"}})
    _records(m, {"type": "build-fix-round", "n": 1})
    page = html.unescape(render.render(m))
    assert "See Time and tokens." not in page and "0 of 0" not in page


def _feature_list(m, rows, mains=("A",), kind="new", sources=None, described=None):
    """A finished feature list: `rows` as (main id or "detail", result, reason); result "works", "differs",
    "platform", "blocked", "after" (blocked after a differs), "dropped" or "open". Ids L001, L002, ..."""
    from harmonify.migration import features

    with features.edit(m.data) as d:
        d["list"]["maker"] |= {"state": "failed" if kind == "maker_failed" else "running" if kind == "unfinished"
                               else "done"}
        d["list"]["missing"] |= {"state": "done"}
        if kind == "new":
            d["main"] = [{"id": f"M{k + 1}", "name": n, "source": (sources or {}).get(n, f'"{n} for all"'),
                          "path": "open it"} for k, n in enumerate(mains)]
        if described is not None:
            d["described"] = described
        ids = []
        for main, result, reason in rows:
            i = features.add(d, f"row {len(ids) + 1}", "list", 1, {"expected": f"does {len(ids) + 1}"}, main=main)
            if result == "after":
                features.verdict(d, [i], "differs", "no icon", {}, 1)
                result = "blocked"
            if result != "open":
                features.verdict(d, [i], result, reason, {}, 1)
            ids.append(i)
    return ids


def _inspected(m, state, answers=None, why="", changed="", sample=None, reached=None, outside=False, ending="",
               results=True, how=None):
    """An inspect record; `results` False: one from before the code check could answer `missing`."""
    from harmonify.migration import inspection, records

    records.append(m, "final-build", ok=True, errors=0, snapshot="s1")
    records.append(m, "inspect", snapshot="s1", state=state, why=why, changed=changed, start="2026-10-31T10:00:00Z",
                   end="2026-10-31T10:05:00Z", rows=list(answers or []), sample=sample or {"worked": [], "failed": []},
                   reached=reached if reached is not None else list(answers or []), outside=outside,
                   answers={i: {"result": r, "how": (how or {}).get(i, ""), "source": [], "migrated": []}
                            for i, r in (answers or {}).items()},
                   ending=ending, **({"results": list(inspection.RESULTS)} if results else {}))


def _ids(rows):
    return [r.id for r in rows]


ACCOUNT = "account: needs a login"


def test_the_hero_states_score_main_features_coverage_and_the_code_check(tmp_path):
    from test_records import mig

    m = mig(tmp_path)
    # 3 main features: M1 works, M2 blocked (account) and read by the code check as matches, M3 works;
    # details 9 of 10 worked; 2 detail rows blocked (account), 1 blocked after differs, 1 dropped duplicate
    _feature_list(m, [("M1", "works", ""), ("M2", "blocked", ACCOUNT), ("M3", "works", "")]
                  + [("detail", "works", "")] * 9 + [("detail", "differs", "no icon")]
                  + [("detail", "blocked", ACCOUNT)] * 2 + [("detail", "after", ACCOUNT)]
                  + [("detail", "dropped", "duplicate of L004")], mains=("A", "B", "C"))
    _inspected(m, "done", {"L002": "matches"})
    # 13 of 16 rows checked (a row blocked after a difference too), 11 of them work; the duplicate left out
    assert facts.hero(m) == (FIGS(("87%", "14 of 16 features"),
                                  ("75%", "12 of 16 features: 11 on the phone, 1 in the source code only"),
                                  ("69%", "11 of 16 features"), ("0%", "0 of 16 features")),
                             (("Not checked", "13%, 2 features. The source code check stopped early."),
                              ("On the phone", "13 of 16 features could be reached: 11 work, 2 differ."),
                              ("In the source code only", "1 feature read: 1 matches."),
                              ("Main features", "2 of 3 seen working on the phone. In the source code, 1 matches.")),
                             "")
    assert "Left out: 1 feature, as a duplicate." in facts.features_row(m).lines
    v = facts.features_view(m)
    groups = dict(v.groups)  # the row blocked after a difference is with the differing one, as the numbers count it
    assert (len(groups["Differ"]), len(groups["Not checked"])) == (2, 2)
    # one main check each: the chip says it all, no count
    assert [(x.name, x.chip, x.count) for x in v.main] == [("A", "works", ""), ("B", "code_matches", ""),
                                                          ("C", "works", "")]
    assert v.main[1].rows[0].note == ("Checked in the source code only: it matches the original. Not run on the phone "
                                      "because it needs a login, a key or an ID: "
                                      "needs a login.")


def test_the_hero_for_old_failed_and_unfinished_lists(tmp_path):
    from test_records import mig

    def made(name, rows, **kw):
        m = mig(tmp_path / name)
        _feature_list(m, rows, **kw)
        return m

    # old list: 4 of 5 details worked, 1 blocked (account); old_all: everything checked
    old = made("old", [("detail", "works", "")] * 4 + [("detail", "differs", "no icon"), ("detail", "blocked", ACCOUNT)],
               kind="old")
    assert facts.hero(old) == (FIGS(("83%", "5 of 6 features"), ("67%", "4 of 6 features"), ("67%", "4 of 6 features")),
                               (("Not checked", "17%, 1 feature. The source code check didn't run. harmonify can't tell "
                                                "whether it was migrated."),
                                ("On the phone", "5 of 6 features could be reached: 4 work, 1 differs."),
                                ("Main features", facts.OLD_LIST)), "")
    old_all = made("old_all", [("detail", "works", "")] * 3, kind="old")
    assert facts.hero(old_all) == (FIGS(("100%", "3 of 3 features"), ("100%", "3 of 3 features"),
                                        ("100%", "3 of 3 features")),
                                   (("On the phone", "3 of 3 features could be reached: 3 work."),
                                    ("Main features", facts.OLD_LIST)), "")
    # new list: M1 has one row that worked and one blocked (account), no detail checked
    partly = made("partly", [("M1", "works", ""), ("M1", "blocked", ACCOUNT)])
    assert facts.hero(partly) == (FIGS(("50%", "1 of 2 features"), ("50%", "1 of 2 features"), ("50%", "1 of 2 features")),
                                  (("Not checked", "50%, 1 feature. The source code check didn't run. harmonify can't "
                                                   "tell whether it was migrated."),
                                   ("On the phone", "1 of 2 features could be reached: 1 works."),
                                   ("Main features", "0 of 1 seen working on the phone.")), "")
    assert facts.features_view(partly).main[0].count == "1 of 2 checked"
    # a source written '"The App is useless without it: Main.kt:3"' (quoted, capitalised) reads as SOURCE_USELESS
    capitalised_source = made("cap", [("M1", "works", "")], sources={"A": '"The App is useless without it: Main.kt:3"'})
    assert facts.features_view(capitalised_source).main[0].source == facts.SOURCE_USELESS
    assert facts.features_view(partly).main[0].source == 'From the app\'s description: "A for all"'  # never doubled
    # better rows get their own group; old lists use the flat legend
    with_better = made("better", [("M1", "works", ""), ("M1", "works", "better: Android 10 lacks the blur")])
    assert facts.features_view(with_better).groups[0][0] == "Better than the original"
    stock = made("stock", [("M1", "works", "native: Android AlertDialog -> HarmonyOS AlertDialog"),
                           ("M1", "works", "native: the system sheet")])
    assert [(r.android_note, r.note) for r in facts.features_view(stock).main[0].rows] == [
        ("Android AlertDialog", "HarmonyOS's own design: HarmonyOS AlertDialog"),
        (facts.ANDROID_STOCK, "HarmonyOS's own design: the system sheet")]
    # a main feature with 2 rows worked on the phone and 1 blocked row the code check matched
    mixed = made("mixed", [("M1", "works", ""), ("M1", "works", ""), ("M1", "blocked", ACCOUNT), ("detail", "works", "")])
    _inspected(mixed, "done", {"L003": "matches"})
    v = facts.features_view(mixed)
    assert (v.main[0].chip, v.main[0].count) == ("phone_and_code", "2 on the phone, 1 in the code only")
    assert dict(facts.hero(mixed)[1])["Main features"] == "0 of 1 seen working on the phone. In the source code, 1 matches."
    # a better row linked to a main feature shows in its main feature's table and in the Better group
    assert "L002" in _ids(facts.features_view(with_better).groups[0][1])
    assert "L002" in _ids(facts.features_view(with_better).main[0].rows)
    assert facts.features_view(old).legend == facts.FEATURES_LEGEND_FLAT.format(platform="Android")
    assert facts.SCORE_HOW_FLAT in facts.features_row(old).lines and facts.SCORE_HOW not in facts.features_row(old).lines
    maker_failed = made("failed", [], kind="maker_failed")
    assert facts.hero(maker_failed) == ((), (), facts.NO_SCORE_MAKER_FAILED)
    unfinished = made("unfinished", [("detail", "works", "")], kind="unfinished")
    assert facts.hero(unfinished) == ((), (), facts.NO_SCORE_UNFINISHED)
    no_list = mig(tmp_path / "none")
    assert facts.hero(no_list) == ((), (), "")


def test_the_main_features_row_counts_those_seen_working_on_the_phone(tmp_path):
    from test_records import mig

    one = mig(tmp_path / "one")
    _feature_list(one, [("M1", "works", ""), ("M2", "differs", "x" * 200), ("M3", "open", "")], mains=("A", "B", "C"))
    assert facts.hero(one)[1:] == ((("Not checked", "33%, 1 feature. The run ended before the phone check. harmonify "
                                                    "can't tell whether it was migrated."),
                                    ("On the phone", "2 of 3 features could be reached: 1 works, 1 differs."),
                                    ("Main features", "1 of 3 seen working on the phone.")), "")
    two = mig(tmp_path / "two")
    _feature_list(two, [("M1", "differs", "no icon"), ("M2", "platform", "no widget")], mains=("A", "B"))
    assert dict(facts.hero(two)[1])["Main features"] == "0 of 2 seen working on the phone."


def test_agreement_counts_only_reached_sample_rows_and_cant_tell_is_a_miss():
    rec = {"state": "done", "sample": {"worked": ["L1", "L2", "L3"], "failed": ["L4"]}, "reached": ["L1", "L2", "L4"],
           "answers": {"L1": {"result": "matches"}, "L2": {"result": "can't tell"}, "L4": {"result": "differs"}}}
    assert facts.agreement(rec) == facts.Agreement(1, 2, 1, 1, 3, 1, False)
    cut = rec | {"reached": ["L1", "L2"]}  # the broken side was drawn but never reached
    assert "they didn't get to the features the phone found broken" in facts.agreement_text(cut, ["differs"])
    none = rec | {"sample": {"worked": ["L1"], "failed": []}}  # no failed row drawn
    assert "there were no features the phone found broken" in facts.agreement_text(none, [])
    assert "all things HarmonyOS can't provide" in facts.agreement_text(none, ["platform", "platform"])
    # one was blocked after a real difference (never drawn): not a HarmonyOS limit
    assert "found differences, but none the code check could be tested on" in facts.agreement_text(none, ["platform", "differs"])


def test_a_code_check_without_a_clean_finish_never_reads_as_a_result(tmp_path):
    from harmonify.migration import inspection
    from test_records import mig

    def made(name, state, **kw):
        m = mig(tmp_path / name)
        _feature_list(m, [("M1", "works", ""), ("M2", "blocked", ACCOUNT)], mains=("A", "B"))
        _inspected(m, state, **kw)
        return m

    # a stopped record that kept sample ids: no agreement, no "didn't reach", no "didn't run"
    m = made("stopped", "stopped", why=inspection.STOPPED, sample={"worked": ["L001"], "failed": []}, reached=[])
    stopped_rec = inspection.record_for(m, "s1")
    assert facts.agreement(stopped_rec) is None
    assert facts.CHECK_NO_RESULT.format(why="the run stopped during the code check") in facts.features_row(m).lines
    assert facts.features_view(m).main[1].chip == "not_checked" and facts.features_view(m).trust == ""
    assert dict(facts.hero(m)[1])["Not checked"].startswith("50%, 1 feature. The source code check ended without results.")
    # skipped "nothing was blocked", discarded "list"
    m2 = made("skipped", "skipped", why=inspection.NOTHING_BLOCKED)
    assert facts.CHECK_NOTHING_BLOCKED in facts.features_row(m2).lines
    m3 = made("discarded", "discarded", why=inspection.CHANGED_LIST, changed="list")
    assert facts.CHECK_CHANGED_LIST in facts.features_row(m3).lines and "discarded" in dict(facts.hero(m3)[1])["Not checked"]


def test_an_empty_code_check_how_never_leaves_a_bare_colon_and_cant_tell_alone_is_not_checked_in_code(tmp_path):
    from harmonify.migration import inspection
    from test_records import mig

    m = mig(tmp_path)
    _feature_list(m, [("M1", "works", ""), ("M2", "blocked", ACCOUNT), ("detail", "blocked", ACCOUNT)],
                  mains=("A", "B"))
    _inspected(m, "done", {"L002": "can't tell", "L003": "differs"})  # both with an empty `how`
    v = facts.features_view(m)
    notes = [v.main[1].rows[0].note, *(c.note for _, rows in v.groups for c in rows if c.id == "L003")]
    assert notes[0].startswith(f"The code check couldn't tell: {inspection.NO_ANSWER}. Not run on the phone because")
    assert notes[1].startswith("Checked in the source code only: no details given. Not run on the phone because")
    # the done record gave B only `can't tell`: never "checked in the source code"
    assert dict(facts.hero(m)[1])["Main features"] == "1 of 2 seen working on the phone."  # B: only can't tell


def _anchors_json(m, n, aborted=False):
    units = [{"id": f"A{k:03}", "screen": "S01", "kind": "click", "file": "app/src/Main.kt", "line": 10 * k,
              "name": f"button{k}", "label": f"Label <{k}>"} for k in range(1, n + 1)]
    m.records.mkdir(parents=True, exist_ok=True)
    (m.records / "anchors.json").write_text(json.dumps(
        {"version": 1, "screens": [{"id": "S01", "name": "Main", "file": "app/src/Main.kt"}], "units": units,
         "dropped": {}, "cut": False} | ({"aborted": True} if aborted else {})))


def _anchor(m, cites, units=5, not_user_facing=None):
    """Turn on anchors for the list in `m`: `cites` maps a row id to its anchors."""
    from harmonify.migration import features

    with features.edit(m.data) as d:
        d["list"]["anchors"] = {"version": 1, "units": units, "cut": False}
        d["list"]["not_user_facing"] = not_user_facing or {}
        for r in d["rows"]:
            r["anchors"] = cites.get(r["id"], [])


def test_report_shows_anchor_coverage_and_the_two_lists(tmp_path):
    from test_records import mig

    from harmonify.migration import features

    m = mig(tmp_path)
    _feature_list(m, [("M1", "works", ""), ("detail", "works", ""), ("detail", "differs", "no icon")])
    _anchors_json(m, 5)
    _anchor(m, {"L001": ["A001"], "L002": ["A002", "A003"]}, not_user_facing={"A004": "dead"})
    v = facts.features_view(m)
    assert v.places == ("harmonify found 5 places in the source code where a user can do or see something. "
                        "The feature list checks 3 of them.")
    assert v.place_lists == (
        ("1 was left out as not user-facing", (facts.Place("button4", "Label <4>", "app/src/Main.kt:40", "dead"),)),
        ("1 wasn't covered", (facts.Place("button5", "Label <5>", "app/src/Main.kt:50", ""),)))
    page = render._features(m)
    assert "<summary><span class=\"mn\">1 was left out as not user-facing</span>" in page
    assert "1 wasn&#x27;t covered" in page and "Label &lt;5&gt;" in page and "app/src/Main.kt:50" in page

    _anchors_json(m, 0, aborted=True)  # read from records/anchors.json, list.anchors set or not
    with features.edit(m.data) as d:
        del d["list"]["anchors"]
    v = facts.features_view(m)
    assert (v.places, v.place_lists) == (facts.ANCHORS_ABORTED, ())

    (m.records / "anchors.json").unlink()
    v = facts.features_view(m)
    assert (v.places, v.place_lists) == ("", ())
    assert "harmonify found" not in render._features(m)


def test_the_hero_of_a_run_that_checked_little_says_so(tmp_path):
    """A run that checked little says so: 3 main features blocked, 31 rows work, 431 blocked."""
    from test_records import mig

    m = mig(tmp_path)
    rows = ([(f"M{i}", "blocked", ACCOUNT) for i in (1, 2, 3)] + [("detail", "works", "")] * 31
            + [("detail", "after", ACCOUNT)] * 28 + [("detail", "blocked", "tool: put-file: a")] * 214
            + [("detail", "blocked", ACCOUNT)] * 105 + [("detail", "blocked", "failure: a full disk")] * 67
            + [("detail", "blocked", "phone: no SIM")] * 3 + [("detail", "blocked", "other: x")] * 11)
    _feature_list(m, rows, mains=("A", "B", "C"))
    assert facts.hero(m) == (FIGS(("13%", "59 of 462 features"), ("7%", "31 of 462 features"), ("7%", "31 of 462 features")),
                             (("Not checked", "87%, 403 features. The source code check didn't run. harmonify can't tell "
                                              "whether they were migrated."),
                              ("On the phone", "59 of 462 features could be reached: 31 work, 28 differ."),
                              ("Main features", "0 of 3 could be run on the phone.")), "")
    every = mig(tmp_path / "every")
    _feature_list(every, [("M1", "works", "")] + [("detail", "works", "")] * 4)
    assert facts.hero(every) == (FIGS(("100%", "5 of 5 features"), ("100%", "5 of 5 features"), ("100%", "5 of 5 features")),
                                 (("On the phone", "5 of 5 features could be reached: 5 work."),
                                  ("Main features", "1 of 1 seen working on the phone.")), "")


def _run_shape(m, works, differs, code, unreached=0, untried=0, ending="", results=True):
    """A list of `works` and `differs` rows checked on the phone, blocked rows answered by the code check (`code`: a
    {result: count}), `unreached` blocked rows it didn't get to and `untried` rows; the code check only with `code`."""
    answers = [r for r, c in code.items() for _ in range(c)]
    _feature_list(m, [("M1", "works", "")] + [("detail", "works", "")] * (works - 1)
                  + [("detail", "differs", "no icon")] * differs
                  + [("detail", "blocked", ACCOUNT)] * (len(answers) + unreached) + [("detail", "open", "")] * untried)
    first = works + differs + 1
    if code:
        _inspected(m, "done", {f"L{first + k:03d}": r for k, r in enumerate(answers)}, ending=ending, results=results)


def test_the_hero_row_places_each_feature_once_and_its_shares_add_up_to_100(tmp_path):
    """Each feature is placed once, the phone first, then the code check, and the shares add up to 100."""
    from test_records import mig

    sudoku = mig(tmp_path / "sudoku")
    _run_shape(sudoku, 252, 1, {"matches": 8, "differs": 5, "missing": 2})
    assert [f.value for f in facts.hero(sudoku)[0]] == ["99%", "97%", "94%", "1%"]
    same = mig(tmp_path / "same")  # the same count shows the same share in every number
    _run_shape(same, 1, 0, {"missing": 1}, unreached=1, ending="timeout")
    assert [f.value for f in facts.hero(same)[0]] == ["34%", "34%", "34%", "33%"]
    low = mig(tmp_path / "low")  # 1 of 200 migrated: lifted to 1%, never 0%
    _run_shape(low, 1, 0, {"missing": 1}, unreached=198)
    assert [f.value for f in facts.hero(low)[0]] == ["1%", "1%", "1%", "1%"]
    none = mig(tmp_path / "none")  # nothing migrated: 0%, never below
    ids = _feature_list(none, [("M1", "blocked", ACCOUNT)] + [("detail", "blocked", ACCOUNT)] * 7)
    _inspected(none, "done", {ids[0]: "missing"})
    assert [f.value for f in facts.hero(none)[0]] == ["0%", "0%", "0%", "13%"]
    code = mig(tmp_path / "code")  # every match from the code check: the split says so
    ids = _feature_list(code, [("M1", "blocked", ACCOUNT), ("detail", "blocked", ACCOUNT)])
    _inspected(code, "done", dict.fromkeys(ids, "matches"))
    assert facts.hero(code)[0][1].detail == "2 of 2 features: 0 on the phone, 2 in the source code only"
    stopped = mig(tmp_path / "stopped")  # no code check: no "not migrated"
    _run_shape(stopped, 38, 0, {}, untried=115)
    assert facts.hero(stopped)[:2] == (
        FIGS(("25%", "38 of 153 features"), ("25%", "38 of 153 features"), ("25%", "38 of 153 features")),
        (("Not checked", "75%, 115 features. The run ended before the phone check. harmonify can't tell whether they "
                         "were migrated."),
         ("On the phone", "38 of 153 features could be reached: 38 work."),
         ("Main features", "1 of 1 seen working on the phone.")))


def test_a_feature_built_and_never_checked_is_not_called_not_tried(tmp_path):
    """A row marked built and never checked counts as not checked, but the report says it was built."""
    from harmonify.migration import features
    from test_records import mig

    m = mig(tmp_path / "built")
    ids = _feature_list(m, [("M1", "open", ""), ("M2", "open", ""), ("detail", "open", ""), ("detail", "open", ""),
                            ("detail", "works", "")], mains=("A", "B"))
    before = facts.hero(m)
    with features.edit(m.data) as d:
        features.built(d, [ids[0], ids[2]], 1)
    assert facts.hero(m) == before  # the AI's word that it is built moves no number
    view = facts.features_view(m)
    assert [(x.chip, x.rows[0].note) for x in view.main] == [
        ("built", "The AI marked it as built, but it was not checked before the run ended."), ("not_tried", "Not tried before the run ended.")]
    groups = {label: [(r.id, r.note) for r in rows] for label, rows in view.groups}
    assert groups["Built, not checked"] == [(ids[2], "The AI marked it as built, but it was not checked before the run ended.")]
    assert groups["Not tried"] == [(ids[3], "Not tried before the run ended.")]
    assert "Built, not checked" in render.render(m)


def test_the_hero_reads_word_for_word_as_310s_two_reference_images(tmp_path):
    from test_records import mig

    ios = mig(tmp_path / "ios")  # 10 main features, all blocked; the code check: 8 match, 2 differ
    ids = _feature_list(ios, [(f"M{i}", "blocked", ACCOUNT) for i in range(1, 11)] + [("detail", "works", "")] * 65
                        + [("detail", "differs", "x")] * 5 + [("detail", "blocked", ACCOUNT)] * 315,
                        mains=tuple("ABCDEFGHIJ"))
    code = ["matches"] * 8 + ["differs"] * 2 + ["matches"] * 142 + ["differs"] * 128 + ["missing"] * 14
    _inspected(ios, "done", dict(zip(ids[:10] + ids[80:], code)), ending="timeout")
    assert facts.hero(ios)[:2] == (
        FIGS(("88%", "350 of 395 features"), ("54%", "215 of 395 features: 65 on the phone, 150 in the source code only"),
             ("16%", "65 of 395 features"), ("4%", "14 of 395 features, each named below")),
        (("Not checked", "8%, 31 features. The source code check ran out of time."),
         ("On the phone", "70 of 395 features could be reached: 65 work, 5 differ."),
         ("In the source code only", "294 features read: 150 match, 130 differ, 14 are missing."),
         ("Main features", "0 of 10 could be run on the phone. In the source code, 8 match and 2 differ.")))
    notes = mig(tmp_path / "notes")  # 7 main features: 6 work on the phone, 1 differs there
    ids = _feature_list(notes, [(f"M{i}", "works", "") for i in range(1, 7)] + [("M7", "differs", "x")]
                        + [("detail", "works", "")] * 110 + [("detail", "differs", "x")] * 2
                        + [("detail", "blocked", ACCOUNT)] * 38, mains=tuple("ABCDEFG"))
    _inspected(notes, "done", dict(zip(ids[119:], ["matches"] * 9 + ["differs"] * 23 + ["missing"] * 6)))
    assert facts.hero(notes)[:2] == (
        FIGS(("96%", "151 of 157 features"), ("80%", "125 of 157 features: 116 on the phone, 9 in the source code only"),
             ("74%", "116 of 157 features"), ("4%", "6 of 157 features, each named below")),
        (("On the phone", "119 of 157 features could be reached: 116 work, 3 differ."),
         ("In the source code only", "38 features read: 9 match, 23 differ, 6 are missing."),
         ("Main features", "6 of 7 seen working on the phone.")))


def test_main_features_the_run_never_reached_arent_called_impossible_and_a_missing_one_isnt_differs(tmp_path):
    from test_records import mig

    m = mig(tmp_path / "m")
    _feature_list(m, [("detail", "works", ""), ("M1", "open", ""), ("M2", "open", "")], mains=("A", "B"))
    assert dict(facts.hero(m)[1])["Main features"] == "0 of 2 seen working on the phone."
    gone = mig(tmp_path / "gone")
    ids = _feature_list(gone, [("detail", "works", ""), ("M1", "blocked", ACCOUNT)], mains=("A",))
    _inspected(gone, "done", {ids[1]: "missing"})
    assert facts.features_view(gone).main[0].chip == "missing"
    from harmonify.report import render
    assert ">Not migrated<" in render.render(gone)
    two = mig(tmp_path / "two")  # an older list: one main feature with two rows shows its count
    ids = _feature_list(two, [("detail", "works", ""), ("M1", "blocked", ACCOUNT), ("M1", "blocked", ACCOUNT)], mains=("A",))
    _inspected(two, "done", {ids[1]: "missing", ids[2]: "differs"})
    assert (facts.features_view(two).main[0].chip, facts.features_view(two).main[0].count) == (
        "missing", "1 not migrated (code only)")


def test_a_code_check_from_before_missing_gives_no_not_migrated_and_several_reasons_are_counted(tmp_path):
    from test_records import mig

    old = mig(tmp_path / "old")  # its differs may hide a missing feature: counted as migrated, no fourth number
    _run_shape(old, 3, 0, {"matches": 1, "differs": 1, "can't tell": 1}, untried=2, results=False)
    figures, rows = facts.hero(old)[:2]
    assert [(f.value, f.label) for f in figures] == [("62%", "migrated"), ("50%", "match the original"),
                                                    ("38%", "seen working on the phone")]
    assert rows[0] == ("Not checked", "38%, 3 features. 2 because the run ended before the phone check and 1 because "
                                      "the source code check couldn't tell. harmonify can't tell whether they were migrated.")


def test_a_missing_feature_is_named_under_not_migrated(tmp_path):
    from test_records import mig

    m = mig(tmp_path)
    _feature_list(m, [("M1", "works", ""), ("detail", "blocked", ACCOUNT), ("detail", "after", ACCOUNT)])
    _inspected(m, "done", {"L002": "missing", "L003": "missing"})
    groups = dict(facts.features_view(m).groups)
    assert [c.id for c in groups["Not migrated"]] == ["L002"]  # L003 differed on the phone first: it stays there
    assert groups["Not migrated"][0].note.startswith("The source code check found it missing from the migrated app: "
                                                     "no details given. Not run on the phone because")
    assert [c.id for c in groups["Differ"]] == ["L003"]
    assert "In the source code it's missing from the migrated app" in groups["Differ"][0].note
    # the code check caught a feature the phone saw failing when it calls it missing
    rec = {"state": "done", "sample": {"worked": [], "failed": ["L001"]}, "reached": ["L001"],
           "answers": {"L001": {"result": "missing"}}}
    assert facts.agreement(rec).caught == 1


def test_a_row_that_works_on_the_phone_shows_a_difference_the_code_check_found(tmp_path):
    """A sampled row the phone saw working stays `works`, its note carrying what the code check found."""
    from test_records import mig

    m = mig(tmp_path)
    _feature_list(m, [("M1", "works", ""), ("detail", "works", ""), ("detail", "works", ""), ("detail", "works", "")])
    how = {"L001": "the bar only opens after release", "L002": "nothing clears the saved account"}
    _inspected(m, "done", {"L001": "differs", "L002": "missing", "L003": "matches", "L004": "missing"},
               sample={"worked": ["L001", "L002", "L003"], "failed": []}, how=how | {"L004": "no sign-out call"})
    view = facts.features_view(m)
    rows = {c.id: c for _, group in view.groups for c in group} | {c.id: c for x in view.main for c in x.rows}
    assert {c.chip for c in rows.values()} == {"works"}
    assert all(how[i] in rows[i].note for i in how)
    assert rows["L003"].note == rows["L004"].note  # `matches`, and the row outside the sample: the plain note
    assert not any(text in rows["L004"].note for text in (*how.values(), "no sign-out call"))


def test_a_right_migration_is_never_a_difference(tmp_path):
    """A feature done HarmonyOS's own way matches; one with nothing to migrate is left out, as a duplicate."""
    from test_records import mig

    m = mig(tmp_path)
    _feature_list(m, [("M1", "works", ""), ("M1", "blocked", ACCOUNT)] + [("detail", "blocked", ACCOUNT)] * 3)
    _inspected(m, "done", {"L002": "replaced", "L003": "nothing to migrate", "L004": "differs", "L005": "missing"})
    figures, rows = facts.hero(m)[:2]
    assert [(f.value, f.detail) for f in figures] == [
        ("75%", "3 of 4 features"), ("50%", "2 of 4 features: 1 on the phone, 1 in the source code only"),
        ("25%", "1 of 4 features"), ("25%", "1 of 4 features, each named below")]
    assert rows[:3] == (("On the phone", "1 of 4 features could be reached: 1 works."),
                        ("In the source code only", "3 features read: 1 matches, 1 differs, 1 is missing."),
                        ("Nothing to migrate", "1 feature had nothing to migrate and is left out, named below."))
    view = facts.features_view(m)
    assert view.main[0].chip == "phone_and_code"  # M1: works on the phone, its other row replaced
    groups = dict(view.groups)
    assert [(c.id, c.chip) for c in groups["Follows HarmonyOS's own design"]] == [("L002", "code_native")]
    assert groups["Follows HarmonyOS's own design"][0].note.startswith("Checked in the source code only")
    from harmonify.report import render
    assert ">Code only: HarmonyOS design<" in render.render(m) and ">Nothing to migrate<" in render.render(m)
    assert [c.id for c in groups["Nothing to migrate"]] == ["L003"]
    assert [c.id for c in groups["Checked in the source code only"]] == ["L004"]
    rec = {"state": "done", "sample": {"worked": ["L001"], "failed": []}, "reached": ["L001"],
           "answers": {"L001": {"result": "replaced"}}}
    assert facts.agreement(rec).confirmed == 1  # the phone saw it working: the code check agrees


def test_a_main_feature_whose_only_row_was_blocked_after_a_difference_doesnt_work(tmp_path):
    """A main feature whose only row differed and was then blocked doesn't work, and the row keeps both reasons."""
    from test_records import mig

    m = mig(tmp_path)
    _feature_list(m, [("M1", "after", ACCOUNT)], mains=("A",))
    _inspected(m, "done", {"L001": "matches"})
    figures, rows, _ = facts.hero(m)
    assert [f.value for f in figures] == ["100%", "0%", "0%", "0%"]
    rows = dict(rows)
    assert rows["On the phone"] == "1 of 1 feature could be reached: 1 differs."
    assert rows["Main features"] == "0 of 1 seen working on the phone."
    row = facts.features_view(m).main[0].rows[0]
    assert row.chip == "differs" and row.note.startswith("no icon. Not checked on the phone again because it needs a login")
    assert row.note.endswith(". In the source code it matches the original.") and "Not run on the phone" not in row.note


def test_the_report_warns_about_the_tools_version_setup_and_doctor_name(tmp_path, monkeypatch):
    """The report warns about a Beta tools version as setup and doctor do."""
    from harmonify.ai import backend
    from harmonify.migration import layout, rules
    from harmonify.toolchain import huawei
    from test_index import make
    monkeypatch.setattr(huawei, "_this", lambda: "linux-x64")
    monkeypatch.setattr(huawei, "KNOWN", {"commandline-tools-linux-x64-26.0.0.865.zip": huawei.Known("b" * 64)})
    monkeypatch.setitem(backend._LIVE, "claude", backend.Login(True, "subscription"))
    tools = tmp_path / "tools"
    (tools / "sdk/default").mkdir(parents=True)
    (tools / "version.txt").write_text("# Command Line Tools(linux-x64)\n# Version: 26.0.0.621\n")
    (tools / "sdk/default/sdk-pkg.json").write_text('{"data": {"platformVersion": "26.0.0", "apiVersion": "26"}}')
    config.set_value("harmonyos_tools_dir", str(tools))
    m = make("Cool_20261024-100000")
    layout.write_record(m, json.loads(m.record_file.read_text()) | {"run": rules.current("claude")})
    row = facts.run_info(m).tools
    assert huawei.warning("26.0.0.621", 26, "en") in row  # the warning setup and doctor show
    assert "26.0.0.621" in row[0]  # and the same version for the tools ahead of it
    record = json.loads(m.record_file.read_text())
    del record["run"]["tools_own_version"]  # a run recorded before the tools' own version: its platform version
    layout.write_record(m, record)
    assert facts.run_info(m).tools == ["26.0.0, SDK API 26.", *filter(None, [huawei.warning("26.0.0", 26, "en")])]


def test_a_row_not_run_on_the_phone_says_why_once_and_ends_with_one_full_stop(tmp_path):
    from harmonify.migration import records
    from test_records import mig

    m = mig(tmp_path)
    _feature_list(m, [("detail", "blocked", "release"), ("detail", "blocked", "release: only in the signed APK.")])
    records.append(m, "final-build", ok=True, errors=0, snapshot="s1")
    records.append(m, "inspect", snapshot="s1", state="done", why="", changed="", start="2026-10-31T10:00:00Z",
                   end="2026-10-31T10:05:00Z", rows=["L002"], sample={"worked": [], "failed": []}, reached=["L002"],
                   outside=False, answers={"L002": {"result": "differs", "how": "the screen is hidden.", "source": [],
                                                    "migrated": []}})
    notes = {c.id: c.note for _, rows in facts.features_view(m).groups for c in rows}
    assert notes == {"L001": "Not run on the phone because it runs only in a release build.",  # `release`: no words
                     "L002": "Checked in the source code only: the screen is hidden. Not run on the phone because it "
                             "runs only in a release build: only in the signed APK."}


def test_an_ios_runs_phones_name_the_simulator(tmp_path):
    """An iOS run-start records no source (the Simulator starts after it); its original-app record names it."""
    from harmonify.migration import layout

    m = M(tmp_path / "ios")
    m.records.mkdir(parents=True)
    layout.write_record(m, {"format": layout.FORMAT, "source_platform": "ios"})
    _records(m, {"type": "run-start", "hm_serial": "ABC2259", "source": ""},
             {"type": "original-app", "installed": True, "device": "U", "simulator": True})
    assert facts.run_info(m).phones == ["HarmonyOS phone, serial ending 2259", "iOS Simulator, harmonify's own"]
    phone = M(tmp_path / "iphone")  # the customer's own iPhone
    phone.records.mkdir(parents=True)
    layout.write_record(phone, {"format": layout.FORMAT, "source_platform": "ios"})
    _records(phone, {"type": "run-start", "hm_serial": "ABC2259", "source": ""},
             {"type": "original-app", "installed": True, "device": "00000000-0000000000000001", "iphone": True},
             {"type": "resume", "id": "p1", "hm_serial": "ABC2259", "source": "00000000-0000000000000001"})
    assert facts.run_info(phone).phones == ["HarmonyOS phone, serial ending 2259", "Your iPhone, ID ending 0001"]


def test_an_iphone_runs_limits_say_what_was_left_out_and_cleared(tmp_path):
    """An iPhone run's report says what signing left out and what the end cleared, never the Android kept-copy line."""
    from harmonify.migration import layout

    def limits(*end):
        m = M(tmp_path / f"m{len(end)}{bool(end and end[0]['wiped'])}")
        m.records.mkdir(parents=True)
        layout.write_record(m, {"format": layout.FORMAT, "source_platform": "ios"})
        _records(m, {"type": "run-start", "hm_serial": "ABC2259", "source": ""},
                 {"type": "original-app", "installed": True, "device": "U", "iphone": True, "clean": False,
                  "dropped": ["aps-environment", "com.apple.developer.icloud-services", "keychain-access-groups"],
                  "extensions": ["Share"]},
                 *end)
        return " ".join(facts.limits(m))

    done = limits({"type": "original-removed", "wiped": True, "removed": True})
    assert "push notifications" in done and "iCloud" in done and "keychain sharing" in done and "Share" in done
    assert "Android" not in done
    assert "keychain" in done
    left = limits({"type": "original-removed", "wiped": False, "removed": True})
    assert "next start" in left  # not cleared: the next start with the iPhone plugged in clears it
    assert "next start" in limits()  # a killed run: no end record


def test_the_emulator_line_names_the_runs_abi(tmp_path, monkeypatch):
    """The emulator line names the run's own ABI, never that of the computer building the report."""
    from harmonify.toolchain import android_sdk

    monkeypatch.setattr(android_sdk, "ABI", "arm64-v8a")
    line = "Android emulator: Android 16 (API 36), Google APIs, {}, image revision 7"
    old = M(tmp_path / "old")
    _records(old, {"type": "run-start", "source": "emulator", "emulator_image": "7"})
    assert line.format("x86_64") in facts.run_info(old).phones
    mac = M(tmp_path / "mac")
    _records(mac, {"type": "run-start", "source": "emulator", "emulator_image": "7", "emulator_abi": "arm64-v8a"})
    assert line.format("arm64-v8a") in facts.run_info(mac).phones



def test_a_migration_fixed_on_another_ai_names_both_in_the_data_rows(tmp_path):
    """A switch to another AI gives one "Sent to" row per AI in run order, each with its own traffic."""
    from harmonify.migration import layout, records

    m = M(tmp_path / "Cool_20261024-100000")
    m.records.mkdir(parents=True)
    layout.write_record(m, {"project": str(tmp_path / "Cool"), "run": {"ai": "claude"}})
    records.append(m, "run-start", sync=True, ai="claude")
    uses = facts.ToolUse(0, {}, 0, [])
    assert [r.label for r in facts.data_rows(m, uses) if r.label.startswith("Sent to")] == ["Sent to Anthropic (Claude)"]

    layout.write_record(m, {"project": str(tmp_path / "Cool"), "run": {"ai": "gpt"}})
    records.append(m, "run-start", sync=True, ai="gpt")
    rows = facts.data_rows(m, uses)
    assert [r.label for r in rows if r.label.startswith("Sent to")] == ["Sent to Anthropic (Claude)",
                                                                       "Sent to OpenAI (GPT)"]
    traffic = next(r for r in rows if r.label == "Other traffic").lines
    assert [x for x in traffic if "usage data" in x] == ["Claude Code's own usage data and error reports go to Anthropic",
                                                         "Codex's own usage data and error reports go to OpenAI"]


def test_a_custom_service_left_for_another_ai_is_named_as_it_ran(tmp_path, monkeypatch):
    """A custom service left for another AI is named as its run-start recorded it, with its caveat."""
    from harmonify.ai import custom
    from harmonify.migration import layout, records

    monkeypatch.setattr(custom, "current", lambda: custom.Service("https://other.example.org/v1", "openai", "m2"))
    m = M(tmp_path / "Cool_20261024-100000")
    m.records.mkdir(parents=True)
    service = {"url": "https://api.example.com/anthropic", "format": "anthropic", "key": True, "images": False}
    records.append(m, "run-start", sync=True, ai="custom", custom=service)
    layout.write_record(m, {"project": str(tmp_path / "Cool"), "run": {"ai": "gpt"}})
    records.append(m, "run-start", sync=True, ai="gpt")
    sent = [r.label for r in facts.data_rows(m, facts.ToolUse(0, {}, 0, [])) if r.label.startswith("Sent to")]
    assert sent[0].startswith("Sent to api.example.com") and "other.example.org" not in " ".join(sent), sent
    assert facts.own_service(m) == ("api.example.com", False)


def test_a_switched_migration_reports_each_ais_own_searches_consent_and_service(tmp_path, monkeypatch):
    """A switched migration reports each AI's own searches, outside reads, consent and service."""
    from harmonify import consent
    from harmonify.migration import layout, records

    m = M(tmp_path / "Cool_20261024-100000")
    m.records.mkdir(parents=True)
    anthropic, openai = consent.provider_of("claude"), consent.provider_of("gpt")
    for kind in ("consent", "ack"):
        consent.record(anthropic, kind)
    records.append(m, "run-start", sync=True, t="2020-01-01T00:00:00Z")  # an old one: no ai; before OpenAI's consent
    records.append(m, "round", sync=True, n=1, stream="1.jsonl")
    search = {"type": "assistant", "message": {"id": "m", "content": [
        *({"type": "tool_use", "id": f"s{i}", "name": "WebSearch", "input": {"query": "q"}} for i in range(2)),
        {"type": "tool_use", "id": "r1", "name": "Read", "input": {"file_path": f"{ROOT}etc/hosts"}}]}}
    _stream(m, 1, search, {"type": "user", "message": {"content": [
        {"type": "tool_result", "tool_use_id": "r1", "is_error": False, "content": ""}]}})
    for kind in ("consent", "ack"):
        consent.record(openai, kind)
    layout.write_record(m, {"project": str(tmp_path / "Cool"), "run": {"ai": "gpt"}})
    records.append(m, "run-start", sync=True, ai="gpt")
    records.append(m, "round", sync=True, n=2, stream="2.jsonl")
    _stream(m, 2, {"type": "assistant", "message": {"id": "m2", "content": [
        {"type": "tool_use", "id": "s9", "name": "WebSearch", "input": {"query": "q"}}]}})
    uses = facts.tool_use(m)
    assert uses.searches_by == {"Anthropic": 2, "OpenAI": 1}
    assert uses.outside_by == {("claude", "Anthropic"): [native("etc/hosts")]}
    rows = facts.data_rows(m, uses)
    found = next(r for r in rows if r.label == "Searches and documentation").lines
    assert [x for x in found if x.startswith("Web searches")] == [
        "Web searches through Anthropic and its search partner: 2", "Web searches through OpenAI and its search partner: 1"]
    sent = {r.label: r.lines for r in rows if r.label.startswith("Sent to")}
    assert list(sent) == ["Sent to Anthropic (Claude)", "Sent to OpenAI (GPT)"]
    assert any(x.startswith("You agreed to what is sent to OpenAI") for x in sent["Sent to OpenAI (GPT)"])
    assert native("etc/hosts") in sent["Sent to Anthropic (Claude)"]
    assert not any(x == native("etc/hosts") or x.startswith(facts.OUTSIDE) for x in sent["Sent to OpenAI (GPT)"])

    # two custom services, each with the model its run recorded
    for host, model in (("a.example", "glm-a"), ("b.example", "glm-b")):
        service = {"url": f"https://{host}/v1", "format": "openai", "key": True, "images": True}
        records.append(m, "run-start", sync=True, ai="custom", custom=service, model=model)
    labels = [r.label for r in facts.data_rows(m, uses) if r.label.startswith("Sent to")]
    assert labels[2:] == ["Sent to a.example (glm-a)", "Sent to b.example (glm-b)"], labels


def test_files_of_an_ai_with_no_run_yet_are_listed_under_the_last_row(tmp_path, monkeypatch):
    """Files read by a stream with no run yet go under the last row, the recorded service's."""
    from harmonify.migration import layout, records

    m = M(tmp_path / "Cool_20261024-100000")
    m.records.mkdir(parents=True)
    monkeypatch.setattr(config, "harmonyos_tools_dir", lambda: tmp_path / "tools")

    def reads(n, path):
        _stream(m, n, {"type": "assistant", "message": {"id": f"m{n}", "content": [
            {"type": "tool_use", "id": f"r{n}", "name": "Read", "input": {"file_path": path}}]}},
            {"type": "user", "message": {"content": [
                {"type": "tool_result", "tool_use_id": f"r{n}", "is_error": False, "content": ""}]}})

    records.append(m, "run-start", sync=True, ai="claude")
    records.append(m, "round", sync=True, n=1, stream="1.jsonl")
    reads(1, f"{ROOT}etc/hosts")
    records.append(m, "run-start", sync=True, ai="gpt")
    records.append(m, "round", sync=True, n=2, stream="2.jsonl")
    reads(2, f"{ROOT}etc/passwd")
    service = {"url": "https://a.example/v1", "format": "openai", "key": True, "images": True}
    layout.write_record(m, {"project": str(tmp_path / "Cool"), "run": {"ai": "custom", "custom": service, "model": "glm-x"}})
    reads(3, f"{ROOT}opt/notes")
    uses = facts.tool_use(m)
    assert uses.outside_by[("custom", "a.example")] == [native("opt/notes")]
    sent = {r.label: r.lines for r in facts.data_rows(m, uses) if r.label.startswith("Sent to")}
    assert list(sent) == ["Sent to Anthropic (Claude)", "Sent to OpenAI (GPT)"]
    assert native("etc/hosts") in sent["Sent to Anthropic (Claude)"]
    assert native("opt/notes") not in sent["Sent to Anthropic (Claude)"]
    assert {native("etc/passwd"), native("opt/notes")} <= set(sent["Sent to OpenAI (GPT)"])


def test_a_round_stopped_before_its_first_event_is_named_by_its_runs_ai(tmp_path):
    """A round stopped before its first event belongs to its run's AI, else the migration's own."""
    from harmonify.migration import layout, records

    m = M(tmp_path / "Cool_20261024-100000")
    m.records.mkdir(parents=True)
    layout.write_record(m, {"project": str(tmp_path / "Cool"), "run": {"ai": "gpt"}})
    records.append(m, "run-start", sync=True, ai="claude")
    records.append(m, "round", sync=True, n=1, stream="1.jsonl")
    records.append(m, "run-start", sync=True, ai="gpt", model="gpt-x")
    records.append(m, "round", sync=True, n=2, stream="2.jsonl")
    for n in (1, 2, 3):
        _stream(m, n)  # 3: a round no record names (a kill before its start was written) is the migration's own AI's
    assert [(r.n, r.codex, r.models) for r in facts.rounds(m)] == [(1, False, []), (2, True, ["gpt-x"]), (3, True, [])]
    # a pass whose stream names no tool, likewise: by its session's run, else the migration's own AI
    records.append(m, "session-start", sync=True, kind="build-fix-round", stream="build-1.jsonl", n=1)
    for name in ("build-1", "build-2"):
        _lines(m.sessions / f"{name}.jsonl", "")
    assert [(p.tried, p.codex) for p in facts.build_usage(m).short] == [(1, True), (2, True)]


def test_platform_limits_the_code_check_answered_count_where_it_put_them(tmp_path):
    """Platform limits the code check answered are placed by its answer, with a table row saying how many and where."""
    from harmonify.migration import records
    from test_records import mig

    m = mig(tmp_path)
    ids = _feature_list(m, [("M1", "works", "")] + [("detail", "works", "")] * 5 + [("detail", "platform", "no CarPlay")]
                        + [("M1", "platform", "no CarPlay")] + [("detail", "platform", "no CarPlay")]
                        + [("detail", "platform", "no Handoff")])
    _inspected(m, "done", {"L007": "missing", "L008": "missing", "L009": "replaced", "L010": "matches"})
    figures, rows, _ = facts.hero(m)
    assert dict(rows)["HarmonyOS limits"] == ("4 features the AI marked as something HarmonyOS can't provide the same "
                                              "way: 1 matches, 2 are missing, 1 still counts as differing on the phone.")
    assert dict(rows)["On the phone"] == "7 of 10 features could be reached: 6 work, 1 differs."
    assert dict(rows)["In the source code only"] == "3 features read: 1 matches, 2 are missing."
    assert figures[3].detail == "2 of 10 features, each named below"  # not migrated
    v = facts.features_view(m)
    row = next(r for _, rs in v.groups for r in rs if r.id == "L007")
    assert (row.chip, row.note) == ("missing", "The source code check found it missing from the migrated app: no details "
                                    "given. The AI marked it as something HarmonyOS can't provide the "
                                    "same way: no CarPlay.")
    assert next(r for _, rs in v.groups for r in rs if r.id == "L010").chip == "differs"
    assert v.main[0].chip == "missing"  # M1: L001 works, L008 missing
    records.append(m, "fix", before=dict.fromkeys(ids, "works") | dict.fromkeys(ids[6:], "platform") | {"L007": "open"})
    assert [(c.id, c.chip) for _, shown in facts.fix_view(m) for c in shown] == [("L007", "differs")]
