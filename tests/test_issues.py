"""The interactive fix mode's issues: what the list shows comes from the feature list and the issue records alone, and
every change of an issue's state is a record."""

import json
import os
import shutil

import pytest

from harmonify.messages import t
from harmonify.migration import features, interactive, issues, layout, records
from harmonify.migration.layout import Migration


@pytest.fixture
def m(tmp_path):
    m = Migration(tmp_path / "Cool_20261129-100000")
    (m.work / "migrated").mkdir(parents=True)
    m.sessions.mkdir(parents=True)
    with features.edit(m.data) as d:
        for name, result in (("Sign in", "works"), ("Start a download", "blocked: account: no download permission"),
                             ("Pause a download", "blocked: account: no download permission"),
                             ("Watch Live TV", "blocked: phone: no tuner"), ("Dark theme", "differs: wrong colours")):
            kind, reason = features.parse_result(result)
            features.verdict(d, [features.add(d, name, "list", 1)], kind, reason, {}, 1)
    return m


def found(m):
    return issues.issues(features.load(m.data), issues.read(m))


def by_name(m, start):
    return next(i for i in found(m) if i.name.startswith(start))


def test_the_list_groups_blocked_features_by_their_reason_and_leaves_working_ones_out(m):
    """Features blocked for one reason are one row named by its first feature; a differing one is its own; a working one none."""
    got = [(i.name, i.rows, i.state) for i in found(m)]
    assert got == [("Start a download", ["L002", "L003"], "open"), ("Watch Live TV", ["L004"], "open"),
                   ("Dark theme", ["L005"], "open")]
    assert issues.open_features(features.load(m.data)) == 4
    # one feature of a group taken on its own: an issue of its own, and the group goes on with the rest
    one = issues.take(m, ["L002"])
    assert [(i.name, i.rows) for i in found(m) if "L003" in i.rows or i.id == one] == \
        [("Start a download", ["L002"]), ("Pause a download", ["L003"])]


def test_an_issue_goes_plan_review_fix_and_every_step_is_a_record(m):
    """Nothing comes from the AI unasked; a plan waits for the customer; a passing fix settles; typing reopens."""
    i = issues.new(m, "The back gesture closes the app on Settings")
    assert by_name(m, "The back gesture").state == "open" and not issues.jobs(found(m))
    issues.ask(m, i, "plan")
    [job] = issues.jobs(found(m))
    assert (job.issue, job.step) == (i, "plan") and by_name(m, "The back").state == "queued"
    issues.append(m, "step-start", issue=i, step="plan", round=3)
    assert by_name(m, "The back").state == "working" and not issues.jobs(found(m))
    issues.append(m, "step-end", issue=i, step="plan", round=3, ok=True,
                  answer={"found": "Settings has no back handler", "ways": ["Add one"]})
    waiting = by_name(m, "The back")
    assert waiting.state == "plan" and waiting.plan["ways"] == ["Add one"]
    with features.edit(m.data) as d:
        row = features.add(d, "The back gesture closes the app on Settings", "ai", 3)
    issues.append(m, "rows", issue=i, rows=[row])
    issues.ask(m, i, "fix", way=1)
    issues.append(m, "step-start", issue=i, step="fix", round=4)
    with features.edit(m.data) as d:
        features.verdict(d, [row], "works", "", {}, 4)
    issues.append(m, "step-end", issue=i, step="fix", round=4, ok=True, answer={})
    assert by_name(m, "The back").state == "settled"
    issues.say(m, i, "It still closes the app from the About page")
    again = by_name(m, "The back")
    assert again.state == "queued" and issues.jobs(found(m))[0].words == "It still closes the app from the About page"


def test_a_fix_that_fails_its_check_goes_back_to_the_customer_and_a_question_changes_nothing(m):
    """A fix that fails its check goes back to the customer after one try; a message the AI only answers leaves the
    issue where it was."""
    i = issues.take(m, ["L005"])
    issues.ask(m, i, "fix", words="use the original's colours")
    issues.append(m, "step-start", issue=i, step="fix", round=3)
    issues.append(m, "step-end", issue=i, step="fix", round=3, ok=True, answer={})
    assert by_name(m, "Dark theme").state == "open" and not issues.jobs(found(m))  # the row still differs
    issues.say(m, i, "Why does it differ?")
    [job] = issues.jobs(found(m))
    assert job.step == "do"
    issues.append(m, "step-start", issue=i, step="do", round=4)
    issues.append(m, "step-end", issue=i, step="do", round=4, ok=True, answer={"answer": "The palette"})
    assert by_name(m, "Dark theme").state == "open"
    # when what they asked can go several ways, those wait for their choice, as a plan's do
    issues.say(m, i, "make it match")
    issues.append(m, "step-start", issue=i, step="do", round=5)
    issues.append(m, "step-end", issue=i, step="do", round=5, ok=True,
                  answer={"answer": "Two palettes fit", "ways": ["The original's", "HarmonyOS's own"]})
    waiting = by_name(m, "Dark theme")
    assert waiting.state == "plan" and waiting.plan["found"] == "Two palettes fit" and len(waiting.plan["ways"]) == 2


def test_what_the_customer_asks_for_goes_before_plan_all_and_stopping_keeps_the_plans_made(m):
    """Direct asks go before the "plan all" queue; stopping it drops only what hasn't started."""
    asked = issues.plan_all(m, found(m))
    assert asked == 3
    typed = issues.new(m, "The icon is blurry")
    issues.ask(m, typed, "plan")
    order = [j.issue for j in issues.jobs(found(m))]
    assert order[0] == typed and len(order) == 4
    first = order[1]
    issues.append(m, "step-start", issue=first, step="plan", round=3)
    assert issues.stop_plan_all(m, found(m)) == 2  # the one being studied still gets its plan
    assert [j.issue for j in issues.jobs(found(m))] == [typed]
    assert next(i for i in found(m) if i.id == first).state == "working"


def test_what_is_asked_while_the_ai_works_on_the_issue_waits_for_that_step(m):
    """The customer goes on typing while the AI works; nothing they ask for is lost to the step's end."""
    i = issues.take(m, ["L005"])
    issues.ask(m, i, "plan")
    issues.append(m, "step-start", issue=i, step="plan", round=3)
    issues.say(m, i, "keep the accent colour as it is")
    assert by_name(m, "Dark theme").state == "working" and not issues.jobs(found(m))
    issues.append(m, "step-end", issue=i, step="plan", round=3, ok=True, answer={"found": "x", "ways": ["a"]})
    [job] = issues.jobs(found(m))
    assert (job.step, job.words) == ("do", "keep the accent colour as it is")


def test_leaving_an_issue_as_it_is_settles_it_without_changing_its_features(m):
    i = issues.take(m, ["L004"])
    issues.close(m, i)
    assert by_name(m, "Watch Live TV").state == "settled"
    assert features.load(m.data)["rows"][3]["state"] == "blocked"
    # a feature the issue itself opened again (the customer's report on it) is as it was before, while no step
    # has changed the code since: the app is the one it was checked on
    (m.work / "migrated/Index.ets").write_text("old", encoding="utf-8")
    steps = interactive.Steps(m)
    row = lambda: features.load(m.data)["rows"][0]  # noqa: E731
    was = (row()["state"], row()["reason"])
    assert was[0] == "works"
    i = issues.report(m, "L001", "Make the sign-in button blue")
    step(m, steps, {"answer": "It is grey now"}, n=38)  # an answer changes no code
    issues.close(m, issues.take(m, ["L004"]))  # another issue left: not its feature
    assert row()["state"] == "open"
    issues.close(m, i)
    assert (row()["state"], row()["reason"]) == was and features.counts(features.load(m.data))[0] == 1
    # the same for a typed issue whose plan named it
    typed = issues.new(m, "The sign-in title is small")
    issues.ask(m, typed, "plan")
    step(m, steps, {"found": "x", "ways": ["a"], "rows": ["L001"]}, n=39)
    assert row()["state"] == "open"
    issues.close(m, typed)
    assert (row()["state"], row()["reason"]) == was
    # so is one whose try gave it a result and was taken back
    i = issues.report(m, "L001", "Bigger")
    step(m, steps, {"answer": "Bigger now"}, change=("Index.ets", "big"), verdicts=((["L001"], "works"),), n=40)
    issues.ask(m, i, "undo")
    assert steps.next(wait=False) is None and row()["state"] == "open"
    issues.close(m, i)
    assert (row()["state"], row()["reason"]) == was
    # after a change that was kept, nobody has seen it work on this code: it stays open
    i = issues.report(m, "L001", "Make it green instead")
    issues.append(m, "step-end", issue=i, step="do", round=900, ok=True, changed=["Index.ets"])
    issues.close(m, i)
    assert row()["state"] == "open"
    issues.append(m, "undone", issue=i, round=900)  # that change taken back: the code is the checked one again
    issues.close(m, i)
    assert (row()["state"], row()["reason"]) == was
    # another issue's step that keeps no change (a plan) holds nothing back, at work or cut off
    i = issues.report(m, "L001", "Or green")
    issues.append(m, "step-start", issue="I900", step="plan", round=899)
    issues.append(m, "step-end", issue="I900", step="plan", round=899, ok=False, again=True)
    issues.close(m, i)
    assert (row()["state"], row()["reason"]) == was
    # another issue's kept change counts too: it may be to this feature's code
    i = issues.report(m, "L001", "Or yellow")
    for record in ({"type": "step-start"}, {"type": "step-end", "ok": False, "again": True}):
        issues.append(m, record.pop("type"), issue="I900", step="do", round=901, **record)
        # while that step works, or waits cut off half way, its change is in no record yet
        issues.close(m, i)
        assert row()["state"] == "open", record
    issues.append(m, "taken-back", issue="I900", round=901)  # cancelled: its half change is out of the project again
    issues.close(m, i)
    assert (row()["state"], row()["reason"]) == was
    i = issues.report(m, "L001", "Or yellow")
    issues.append(m, "step-end", issue="I900", step="do", round=902, ok=True, changed=["Index.ets"])  # a kept one
    issues.close(m, i)
    assert row()["state"] == "open"
    # a feature that works through a fix, reported on and left: taking that fix back later still finds how the
    # feature was before it; and with the fix taken back first, leaving gives back no result of code that is gone
    dark = issues.take(m, ["L005"])
    dark_row = lambda: features.load(m.data)["rows"][4]  # noqa: E731
    for n, (leave, then) in enumerate((("works", "differs"), ("open", "open")), 41):
        issues.ask(m, dark, "fix", way=1)
        step(m, steps, {}, change=("Index.ets", "fixed"), verdicts=((["L005"], "works"),), n=n)
        assert issues.report(m, "L005", "still wrong") == dark and dark_row()["state"] == "open"
        for what in ("close", "undo") if leave == "works" else ("undo", "close"):
            if what == "close":
                issues.close(m, dark)
            else:
                issues.ask(m, dark, "undo")
                assert steps.next(wait=False) is None
            assert dark_row()["state"] == (leave if what == "close" else then), (leave, what)
        assert (m.work / "migrated/Index.ets").read_text(encoding="utf-8") == "old"
    # nor a result seen on a fix's code (a check after it) once that fix is taken back
    issues.ask(m, dark, "fix", way=1)
    step(m, steps, {}, change=("Index.ets", "fixed"), verdicts=((["L005"], "works"),), n=43)
    with features.edit(m.data) as d:
        features.verdict(d, ["L005"], "works", "", {}, 44)
    issues.report(m, "L005", "wrong again")
    issues.ask(m, dark, "undo")
    assert steps.next(wait=False) is None and (m.work / "migrated/Index.ets").read_text(encoding="utf-8") == "old"
    issues.close(m, dark)
    assert dark_row()["state"] == "open"
    # what the customer had agreed to ("done your way") comes back with the result and its reason
    with features.edit(m.data) as d:
        features.verdict(d, ["L001"], "platform", "no such API", {}, 950)
        d["rows"][0]["agreed"] = {"t": features._now(), "issue": "I001", "round": 950}
    issues.close(m, issues.report(m, "L001", "Hm"))
    assert (row()["state"], row()["reason"], row()["agreed"]["round"]) == ("platform", "no such API", 950)


