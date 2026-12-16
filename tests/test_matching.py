import json
from pathlib import Path

import pytest

from harmonify import config, terminal
from harmonify.agent.hmfy import settings
from harmonify.cli import config as config_cli
from harmonify.devices import emulator, matching
from harmonify.migration import hap_install
from harmonify.messages import t

# `hdc list targets -v` in the state words test_doctor pins, `adb devices -l` as adb prints it
HDC = ("HM22\t\tUSB\tConnected\tlocalhost\n"
       "HM20\t\tUSB\tConnected\tlocalhost\n"
       "HMNEW\t\tUSB\tConnected\tlocalhost\n"
       "HMLOCK\t\tUSB\tUnauthorized\tlocalhost\n")
API = {"HM22": "22", "HM20": "20", "HMNEW": "21"}
ADB = ("List of devices attached\n"
       "emulator-5554          device product:sdk_gphone64_x86_64 model:sdk_gphone64_x86_64 transport_id:2\n"
       "emulator-5580          device product:sdk_gphone64_x86_64 model:sdk_gphone64_x86_64 transport_id:1\n"
       "P1                     unauthorized usb:1-1 transport_id:3\n\n")
AVDS = {"emulator-5580": emulator.AVD, "emulator-5554": "Pixel_7"}
UDIDS: dict[str, str] = {}


@pytest.fixture
def phones(monkeypatch):
    """Canned listings; `phones.hdc` can be changed between calls."""
    canned = type("Canned", (), {"hdc": HDC})()

    def output(argv, env=None):
        if argv[-2:] == ["targets", "-v"]:
            return canned.hdc
        if argv[-1] == "const.ohos.apiversion":
            return API[argv[2]] + "\r\n"
        if argv[-1] == "const.product.model":
            return "ALN-AL00\n"
        if argv[-2:] == ["get", "--udid"]:
            return f"udid of {argv[2]}:\r\n{UDIDS.get(argv[2], 'no udid')}\r\n"
        assert argv[1:] == ["devices", "-l"], argv
        return ADB

    monkeypatch.setattr(settings, "hdc_cmd", lambda: ["hdc"])
    monkeypatch.setattr(settings, "adb_path", lambda: Path("adb"))
    monkeypatch.setattr(matching, "output", output)
    monkeypatch.setattr(emulator, "_avd_name", AVDS.__getitem__)
    monkeypatch.setattr(terminal, "is_interactive", lambda: True)
    return canned


def serials(devices):
    return [d.serial for d in devices]


def asked(monkeypatch, menu=None, confirm=None):
    """Records the questions; `menu`/`confirm` answer them (by default: as at the timeout, or a test failure)."""
    seen = []

    def fake_menu(title, options, *, default=0, timeout=None, **kw):
        seen.append(("menu", title, options, default, timeout))
        return default if menu is None else menu.pop(0)

    def fake_confirm(question, *, default, timeout=None, **kw):
        seen.append(("confirm", question, default, timeout))
        if confirm is None:
            pytest.fail(f"asked to confirm: {question}")
        return confirm.pop(0)

    monkeypatch.setattr(terminal, "menu", fake_menu)
    monkeypatch.setattr(terminal, "confirm", fake_confirm)
    return seen


def test_matching_and_confirmation(phones, monkeypatch):
    # nothing confirmed: a ready phone is never matched, and the start asks to confirm it (no default, no timeout)
    assert matching.matching("harmonyos") == []
    seen = asked(monkeypatch, confirm=[False, True])
    declined: set[str] = set()
    picked = matching.start("harmonyos", "phone", declined)
    assert picked is not None and picked.serial == "HMNEW" and picked.model == "ALN-AL00"
    assert [(q[0], q[2], q[3]) for q in seen] == [("confirm", None, None)] * 2  # HM20 (API 20) is never offered
    assert declined == {"HM22"} and config.phones() == {"harmonyos": ["HMNEW"], "android": []}
    assert "HM22" in seen[0][1] and "HMNEW" in seen[1][1]

    # one confirmed phone: used without a question; API 20 doesn't match even when confirmed
    asked(monkeypatch)
    matching.confirm(matching.Device("harmonyos", "HM20", "Connected"))
    assert serials(matching.matching("harmonyos")) == ["HMNEW"]
    assert matching.start("harmonyos", "phone", set()).serial == "HMNEW"

    # two: the timed menu, the first by serial at the timeout
    matching.confirm(matching.Device("harmonyos", "HM22", "Connected"))
    seen = asked(monkeypatch)
    assert matching.start("harmonyos", "phone", set()).serial == "HM22"
    assert seen == [("menu", t("device.pick", kind=t("device.kind.harmonyos")), ["HM22 (ALN-AL00)", "HMNEW (ALN-AL00)"],
                     0, config.question_timeout())]

    # none: the timed start question, "start anyway" at the timeout; "check again" lists again
    phones.hdc = "[Empty]\n"
    seen = asked(monkeypatch)
    assert matching.start("harmonyos", "phone", set()) is None
    assert [(q[1], q[3], q[4]) for q in seen] == [(t("device.none_ask", kind=t("device.kind.harmonyos")), 1, config.question_timeout())]

    def plug_in(title, options, **kw):
        phones.hdc = HDC
        return 0  # check again

    monkeypatch.setattr(terminal, "menu", plug_in)
    assert matching.start("harmonyos", "phone", set()) is not None

    # Android: harmonify's emulator needs no confirmation for an emulator migration; another emulator is confirmed
    # like a phone, and harmonify's own never stands in for a phone
    assert serials(matching.matching("android", "emulator")) == ["emulator-5580"]
    assert matching.matching("android", "phone") == []
    matching.confirm(matching.Device("android", "emulator-5554", "device"))
    matching.confirm(matching.Device("android", "emulator-5580", "device"))
    assert serials(matching.matching("android", "phone")) == ["emulator-5554"]
    assert serials(matching.matching("android", "emulator")) == ["emulator-5580"]


