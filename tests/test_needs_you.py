import re
import time
from pathlib import Path

import pytest

from harmonify import agent, masking
from harmonify.cli.migrate import end_screen
from harmonify.migration import features, fix, layout, needs_you, records, relay, source_platform, translation
from harmonify.migration.activity import State, so_far
from harmonify.report import facts, render

from test_records import mig

JOURNAL = "\n".join([
    "# Cool",
    "The app needs you to sign in; this prose line is no item.",
    "## Needs you:",
    "- Maps: add your \x1b[31mMap Kit\x1b[0m key\r (entry/src/main/ets/common/Keys.ets)\u202e",
    "- Push: built with a placeholder; blocked: login until you set up Push Kit \U0001f469\u200d\U0001f4bb",
    "- " + "x" * 500,
    *(f"- item {i}" for i in range(17)),
    "Next: the settings page",
    "- after the prose",
    "## Next",
    "- after the section",
])
ROWS = [("Search", "works", ""), ("Sync", "blocked", "login"), ("Profile", "blocked", "login, no test account"),
        ("Notes", "blocked", "no test account"), ("Orders", "blocked", "SMS code"),
        ("Settings", "blocked", "by login screen")]


def _rows(m, rows=ROWS):
    with features.edit(m.data) as d:
        for name, kind, why in rows:
            features.verdict(d, [features.add(d, name, "list", 1)], kind, why, {}, 1)


SECRET = "AIzaSyD-SECRETKEY-123"


def test_needs_you_is_bounded_clean_and_counts_only_login(tmp_path):
    """The section's items are cleaned and capped at 12 plus "and N more"; only `blocked` login rows count as login."""
    m = mig(tmp_path / "Cool_20261024-120000")
    layout.write_record(m, {"format": 1, "id": "x", "app": "Cool"})
    (m.work / "JOURNAL.md").write_text(JOURNAL, encoding="utf-8")
    _rows(m)

    items, more = needs_you.from_journal(m.work)
    assert items[0] == "Maps: add your Map Kit key (entry/src/main/ets/common/Keys.ets)"
    assert len(items[2]) == 160 and items[2].endswith("…")
    # Chinese has few spaces; a space far back doesn't cut the line to a fraction of its width
    (tmp_path / "zh").mkdir()
    (tmp_path / "zh/JOURNAL.md").write_text("## Needs you\n- 在 AppGallery Connect 中" + "开启地图服务并填写密钥" * 20 + "\n",
                                            encoding="utf-8")
    assert len(needs_you.from_journal(tmp_path / "zh")[0][0]) == 160
    assert items[1].endswith("\U0001f469\u200d\U0001f4bb")  # a joiner stays: emoji, Persian and Indic text need it
    assert len(items) == 12 and more == 8 and not any("after" in i for i in items)
    assert needs_you.login_gated(m) == 3  # the Needs you lines are never rows
    assert so_far(m) == (1, 0, 0, 0, 5)

    shown = end_screen(State(m), ("stopped", ""))
    at = shown.index(" ! Needs you (the AI's list; details in the report)")
    journal = m.work / "JOURNAL.md"
    assert shown[at + 1] == f"   · {items[0]}" and shown[at + 13] == f"   · and 8 more (see {journal})"
    assert shown[at + 14] == " ! 3 features behind a login weren't checked (no test account)"
    assert "\x1b" not in "\n".join(shown)
    rows = {r.label: r for r in facts.setup_rows(m)}
    assert rows["What the AI says you must add"].lines[-1] == "and 8 more (see `harmonify-data/work/JOURNAL.md`)"
    assert rows["Behind a login"].lines == ["3 features behind a login weren't checked: no test account was given."]

    assert "you set up in harmonify" in rows["Signing"].lines[0]
    layout.write_record(m, {"format": 1, "id": "x", "app": "Cool", "answers": {"test_account": "given"},
                            "run": {"signing": {"key": "k", "profile": "p", "auto": True}}})
    made = {r.label: r for r in facts.setup_rows(m)}["Signing"]  # files harmonify made, said as such
    assert "harmonify made for you" in made.lines[0] and "your own release certificate" in made.action
    layout.write_record(m, {"format": 1, "id": "x", "app": "Cool", "answers": {"test_account": "given"}})
    assert not any("behind a login" in line for line in end_screen(State(m), ("stopped", "")))
    assert "Behind a login" not in {r.label for r in facts.setup_rows(m)}
    layout.write_record(m, {"format": 1, "id": "x", "app": "Cool",
                            "answers": {"test_account": "given", "test_server": "https://a.example/x"}})
    for typed in (False, True):  # the report names the server whether or not the account was typed
        if typed:
            records.append(m, "account", ok=True, phone="harmonyos", serial="HM1", app="com.example.cool")
        assert any("https://a.example/x" in line for r in facts.setup_rows(m) if r.label == "Test account"
                   for line in r.lines), typed