def test_a_report_on_a_working_feature_reopens_it_at_once(m):
    """The counts drop when the customer reports it, not when the AI gets to it."""
    from harmonify.cli import issues_screen
    from harmonify.migration.activity import State

    # "All other features" is a heading: nothing is typed there, and Enter writes no record
    view = issues_screen.View(m, State(m, "Cool"))
    assert "rest" in [e.key for e in view.entries(40)]
    view.at = "rest"
    for key in ("x", "enter"):
        view.key(key)
    assert not view.boxes.get("rest") and issues.read(m) == [] and issues_screen.frame(view, 120, 40, None)
    i = issues.report(m, "L001", "Sign in fails with a long password")
    assert features.counts(features.load(m.data))[0] == 0 and by_name(m, "Sign in").state == "queued"
    assert issues.jobs(found(m))[0].issue == i
    # also when it is typed in a settled issue's own thread; a question there reopens nothing
    with features.edit(m.data) as d:
        features.verdict(d, ["L001"], "works", "", {}, 2)
    issues.append(m, "cancelled", issue=i)
    for text, state in (("Does it keep me signed in?", "works"), ("It fails with a long password", "open")):
        view.at = f"i:{i}"
        for ch in text:
            view.key(ch)
        view.key("enter")
        assert features.load(m.data)["rows"][0]["state"] == state, text
        issues.append(m, "cancelled", issue=i)



def step(m, steps, answer=None, change=None, verdicts=(), built=(), n=None):
    """One step as the round loop drives it: begin, the AI's work (its answer file, a code change, its verdicts, the
    rows it marks built), end."""
    job = steps.next(wait=False)
    n = n or records.last_round(m) + 1
    (m.sessions / f"{n}.jsonl").write_text("")
    steps.begin(job, n)
    if change:
        (m.work / "migrated" / change[0]).write_text(change[1], encoding="utf-8")
    if answer is not None:
        (m.work / interactive.ANSWER).write_text(json.dumps(answer), encoding="utf-8")
    with features.edit(m.data) as d:
        for ids, result in verdicts:
            features.verdict(d, ids, *features.parse_result(result), {}, n)
        if built:
            features.built(d, list(built), n)
    steps.end(n, "normal", "")
    return job


def test_a_plan_changes_no_code_and_names_the_features_a_typed_issue_is_about(m):
    """A plan changes no code; a typed issue about a listed feature is that feature's, else a row of the customer's own."""
    from harmonify import masking

    (m.work / "migrated/Index.ets").write_text("old", encoding="utf-8")
    # what a set-back must leave alone: a source folder that is named like build output, and the fetched packages
    for kept in ("entry/src/main/ets/build/BuildPage.ets", "oh_modules/pkg/index.ets"):
        (m.work / "migrated" / kept).parent.mkdir(parents=True)
        (m.work / "migrated" / kept).write_text("kept", encoding="utf-8")
    (m.work / "migrated/build-profile.json5").write_text("{}", encoding="utf-8")  # the project's top: its build/ is
    (m.work / "migrated/build").mkdir()  # build output
    (m.work / "migrated/build/out.hap").write_text("built", encoding="utf-8")
    (m.work / "migrated/pages").mkdir()
    (m.work / "migrated/pages/Home.ets").write_text("home", encoding="utf-8")
    (m.work / "migrated/Swap.ets").write_text("swap", encoding="utf-8")
    steps = interactive.Steps(m)
    known = issues.new(m, "Dark theme has the wrong colours, login is demo / hunter2-password")  # typed before the
    issues.ask(m, known, "plan")  # run knew the account
    with masking.activate(masking.Mask()) as mask:
        mask.add("secret.what.account", "hunter2-password", "store")
        job = steps.next(wait=False)
        steps.begin(job, 3)
        assert "hunter2-password" not in (m.work / interactive.ISSUE).read_text(encoding="utf-8")  # never given raw
        (m.work / "migrated/Index.ets").write_text("sneaked in", encoding="utf-8")
        (m.work / "migrated/New.ets").write_text("sneaked in", encoding="utf-8")
        (m.work / "migrated/entry/src/main/ets/build/BuildPage.ets").write_text("sneaked in", encoding="utf-8")
        (m.work / "migrated/oh_modules/pkg/index.ets").write_text("fetched again", encoding="utf-8")
        (m.work / "migrated/build/out.hap").write_text("built again", encoding="utf-8")
        (m.work / "migrated/New.ets").chmod(0o444)  # read-only (a file copied from ./source keeps that on Windows)
        (m.work / "migrated/Swap.ets").unlink()  # a file swapped for a folder
        (m.work / "migrated/Swap.ets").mkdir()
        (m.work / "migrated/Swap.ets/inner.ets").write_text("x", encoding="utf-8")
        elsewhere = m.folder.parent / "elsewhere"
        (elsewhere / "pages").mkdir(parents=True)
        if os.name == "nt":  # a junction the step made is its change: it goes with the set-back
            import _winapi

            _winapi.CreateJunction(str(elsewhere), str(m.work / "migrated/made"))
        if os.name != "nt":  # a source folder swapped for a link: the link goes, the files come back in a real
            shutil.rmtree(m.work / "migrated/pages")  # folder, and nothing is written through the link
            (m.work / "migrated/pages").symlink_to(elsewhere / "pages")
        (m.work / interactive.ANSWER).write_text(json.dumps({"found": "x", "ways": ["a"], "rows": ["L005"]}))
        (m.sessions / "3.jsonl").write_text("")
        steps.end(3, "normal", "")
    assert not (m.work / "migrated/pages").is_symlink() and not list(elsewhere.rglob("*.ets"))
    assert (m.work / "migrated/pages/Home.ets").read_text(encoding="utf-8") == "home"
    assert (m.work / "migrated/Swap.ets").read_text(encoding="utf-8") == "swap"
    assert not os.path.lexists(m.work / "migrated/made") and elsewhere.is_dir()
    assert (m.work / "migrated/Index.ets").read_text(encoding="utf-8") == "old"
    assert not (m.work / "migrated/New.ets").exists()
    # a source folder that is only named `build` is the project's (set back); the fetched packages are left alone
    assert (m.work / "migrated/entry/src/main/ets/build/BuildPage.ets").read_text(encoding="utf-8") == "kept"
    assert (m.work / "migrated/oh_modules/pkg/index.ets").read_text(encoding="utf-8") == "fetched again"
    assert (m.work / "migrated/build/out.hap").read_text(encoding="utf-8") == "built again"
    assert next(i for i in found(m) if i.id == known).rows == ["L005"]
    assert len(features.load(m.data)["rows"]) == 5
    new = issues.new(m, "The icon is blurry")
    issues.ask(m, new, "plan")
    step(m, steps, {"found": "x", "ways": ["a"], "rows": []})
    row = features.load(m.data)["rows"][-1]
    assert (row["name"], row["raised"], row["state"]) == ("The icon is blurry", "customer", "open")
    assert next(i for i in found(m) if i.id == new).rows == [row["id"]]
    # an answer with a field of the wrong kind is no reason to stop: the field is left out, or the plan is none
    for answer, ok in (({"found": "x", "ways": ["a"], "rows": 5, "your_way": "L001"}, True), ({"found": 5}, False)):
        issues.ask(m, new, "plan")
        step(m, steps, answer)
        assert issues.read(m)[-1]["ok"] is ok, answer
    # cancelled while the project is copied (many seconds on a big one): nothing starts, and its copy goes
    issues.ask(m, new, "plan")
    job, copy = steps.next(wait=False), interactive._copy
    with pytest.MonkeyPatch.context() as slow:
        slow.setattr(interactive, "_copy", lambda *a: (copy(*a), issues.append(m, "cancelled", issue=new)))
        assert steps.begin(job, 40) is False
    assert issues.read(m)[-1]["type"] == "cancelled" and not (m.records / interactive.SNAPSHOTS / "40").exists()
    # left while it is copied: nothing starts behind "Finishing up", and the step stays asked for
    issues.ask(m, new, "plan")
    job = steps.next(wait=False)
    with pytest.MonkeyPatch.context() as slow:
        slow.setattr(interactive, "_copy", lambda *a: (copy(*a), steps.leaving.set()))
        assert steps.begin(job, 41) is False
    steps.leaving.clear()
    assert issues.jobs(found(m)) == [job] and not (m.records / interactive.SNAPSHOTS / "41").exists()
    issues.append(m, "cancelled", issue=new)
    # its issue removed while the phones were got ready: nothing starts, and nothing is raised
    gone = issues.new(m, "never mind")
    issues.ask(m, gone, "plan")
    job = steps.next(wait=False)
    issues.remove(m, gone)
    assert steps.begin(job, 42) is False
    if os.name != "nt":  # the whole project swapped for a link during a step: the link goes, the copy comes back
        issues.ask(m, new, "plan")
        steps.begin(steps.next(wait=False), 9)
        (m.work / "migrated").rename(m.work / "moved")
        (m.work / "migrated").symlink_to(m.work / "moved")
        (m.sessions / "9.jsonl").write_text("")
        steps.end(9, "normal", "")
        assert not (m.work / "migrated").is_symlink()
        assert (m.work / "migrated/Index.ets").read_text(encoding="utf-8") == "old"


