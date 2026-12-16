"""The score's row placement, main-feature results and row groups, from features.json and the code check's answers."""

import pytest

from harmonify.migration import features

LOGIN = "blocked: account: needs a login"


def _close(d, row_id, text):
    if text != "open":
        features.verdict(d, [row_id], *features.parse_result(text), {}, 1)


def _list(main_works=0, main_fails=0, main_blocked=0, detail=(0, 0), detail_blocked=0, details=()):
    """Both passes done, one list row per main feature; `detail` = (worked, checked) detail rows."""
    d = features.empty()
    for p in features.PASSES:
        d["list"][p]["state"] = "done"
    d["main"] = []
    for text in ["works"] * main_works + ["differs: platform: no NFC"] * main_fails + [LOGIN] * main_blocked:
        m = f"M{len(d['main']) + 1}"
        d["main"].append({"id": m, "name": m, "source": "s", "path": "p"})
        _close(d, features.add(d, m, "list", 1, main=m), text)
    w, c = detail
    for text in ["works"] * w + ["differs: off by one"] * (c - w) + [LOGIN] * detail_blocked + list(details):
        _close(d, features.add(d, "detail", "list", 1), text)
    return d


def _placed(d, answers=None):
    return dict(features.score(d, answers or {}).placed)


def test_each_row_but_the_dropped_is_placed_once_the_phone_first_then_the_code_check():
    # a real run: 3 main features blocked, 31 rows work, 28 blocked after a difference, 400 other rows blocked
    d = _list(main_blocked=3, detail=(31, 31), detail_blocked=400, details=["differs: off by one"] * 28)
    for r in d["rows"][-28:]:
        _close(d, r["id"], LOGIN)
    s = features.score(d, {})
    assert dict(s.placed) == {"worked": 31, "failed": 28, "unchecked": 403} and sum(s.blocked.values()) == 403
    assert [x.result for x in s.main] == ["unchecked"] * 3
    # the code check answers only rows the phone didn't decide; an answer it can't use is "cant"; a duplicate is left out
    d = _list(main_works=1, detail=(1, 2), detail_blocked=4, details=["open", "dropped: duplicate of L002"])
    ids = [r["id"] for r in d["rows"]]
    answers = {ids[0]: "differs", ids[2]: "matches", ids[3]: "matches", ids[4]: "missing", ids[5]: "can't tell",
               ids[7]: "matches"}
    assert _placed(d, answers) == {"worked": 2, "failed": 1, "matches": 1, "missing": 1, "cant": 1, "unchecked": 1,
                                   "untried": 1}
    assert features.score(d, answers).dropped == 1


@pytest.mark.parametrize(("history", "result", "reason"), [
    (["differs: off by one", LOGIN], "failed", "off by one"),  # blocked after a difference: checked, doesn't work
    (["differs: platform: no NFC", LOGIN], "failed", "no NFC"),
    (["differs: platform: no NFC", "differs: off by one", LOGIN], "failed", "off by one"),  # the deciding one's reason
    (["differs: off by one", "works", LOGIN], "unchecked", ""),  # a later check found it working
    (["differs: platform: no NFC", "works", LOGIN], "unchecked", ""),
    (["works", LOGIN], "unchecked", ""),
    (["differs: off by one", "works"], "worked", ""),
])
def test_a_row_s_result_is_read_from_its_history_in_order(history, result, reason):
    """A row works when its history ends `works`, fails when its last phone result differs or is a limit, else unchecked."""
    d = _list(main_blocked=1)
    row = d["rows"][0]
    for text in history:
        _close(d, row["id"], text)
    assert features.group(row) == result
    s = features.score(d, {})
    assert s.main[0].result == {"failed": "fails", "worked": "works", "unchecked": "unchecked"}[result]
    assert [f[2] for f in s.main[0].failed] == ([reason] if reason else [])


def test_anchors_dont_change_the_numbers():
    d = _list(main_works=2, main_fails=1, detail=(5, 7))
    want = _placed(d)
    d["list"]["anchors"] = {"version": 1, "units": 9, "cut": False}
    for r in d["rows"]:
        r["anchors"] = ["A001"]
    assert _placed(d) == want == {"worked": 7, "failed": 3}