def test_migration_phones_setting(capsys):
    with pytest.raises(config.ConfigError) as e:
        config_cli.run(["migration_phones", "ABC123"])
    assert e.value.key == "config.migration_phones.set_refused"
    assert "migration_phones" not in json.loads(config.config_file().read_text() if config.config_file().exists() else "{}")

    config.update(lambda data: data.update(migration_phones={"harmonyos": ["HM1", "HM2"], "android": ["HM1"]}))
    assert config_cli.run(["migration_phones", "remove", "HM2"]) == 0
    assert config.phones() == {"harmonyos": ["HM1"], "android": ["HM1"]}
    with pytest.raises(config.ConfigError) as e:
        config_cli.run(["migration_phones", "remove", "HM2"])
    assert e.value.key == "config.migration_phones.not_there"
    capsys.readouterr()
    config_cli.run(["migration_phones"])
    assert capsys.readouterr().out.splitlines()[1:] == [f"  {t('device.kind.harmonyos')} HM1",
                                                       f"  {t('device.kind.android')} HM1"]
    config_cli.run(["migration_phones", "remove", "HM1"])  # every kind; the last one leaves no key behind
    assert "migration_phones" not in json.loads(config.config_file().read_text())


def test_an_earlier_test_phones_key_keeps_working_and_is_saved_as_migration_phones():
    old = {"harmonyos": ["HM1"], "android": ["AN1"]}
    config.update(lambda data: data.update(test_phones=old))  # a config.json an earlier harmonify wrote
    assert config.phones() == old
    config.set_value("keep_awake", "off")  # any later write saves it under today's name
    data = json.loads(config.config_file().read_text())
    assert data["migration_phones"] == old and "test_phones" not in data
    config.reset("migration_phones")  # and a reset can't bring the old key's phones back
    assert config.phones() == {"harmonyos": [], "android": []}


def test_the_build_fix_settings_earlier_name_keeps_its_value_and_still_works_in_config(capsys):
    """The build fix setting's earlier name, fix_android_build, keeps its value and still works in config."""
    config.update(lambda data: data.update(fix_android_build="no"))  # a config.json an earlier harmonify wrote
    assert config.get("fix_original_build") == ("no", "set")
    config.set_value("keep_awake", "off")  # any later write saves it under today's name
    assert json.loads(config.config_file().read_text()).items() >= {"fix_original_build": "no"}.items()
    assert "fix_android_build" not in config.config_file().read_text()
    assert config_cli.run(["fix_android_build", "yes"]) == 0 and config.get("fix_original_build") == ("yes", "set")
    assert config_cli.run(["reset", "fix_android_build"]) == 0 and config.get("fix_original_build") == ("yes", "default")
    assert config_cli.run(["reset", "test_phones"]) == 2  # the phones' earlier name was never a command's
    capsys.readouterr()
    # hand-edited: today's name wins even when empty, as it does at the next save, and a value that isn't text is refused
    config.update(lambda data: data.update(fix_original_build="", fix_android_build="no", keep_awake=None))
    assert config.get("fix_original_build") == ("yes", "default")
    with pytest.raises(config.ConfigError, match="keep_awake"):
        config.get("keep_awake")