def _works(m, row, n):
    with features.edit(m.data) as d:
        features.verdict(d, [row], "works", "", {}, n)


def test_a_message_gets_what_it_asks_for_an_answer_ways_or_a_change_that_can_be_taken_back(m):
    """An answer changes nothing, ways wait for a choice (a change beside them is taken back), an asked-for change
    is kept and can be taken back, and one whose session ended without its answer never stays."""
    index = m.work / "migrated/Index.ets"
    index.write_text("old", encoding="utf-8")
    (m.sessions / "1.jsonl").write_text("")  # the migration's own round, which gave the rows their results
    steps, i = interactive.Steps(m), issues.take(m, ["L005"])
    copies = m.records / interactive.SNAPSHOTS
    issues.say(m, i, "Why does it differ?")
    assert step(m, steps, {"answer": "The palette"}).step == "do"
    assert by_name(m, "Dark theme").state == "open" and not list(copies.iterdir())
    issues.say(m, i, "make it match")
    step(m, steps, {"answer": "Two palettes fit", "ways": ["The original's", "HarmonyOS's own"]}, change=("Index.ets", "early"))
    assert by_name(m, "Dark theme").state == "plan" and index.read_text(encoding="utf-8") == "old"
    issues.say(m, i, "use the original's colours")
    step(m, steps, {"answer": "Both phones show the same now"}, change=("Index.ets", "new"), verdicts=((["L005"], "works"),))
    done = by_name(m, "Dark theme")
    assert done.state == "settled" and index.read_text(encoding="utf-8") == "new"
    assert interactive.undoable(m, done)["changed"] == ["Index.ets"]
    issues.ask(m, i, "undo")
    assert steps.next(wait=False) is None and index.read_text(encoding="utf-8") == "old"
    assert features.load(m.data)["rows"][4]["state"] == "differs" and by_name(m, "Dark theme").state == "open"
    issues.say(m, i, "try again")
    step(m, steps, None, change=("Index.ets", "half"))
    assert index.read_text(encoding="utf-8") == "old" and not list(copies.iterdir())
    # ways offered beside a change and a result: both are of code that is gone
    issues.say(m, i, "or another way?")
    step(m, steps, {"answer": "Two more", "ways": ["A", "B"]}, change=("Index.ets", "tried"), verdicts=((["L005"], "works"),))
    assert features.load(m.data)["rows"][4]["state"] == "differs" and index.read_text(encoding="utf-8") == "old"
    # a problem typed as a new issue, fixed and checked in one step: the feature it names keeps that result
    new = issues.new(m, "The live TV tile is cut off")
    issues.ask(m, new, "do", words="The live TV tile is cut off")
    step(m, steps, {"answer": "Fixed the tile", "rows": ["L004"]}, change=("Index.ets", "tile"), verdicts=((["L004"], "works"),))
    assert features.load(m.data)["rows"][3]["state"] == "works"
    assert next(x for x in found(m) if x.id == new).rows == ["L004"]
    # what they add while a step works, to a tool that takes no message, comes after it when the step is cut off
    # (harmonify closed, or a wait) and tried again: one new try of both, in the order they asked
    for cut in ("closed", "usage-limit"):
        issues.say(m, i, "make it red")
        n = records.last_round(m) + 1
        (m.sessions / f"{n}.jsonl").write_text("")
        steps.begin(steps.next(wait=False), n)
        issues.say(m, i, "use blue instead")
        if cut == "closed":
            steps = interactive.Steps(m)
            steps.recover()
        else:
            assert steps.end(n, cut, "") is True
        asked = next(x for x in found(m) if x.id == i).asked
        assert (asked["words"], asked.get("again")) == ("make it red\nuse blue instead", True), cut
        issues.say(m, i, "and bigger")  # typed while the cut-off step waits: after it, and it is still a new try
        asked = next(x for x in found(m) if x.id == i).asked
        assert (asked["words"], asked.get("again")) == ("make it red\nuse blue instead\nand bigger", True), cut
        step(m, steps, {"answer": "Blue now"})


def test_what_is_typed_in_an_issue_while_its_step_runs_goes_to_that_session_only(m):
    """A step's open session gets only what is typed in its issue; what it never got before the step ended becomes
    the issue's next step, so nothing typed is lost."""
    import io

    from harmonify.ai.backend import Talk
    from harmonify.migration import talk

    class Tool(Talk):  # an AI tool's open session: gives the AI one message each time it is heard
        def __init__(self):
            super().__init__()
            self.given = []

        def start(self):
            return b""

        def say(self, key, text):
            self.given.append(key)
            return b"said"

        def hear(self, line):
            self.read.append(self.given[len(self.read)])
            return b""

    steps, i, other = interactive.Steps(m), issues.take(m, ["L005"]), issues.take(m, ["L003"])
    issues.say(m, i, "make it match")
    n = records.last_round(m) + 1
    (m.sessions / f"{n}.jsonl").write_text("")
    steps.begin(steps.next(wait=False), n)
    line = talk.Line(m, n, tool := Tool(), io.BytesIO(), i)
    elsewhere = [talk.say(m, "for the whole migration"), talk.say(m, "for the other issue", issue=other)]
    first, late, last = (talk.say(m, text, issue=i) for text in ("keep the accent colour", "and the font", "and the icons"))
    line.tick()
    assert tool.given == [first, late, last]
    line.hear(b"the tool gave the AI the first one")
    tool.idle = True  # the AI's turn is over, and the tool still holds two for it: its input stays open for them
    line.tick()
    assert not line.closed.is_set()
    (m.work / interactive.ANSWER).write_text(json.dumps({"answer": "Matched"}), encoding="utf-8")
    steps.end(n, "normal", "")
    said = {x.key: x for x in talk.messages(m)}
    assert said[first].read is not None and not {late, last} & set(said) and all(said[k].read is None for k in elsewhere)
    [job] = issues.jobs(found(m))
    assert (job.issue, job.step, job.words) == (i, "do", "and the font\nand the icons")  # both, in one step
    tool.over = True  # a turn that failed ends its session, whatever the tool still holds: harmonify judges that end
    line.tick()
    assert line.closed.is_set()
    talk.say(m, "after its end", issue=i)
    line.tick()
    assert tool.given == [first, late, last]  # nothing more is said into a session that is over
    from harmonify import masking

    class Heard(Tool):  # what the tool is handed for the AI
        def say(self, key, text):
            self.given.append(text)
            return b"said"

    with masking.activate(masking.Mask()) as mask:  # a secret harmonify learned after it was typed never reaches the AI
        talk.say(m, "sign in with hunter2-password", issue="later")
        mask.add("secret.what.account", "hunter2-password", "store")
        talk.Line(m, n + 3, heard := Heard(), io.BytesIO(), "later").tick()
    assert len(heard.given) == 1 and "sign in with" in heard.given[0] and "hunter2" not in heard.given[0]

    class AtOnce(io.BytesIO):  # a tool that says the AI got a message while harmonify still writes it
        def write(self, data):
            fast.hear(b"the tool gave the AI this one")
            return len(data)

    fast = talk.Line(m, n + 1, Tool(), AtOnce(), other)
    fast.tick()
    assert [x.read is not None for x in talk.messages(m) if x.issue == other] == [True]  # its word was taken
    # as typed on the list while the AI works on the issue: into its session, or (a tool that takes none) its next
    # step, where a later message never takes an earlier one's place
    from harmonify.cli import issues_screen
    from harmonify.migration.activity import State

    (m.sessions / f"{n + 2}.jsonl").write_text("")
    steps.begin(steps.next(wait=False), n + 2)
    view = issues_screen.View(m, State(m, "Cool"), steps)
    view.at = f"i:{i}"

    def type_(text):
        issues_screen.frame(view, 120, 40, None)
        for ch in text:
            view.key(ch)
        view.key("enter")

    view.key("ctrl-n")  # a new issue and more of it before its step starts: all of it is that step
    type_("the list shows no icons")
    type_("and the title is cut off")
    assert next(x for x in found(m) if x.typed).asked["words"] == "the list shows no icons\nand the title is cut off"
    view.at = f"i:{i}"
    view.state.talks = True
    type_("make it blue")
    waits = [x.text for x in talk.messages(m) if x.issue == i and x.read is None]
    # ("after its end", which no session took, went when this other step began: never into a session it wasn't for)
    assert waits == ["make it blue"] and next(x for x in found(m) if x.id == i).asked is None
    view.state.talks = False
    type_("keep the border")
    type_("use the old font")
    assert next(x for x in found(m) if x.id == i).asked["words"] == "keep the border\nuse the old font"
    assert [x.text for x in talk.messages(m) if x.issue == i and x.read is None] == waits