def test_a_secret_is_masked_before_the_cut(tmp_path):
    """A known secret crossing character 160, or split by an escape the cleaning removes, leaves none of itself."""
    mask = masking.Mask()
    mask.add("secret.what.project", SECRET, "project-readable", entry="k", file="f")
    (tmp_path / "JOURNAL.md").write_text("\n".join([
        "## Needs you", "- Maps: " + "y" * 148 + SECRET, "- Push: AIzaSyD-\x1b[0mSECRETKEY-123"]), encoding="utf-8")
    with masking.activate(mask):
        items, _ = needs_you.from_journal(tmp_path)
    assert len(items) == 2 and not any("AIz" in i or "SECRET" in i for i in items), items


def test_a_long_heading_line_is_read_at_once(tmp_path):
    """An AI-written heading with a long run of spaces can't make the heading match backtrack (it took minutes)."""
    (tmp_path / "JOURNAL.md").write_text("## Needs you" + " " * 50_000 + "x\n- a\n## Needs you\n- b", encoding="utf-8")
    started = time.monotonic()
    assert needs_you.from_journal(tmp_path) == (["b"], 0)
    assert time.monotonic() - started < 1


def test_blocked_rows_are_listed_by_what_they_wait_for(tmp_path):
    """Blocked rows are grouped by what they wait for, most rows first; the report and the end screen name the same."""
    m = mig(tmp_path / "Cool_20261024-120000")
    layout.write_record(m, {"format": 1, "id": "x", "app": "Cool"})
    _rows(m, [(str(i), "blocked", why) for i, why in enumerate((
        "agc: In-App Purchases: no products", "agc: Map Kit: error 1011900001",
        "agc: map kit: error 1011900001", "agc: Map Kit: no forecast without it",
        "account: Huawei Ads slot IDs are not provided", "account: Huawei Ads slot IDs are not provided",
        "account: login (no test account)", "backend: purchase server: no endpoint to check a purchase",
        "tool: src-launch: no iOS Simulator", "failure: full disk", "release",
        "account: key: Ads slot ID: none given", "account: key: Ads slot ID: none given"))])  # named keys
    with features.edit(m.data) as d:  # the AI's own row: --fix asks about it too, so it is named here
        features.verdict(d, [features.add(d, "Mine", "ai", 1)], "blocked", "agc: Push Kit: off", {}, 1)
    assert {c: [(name, n, why) for name, n, why, _ in things] for c, things in needs_you.waiting(m).items()} == {
        "agc": [("Map Kit", 3, "error 1011900001"), ("In-App Purchases", 1, "no products"),
                ("Push Kit", 1, "off")],
        "account": [("", 2, "Huawei Ads slot IDs are not provided"), ("Ads slot ID", 2, "none given")],
        "backend": [("purchase server", 1, "no endpoint to check a purchase")]}
    # which features wait for it, each with its own why: the customer sees what a setup clears
    assert needs_you.waiting(m)["agc"][0][3] == [("1", "error 1011900001"), ("2", "error 1011900001"),
                                                 ("3", "no forecast without it")]

    rows = facts.setup_rows(m)[:3]  # first in Needs your setup: what the customer can act on
    assert [[(what, n) for what, n, *_ in r.parts] for r in rows] == [
        [("Map Kit", "3"), ("In-App Purchases", "1"), ("Push Kit", "1")],
        [("Huawei Ads slot IDs are not provided", "2"), ("Ads slot ID", "2")],
        [("purchase server", "1")]]
    assert f"harmonify chat {m.name}" in rows[0].action  # the way to have them checked again
    line = [x for x in end_screen(State(m), ("stopped", "")) if "AppGallery Connect" in x]
    assert len(line) == 1 and "5 features" in line[0] and "Map Kit, In-App Purchases, Push Kit" in line[0]
    # the page: each row opens like a feature group, what waits first; an AI item is a title and a to-do
    more = "".join(f"- item {i}\n" for i in range(needs_you.SHOWN - 1))  # 13 items: 12 shown, 1 more
    (m.work / "JOURNAL.md").write_text(f"## Needs you\n- Maps <b>: add your key\n- no colon here\n{more}", encoding="utf-8")
    marked = "s3cr3t**470**key"  # a known secret with Markdown marks in a service name: masked before the marks go
    cut = "pa: ss470word"  # and one holding the ": " a name ends at: masked whole, before the cut
    _rows(m, [("Maps", "blocked", f"agc: Map Kit {marked}: off"), ("Ads", "blocked", f"agc: Ads {cut} Kit: off")])
    mask = masking.Mask()
    for entry, secret in enumerate((marked, cut)):
        mask.add("secret.what.project", secret, "project-readable", entry=f"k{entry}", file="f")
    with masking.activate(mask):
        page = mask.text(render.render(m))  # as the report's writer masks the page
    assert "s3cr3t" not in page and "470key" not in page and "ss470word" not in page.casefold()  # a reason is capitalised
    setup = page[page.index('id="setup"'):page.index("How the run ended")]
    assert "<b>" not in setup  # the AI's tag is text
    assert setup.index("Map Kit") < setup.index("Maps &lt;b&gt;") < setup.index("Signing")
    assert ">Add your key<" in setup and ">no colon here<" in setup  # the to-do apart from its title
    assert '<span class="cnt">13</span>' in setup  # every item counted, not only those shown
    assert ">no forecast without it<" in setup  # a feature's own why, under the service it waits for
    assert "it needs Map Kit set up in AppGallery Connect" in page  # the feature row's own note
    only = mig(tmp_path / "Only_20261024-120000")  # nothing left but AppGallery Connect: still something to fix
    _rows(only, [("Weather", "blocked", "agc: Map Kit: error 1011900001")])
    assert fix.anything(features.load(only.data))
    assert needs_you.waiting(mig(tmp_path / "Empty_20261024-120000")) == {}