def test_main_results_and_their_precedence():
    d = _list()
    d["main"] = [{"id": f"M{i}", "name": f"Main {i}", "source": "s", "path": "p"} for i in range(1, 6)]
    # one tuple per row: its verdicts in order (M2's single row: platform, then blocked)
    for m, rows in (("M1", [("works",), ("works",)]), ("M2", [("differs: platform: no NFC", LOGIN)]),
                    ("M3", [("open",), (LOGIN,)]), ("M4", [(LOGIN,)])):
        for texts in rows:
            row_id = features.add(d, f"{m} row", "list", 1, main=m)
            for text in texts:
                _close(d, row_id, text)
    features.rename(d, "L003", "renamed by the AI", 1)
    _close(d, features.add(d, "own", "ai", 1, main="M1"), "differs: broken")  # the AI's own row never counts
    s = features.score(d, {})
    assert [r.result for r in s.main] == ["works", "fails", "untried", "unchecked", "unchecked"]
    assert s.main[1].failed == (("L003", "M2 row", "no NFC"),)  # the original name, the last platform reason
    assert s.main[4].no_row and not s.main[3].no_row and s.main[3].reasons == ("account",)
    assert dict(s.placed) == {"worked": 2, "failed": 1, "untried": 1, "unchecked": 2}  # the AI's own row never


def test_old_lists_failed_and_unfinished_lists():
    old = _list(main_works=1, detail=(1, 2))
    del old["main"]
    assert features.score(old, {}).kind == "old" and features.score(old, {}).main == ()
    assert _placed(old) == {"worked": 2, "failed": 1}
    assert features.score(_list(detail=(1, 1)), {}).kind == "no_main"
    maker_failed = _list(detail=(1, 1))
    maker_failed["list"]["maker"]["state"] = "failed"
    assert features.score(maker_failed, {}).kind == "maker_failed"
    running = features.empty()
    running["list"]["maker"]["state"] = "running"
    features.add(running, "own", "ai", 1)
    assert features.score(running, {}).kind == "unfinished"
    assert features.score(features.empty(), {}).kind == "no_list"


def test_live_counts_show_platform_on_its_own():
    d = features.empty()
    for text in ("works", "works", "differs: platform: no NFC", "differs: badge", "open", "open", LOGIN,
                 "dropped: duplicate of L001"):
        _close(d, features.add(d, "x", "list", 1), text)
    assert features.counts(d) == (2, 1, 1, 2, 1)


def test_better_than_the_original_counts_as_working_and_keeps_its_why():
    assert features.parse_result("works: better: Android 10 has no runtime notification permission") == \
        ("works", "better: Android 10 has no runtime notification permission")
    assert features.parse_result("Works:  BETTER:  no ads") == ("works", "better: no ads")
    assert features.parse_result("works: Native: Android share sheet -> HarmonyOS share sheet") == \
        ("works", "native: Android share sheet -> HarmonyOS share sheet")
    for bad in ("works: better:", "works: native:", "works: looks fine", "works:", "works: native: system share sheet",
                "works: native: -> HarmonyOS share sheet", "works: native: Android share sheet ->"):
        with pytest.raises(ValueError):
            features.parse_result(bad)
    # a detail row with a better verdict counts as worked in the score
    d = _list(details=["works", "works: better: Android 10 lacks it",
                       "works: native: Android share sheet -> HarmonyOS share sheet"])
    assert _placed(d) == {"worked": 3}
    assert [features.better(r) for r in d["rows"]] == ["", "Android 10 lacks it", ""]
    assert [features.native(r) for r in d["rows"]] == ["", "", "Android share sheet -> HarmonyOS share sheet"]




def test_a_platform_limit_the_code_check_answered_is_placed_by_its_answer():
    """A platform limit the code check answered is placed by that answer, as a blocked row is; otherwise it stays put."""
    d = _list(main_fails=1, details=["differs: platform: no CarPlay"] * 6 + [LOGIN])
    limits = [r["id"] for r in d["rows"]][:7]
    blocked = d["rows"][-1]["id"]
    answers = {limits[0]: "missing", limits[1]: "differs", limits[2]: "replaced", limits[3]: "nothing to migrate",
               limits[4]: "can't tell", limits[5]: "matches", blocked: "missing"}
    s = features.score(d, answers)
    assert dict(s.placed) == {"missing": 2, "differs": 1, "matches": 1, "nothing to migrate": 1, "failed": 3}
    assert dict(s.limits) == {"missing": 1, "differs": 1, "matches": 1, "nothing to migrate": 1, "failed": 3}
    assert sum(s.blocked.values()) == 1  # a platform limit is never counted as blocked
    assert [x.result for x in s.main] == ["unchecked"] and s.main[0].failed == ()  # M1's row: answered "missing"
    assert [x.result for x in features.score(d, {}).main] == ["fails"]
    # a limit blocked later is placed by the answer too; a row the phone later saw working is no limit
    d = _list(details=[])
    for texts in (["differs: platform: no NFC", LOGIN], ["differs: platform: no NFC", "works", LOGIN]):
        row_id = features.add(d, "row", "list", 1)
        for text in texts:
            _close(d, row_id, text)
    ids = [r["id"] for r in d["rows"]]
    assert [features.limit(r) for r in d["rows"]] == [True, False]
    assert _placed(d, {ids[0]: "missing", ids[1]: "missing"}) == {"missing": 2}