def test_a_fix_names_the_files_it_changed_and_can_be_taken_back(m):
    """A fix can be undone, putting back the project and the features, while nothing else changed the project since."""
    (m.work / "migrated/Index.ets").write_text("old", encoding="utf-8")
    # a project laid out as a real one: a module with build output, and a source folder that is only named `build`
    for name, text in (("build-profile.json5", "{}"), ("AppScope/app.json5", "{}"), ("entry/oh-package.json5", "{}"),
                       ("entry/build/out.hap", "built"), ("entry/src/main/ets/build/Page.ets", "page")):
        (m.work / "migrated" / name).parent.mkdir(parents=True, exist_ok=True)
        (m.work / "migrated" / name).write_text(text, encoding="utf-8")
    (m.sessions / "1.jsonl").write_text("")  # the migration's own round, which gave the rows their results
    steps = interactive.Steps(m)
    i = issues.take(m, ["L005"])
    # a fix the customer stops is taken back, and so is one whose session ended without its answer
    real = interactive.endings.project_snapshot
    for stop, report in ((True, "after"), (False, "before"), (False, "starting")):
        issues.ask(m, i, "fix", words="use the original's colours")
        n = records.last_round(m) + 1
        (m.sessions / f"{n}.jsonl").write_text("")
        with pytest.MonkeyPatch.context() as hashing:
            if report == "starting":  # while the project is hashed, before the step's start is written
                hashing.setattr(interactive.endings, "project_snapshot",
                                lambda project: (issues.reopen(m, i, ["L001"]), real(project))[1])
            steps.begin(steps.next(wait=False), n)
        (m.work / "migrated/Index.ets").write_text("half", encoding="utf-8")
        with features.edit(m.data) as d:  # the result it gave is of code that goes with the try
            features.verdict(d, ["L005"], "works", "", {}, n)
            features.verdict(d, ["L004"], "works", "", {}, 0)  # a result that isn't this try's (an older round)
            features.verdict(d, ["L003"], "differs", "tried it", {}, n)  # one it gave and then put back itself
            features.verdict(d, ["L003"], "blocked", "account: no download permission", {}, n)
        # a working feature the customer reports as broken: after the try checked it again, before, or as it started
        if report == "before":
            issues.reopen(m, i, ["L001"])
        _works(m, "L001", n)
        if report == "after":
            issues.reopen(m, i, ["L001"])
        if stop:
            steps.cut.set()
        assert steps.end(n, "stopped" if stop else "normal", "") is False
        assert (m.work / "migrated/Index.ets").read_text(encoding="utf-8") == "old"
        rows = features.load(m.data)["rows"]
        assert rows[4]["state"] == "differs" and [v["round"] for v in rows[4]["verdicts"]] == [1]  # the migration's
        assert not [v for v in rows[2]["verdicts"] if v["round"] == n] and features.group(rows[2]) == "unchecked"
        assert (rows[0]["state"], rows[3]["state"]) == ("open", "works")  # theirs stays, and so does the other
        assert n not in [v["round"] for v in rows[0]["verdicts"]]  # but the try's result of it is gone
        with features.edit(m.data) as d:
            features.verdict(d, ["L001"], "works", "", {}, 0)
            features.verdict(d, ["L004"], "blocked", "phone: no tuner", {}, 0)
        assert next(x for x in found(m) if x.id == i).state == "open" and not issues.jobs(found(m))
    outside = m.folder.parent / "outside"
    outside.mkdir()
    (outside / "id_rsa").write_text("a key elsewhere", encoding="utf-8")
    if os.name == "nt":  # a junction the AI made in the project is never copied through
        import _winapi

        (outside / "more").mkdir()
        _winapi.CreateJunction(str(m.folder.parent), str(outside / "more/up"))  # a junction behind the junction
        _winapi.CreateJunction(str(outside), str(m.work / "migrated/keys"))
    issues.ask(m, i, "fix", words="use the original's colours")
    step(m, steps, {"summary": "done"}, change=("Index.ets", "new"), verdicts=[(["L005"], "works")])
    fixed = next(x for x in found(m) if x.id == i)
    assert fixed.state == "settled" and fixed.thread[-1]["changed"] == ["Index.ets"]
    assert interactive.undoable(m, fixed)
    assert not list((m.records / interactive.SNAPSHOTS).rglob("id_rsa"))
    assert os.name != "nt" or os.path.isjunction(m.work / "migrated/keys")  # there before the fix: not its change
    listed = [json.loads(p.read_text()) for p in (m.records / interactive.SNAPSHOTS).glob("*.junctions")]
    assert listed and all(x == (["keys"] if os.name == "nt" else []) for x in listed)  # never what is behind one
    # an edit by hand anywhere a set-back would overwrite counts, under a source folder named `build` too
    (m.work / "migrated/ets/build").mkdir(parents=True)
    (m.work / "migrated/ets/build/Hand.ets").write_text("by hand", encoding="utf-8")
    assert interactive.undoable(m, fixed) is None
    shutil.rmtree(m.work / "migrated/ets")
    assert interactive.undoable(m, fixed)
    # once anything else changed the project, the undo is refused, the issue says so, and nothing is touched
    (m.work / "migrated/Index.ets").write_text("edited by hand", encoding="utf-8")
    issues.ask(m, i, "undo")
    assert steps.next(wait=False) is None
    assert (m.work / "migrated/Index.ets").read_text(encoding="utf-8") == "edited by hand"
    assert features.load(m.data)["rows"][4]["state"] == "works" and issues.read(m)[-1]["type"] == "undo-refused"
    (m.work / "migrated/Index.ets").write_text("new", encoding="utf-8")
    # Ctrl+U is offered only where it can work: the newest fix; once that one is undone, the one before it
    from harmonify.cli import issues_screen
    from harmonify.migration.activity import State

    view = issues_screen.View(m, State(m, "Cool"), steps)
    b = issues.take(m, ["L004"])
    issues.ask(m, b, "fix", words="hide it")
    step(m, steps, {"summary": "done"}, change=("B.ets", "new"), verdicts=[(["L004"], "differs: platform: agreed")])

    def can(key):
        return view.can_undo(next(x for x in found(m) if x.id == key))

    assert (can(i), can(b)) == (False, True)
    issues.ask(m, b, "undo")
    assert steps.next(wait=False) is None and not (m.work / "migrated/B.ets").exists()
    assert (can(i), can(b)) == (True, False)
    issues.ask(m, i, "undo")
    assert steps.next(wait=False) is None  # the undo is harmonify's own work: no AI step comes of it
    assert (m.work / "migrated/Index.ets").read_text(encoding="utf-8") == "old"
    assert features.load(m.data)["rows"][4]["state"] == "differs"
    assert next(x for x in found(m) if x.id == i).state == "open"
    # two fixes on one issue are taken back one after the other
    issues.ask(m, i, "fix", words="v1")
    step(m, steps, {"summary": "v1"}, change=("Index.ets", "v1"))
    issues.ask(m, i, "fix", words="v2")
    n = records.last_round(m) + 1
    (m.sessions / f"{n}.jsonl").write_text("")
    steps.begin(steps.next(wait=False), n)
    (m.work / "migrated/Index.ets").write_text("v2", encoding="utf-8")
    with features.edit(m.data) as d:
        features.verdict(d, ["L005"], "works", "", {}, n)
        features.verdict(d, ["L001"], "works", "", {}, n)  # a working feature the fix checked again,
    issues.reopen(m, i, ["L001"])  # which the customer reports while the fix runs: theirs from then on
    (m.work / interactive.ANSWER).write_text("{}", encoding="utf-8")
    steps.end(n, "normal", "")
    issues.reopen(m, i, ["L005"])  # and this one since the fix: an undo leaves both as they are
    issues.ask(m, i, "check")  # a later check finds the first one working: its result is not the fix's
    step(m, steps, {"summary": "checked"}, verdicts=[(["L001"], "works")])
    for text in ("v1", "old"):
        issues.ask(m, i, "undo")
        assert steps.next(wait=False) is None and (m.work / "migrated/Index.ets").read_text(encoding="utf-8") == text
    rows = features.load(m.data)["rows"]
    assert [rows[k]["state"] for k in (0, 4)] == ["works", "open"]
    assert [v["round"] for v in rows[0]["verdicts"] if v["round"] >= n] == [n + 1]  # the fix's own is gone
    # a feature done the customer's way stays so when a later fix that only checked it again is undone
    way = "differs: platform: agreed"
    issues.ask(m, b, "fix", words="hide it")
    step(m, steps, {"summary": "done", "your_way": ["L004"]}, change=("B.ets", "new"), verdicts=[(["L004"], way)])
    first = features.load(m.data)["rows"][3]["agreed"]["round"]
    issues.ask(m, b, "fix", words="hide it better")  # a second fix agreeing the same, undone: the first one's stays
    step(m, steps, {"summary": "done", "your_way": ["L004"]}, change=("B.ets", "newer"), verdicts=[(["L004"], way)])
    issues.ask(m, b, "undo")
    assert steps.next(wait=False) is None and features.load(m.data)["rows"][3]["agreed"]["round"] == first
    issues.ask(m, i, "fix", words="v3")
    step(m, steps, {"summary": "v3"}, change=("Index.ets", "v3"), verdicts=[(["L004"], way)])
    assert features.load(m.data)["rows"][3]["agreed"]["issue"] == b
    issues.ask(m, i, "undo")
    assert steps.next(wait=False) is None and (m.work / "migrated/Index.ets").read_text(encoding="utf-8") == "old"
    row = features.load(m.data)["rows"][3]
    assert row["state"] == "platform" and row["agreed"]["issue"] == b
    issues.ask(m, b, "undo")  # the fix that set it, undone: no longer done their way
    assert steps.next(wait=False) is None and "agreed" not in features.load(m.data)["rows"][3]
    # a built mark the undone fix gave leaves with it (a block needs it); one from before the fix stays
    with features.edit(m.data) as d:
        features.built(d, ["L002"], 1)
    issues.ask(m, i, "fix", words="v4")
    step(m, steps, {"summary": "v4"}, change=("Index.ets", "v4"), built=["L003"])
    issues.ask(m, i, "undo")
    assert steps.next(wait=False) is None and (m.work / "migrated/Index.ets").read_text(encoding="utf-8") == "old"
    rows = features.load(m.data)["rows"]
    assert rows[1]["built"]["round"] == 1 and "built" not in rows[2]
    # "The app does not build" is made once for a failed final build, and not again once a fix of it built, though
    # no final build ran since (the customer stopped before leaving)
    records.append(m, "final-build", ok=False)
    issues_screen.note_build(m)
    issues_screen.note_build(m)
    [broken] = [x for x in found(m) if x.build]
    assert issues.plan_all(m, found(m)) and broken.id not in [j.issue for j in issues.jobs(found(m))]  # never planned
    issues.stop_plan_all(m, found(m))
    issues.ask(m, broken.id, "fix")
    steps.builds = lambda: False  # a repair after which it still doesn't build settles nothing
    step(m, steps, {"summary": "tried"}, change=("Index.ets", "still broken"))
    assert [x.state for x in found(m) if x.build] == ["open"]
    issues.say(m, broken.id, "try the other import")  # ways on it are offered, never "Leave it as it is"
    step(m, steps, {"answer": "x", "ways": ["a"]})
    assert [what for what, _ in view.options(issues_screen.Entry("", "", next(x for x in found(m) if x.build)))] == ["way:1"]
    # leaving while the repair is checked: the second Ctrl+C asks as during the AI's session, the issue stays on the
    # screen (never "Finishing up", "Your work is saved") until the check ends, and "Stop it now" takes the repair back
    issues.ask(m, broken.id, "fix")

    def checked():
        assert view.stop() and view.card["kind"] == "leave"
        view.key("2")
        assert t("issues.finish.title") not in "\n".join(issues_screen.frame(view, 120, 40, None))
        return True
    steps.builds = checked
    step(m, steps, {"summary": "half"}, change=("Index.ets", "half"))
    assert (m.work / "migrated/Index.ets").read_text(encoding="utf-8") == "still broken"
    assert [x.state for x in found(m) if x.build] == ["plan"]  # as before the fix: its plan stays
    assert t("issues.finish.title") in "\n".join(issues_screen.frame(view, 120, 40, None))
    steps.leaving.clear()
    view.finishing = False
    issues.ask(m, broken.id, "fix")
    steps.builds = lambda: True
    step(m, steps, {"summary": "a missing import"}, change=("Index.ets", "builds"))
    issues_screen.note_build(m)
    assert [(x.id, x.state) for x in found(m) if x.build] == [(broken.id, "settled")]
    issues.say(m, broken.id, "What was wrong with it?")  # a question about it afterwards: it stays repaired
    step(m, steps, {"answer": "A missing import"})
    assert [x.state for x in found(m) if x.build] == ["settled"]
    # that fix taken back: the app doesn't build again, so the issue is open again and the others wait for it
    issues.ask(m, broken.id, "undo")
    issues.ask(m, i, "plan")
    assert steps.next(wait=False) is None  # the undo is done; the other issue's step waits for the build
    issues_screen.note_build(m)
    assert [(x.id, x.state) for x in found(m) if x.build] == [(broken.id, "open")]
    issues.append(m, "cancelled", issue=i)
    # repaired again, then a later final build fails: that is a new issue
    issues.ask(m, broken.id, "fix")
    step(m, steps, {"summary": "the import again"}, change=("Index.ets", "builds"))
    with pytest.MonkeyPatch.context() as later:
        later.setattr(records, "utc", lambda t=None: "2099-01-01T00:00:00Z")
        records.append(m, "final-build", ok=False)
    issues_screen.note_build(m)
    assert sorted(x.state for x in found(m) if x.build) == ["open", "settled"]