def test_agc_groups_link_huaweis_guide_from_their_reasons(tmp_path):
    """Every AppGallery Connect group said "switch each one on", even for a restricted permission, and named no
    page to do it on. Each group links Huawei's guide for what it asks (an error code, a permission or a kit named in
    the group's name or a feature's own reason), each link once, in the page's language."""
    m = mig(tmp_path / "Nextcloud_20261214-120000")
    layout.write_record(m, {"format": 1, "id": "x", "app": "Nextcloud"})
    media = ("agc: Media Library Kit: Approve READ_IMAGEVIDEO and regenerate signing profile; permission request and "
             "media-only path are implemented, supplied profile refused the declaration with 9568289")  # Nextcloud's
    _rows(m, [*((f"Map {i}", "blocked", "agc: Map Kit: the map stays blank; the phone reported 1002600004")
                for i in range(3)),
              ("Map 3", "blocked", "agc: Map Kit: enable Map Kit for this app"),
              # the group's most common why names nothing: one feature's own why does
              *((f"Contacts {i}", "blocked", "agc: Contacts Kit and Calendar Kit: the profile refused it")
                for i in range(2)),
              ("Calendar", "blocked", "agc: Contacts Kit and Calendar Kit: WRITE_WHOLE_CALENDAR is not in the profile"),
              ("Photos", "blocked", "agc: Restricted permissions: ohos.permission.READ_IMAGEVIDEO is not in the profile"),
              ("Media", "blocked", media),
              ("Push", "blocked", "agc: Push Kit: switch on Push Kit"),
              # Food Truck's (iOS): IAP Kit in two wordings; a review dialog that needs a release, no switch to turn on
              ("Plans", "blocked", "agc: IAP Kit: no product loads (the original in the Simulator has none either); "
                                   "enable IAP Kit for this app and create feature.annualhistory, socialfeedplus.monthly "
                                   "and socialfeedplus.yearly in AppGallery Connect"),
              ("Restore", "blocked", "agc: IAP Kit: Manage subscription opens IAP Kit's managed-subscriptions page and "
                                     "Restore re-reads the entitlements; IAP Kit must be enabled for this app in "
                                     "AppGallery Connect (the original's App Store sheet needs a signed-in Apple account)"),
              ("Review", "blocked", "agc: AppGallery Kit (product review): showCommentDialog fails with 1021500006; the "
                                    "app must be released on AppGallery for the review dialog"),
              # Food Truck's lock screen widgets, named in the group and the reason
              ("Lock", "blocked", "agc: Lock screen widget: built as 1x1/1x2 lock-screen forms OrdersLockScreen and "
                                  "ParkingSpot; request the lock screen widget open capability for this app in AppGallery "
                                  "Connect and sign with that profile"),
              ("Live", "blocked", "agc: Live View Kit: apply for the formal permission"),  # the kit in the name only
              ("Sign in", "blocked", "agc: Account Kit: 1001502014 when asking for the phone number"),
              # each Cloud Foundation Kit service links its own page; Weather is for system apps only: no setup group
              ("Firestore", "blocked", "agc: Cloud Foundation Kit (Cloud DB): fails with schema parse fail; create object "
                                       "type kit_test in zone kit_test and add its exported schema to the app"),
              ("Storage", "blocked", "agc: Cloud Foundation Kit (Cloud Storage): fails with Product does not exist; "
                                     "enable Cloud Storage for this app"),
              ("Weather", "blocked", "agc: Weather Service Kit: getWeather fails with Capability is not configured; "
                                     "enable Weather Service Kit for this app"),
              ("Contacts zh", "blocked", "agc: 受限权限: 请申请READ_CONTACTS权限。"),  # Chinese: no space around the name
              ("Badge", "blocked", "agc: Push Kit: the app icon's badge stays empty"),  # an icon, not a switch of it
              ("Icons", "blocked", "agc: Alternate app icons: the original switches between three home screen icons"),
              # wordings of DevEco's list of open capabilities (ide-signing-auto)
              ("Shield", "blocked", "agc: Open capabilities: request the Digital Shield Service"),
              ("Call", "blocked", "agc: Open capabilities: the In-App Call Message needs its permission"),
              ("Launch", "blocked", "agc: Open capabilities: Second-Level Game Launch is not granted"),
              ("Bucket", "blocked", "backend: Cloud Storage: the original's own bucket")])
    permission = ["Check which use cases qualify", "Request the permission"]
    agc, backend = facts.setup_rows(m)[:2]
    assert {what: [label for label, _ in guides] for what, _, _, _, guides in agc.parts} == {
        "Map Kit": ["Turn on Map Kit"], "Contacts Kit and Calendar Kit": permission,
        "Restricted permissions": permission, "Media Library Kit": permission, "Push Kit": ["Turn on Push Kit"],
        "IAP Kit": ["Turn on IAP Kit"], "AppGallery Kit (product review)": [],
        "Lock screen widget": ["Apply for lock screen widgets"], "Live View Kit": ["Apply for Live View Kit"],
        "Account Kit": ["Set up Account Kit", "Apply for Account Kit scopes"],
        "Cloud Foundation Kit (Cloud DB)": ["Turn on Cloud DB"],
        "Cloud Foundation Kit (Cloud Storage)": ["Turn on Cloud Storage"],
        "受限权限": permission, "Alternate app icons": ["Apply for dynamic app icons"],
        "Open capabilities": ["Apply for scenario-specific Push Kit messages", "Turn on Device Security Kit",
                              "Apply for game launch acceleration"]}
    assert agc.parts[0][4] == [("Turn on Map Kit",
                                "https://developer.huawei.com/consumer/en/doc/harmonyos-guides/map-config-agc")]
    assert [guides for *_, guides in backend.parts] == [[]]
    assert "Switch each one on" not in agc.action

    # the AI's own items link the steps they name too (Nextcloud's): the Push Kit group's link, and the item's own
    push = "Push Kit: Enable Push Kit under AppGallery Connect Grow for this app"
    (m.work / "JOURNAL.md").write_text(f"## Needs you\n- {push}\n- Listing: publish the app in AppGallery\n"
                                       "- Branding: change the app icon to your own 1024 px PNG\n", encoding="utf-8")

    # the Chinese copy, its reasons translated: the codes were read before, the labels and Huawei's pages are Chinese
    why = features.blocked_why(media)
    lang, ai = facts.LANG.set("zh"), facts.AI_ZH.set({translation.key(why): "媒体库权限被签名文件拒绝",
                                                      translation.key(push): "推送服务：请为此应用开通推送服务"})
    try:
        rows = facts.setup_rows(m)
    finally:
        facts.LANG.reset(lang)
        facts.AI_ZH.reset(ai)
    zh_parts = {what: guides for what, _, _, _, guides in rows[0].parts}
    assert [[url for _, url in guides] for guides in next(r for r in rows if r.ai).guides] == [
        ["https://developer.huawei.com/consumer/cn/doc/harmonyos-guides/push-config-setting"], [], []]
    assert [url for _, url in zh_parts["Media Library Kit"]] == [
        "https://developer.huawei.com/consumer/cn/doc/harmonyos-guides/restricted-permissions",
        "https://developer.huawei.com/consumer/cn/doc/harmonyos-guides/declare-permissions-in-acl"]
    assert not {label for label, _ in zh_parts["Media Library Kit"]} & set(permission)

    setup = (page := render.render(m))[page.index('id="setup"'):page.index("How the run ended")]
    assert setup.count('href="https://developer.huawei.com/consumer/en/doc/harmonyos-guides/map-config-agc"') == 1
    assert setup.count('href="https://developer.huawei.com/consumer/en/doc/harmonyos-guides/push-config-setting"') == 2