def test_the_signing_flows_ask_about_a_connected_phone_that_isnt_confirmed(phones, monkeypatch):
    """A connected phone that isn't confirmed is asked about in the signing flows, never waited past without a word."""
    from harmonify.cli import signing_flow

    monkeypatch.setattr(signing_flow.doctor, "_server", lambda name, port: Path("hdc"))
    monkeypatch.setattr(matching, "_udids", {})
    monkeypatch.setitem(UDIDS, "HMNEW", "A" * 64)
    matching.confirm(matching.Device("harmonyos", "EARLIER", ""))
    phones.hdc = "HMNEW\t\tUSB\tConnected\tlocalhost\nHMLOCK\t\tUSB\tUnauthorized\tlocalhost\n"
    waits = []
    monkeypatch.setattr(terminal, "wait", lambda prompt, poll, **k: waits.append((poll(), k["hints"](0)[0])))  # Esc
    seen = asked(monkeypatch, confirm=[False])
    assert signing_flow.harmony_phone(wait=True) is None and len(seen) == 1 and "HMNEW" in seen[0][1]
    (ready, said), = waits
    assert ready is None and config.phones()["harmonyos"] == ["EARLIER"]
    assert t("device.declined", serial="HMNEW") in said and any("HMLOCK" in line for line in said)
    asked(monkeypatch, confirm=[True])
    assert signing_flow.harmony_phone() == ("HMNEW", "A" * 64) and "HMNEW" in config.phones()["harmonyos"]
    asked(monkeypatch)  # confirmed now: used without a question
    assert signing_flow.harmony_phone() == ("HMNEW", "A" * 64)
    # two confirmed phones connected: asked which, in the signing flows' own words (no migration is running)
    monkeypatch.setitem(UDIDS, "HM22", "B" * 64)
    matching.confirm(matching.Device("harmonyos", "HM22", ""))
    phones.hdc = HDC
    seen = asked(monkeypatch, menu=[1])
    assert signing_flow.harmony_phone() == ("HMNEW", "A" * 64)
    assert [(q[1], q[2]) for q in seen] == [(t("signing.pick_phone"), ["HM22 (ALN-AL00)", "HMNEW (ALN-AL00)"])]


def test_a_phone_confirmed_under_an_older_wording_is_asked_again_once(phones, monkeypatch):
    from harmonify.setup import devices

    monkeypatch.setattr(devices, "_provider", lambda: "Anthropic")
    # bare serials: confirmed by an earlier harmonify, under wording 1 (no word of the original app's uninstall)
    config.update(lambda data: data.update(migration_phones={"android": ["P9", "emulator-5554"], "harmonyos": ["HMNEW"]}))
    p9 = matching.Device("android", "P9", "device")

    # setup: asked again with today's text; yes records today's wording, and that phone isn't asked again
    seen = asked(monkeypatch, confirm=[True])
    devices._confirm(p9)
    assert len(seen) == 1 and "P9" in seen[0][1] and seen[0][2] is None
    assert config.phone_wordings()["android"]["P9"] == config.PHONE_WORDING
    asked(monkeypatch)
    devices._confirm(p9)

    # run start: a no keeps the record as it was (still confirmed, still used, on the old path) and isn't asked again,
    # neither at the next start nor in setup
    seen = asked(monkeypatch, confirm=[False])
    assert matching.start("android", "phone", set()).serial == "emulator-5554"
    assert len(seen) == 1 and "emulator-5554" in seen[0][1]
    assert config.phone_wordings()["android"] == {"P9": config.PHONE_WORDING, "emulator-5554": 1}
    asked(monkeypatch)
    assert matching.start("android", "phone", set()).serial == "emulator-5554"
    devices._confirm(matching.Device("android", "emulator-5554", "device"))

    # a HarmonyOS phone too: until a yes, a same-bundle app on it isn't replaced unasked (step 0's question and the
    # not_ours pause)
    assert not hap_install.migration_phone("HMNEW")
    assert matching.pick("harmonyos", "phone", matching.listed("harmonyos"), set()).serial == "HMNEW"  # a pause: no ask
    seen = asked(monkeypatch, confirm=[True])
    assert matching.start("harmonyos", "phone", set()).serial == "HMNEW" and len(seen) == 1
    assert hap_install.migration_phone("HMNEW")
    asked(monkeypatch)  # today's wording: never asked
    assert matching.start("harmonyos", "phone", set()).serial == "HMNEW"
    # harmonify's own emulator is never asked
    config.update(lambda data: data.update(migration_phones={"android": ["emulator-5580"]}))
    assert matching.pick("android", "emulator", matching.listed("android"), set(), ask_again=True).serial == "emulator-5580"


# a real phone's answer to facts()' one shell command (YAL-L21, Android 10), read-only
YAL = (Path(__file__).parent / "fixtures/android-facts-yal-l21.txt").read_text()
NEEDS = Path(__file__).parent / "fixtures/needs.apk"  # aapt2 link: minSdk 30, NFC required, Play billing, armv7 code