def test_an_install_refused_for_the_project_is_an_issue_until_one_goes_in(m, monkeypatch):
    """Leaving the chat ended on an install the phone refused: the next opening lists it with the phone's words, so
    the customer can have the AI fix it; once while it is refused for the same thing, and settled when one goes in."""
    from harmonify.cli import issues_screen

    def refused(second, why):
        monkeypatch.setattr(records, "utc", lambda t=None: f"2099-01-01T00:00:{second:02d}Z")
        records.append(m, "final-install", ok=False, why="project", text=why)
        issues_screen.note_build(m)
        return [(x.install, x.state) for x in found(m) if x.install]

    contacts = "code:9568289 grant request permissions failed. READ_CONTACTS"
    assert refused(1, contacts.replace(". ", ".\n")) == refused(2, contacts) == [(contacts, "open")]
    assert refused(3, "WRITE_CALENDAR") == [(contacts, "settled"), ("WRITE_CALENDAR", "open")]  # the newest reason
    [issue] = [x for x in found(m) if x.install and x.state == "open"]
    issues.ask(m, issue.id, "plan")
    [job] = issues.jobs(found(m))
    told = interactive.issue_file(issue, job, features.load(m.data), {}, "en")
    assert "install of the app failed: WRITE_CALENDAR" in told and "The customer's own problem" not in told
    rows = features.load(m.data)["rows"]
    step(m, interactive.Steps(m), {"found": "x", "ways": ["a"], "rows": []})
    assert features.load(m.data)["rows"] == rows  # no feature of the app: never added to the list as the customer's
    issues.ask(m, issue.id, "plan")
    [job] = issues.jobs(found(m))
    issues.install_over(m, ok=True)
    assert issues.jobs(found(m)) == [job]  # what the customer asked for is never dropped
    issues.append(m, "cancelled", issue=issue.id)
    issues.install_over(m, ok=True)
    assert [x.state for x in found(m) if x.install] == ["settled", "settled"]
    issues_screen.note_build(m)  # settled since that refusal: not listed again before the next final install
    assert len([x for x in found(m) if x.install]) == 2
    assert refused(4, contacts)[2] == (contacts, "open")  # refused later on: a new issue


@pytest.mark.parametrize("ok, card, chip", [(True, "✓ The app installs again", "The app installs again"),
                                            (False, "● The app still has to be installed", "Still open")])
def test_a_fixed_install_issue_says_installed_only_once_one_went_in(m, ok, card, chip):
    """It has no feature to go by: its card and the report go by the final install after the fix, and one refused for
    something else is no success."""
    from harmonify.cli import issues_screen
    from harmonify.migration.activity import State
    from harmonify.report import facts

    view = issues_screen.View(m, State(m))
    records.append(m, "fix", interactive=True, round=0)
    issues.install_refused(m, "The app can't be installed: READ_CONTACTS", "READ_CONTACTS", 0)
    [issue] = [x for x in found(m) if x.install]
    issues.append(m, "step-start", issue=issue.id, step="fix", round=1)
    issues.append(m, "step-end", issue=issue.id, step="fix", round=1, ok=True, changed=["Invite.ets"], states={}, answer={})

    def shown():
        [x] = [x for x in found(m) if x.install]
        lines = view._ended(x, x.thread[-1 if x.thread[-1]["type"] == "step-end" else -2], False, 78, lambda s, *c: [s], {}, "")
        return x.state, "\n".join(lines)

    assert shown()[0] == "open" and "● The app still has to be installed" in shown()[1]
    issues.install_over(m, ok=ok)
    assert shown()[0] == "settled" and card in shown()[1]
    assert [(x.by, x.chip[1]) for s in facts.follow_up(m) for x in s.issues] == [("The migration", chip)]