def test_login_rows_old_and_new_forms(tmp_path):
    """A resumed migration's rows say "blocked: login" without a category: both forms are counted."""
    m = mig(tmp_path / "Cool_20261024-120000")
    _rows(m, [(str(i), "blocked", why) for i, why in enumerate(
        ("account: login (no test account)", "account: login", "login (no test account)", "login",
         "account: service key", "account: login: the sync needs Feedbin", "account: key: Feedbin key: none"))])
    assert needs_you.login_gated(m) == 5


@pytest.mark.parametrize("platform", ["android", "ios"])
def test_goal_markers_are_the_ones_harmonify_reads(tmp_path, platform):
    """A JOURNAL written exactly as GOAL.md and the no-account answer say is found, for an app from either platform."""
    goal = source_platform.fill((Path(agent.__file__).parent / "goal.md").read_text(encoding="utf-8"), platform)
    headings = set(re.findall(r"`(#+ [^`]*)`", goal))
    assert len(headings) == 1
    marks = re.findall(r'"(blocked: account: login[^"]*)"', goal + relay.NO_ACCOUNT)
    assert len(marks) == 3
    m = mig(tmp_path / "Cool_20261024-120000")
    _rows(m, [(f"Feature {i}", "blocked", mark.removeprefix("blocked: ")) for i, mark in enumerate(marks)])
    (tmp_path / "JOURNAL.md").write_text("\n".join([*headings,
                                                    "- Maps: add your Map Kit key"]), encoding="utf-8")
    assert needs_you.login_gated(m) == 3
    assert needs_you.from_journal(tmp_path) == (["Maps: add your Map Kit key"], 0)