def test_an_android_devices_facts_from_one_read_only_command(monkeypatch):
    seen = []
    monkeypatch.setattr(settings, "adb_path", lambda: Path("adb"))
    monkeypatch.setattr(matching, "output", lambda argv, env=None: seen.append(argv) or YAL)
    f = matching.facts("ABCDU00C00001234")
    assert (f.api, f.abis, f.play_store) == (29, ("arm64-v8a", "armeabi-v7a", "armeabi"), True)
    assert len(f.features) == 81 and "android.hardware.nfc" in f.features and "reqGlEsVersion" in f.features
    assert seen[0][:4] == ["adb", "-s", "ABCDU00C00001234", "shell"]
    assert {c.split()[0] for c in seen[0][4].split("; ")} == {"getprop", "pm", "echo"}  # reads only
    monkeypatch.setattr(matching, "output", lambda argv, env=None: "error: device offline\n")
    assert matching.facts("X") is None


def test_gaps_say_what_the_device_lacks_for_the_app():
    from harmonify.android import apk

    needs = apk.needs(NEEDS)
    assert needs == apk.Needs(30, frozenset({"armeabi-v7a"}), ("android.hardware.nfc",), True)
    phone = matching.Facts(29, ("arm64-v8a", "armeabi-v7a"), frozenset({"android.hardware.nfc"}), True)
    assert matching.gaps(needs, phone) == ["Android API 30 or newer (it has API 29)"]
    emulator_like = matching.Facts(36, ("x86_64", "arm64-v8a"), frozenset({"android.hardware.camera"}), False)
    assert matching.gaps(needs, emulator_like) == [
        "a processor for its native code (armeabi-v7a; it runs x86_64, arm64-v8a)", "android.hardware.nfc",
        "the Play Store"]
    # only the processor stops it there; NFC and the Play Store rank and mark the device, the app still installs
    assert matching.blockers(needs, emulator_like) == [
        "a processor for its native code (armeabi-v7a; it runs x86_64, arm64-v8a)"]
    assert matching.blockers(apk.Needs(30, features=("android.hardware.nfc",), play_store=True), emulator_like) == []
    assert matching.gaps(apk.needs(Path(__file__).parent / "fixtures/minimal.apk"), emulator_like) == []
    unread = matching.Facts(None, (), frozenset(), False)  # nothing read: no gap, the install says
    assert matching.gaps(apk.Needs(99, frozenset({"mips"}), ("x",)), unread) == []


def test_the_timed_pick_lists_the_phones_that_fit_first(phones, monkeypatch):
    """Two confirmed Android phones: the one that can run the app first (the timeout's), the other marked."""
    from harmonify.android import apk

    two = [matching.Device("android", "P1", "device", "Old"), matching.Device("android", "P2", "device", "New")]
    for d in two:
        matching.confirm(d)
    facts = {"P1": matching.Facts(29, ("arm64-v8a",), frozenset(), True),
             "P2": matching.Facts(34, ("arm64-v8a",), frozenset(), True)}
    monkeypatch.setattr(matching, "facts", facts.get)
    seen = asked(monkeypatch)
    picked = matching.pick("android", "phone", two, set(), needs=apk.Needs(30))
    assert picked.serial == "P2" and seen[0][2] == ["P2 (New)", "P1 (Old) (lacks Android API 30 or newer (it has "
                                                    "API 29) for this app)"] and seen[0][3] == 0
    seen = asked(monkeypatch)
    assert matching.pick("android", "phone", two, set()).serial == "P1"  # no needs known: by serial, as before
    assert seen[0][2] == ["P1 (Old)", "P2 (New)"]
    facts["P2"] = matching.Facts(34, ("arm64-v8a",), frozenset(), False)  # both lack something: the store only first
    seen = asked(monkeypatch)
    assert matching.pick("android", "phone", two, set(), needs=apk.Needs(30, play_store=True)).serial == "P2"
    assert seen[0][2][0] == "P2 (New) (lacks the Play Store for this app)"


def test_the_phone_picker_escapes_what_the_phone_reports(phones, monkeypatch):
    """A control character in the phone's serial or model is shown escaped in the confirm question and the picker."""
    canned = matching.output
    monkeypatch.setattr(matching, "output", lambda argv, env=None: "ALN\x1b[2J\n"
                        if argv[-1] == "const.product.model" else canned(argv, env))
    answers = []
    monkeypatch.setattr(terminal, "confirm", lambda q, **k: answers.append(k["answers"][0]) or True)
    assert matching.start("harmonyos", "phone", set()).serial == "HM22"
    assert answers == ["HM22 (ALN\\x1b[2J)"]
    for serial in ("HM22", "HMNEW"):
        matching.confirm(matching.Device("harmonyos", serial, "Connected"))
    seen = asked(monkeypatch)
    matching.start("harmonyos", "phone", set())
    assert seen[0][2] == ["HM22 (ALN\\x1b[2J)", "HMNEW (ALN\\x1b[2J)"]