def test_a_step_killed_half_way_starts_again_from_the_project_as_it_was(m):
    """A step that was running starts again from its issue file; the half-made change is gone."""
    (m.work / "migrated/Index.ets").write_text("old", encoding="utf-8")
    steps = interactive.Steps(m)
    i = issues.take(m, ["L005"])
    issues.ask(m, i, "fix", way=1)
    job = steps.next(wait=False)
    steps.begin(job, 3)
    (m.work / "migrated/Index.ets").write_text("half", encoding="utf-8")
    (m.sessions / "3.jsonl").write_text("")
    with features.edit(m.data) as d:
        features.verdict(d, ["L005"], "works", "", {}, 3)
    from harmonify.migration import talk

    for text in ("use blue instead", "add another button"):  # typed into its session; the AI read the first
        issues.append(m, "message", issue=i, text=text, files=[], said=talk.say(m, text, issue=i))
    talk.given(m, 3, [x for x in talk.messages(m) if x.text == "use blue instead"])
    again = interactive.Steps(m)  # harmonify was killed: the next opening
    again.recover()
    assert features.load(m.data)["rows"][4]["state"] == "differs"  # its result went with its half change
    assert issues.read(m)[-1]["type"] == "asked" and issues.read(m)[-1]["again"] is True  # it keeps its place
    assert (m.work / "migrated/Index.ets").read_text(encoding="utf-8") == "old"
    job = again.next(wait=False)
    assert job.step == "fix"
    again.begin(job, 4)
    # what they wrote into the try that was cut off and the AI read is part of the new try, whose session knows
    # none of it; what no AI read reaches that session itself, so never twice
    told = (m.work / interactive.ISSUE).read_text(encoding="utf-8").split("## The issue")[0]
    assert "- use blue instead" in told and "another button" not in told
    (m.work / "migrated/Index.ets").write_text("half again", encoding="utf-8")
    other_issue = issues.take(m, ["L004"])
    issues.ask(m, other_issue, "fix", words="asked while the first fix worked")
    assert again.end(4, "usage-limit", "") is True  # a wait: the step goes on by itself, from where it is
    # it keeps its place: no other issue's step runs between its tries (its copy would span that step's change)
    assert [j.issue for j in issues.jobs(found(m))] == [i, other_issue]
    issues.append(m, "cancelled", issue=other_issue)
    # the wait goes on by itself: the next try keeps the half change and the copy from before the first try
    again = interactive.Steps(m)
    job = again.next(wait=False)
    assert job.step == "fix" and (m.work / "migrated/Index.ets").read_text(encoding="utf-8") == "half again"
    again.begin(job, 5)
    told = (m.work / interactive.ISSUE).read_text(encoding="utf-8").split("## The issue")[0]
    assert "cut off" in told and "- use blue instead" in told  # through every try, and a sitting left between them
    with features.edit(m.data) as d:
        features.verdict(d, ["L005"], "works", "", {}, 5)  # a result the cut-off try gave
    assert again.end(5, "usage-limit", "") is True
    # cancelled while it waits, and another way asked for: the first try's half change is gone before that starts
    issues.append(m, "cancelled", issue=i)
    issues.ask(m, i, "fix", way=2)
    other = interactive.Steps(m)
    job = other.next(wait=False)
    assert job.way == 2 and (m.work / "migrated/Index.ets").read_text(encoding="utf-8") == "old"
    other.begin(job, 6)  # another step: nothing written into the cancelled one's tries is its own
    assert "use blue instead" not in (m.work / interactive.ISSUE).read_text(encoding="utf-8").split("## The issue")[0]
    assert not [x for x in talk.messages(m) if x.issue == i and x.read is None]  # nor reaches its session later
    assert features.load(m.data)["rows"][4]["state"] == "differs"  # and its result with it
    (m.work / "migrated/Index.ets").write_text("old", encoding="utf-8")
    interactive.Steps(m).next(wait=False)
    assert sum(r["type"] == "taken-back" for r in issues.read(m)) == 1  # once: never a second take-back of one try
    other.begin(job, 20)
    assert "cut off" not in (m.work / interactive.ISSUE).read_text(encoding="utf-8")
    (m.work / "migrated/Index.ets").write_text("half of way 2", encoding="utf-8")
    assert other.end(20, "usage-limit", "") is True
    # left while it still waits: never half a fix in what is delivered; the step stays asked for
    other = interactive.Steps(m)
    other.leaving.set()
    assert other.next(wait=False) is None
    other.close()
    assert (m.work / "migrated/Index.ets").read_text(encoding="utf-8") == "old"
    again = interactive.Steps(m)
    job = again.next(wait=False)
    assert job.way == 2
    again.begin(job, 21)  # a fresh copy: an undo goes back to "old"
    (m.work / "migrated/Index.ets").write_text("new", encoding="utf-8")
    (m.work / interactive.ANSWER).write_text("{}", encoding="utf-8")
    again.end(21, "normal", "")
    issues.ask(m, i, "undo")
    assert again.next(wait=False) is None and (m.work / "migrated/Index.ets").read_text(encoding="utf-8") == "old"
    # during a wait the customer asks for a fix on another issue, then types in the cut-off one: its half change
    # goes before the other fix runs, so that fix is never set back with it
    issues.ask(m, i, "fix", way=1)
    again.begin(again.next(wait=False), 30)
    (m.work / "migrated/Index.ets").write_text("half of A", encoding="utf-8")
    assert again.end(30, "usage-limit", "") is True
    issues.ask(m, other_issue, "fix", words="fix B")
    issues.say(m, i, "Why does it take so long?")
    job = again.next(wait=False)
    assert job.issue == other_issue and (m.work / "migrated/Index.ets").read_text(encoding="utf-8") == "old"
    again.begin(job, 31)
    (m.work / "migrated/B.ets").write_text("b-fixed", encoding="utf-8")
    (m.work / interactive.ANSWER).write_text("{}", encoding="utf-8")
    again.end(31, "normal", "")
    job = again.next(wait=False)
    assert (job.issue, job.step) == (i, "do")
    again.begin(job, 32)
    (m.work / interactive.ANSWER).write_text('{"answer": "x"}', encoding="utf-8")
    again.end(32, "normal", "")
    assert (m.work / "migrated/B.ets").read_text(encoding="utf-8") == "b-fixed"
    # a question typed while a fix runs isn't lost when the fix then hits a wait: it comes next, and the fix's half
    # change is taken back first
    issues.ask(m, i, "fix", way=1)
    again.begin(again.next(wait=False), 34)
    (m.work / "migrated/Index.ets").write_text("half of A", encoding="utf-8")
    issues.say(m, i, "Is this the right screen?")
    assert again.end(34, "usage-limit", "") is True
    job = again.next(wait=False)
    assert (job.step, job.words) == ("do", "Is this the right screen?")
    assert (m.work / "migrated/Index.ets").read_text(encoding="utf-8") == "old"
    issues.append(m, "cancelled", issue=i)
    # a "plan all" step cut off by a wait is still one of that queue when it is asked again
    issues.ask(m, other_issue, "plan", all_=True)
    again.begin(again.next(wait=False), 33)
    assert again.end(33, "network", "") is True
    assert (issues.read(m)[-1].get("all"), issues.read(m)[-1].get("again")) == (True, True)
    issues.append(m, "cancelled", issue=other_issue)
    # a fix that finishes on its second try is undone whole: the result its first try gave before the wait too,
    # and none of the fix's results stays on the row (the report reads a row's last phone result)
    issues.ask(m, i, "fix", way=1)
    again.begin(again.next(wait=False), 50)
    with features.edit(m.data) as d:
        features.verdict(d, ["L005"], "works", "", {}, 50)
    assert again.end(50, "usage-limit", "") is True
    again.begin(again.next(wait=False), 51)
    (m.work / "migrated/Index.ets").write_text("fixed", encoding="utf-8")
    (m.work / interactive.ANSWER).write_text("{}", encoding="utf-8")
    again.end(51, "normal", "")
    issues.ask(m, i, "undo")
    assert again.next(wait=False) is None
    row = features.load(m.data)["rows"][4]
    assert row["state"] == "differs" and not [v for v in row["verdicts"] if v["round"] in (50, 51)]
    assert features.group(row) == "failed" and (m.work / "migrated/Index.ets").read_text(encoding="utf-8") == "old"
    # leaving lets a take-back that fails out: the caller must not build or deliver
    with pytest.MonkeyPatch.context() as held:
        held.setattr(interactive.Steps, "_take_back", lambda self, waiting: (_ for _ in ()).throw(OSError(13, "held")))
        with pytest.raises(OSError):
            interactive.Steps(m).close()
    last, n = interactive.Steps(m), 30
    issues.ask(m, i, "fix", way=1)
    last.begin(last.next(wait=False), n)
    # the same without a cancel: a try that waits gives way to what the customer types, and when that step is cut
    # off too, its new try holds nothing written into the one it took the place of
    issues.append(m, "message", issue=i, text="make it purple", files=[], said=talk.say(m, "make it purple", issue=i))
    talk.given(m, n, [x for x in talk.messages(m) if x.text == "make it purple"])
    assert last.end(n, "usage-limit", "") is True
    issues.say(m, i, "no: make it green")
    job = last.next(wait=False)
    assert job.step == "do"
    last.begin(job, n + 1)
    assert "purple" not in (m.work / interactive.ISSUE).read_text(encoding="utf-8").split("## The issue")[0]
    assert last.end(n + 1, "usage-limit", "") is True
    last.begin(last.next(wait=False), n + 2)
    told = (m.work / interactive.ISSUE).read_text(encoding="utf-8").split("## The issue")[0]
    assert "cut off" in told and "purple" not in told