def test_a_kit_only_system_apps_get_is_never_set_up_in_appgallery_connect(tmp_path):
    """Weather Service Kit is open only to Huawei's system apps. A new `agc` block naming it is refused (hmfy verdict
    checks with new=True): the original app's service, else `differs: platform`, never another company's service the
    AI picks. One saved before is no AppGallery Connect setup: not on the to-do list or the fix's set-up question (a fix
    reopens it as any `other` row, and the refusal then leads to `differs: platform`), and the report says it needs another service, without its words asking for the setup."""
    with pytest.raises(ValueError) as refused:
        features.blocked_category("agc: Weather Service Kit: no forecast; enable it", new=True)
    said = str(refused.value)
    assert "the service the original app uses" in said and "don't pick another company's service" in said
    assert said.endswith("differs: platform: Weather Service Kit is only for Huawei's system apps, so this needs "
                         "another service")
    assert features.parse_result(said[said.index("differs: platform:"):])[0] == "platform"  # hmfy takes it as given
    for name in ("Weather Service", "WeatherServiceKit", "天气服务"):  # as Codex wrote it in a replay, and in Chinese
        with pytest.raises(ValueError, match="open only to Huawei's system apps"):
            features.blocked_category(f"agc: {name}: getWeather fails with 1011900001", new=True)
    assert features.blocked_category("agc: Push Kit: no alerts", new=True) == ("agc", "")  # any other kit as before
    # a kit any app can set up, named for what a weather app does with it
    for kit in ("Push Kit (weather service alerts)", "Cloud Foundation Kit (Cloud Functions, weather service)"):
        assert features.blocked_category(f"agc: {kit}: token fails 6003", new=True) == ("agc", "")
    m = mig(tmp_path)
    _rows(m, [("Forecast", "blocked", "agc: Weather Service Kit: no forecast; enable Weather Service Kit"),
              ("Alerts", "blocked", "agc: Push Kit: no alert arrives")])
    rows = features.load(m.data)["rows"]
    assert [features._category(r) for r in rows] == ["other", "agc"]
    assert features.blocked_name(rows[0]["reason"]) == "Weather Service Kit"
    assert [name for name, *_ in needs_you.waiting(m)["agc"]] == ["Push Kit"]
    assert [r["name"] for r in fix.setup_rows(features.load(m.data))] == ["Alerts"]
    notes = {c.id: c.note for _, group in facts.features_view(m).groups for c in group}
    system = facts.ROW_BLOCKED_WHY["system-only"].format(name="Weather Service Kit")
    assert notes[rows[0]["id"]] == facts.ROW_BLOCKED.format(blocked=system)
    assert facts._again_note(rows[0], {}).startswith(facts.ROW_AGAIN.format(blocked=system))  # after a difference too
