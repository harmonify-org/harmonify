import json

from harmonify import config
from harmonify.devices import phone_state
from harmonify.migration import hap_install, installs

from harmonify.signing import Signer

from test_phone_state import FIX
from test_relay import OK, listing, work  # noqa: F401

DUMP = (FIX / "harmonyos-bm-dump-n.txt").read_text(encoding="utf-8")


def test_update_times_read_from_the_phones_dumps():
    """Captured on the BRA-AL00 (bm dump -n) and the YAL-L21 (dumpsys package): the field the index compares."""
    assert phone_state.parse_updated("harmonyos", DUMP) == "1792842339774"
    android = (FIX / "android-dumpsys-package.txt").read_text(encoding="utf-8")
    assert phone_state.parse_updated("android", android) == "2026-10-15 11:34:53"
    assert phone_state.parse_updated("harmonyos", "[Fail]error: failed to get bundle info") == ""


def test_old_index_is_folded_in_and_stays_ours():
    old = config.config_dir() / installs.OLD
    old.write_text(json.dumps({"HM1": ["com.a"]}), encoding="utf-8")
    assert installs.ours("harmonyos", "HM1", "com.a", "123")  # recorded before update times: any time is ours
    installs.remember("android", "A1", "com.b", "App_1", "2026-10-15 11:34:53")
    assert not old.exists()
    assert installs.ours("harmonyos", "HM1", "com.a", "456") and installs.ours("android", "A1", "com.b", "")
    assert not installs.ours("android", "A1", "com.b", "2026-10-16 08:00:00")


def test_a_users_own_reinstall_of_harmonifys_app_is_asked_about(work):  # noqa: F811
    """A user's own reinstall of harmonify's app (another update time) is never touched without a yes."""
    hap = work.work / "migrated/entry/build/default/outputs/default/entry-default-unsigned.hap"
    signer = Signer("a", work.folder / "c", work.folder / "k", work.folder / "p", "throwaway1", "throwaway2")
    times = ["1792842339774"]

    def hdc(*args):
        calls.append(args)
        if args[:4] == ("shell", "bm", "dump", "-n"):
            return DUMP.replace("1792842339774", times[0]) if times[0] else "[Fail]no bundle info"
        return listing("com.x") if args[0] == "shell" else OK if args[0] == "install" else ""

    def go(**kw):
        return hap_install.install(hap, root=work.work, signer=signer, bundle="com.x", serial="HM1",
                                   lock_path=work.folder / "phone.lock", hdc=hdc, migration="App_1", **kw)

    calls: list[tuple] = []
    installs.remember("harmonyos", "HM1", "com.x", "App_1", "1792842339774")
    assert go().ok
    times[0] = "1792900000000"  # the user's own build, installed from DevEco Studio
    calls.clear()
    out = go(request="fresh")
    assert out.why == "not_ours" and not [c for c in calls if c[0] in ("install", "uninstall")]
    times[0] = ""  # unreadable: installed over as ours, but never uninstalled for a fresh start
    calls.clear()
    out = go(request="fresh")
    assert out.ok and [c[0] for c in calls if c[0] in ("install", "uninstall")] == ["install"]
    # never a silent "INSTALLED" the agent takes for a first start
    assert out.text == hap_install.NOT_CLEARED.format(command="fresh")


def test_a_downgrade_of_an_app_not_proven_ours_asks_for_the_replace(work):  # noqa: F811
    """The phone holds a newer build of the bundle, recorded before update times (ours, not proven): the phone refuses
    the downgrade, which ends in the replace pause, never the run; the user's yes then uninstalls it and installs."""
    old = config.config_dir() / installs.OLD
    old.write_text(json.dumps({"HM1": ["com.x"]}), encoding="utf-8")
    hap = work.work / "migrated/entry/build/default/outputs/default/entry-default-unsigned.hap"
    signer = Signer("a", work.folder / "c", work.folder / "k", work.folder / "p", "throwaway1", "throwaway2")
    calls: list[tuple] = []

    def hdc(*args):
        calls.append(args)
        if args[:4] == ("shell", "bm", "dump", "-n"):
            return DUMP
        if args[0] == "install" and "uninstall" not in [c[0] for c in calls]:
            return "error: failed to install bundle. code:9568263 error: install version downgrade."
        return listing("com.x") if args[0] == "shell" else OK if args[0] == "install" else ""

    def go(**kw):
        return hap_install.install(hap, root=work.work, signer=signer, bundle="com.x", serial="HM1",
                                   lock_path=work.folder / "phone.lock", hdc=hdc, migration="App_1", **kw)

    out = go()
    assert out.why == "not_ours" and "uninstall" not in [c[0] for c in calls]
    calls.clear()
    out = go(replace_ok=True)
    assert out.ok and out.replaced and [c[0] for c in calls if c[0] in ("install", "uninstall")] == \
        ["install", "uninstall", "install"]
    assert out.new  # in where the app wasn't, its permissions reset


def test_an_uninstall_hdc_didnt_confirm_counts_when_the_app_is_gone():
    """The uninstall happened but hdc's reply lacks its success line, and the install then fails: the app list shows
    it gone, so the replace is still told, never silently lost."""
    gone: list[bool] = [False]

    def hdc(*args):
        if args[0] == "uninstall":
            gone[0] = True
            return ""
        if args[:4] == ("shell", "bm", "dump", "-a"):
            return listing("com.other") if gone[0] else listing("com.x")
        return listing("com.x") if args[0] == "shell" else ""

    assert hap_install.uninstall(hdc, "com.x")
    gone[0] = False
    assert not hap_install.uninstall(lambda *a: listing("com.x") if a[0] == "shell" else "", "com.x")