def test_the_issue_file_holds_the_customers_words_and_the_agreed_way(m):
    """A new session per step reads the issue's file and answers in the migration's language, not harmonify's now."""
    m.records.mkdir(parents=True, exist_ok=True)
    layout.write_record(m, {"format": layout.FORMAT, "language": "zh"})
    steps = interactive.Steps(m)
    steps.leaving.set()  # leaving: nothing new starts, and what was asked stays asked for
    issues.ask(m, issues.take(m, ["L005"]), "plan")
    assert steps.next() is None and issues.jobs(found(m))
    steps = interactive.Steps(m)
    issues.append(m, "cancelled", issue=issues.take(m, ["L005"]))
    i = issues.take(m, ["L004"])
    issues.say(m, i, "We do not use Live TV. Leave it out and hide its menu entry")
    step(m, steps, {"answer": "The menu entry is in Home.ets", "ways": ["Hide the entry", "Keep it greyed"],
                    "notes": "entry at Home.ets:40"})
    issues.ask(m, i, "fix", way=2)
    job = steps.next(wait=False)
    steps.begin(job, records.last_round(m) + 1)
    text = (m.work / interactive.ISSUE).read_text(encoding="utf-8")
    for part in ("L004", "Watch Live TV", "no tuner", "hide its menu entry", "Keep it greyed", "entry at Home.ets:40",
                 interactive.LANGUAGES["zh"]):
        assert part in text, part
    # the report says what the customer said yes to as it read then, whatever a later plan says
    from harmonify.report import facts

    records.append(m, "fix", interactive=True, round=0)
    (m.work / interactive.ANSWER).write_text("{}", encoding="utf-8")
    steps.end(records.last_round(m) + 1, "normal", "")
    issues.say(m, i, "another way please")
    step(m, steps, {"answer": "again", "ways": ["Remove the entry", "Something else"]})
    assert [x.agreed for s in facts.follow_up(m) for x in s.issues] == ["Keep it greyed"]
    shutil.rmtree(m.folder)



def test_what_is_typed_becomes_a_record_or_is_refused_before_it_is_stored(m, tmp_path):
    """A typed issue, Chinese too, is its first message and asks for a plan; a known secret or a missing file is
    refused before storing."""
    import time

    from harmonify import masking
    from harmonify.cli import issues_screen
    from harmonify.migration.activity import Paused, State

    view = issues_screen.View(m, State(m, "Cool"))

    def type_(text):
        issues_screen.frame(view, 120, 40, None)  # typed at what the screen shows
        for ch in text:
            view.key(ch)
        view.key("enter")

    with masking.activate(masking.Mask()) as mask:
        mask.add("secret.what.account", "hunter2-password", "store")
        type_("the password is hunter2-password")
        assert not issues.read(m) and view.note and view.boxes["new"]  # kept in the box to correct, never stored
        view.key("esc")
        type_(f"see {tmp_path}/missing.png")
        assert not issues.read(m) and view.note
        view.key("esc")
        shot = tmp_path / "back.png"
        shot.write_bytes(b"png")
        type_(f"设置页的返回手势会关闭应用 {shot}")
        # a file the AI may not see (by its name, or by what it holds) and one too big are refused
        (tmp_path / "release.jks").write_bytes(b"key store")
        (tmp_path / "big.png").write_bytes(b"x" * 2048)
        (tmp_path / "client.json").write_text('{"installed": {"client_secret": "x"}}', encoding="utf-8")
        (tmp_path / "notes.txt").write_text("-----BEGIN PRIVATE KEY-----\nMIIB\n-----END PRIVATE KEY-----\n")
        for refused in (f"my key {tmp_path}/release.jks", f"see {tmp_path}/big.png", f"see {tmp_path}/client.json",
                        f"see {tmp_path}/notes.txt and more", f"{tmp_path}/notes.txt"):
            view.key("ctrl-n")
            with pytest.MonkeyPatch.context() as small:
                small.setattr(issues_screen, "FILE_MAX", 1024)
                type_(refused)
            assert len([i for i in found(m) if i.typed]) == 1 and view.note, refused
            view.key("esc")
    [issue] = [i for i in found(m) if i.typed]
    assert issue.name.startswith("设置页的返回手势会关闭应用") and issue.state == "queued" and view.wants_run.is_set()
    assert issues.jobs(found(m))[0].step == "do"
    asked = interactive.issue_file(issue, issues.jobs(found(m))[0], features.load(m.data), {}, "en")
    assert "## What the customer asks now\n\n设置页的返回手势会关闭应用" in asked  # where the step's text sends the AI
    # a wait's choices (a phone gone at the final build) are picked by their number here too, once they are drawn
    view.state.pause = Paused("phone-missing", {"serial": "HM1", "kind": "harmonyos"}, time.time(), time.time() + 60,
                              ("pause.offer_emulator", "pause.offer_source_only"))
    view.key("1")
    assert view.state.chosen is None
    issues_screen.frame(view, 120, 40, None)
    view.key("1")
    assert view.state.chosen == 0
    view.state.pause = view.state.chosen = None
    for words in ("takes ~1.5 seconds, shows /index.html at 9:30. ratio 1:1.5", "the app writes logs/output.txt",
                  "the text in entry/src/main/resources/base/element/string.json is wrong",
                  "see https://example.com/shot.png"):
        assert issues_screen._paths(words) == [], words
    assert issues_screen._paths('tapping "/settings" does nothing') == [] == issues_screen._paths("'/giphy cat'")
    mac = tmp_path / "Screenshot 2026-11-29 at 10.00.00\u202fAM.png"  # macOS, 12-hour time: a narrow no-break space
    mac.write_bytes(b"png")
    view.key("ctrl-n")
    for ch in str(mac):
        view.key(ch)
    assert view.boxes["new"] == str(mac) and [n for _, n in issues_screen._paths(view.boxes["new"])] == [str(mac)]
    dragged = str(mac).replace(" ", "\\ ")  # as Terminal.app and iTerm2 hand over a dragged file
    assert [n for _, n in issues_screen._paths(f"see {dragged}")] == [str(mac)]
    view.key("esc")
    view.at = f"i:{issue.id}"
    # right after Chinese text a file that exists is found; a missing one there, or one that isn't a picture, is words
    for chinese in (f"截图：{shot}", f"见{shot}，谢谢", f"返回手势会关闭应用{shot}"):
        assert [named for _, named in issues_screen._paths(chinese)] == [str(shot)], chinese
    for words in ("cannot open /data/storage/el2/base/haps/entry/files/cache.json", "资源/图片.png 显示不出来",
                  "café/menu.md is wrong"):
        assert issues_screen._paths(words) == [], words
    assert [named for _, named in issues_screen._paths("see /home/x/missing.png")] == ["/home/x/missing.png"]
    spaced = tmp_path / "Screenshot from 2026-11-29 10-00-00.png"
    spaced.write_bytes(b"png")
    for typed in (f"see {spaced} please", f"see '{spaced}'", "see " + str(spaced).replace(" ", "\\ ")):
        assert [named for _, named in issues_screen._paths(typed)] == [str(spaced)], typed
    # the way back: a step that waits in line is cancelled by its number and Enter; a digit alone starts nothing
    view.at = f"i:{issue.id}"
    issues_screen.frame(view, 120, 40, None)
    view.key("1")
    assert by_name(m, "设置页").state == "queued" and view.boxes[view.at] == "1"
    view.key("enter")
    assert by_name(m, "设置页").state == "open" and not issues.jobs(found(m))
    # never worked on: it can be planned or removed, and "Leave it as it is" isn't offered beside "Remove"
    assert [what for what, _ in view.options(view.chosen())] == ["plan", "remove"]
    # with a plan: a sentence that starts with a number is a message, a number alone picks that way
    issues.append(m, "step-start", issue=issue.id, step="plan", round=3)
    issues.append(m, "step-end", issue=issue.id, step="plan", round=3, ok=True, answer={"found": "x", "ways": ["a", "b"]})
    assert "remove" not in [what for what, _ in view.options(view.chosen())]  # the AI worked on it: no longer removable
    type_("②")  # not a number to pick with: a message
    issues.append(m, "cancelled", issue=issue.id)
    type_("2 buttons are missing")
    [job] = issues.jobs(found(m))
    assert (job.step, job.way, job.words) == ("do", None, "2 buttons are missing")
    issues.append(m, "cancelled", issue=issue.id)
    issues_screen.frame(view, 120, 40, None)
    view.key("2")  # typed at the plan's ways, which a new plan replaces before Enter: nothing is sent
    issues.append(m, "step-end", issue=issue.id, step="plan", round=3, ok=True, answer={"found": "x", "ways": ["c", "d"]})
    view.key("enter")
    assert not issues.jobs(found(m)) and view.note == t("issues.too_late") and not view.boxes[view.at]
    type_("2")
    [job] = issues.jobs(found(m))
    assert (job.step, job.way) == ("fix", 2)
    view.key("ctrl-n")
    type_("404")  # where no choices are shown, a number is what the customer says
    assert by_name(m, "404").state == "queued"
    issues.append(m, "removed", issue=by_name(m, "404").id)
    view.at = f"i:{issue.id}"
    # two attached files of one name are both kept
    for folder in ("a", "b"):
        (tmp_path / folder).mkdir()
        (tmp_path / folder / "shot.png").write_bytes(folder.encode())
    view.key("ctrl-n")
    type_(f"before {tmp_path}/a/shot.png after {tmp_path}/b/shot.png")
    both = next(i for i in found(m) if i.name.startswith("before shot.png")).thread[0]["files"]
    assert sorted((m.work / f).read_bytes() for f in both) == [b"a", b"b"]
    issues.append(m, "removed", issue=next(i for i in found(m) if i.name.startswith("before shot.png")).id)
    # an own issue never worked on can be removed; pressed a moment after its step started, nothing happens
    view.key("ctrl-n")
    type_("Never mind this one")
    gone = next(i for i in found(m) if i.name == "Never mind this one")
    view.at = f"i:{gone.id}"
    issues_screen.frame(view, 120, 40, None)
    view.key("2")  # the number for "Remove this issue" is typed, the step starts, then Enter: never a message
    issues.append(m, "step-start", issue=gone.id, step="plan", round=60)
    view.key("enter")
    assert issues.read(m)[-1]["type"] == "step-start" and view.note == t("issues.too_late")
    stale = [("cancel", ""), ("remove", "")]  # and the choice made in the very moment the step starts
    issues.append(m, "step-end", issue=gone.id, step="plan", round=60, ok=False, why="stopped")
    issues.ask(m, gone.id, "plan")
    # "Cancel this step" is on the screen, the step starts before the next redraw: the number typed then sends nothing
    issues_screen.frame(view, 120, 40, None)
    issues.append(m, "step-start", issue=gone.id, step="plan", round=59)
    view.key("1")
    view.key("enter")
    assert issues.read(m)[-1]["type"] == "step-start" and view.note == t("issues.too_late")
    # the AI at work is on the screen, its plan comes before the next redraw: a number is no yes to a plan never seen
    issues_screen.frame(view, 120, 40, None)
    issues.append(m, "step-end", issue=gone.id, step="plan", round=59, ok=True, answer={"found": "x", "ways": ["a"]})
    view.key("1")
    view.key("enter")
    assert issues.read(m)[-1]["type"] == "step-end" and view.note == t("issues.too_late")
    issues.ask(m, gone.id, "plan")
    issues.append(m, "step-start", issue=gone.id, step="plan", round=61)
    with pytest.MonkeyPatch.context() as late:
        late.setattr(view, "options", lambda entry: stale)
        type_("1")
    assert issues.read(m)[-1]["type"] == "step-start" and view.note == t("issues.too_late")
    issues.append(m, "step-end", issue=gone.id, step="plan", round=61, ok=False, why="stopped")
    issues.append(m, "issue", id="I900", typed=True, text="Never mind this either", rows=[])
    issues.ask(m, "I900", "plan")
    gone = next(i for i in found(m) if i.name == "Never mind this either")
    view.at = f"i:{gone.id}"
    type_("2")
    assert not [i for i in found(m) if i.name == "Never mind this either"]
    [attached] = issue.thread[0]["files"]
    assert (m.work / attached).read_bytes() == b"png" and str(tmp_path) not in issue.thread[0]["text"]
    assert issue.name == "设置页的返回手势会关闭应用 back.png"  # the customer's words, the file by its own name
    note = tmp_path / "problem.txt"
    note.write_text("Sync never finishes\nIt spins for ever on the Sync page.", encoding="utf-8")
    view.key("ctrl-n")
    type_(str(note))  # a problem written down elsewhere: the file's text is the issue, its first line the name
    assert [i.name for i in found(m) if i.typed][-1] == "Sync never finishes"
    # a number typed at an issue that leaves the list before Enter (another step settled its feature) sends nothing
    view.at = "i:L005"
    issues_screen.frame(view, 120, 40, None)
    view.key("1")
    with features.edit(m.data) as d:
        features.verdict(d, ["L005"], "works", "", {}, 70)
    written = issues.read(m)
    view.key("enter")
    assert issues.read(m) == written and view.note == t("issues.too_late") and not view.boxes["i:L005"]
    assert issues_screen.frame(view, 120, 40, None)  # the screen draws it


def test_a_sittings_time_is_never_the_migrations(m):
    """A sitting's time, killed or finished, never counts as the migration's; a run after it counts again."""
    def rec(kind, at, **k):
        return {"type": kind, "t": f"2026-11-29T{at}:00Z", **k}

    own = [rec("run-start", "08:00"), rec("round", "09:00", n=1, start="2026-11-29T08:00:00Z", end="2026-11-29T09:00:00Z"),
           rec("run-end", "09:00", reason="done")]
    killed = [rec("fix", "10:00", interactive=True), rec("run-start", "10:00"),
              rec("round", "10:30", n=2, start="2026-11-29T10:00:00Z", end="2026-11-29T10:30:00Z")]
    left = [rec("fix", "11:00", interactive=True), rec("run-start", "11:00"), rec("pause", "11:01", id="a", cause="your-turn"),
            rec("resume", "11:20", id="a"), rec("final-install", "11:30", ok=True), rec("run-end", "11:30", reason="done")]
    auto = [rec("fix", "12:00"), rec("run-start", "12:00"),
            rec("round", "12:10", n=3, start="2026-11-29T12:00:00Z", end="2026-11-29T12:10:00Z"),
            rec("run-end", "12:10", reason="done")]
    kept = records.without_follow_up([*own, *killed, *left, *auto])
    assert records.round_seconds(kept) == 3600 + 600 and records.run_time(kept).total == 3600 + 600
    assert not records.pause_spans(kept) and any(r["type"] == "final-install" for r in kept)  # what it found stays
    # the code check a sitting runs when the customer leaves is that sitting's, never the migration's
    from harmonify.report import facts

    def started(stream):
        return {"type": "session-start", "kind": "inspect", "stream": stream}

    def fixed(n, minutes):  # a build-fix round's record
        return {"type": "build-fix-round", "n": n, "stream": f"build-{n}.jsonl", "start": "2026-11-29T08:00:00Z",
                "end": f"2026-11-29T08:0{minutes}:00Z"}

    for r in [*own[:2], started("inspect-1.jsonl"), started("build-1.jsonl"), fixed(1, 1), own[2], *left[:2],
              started("build-2.jsonl"), fixed(2, 2), started("inspect-2.jsonl"), *left[2:]]:
        records.append(m, r["type"], **{k: v for k, v in r.items() if k not in ("type", "t")})
    for name in ("inspect-1.jsonl", "inspect-2.jsonl", "build-1.jsonl", "build-2.jsonl"):
        (m.sessions / name).write_text("{}\n")
    key = issues.take(m, ["L005"])  # something done in the sitting, so the report has its block
    issues.append(m, "step-start", issue=key, step="plan", round=9)
    issues.append(m, "step-end", issue=key, step="plan", round=9, ok=True, answer={"found": "x", "ways": ["a"]})
    assert facts.build_usage(m).seconds == 60 and [s.check_seconds for s in facts.follow_up(m)] == [120]
    assert facts._in_sitting(m) == {"inspect-2.jsonl", "build-2.jsonl"}  # its rebuild of the original too
    assert [p.name for p in m.sessions.glob("inspect-*.jsonl") if p.name not in facts._in_sitting(m)] == ["inspect-1.jsonl"]


def test_an_account_given_on_the_card_takes_the_first_ones_place_and_keeps_the_others(m):
    """The card's test account replaces the first one given; the other accounts stay."""
    from harmonify import config, masking
    from harmonify.cli import issues_screen
    from harmonify.migration import layout, secrets
    from harmonify.migration.activity import State

    config.config_dir()
    layout.write_record(m, {"format": layout.FORMAT, "id": "card1", "answers": {"test_account": "given", "test_accounts": [
        {"label": "NewsBlur", "server": "https://a.example"}, {"label": "admin", "server": ""}]}})
    secrets.put_accounts("card1", [secrets.Account("old", "old-pass", "https://a.example", "NewsBlur"),
                                   secrets.Account("boss", "boss-pass", "", "admin")])
    view = issues_screen.View(m, State(m, "Cool"))
    entry = issues_screen.Entry("", "", by_name(m, "Start a download"))
    view._pick(entry, [w for w, _ in view.options(entry)].index("account") + 1)
    assert any('"NewsBlur"' in line for line in issues_screen._card(view, 100))  # says which one it takes over
    with masking.activate(masking.Mask()):
        view._account({"kind": "account", "issue": None, "user": "new-user", "password": "new-pass", "field": 1})
    assert view.accounts == secrets.get_accounts("card1") == [
        secrets.Account("new-user", "new-pass", "https://a.example", "NewsBlur"),
        secrets.Account("boss", "boss-pass", "", "admin")]


def test_the_fix_mode_says_what_the_ai_session_does(tmp_path):
    """The fix mode's screen has the status line of the AI session that runs, as the live screen does."""
    from harmonify.cli import issues_screen
    from harmonify.migration.activity import State
    from harmonify.migration.stream import Steady, StreamLog
    from test_records import mig

    m = mig(tmp_path / "Cool_20261024-120000")
    state, now = State(m, "Cool"), [0.0]
    view = issues_screen.View(m, state, interactive.Steps(m))
    state.attach(StreamLog(state.activity.backend, clock=lambda: now[0]))
    state.shown = Steady(clock=lambda: now[0])
    state.ai.feed(json.dumps({"type": "system", "subtype": "init", "session_id": "s", "cwd": "w"}))
    now[0] = 30
    assert any("Waiting for the AI's reply · 30 s" in line for line in issues_screen.frame(view, 120, 40, None))


def test_only_rows_behind_a_login_offer_the_test_account_card(m):
    """Only rows behind a login, or written before kinds, offer the test account card; a key's row doesn't."""
    from harmonify.cli import issues_screen
    from harmonify.migration.activity import State

    with features.edit(m.data) as d:
        for name, result in (("Show the map", "blocked: account: key: MAPS_API_KEY: the map stays blank"),
                             ("Sync", "blocked: account: login: needs Feedbin")):
            kind, reason = features.parse_result(result)
            features.verdict(d, [features.add(d, name, "list", 1)], kind, reason, {}, 1)
    view = issues_screen.View(m, State(m, "Cool"))
    offers = {i.name: "account" in [w for w, _ in view.options(issues_screen.Entry("", "", i))] for i in found(m)}
    assert offers["Sync"] and offers["Start a download"] and not offers["Show the map"]
    # what the migration said keeps the kind, as a login row with no words of its own has nothing else
    with features.edit(m.data) as d:
        features.verdict(d, [features.add(d, "Feeds", "list", 1)], "blocked", "account: login", {}, 1)
    said = {i.name: " ".join(view.thread(issues_screen.Entry("", "", i), 100)) for i in found(m)}
    assert "blocked: login" in said["Feeds"] and "blocked: key: MAPS_API_KEY: the map stays blank" in said["Show the map"]