"""harmonify install (harmonify.cli.install): a finished migration's project is built from a copy without the user's
DevEco Studio signing settings, and the project itself never changes."""

import hashlib
import json
import ntpath
import os
import shutil
import subprocess

from types import ModuleType, SimpleNamespace

import pytest

from harmonify import config, doctor, signing, terminal
from harmonify.cli import install, signing_flow
from harmonify.devices import matching, servers
from harmonify.messages import t
from harmonify.migration import endings, finish, hap_install, records
from harmonify.signing import Signer
from harmonify.system import files, processes
from harmonify.toolchain import hvigor, json5

from conftest import UDID, links_followable
from test_app_identity import TEMPLATE
from test_finish import StandInRun
from test_index import end, hold, make
from test_relay import OK, Hdc, listing, work  # noqa: F401  (work is a fixture)
from test_records import stand_in_tools
from test_signing_store import defaults, migration, put_key, put_profile

PROFILE = """{
  // signingConfigs: the user's own, below (a "signingConfig" word in a comment)
  "app": {
    "signingConfigs": [
      {
        "name": "default",
        "type": "HarmonyOS",
        "material": {
          "certpath": "/nowhere/throwaway.cer",
          'storePassword': "throwaway/*not a comment*/",
          "keyAlias": "debugKey",
        }
      }
    ],
    "products": [
      {
        "name": "default",
        "signingConfig": "default",
        "compatibleSdkVersion": "6.0.1(21)",
        "runtimeOS": "HarmonyOS",
      },
      {
        name: 'other',
        label: 'the signingConfigs word in a string',
        'signingConfig': 'default'
      }
    ],
  },
  "modules": [{ "name": "entry", "srcPath": "./entry" }]
}
"""
DROPPED = """{
  // signingConfigs: the user's own, below (a "signingConfig" word in a comment)
  "app": {
    "signingConfigs": [],
    "products": [
      {
        "name": "default",
        "compatibleSdkVersion": "6.0.1(21)",
        "runtimeOS": "HarmonyOS",
      },
      {
        name: 'other',
        label: 'the signingConfigs word in a string'
      }
    ],
  },
  "modules": [{ "name": "entry", "srcPath": "./entry" }]
}
"""


def test_signing_is_stripped_and_nothing_else():
    """Only the two signing keys change: every other byte, CRLF line ends and a BOM stay. A broken file is None.
    A wrong edit either signs with the user's files or breaks the build."""
    assert json5.drop_signing(PROFILE) == DROPPED
    crlf = "﻿" + PROFILE.replace("\n", "\r\n")
    assert json5.drop_signing(crlf) == "﻿" + DROPPED.replace("\n", "\r\n")
    assert json5.drop_signing(DROPPED) == DROPPED
    for broken in ('{ "app": { "signingConfigs": [ }', '{ "app": "x" } }', '{ "a": "b\n" }', "[1]", "{ /* }"):
        assert json5.drop_signing(broken) is None, broken


MATERIAL = {"certpath": "/Users/renée k/signing/cert.cer", "storePassword": "0000001AFF", "keyAlias": "debug Key",
            "keyPassword": "0000001BEE", "profile": "/Users/renée k/signing/p.p7b", "signAlg": "SHA256withECDSA",
            "storeFile": "C:\\Users\\Renée K\\harmonify\\key \"store\".p12"}


def test_signing_is_added_and_nothing_else():
    """harmonify's signing config goes into a profile with none, all else kept; one with its own is never edited."""
    template = (TEMPLATE / "build-profile.json5").read_text(encoding="utf-8")
    for bom, nl in (("", "\n"), ("\ufeff", "\r\n")):
        text = bom + template.replace("\n", nl)
        assert json5.has_signing(text) is False
        added = json5.add_signing(text, MATERIAL)
        assert json5.has_signing(added) is True
        # taken out again, only the emptied list is left of it: nothing else moved
        assert json5.drop_signing(added).replace(f'    "signingConfigs": [],{nl}', "", 1) == text
        plain = "\n".join(line for line in added.lstrip("\ufeff").splitlines() if not line.lstrip().startswith("//"))
        app = json.loads(plain)["app"]
        assert app["signingConfigs"] == [{"name": "default", "type": "HarmonyOS", "material": MATERIAL}]
        assert [p["signingConfig"] for p in app["products"]] == ["default"]

    added = json5.add_signing(DROPPED, MATERIAL)  # an emptied list, two products, bare keys and trailing commas
    assert json5.has_signing(added) is True and json5.drop_signing(added) == DROPPED
    assert added.count('"signingConfig": "default"') == 2

    assert json5.has_signing(PROFILE) is True and json5.add_signing(PROFILE, MATERIAL) is None  # a "default" of the user's
    own_product = DROPPED.replace("name: 'other',", "name: 'other', signingConfig: 'mine',")
    assert json5.has_signing(own_product) is True
    assert json5.add_signing(own_product, MATERIAL).count('"signingConfig": "default"') == 1  # the user's choice stays


def test_only_the_signing_under_a_folder_is_taken_out():
    """A fix run takes out only the signing config under harmonify's folder, however spelled; the user's own stays."""
    home = "C:/ProgramData/Harmonify/signing/"
    ours = MATERIAL | {"storeFile": home + "keys/aaaa/keystore.p12"}
    release = """{ "name": "release", "type": "HarmonyOS", "material": { "storeFile": "D:/mine/release.p12" } }"""
    both = json5.add_signing(DROPPED, ours).replace('"signingConfigs": [', '"signingConfigs": [\n      ' + release + ",", 1)
    both = both.replace("label: 'the signingConfigs word in a string'",
                        "label: 'the signingConfigs word in a string', signingConfig: 'release'", 1)
    left = json5.drop_signing_under(both, home)
    assert "D:/mine/release.p12" in left and "signingConfig: 'release'" in left
    assert "keystore.p12" not in left and ours["storePassword"] not in left and '"signingConfig": "default"' not in left
    assert json5.drop_signing_under(left, home) == left and json5.drop_signing_under(PROFILE, home) == PROFILE
    again = json5.add_signing(left, ours)  # beside the user's, for the product that chose none
    assert again.count("keys/aaaa/keystore.p12") == 1 and again.count('"signingConfig": "default"') == 1
    assert "D:/mine/release.p12" in again and json5.drop_signing_under(again, home) == left

    alone = json5.add_signing(DROPPED, ours)
    assert json5.drop_signing_under(alone, home) == DROPPED
    for spelled in ("C:\\\\ProgramData\\\\Harmonify\\\\signing\\\\keys", "C:\\u002fProgramData/Harmonify/signing/keys",
                    "c:/programdata/harmonify/Signing/keys"):  # Windows and macOS name a folder in any case
        other = alone.replace("C:/ProgramData/Harmonify/signing/keys", spelled)
        assert other != alone and json5.drop_signing_under(other, home) == DROPPED, spelled
    assert json5.drop_signing_under("[1]", home) is None

    # every fix run takes it out and its finish puts it back: the user's file is the same each time
    for mine in ('[ { "name": "release" } ]', '[ { "name": "release" }, ]', '[{ "name": "release" }]',
                 '[\n      { "name": "release" },\n    ]', '[\n      { "name": "release" }\n    ]'):
        text = '{ "app": { "signingConfigs": %s, "products": [ { "name": "default" } ] } }\n' % mine
        once = json5.add_signing(text, ours)
        stripped = json5.drop_signing_under(once, home)
        assert mine in stripped, mine
        assert json5.add_signing(stripped, ours) == once and json5.drop_signing_under(once, home) == stripped

    # the user's entries with comments beside them: each comment stays with its entry, in and out
    for nl in ("\n", "\r\n"):
        noted = """{ "app": { "signingConfigs": [
      // my release files
      { "name": "release" }, // for the store
      /* and the beta ones */
      { "name": "beta" } // testers
    ], "products": [ { "name": "default" } ] } }
""".replace("\n", nl)
        added = json5.add_signing(noted, ours)
        assert added.index("// for the store") < added.index("// testers") < added.index("keys/aaaa/keystore.p12")
        assert added.index('{ "name": "beta" }') < added.index("// testers")
        assert json5.has_signing(added) and json5.drop_signing_under(added, home) == noted
        between = noted.replace('{ "name": "beta" }', '{ "name": "mid", "material": { "storeFile": "%skeys/k.p12" } }' % home)
        between = between.replace("// testers", "// harmonify's\n      , { 'name': 'last' } // kept")
        left = json5.drop_signing_under(between, home)
        for kept in ("// my release files", "// for the store", "{ 'name': 'last' } // kept"):
            assert kept in left, kept
        assert "keys/k.p12" not in left and json5.has_signing(left) and json5.drop_signing_under(left, home) == left
    for broken in ('{ "app": { "products": [ }', "[1]", '{ "modules": [] }', '{ "app": { "products": {} } }'):
        assert json5.add_signing(broken, MATERIAL) is None, broken
    assert json5.has_signing("[1]") is None


OWN = """{
  "app": {
    // my signing files
    "signingConfigs": [
      {
        "name": "default",
        "type": "HarmonyOS",
        "material": { "storeFile": "C:/mine/debug.p12", 'keyAlias': "debugKey", },
      },
      { "name": "release", "material": { "storeFile": "C:/mine/release.p12" } } // for the store
    ],
    "products": [
      {
        %s
        "compatibleSdkVersion": "5.0.0(12)",
      },
      { %s /* chosen */ }
    ],
  },
  "modules": [{ "name": "entry", "srcPath": "./entry" }]
}
"""
CHOICE_FIRST = ('"signingConfig": "default",\n        "name": "default",', """"signingConfig": 'release', name: 'store'""")
# as DevEco Studio writes a product: its name, then its signing config
NAME_FIRST = ('"name": "default",\n        "signingConfig": "default",', "name: 'store', 'signingConfig': 'release'")


@pytest.mark.parametrize("product", [CHOICE_FIRST, NAME_FIRST])
def test_the_customers_signing_settings_taken_out_go_back_as_they_were(product):
    """The customer's own project gets its signing settings back at the finish, two configs and each product's
    choice of one, byte for byte; never over settings someone put in meanwhile, and never from a file with none."""
    for nl in ("\n", "\r\n"):
        text = (OWN % product).replace("\n", nl)
        dropped = json5.drop_signing(text)
        assert json5.has_signing(dropped) is False
        assert json5.restore_signing(dropped, text) == text
        assert json5.restore_signing(json5.add_signing(dropped, MATERIAL), text) is None
        assert json5.restore_signing(dropped, dropped) is None


def test_one_string_is_set_and_nothing_else():
    text = "{\n  // the app\n  'app': {\n    bundleName: 'com.mine.notes', /* own */\r\n    \"vendor\": 'me',\n  },\n}\n"
    assert json5.string_at(text, "app", "bundleName") == "com.mine.notes"
    new = json5.set_string(text, "com.signed.notes", "app", "bundleName")
    assert new == text.replace("'com.mine.notes'", '"com.signed.notes"')
    assert json5.string_at(new, "app", "bundleName") == "com.signed.notes"
    for none in ('{ "app": {} }', '{ "app": { "bundleName": 7 } }', "[1]"):
        assert json5.set_string(none, "x", "app", "bundleName") is None and json5.string_at(none, "app", "bundleName") is None


def _tree(root):
    """Every file's bytes, every link's target and every folder, by relative path."""
    out = {}
    for folder, dirs, names in os.walk(root):
        for n in dirs + names:
            p = os.path.join(folder, n)
            rel = os.path.relpath(p, root).replace(os.sep, "/")
            if os.path.islink(p):
                out[rel] = "-> " + os.readlink(p)
            elif os.path.isfile(p):
                out[rel] = hashlib.sha256(open(p, "rb").read()).hexdigest()
            else:
                out[rel] = "dir"
    return out


def _project(monkeypatch):
    m = make("Cool_20261024-150000")
    top = finish.target(m)
    shutil.copytree(TEMPLATE, top)
    (top / "build-profile.json5").write_text(PROFILE, encoding="utf-8")
    (top / "local.properties").write_text("sdk.dir=/nowhere\n", encoding="utf-8")
    (top / "entry/src/main/ets/build").mkdir(parents=True)  # a source folder named build is no build output
    (top / "entry/src/main/ets/build/Kept.ets").write_text("x", encoding="utf-8")
    (top / "entry/build").mkdir()  # DevEco Studio's own build output: never copied
    os.symlink(os.path.join("src", "main", "ets", "build", "Kept.ets"), top / "entry/link.ets")  # Windows follows no link with /
    monkeypatch.setattr(processes, "Run", StandInRun)
    return m, top


@pytest.mark.symlinks
def test_the_project_is_never_changed(monkeypatch):
    """install builds a clean copy, so the user's project never changes, passing build or failing."""
    m, top = _project(monkeypatch)
    before, seen = _tree(top), []

    def build(run, project):
        seen.append(_tree(project))
        assert (project / "build-profile.json5").read_text(encoding="utf-8") == DROPPED
        for d in ("build", "oh_modules", "entry/build/default/outputs/default"):
            (project / d).mkdir(parents=True, exist_ok=True)
        if len(seen) == 2:
            return hvigor.Result(False, errors=["ArkTS:ERROR File: Index.ets"])
        hap = project / "entry/build/default/outputs/default/entry-default-unsigned.hap"
        hap.write_bytes(b"hap")
        return hvigor.Result(True, hap=hap)

    monkeypatch.setattr(finish, "build", build)
    for ok in (True, False):
        with install.built(m, m.name, top) as (result, copy):
            assert result.ok is ok and copy == m.data / install.BUILD
    assert _tree(top) == before
    if links_followable():
        assert "entry/link.ets" in seen[0] and seen[0]["entry/link.ets"].startswith("-> ")  # a link stays a link
    else:  # nobody could build through it on this machine: left out, said so
        assert "entry/link.ets" not in seen[0]
    assert "entry/src/main/ets/build/Kept.ets" in seen[0]
    assert not {"local.properties", "entry/build"} & seen[0].keys()
    assert not (m.data / install.BUILD).exists() and not (m.data / install.SCRATCH).exists()


@pytest.mark.symlinks
def test_an_unreadable_build_profile_refuses_before_building(monkeypatch):
    m, top = _project(monkeypatch)
    (top / "build-profile.json5").write_text('{ "app": { "signingConfigs": [ }', encoding="utf-8")
    monkeypatch.setattr(finish, "build", lambda *a, **k: pytest.fail("built with the user's signing settings"))
    with pytest.raises(install.Refused, match="build-profile.json5"), install.built(m, m.name, top):
        pass
    assert not (m.data / install.BUILD).exists()


@pytest.mark.symlinks
@pytest.mark.windows
def test_a_junction_refuses_and_nothing_behind_it_is_copied(tmp_path, monkeypatch):
    m, top = _project(monkeypatch)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.txt").write_text("x", encoding="utf-8")
    subprocess.run(["cmd", "/c", "mklink", "/J", str(top / "entry/linked"), str(outside)], check=True,
                   capture_output=True)
    monkeypatch.setattr(finish, "build", lambda *a, **k: pytest.fail("built"))
    with pytest.raises(install.Refused, match="linked"), install.built(m, m.name, top):
        pass
    assert not (m.data / install.BUILD).exists() and (outside / "secret.txt").is_file()


# --- the command ------------------------------------------------------------------------------------------------------

K, P = "0" * 16, "1" * 16


class Cmd:
    """Finished migrations with their projects at the top, a canned phone listing, the build and the installer as
    recording stand-ins, and harmonify's signing files (stored facts only: no Java)."""

    def __init__(self, monkeypatch, phones, names=("Cool_20261024-150000",), udids=(UDID,)):
        config.config_dir()
        stand_in_tools(monkeypatch)  # the tools line reads the tools folder
        put_key(K)
        put_profile(P, "com.x", udids=udids)
        defaults(K, P)
        self.ms = []
        for name in names:
            m = migration(name, {"bundle": "com.x", "signing": {"key": K, "profile": P}}, done=True)
            shutil.copytree(TEMPLATE, finish.target(m))
            records.append(m, "finish", sync=True, project=str(finish.target(m)))  # step 8 put it there
            self.ms.append(m)
        self.builds, self.installs, self.outcomes, self.replace_ok = [], [], [], []
        monkeypatch.setattr(processes, "Run", StandInRun)
        monkeypatch.setattr(servers, "start_servers", lambda log, *names: None)
        monkeypatch.setattr(doctor, "install_failures", lambda signing=True: [])
        monkeypatch.setattr(finish, "build", self.build)
        monkeypatch.setattr(hap_install, "install", self.install)
        monkeypatch.setattr(matching, "listed", lambda kind, **k: list(phones))
        monkeypatch.setattr(matching, "udid", lambda serial: UDID)
        monkeypatch.setattr(signing, "load", lambda kid, pid: SimpleNamespace(kid=kid, pid=pid, key_pwd="throwaway",
                                                                              keystore_pwd="throwaway"))

    def build(self, run, project):
        self.builds.append(project)
        hap = project / "entry/build/default/outputs/default/entry-default-unsigned.hap"
        hap.parent.mkdir(parents=True)
        hap.write_bytes(b"hap")
        return hvigor.Result(True, hap=hap)

    def install(self, hap, *, signer, choice, serial, replace_ok=False, **k):
        self.installs.append((serial, signer.pid, choice.pid, choice.bundle))
        self.replace_ok.append((serial, replace_ok))
        return self.outcomes.pop(0)() if self.outcomes else hap_install.Outcome(True, "")


def phone(serial, state="Connected", api=21):
    return matching.Device("harmonyos", serial, state, api=api if state == "Connected" else None)


def test_the_profile_offer_goes_through_piece_31(monkeypatch, capsys):
    """A phone the profile doesn't list gets the profile offer for that UDID before signing; Esc installs nothing."""
    c = Cmd(monkeypatch, [phone("hm1")], udids=())
    monkeypatch.setattr(terminal, "is_interactive", lambda: True)
    asked = []

    def give_profile(key, bundle=None, udid=None, serial=None, hint=None):
        asked.append((key.kid, bundle, udid, serial))
        if len(asked) == 1:
            return None  # Esc
        return put_profile("2" * 16, "com.x", udids=(UDID,))

    monkeypatch.setattr(signing_flow, "give_profile", give_profile)
    assert install.run(["Cool"]) == 130 and c.installs == []
    assert "isn't in your signing profile" in capsys.readouterr().out
    assert install.run(["Cool"]) == 0
    assert asked == [(K, "com.x", UDID, "hm1")] * 2
    assert c.installs == [("hm1", "2" * 16, "2" * 16, "com.x")]


def test_signing_files_harmonify_made_are_made_again_for_a_phone_they_leave_out(monkeypatch):
    """Signing files DevEco CLI made are made again for a phone they leave out, signing with the new key and profile."""
    c = Cmd(monkeypatch, [phone("hm1")], udids=())
    facts = signing.key_dir(K) / "key.json"
    facts.write_text(json.dumps(json.loads(facts.read_text()) | {"auto": True}))
    monkeypatch.setattr(terminal, "is_interactive", lambda: True)
    asked, loaded = [], []

    def make(bundle=None, *, locked=False, phone=None, provider=None):
        asked.append((bundle, locked, phone))
        made = put_key("9" * 16), put_profile("8" * 16, "com.x", udids=(UDID,))
        defaults("9" * 16, "8" * 16)
        return made

    monkeypatch.setattr(signing_flow, "make_signing_files", make)
    monkeypatch.setattr(signing_flow, "give_profile", lambda *a, **k: pytest.fail("asked for a profile file"))
    monkeypatch.setattr(signing, "load", lambda kid, pid: loaded.append(kid) or SimpleNamespace(
        kid=kid, pid=pid, key_pwd="throwaway", keystore_pwd="throwaway"))
    assert install.run(["Cool"]) == 0
    assert asked == [("com.x", True, ("hm1", UDID))] and loaded == ["9" * 16]  # for the phone install chose
    assert c.installs == [("hm1", "8" * 16, "8" * 16, "com.x")]


def test_a_phone_refusing_for_its_device_id_gets_the_profile_offer(monkeypatch, capsys):
    """A phone refusing the app for its device ID (9568423) gets harmonify's own line and the profile offer."""
    c = Cmd(monkeypatch, [phone("hm1")])
    trouble = signing.Trouble("phone_not_in_profile", {"udid": UDID, "serial": "hm1"})
    refused = hap_install.Outcome(False, "code:9568423 error: Failed to install the HAP", "signing", trouble)
    monkeypatch.setattr(terminal, "is_interactive", lambda: True)
    asked = []

    def give_profile(key, bundle=None, udid=None, serial=None, hint=None):
        asked.append((bundle, udid, serial))
        return put_profile("2" * 16, "com.x", udids=(UDID,))

    monkeypatch.setattr(signing_flow, "give_profile", give_profile)
    c.outcomes += [lambda: refused]
    assert install.run(["Cool"]) == 0
    out = capsys.readouterr()
    assert t("install.not_in_profile", serial="hm1", udid=UDID) in out.out and "9568423" not in out.out + out.err
    assert asked == [("com.x", UDID, "hm1")]
    assert c.installs == [("hm1", P, P, "com.x"), ("hm1", "2" * 16, "2" * 16, "com.x")]

    monkeypatch.setattr(matching, "udid", lambda serial: "")
    c.outcomes += [lambda: refused]
    assert install.run(["Cool"]) == 1
    assert t("install.udid_unread") in capsys.readouterr().err and len(asked) == 1
    assert install.run(["Cool"]) == 0 and len(c.installs) == 4  # no refusal: an unread ID doesn't stop the install
    assert t("install.udid_unread") not in capsys.readouterr().err


def test_choices_outside_a_terminal(monkeypatch, capsys):
    """No question can be asked: several migrations or phones exit 1 naming the choices and build nothing; one of
    each installs with no question. Unusable phones are named with their reasons, also for --device."""
    names = ("Cool_20261024-150000", "Cool_20261024-160000")
    c = Cmd(monkeypatch, [phone("hm1"), phone("hm2")], names=names)
    assert install.run([]) == 1
    err = capsys.readouterr().err
    assert all(n in err for n in names), err
    assert install.run([names[0]]) == 1 and "add --device with one of: hm1, hm2" in capsys.readouterr().err
    assert c.builds == [] and c.installs == []
    assert install.run([names[0], "--device=hm2"]) == 0 and c.installs == [("hm2", P, P, "com.x")]

    monkeypatch.setattr(matching, "listed", lambda kind, **k: [phone("hm3", "Unauthorized"), phone("hm4", api=20)])
    assert install.run([names[1]]) == 1
    err = capsys.readouterr().err
    assert "hm3 is connected but not allowed yet" in err and "hm4 runs HarmonyOS API 20" in err
    assert install.run([names[1], "--device", "hm3"]) == 1
    assert "accept the USB debugging question" in capsys.readouterr().err
    assert install.run([names[1], "--device", "hm9"]) == 1
    assert "hm9 isn't connected. Connected HarmonyOS phones: hm3, hm4" in capsys.readouterr().err
    assert len(c.builds) == 1


def test_a_replace_keeps_the_users_app_unless_allowed(work):  # noqa: F811
    """A user's app of this bundle name is never touched unless allowed; then installed over, its data kept if possible."""
    hap = work.work / "migrated/entry/build/default/outputs/default/entry-default-unsigned.hap"
    signer = Signer("a", work.folder / "c", work.folder / "k", work.folder / "p", "throwaway1", "throwaway2")

    def go(hdc, replace_ok, serial="hm1"):
        return hap_install.install(hap, root=work.work, signer=signer, bundle="com.x", serial=serial,
                                   lock_path=work.folder / "phone.lock", hdc=hdc, replace_ok=replace_ok)

    for request in ("install", "fresh"):
        hdc = Hdc(shell=listing("com.x"), install=OK)
        out = hap_install.install(hap, root=work.work, signer=signer, bundle="com.x", serial="hm1",
                                  lock_path=work.folder / "phone.lock", hdc=hdc, request=request)
        assert out.why == "not_ours" and not hdc.made("uninstall") and not hdc.made("install")
    hdc = Hdc(shell=listing("com.x"), install=OK)
    assert go(hdc, True).ok and not hdc.made("uninstall")
    clash = "[Fail]error: install sign info inconsistent. code:9568332"
    hdc = Hdc(shell=listing("com.x"), install=[clash, OK])
    assert go(hdc, True, "hm2").ok and len(hdc.made("uninstall")) == 1 and len(hdc.made("install")) == 2


def test_a_yes_to_replace_is_for_that_phone_only(monkeypatch):
    """A yes for phone A retries A at once; when A goes away, phone B is never installed over its own app without
    its own question. A carried-over yes deletes B's app and its data."""
    phones = [phone("A"), phone("B")]
    c = Cmd(monkeypatch, phones)
    monkeypatch.setattr(matching, "listed", lambda kind, **k: list(phones))
    monkeypatch.setattr(terminal, "is_interactive", lambda: True)
    menus = []
    monkeypatch.setattr(terminal, "menu", lambda title, options, **k: menus.append(options) or 0)
    monkeypatch.setattr(terminal, "confirm", lambda q, **k: "A already has the app" in q)

    def a_gone():
        phones.remove(phone("A"))
        return hap_install.Outcome(False, "couldn't read the phone's app list", "missing")

    not_ours = hap_install.Outcome(False, "not ours", "not_ours")
    c.outcomes += [lambda: not_ours, a_gone, lambda: not_ours]
    assert install.run(["Cool"]) == 1  # B's question is asked (no): kept
    assert c.replace_ok == [("A", False), ("A", True), ("B", False)] and menus == [["A", "B"]]


@pytest.mark.symlinks
def test_a_linked_build_profile_is_never_written_through(tmp_path):
    """The copy's build-profile.json5 is a link (copytree keeps links): its target stays as it was, and the copy
    gets a regular file without the signing settings. Writing through it would change a file outside the copy."""
    outside = tmp_path / "elsewhere.json5"
    outside.write_text(PROFILE, encoding="utf-8")
    project = tmp_path / "project"
    project.mkdir()
    (project / "build-profile.json5").symlink_to(outside)
    install.copy(project, tmp_path / "copy", "Cool")
    assert outside.read_text(encoding="utf-8") == PROFILE
    copied = tmp_path / "copy/build-profile.json5"
    assert not copied.is_symlink() and copied.read_text(encoding="utf-8") == DROPPED


def test_a_busy_build_copy(monkeypatch, capsys):
    """Windows: a leftover copy another program holds refuses with what to close; one held at the end never
    replaces the installed result (the next install deletes it)."""
    c = Cmd(monkeypatch, [phone("hm1")])
    real, busy = files.remove_tree, []

    def remove_tree(root, rel=""):
        if busy and rel == install.BUILD:
            e = OSError(13, "in use", str(root / rel))
            e.winerror = 32
            raise e
        return real(root, rel)

    monkeypatch.setattr(files, "remove_tree", remove_tree)
    original = c.build

    def build(*a, **k):
        busy.append(1)  # held from the build on
        return original(*a, **k)

    monkeypatch.setattr(finish, "build", build)
    assert install.run(["Cool"]) == 0 and len(c.installs) == 1
    assert install.run(["Cool"]) == 1 and "is open in another program" in capsys.readouterr().err
    assert len(c.builds) == 1


def test_install_on_tools_with_a_lower_api_says_so_before_building(monkeypatch, capsys):
    """A migration built on 26.0.0 tools (API 26), installed with 6.0.1 tools (API 21): install says the tools
    changed and that guarded code may not build, as a continue does."""
    from harmonify.migration import index, layout
    c = Cmd(monkeypatch, [phone("hm1")])
    m = c.ms[0]
    layout.write_record(m, layout.open(m.folder)[1] | {"run": {"tools_version": "26.0.0", "tools_api": 26,
                                                                "tools_own_version": "26.0.0.621"}})
    sdk = config.harmonyos_tools_dir() / "sdk/default"
    sdk.mkdir(parents=True)
    (config.harmonyos_tools_dir() / "version.txt").write_text("# Version: 6.0.1.268\n", encoding="utf-8")
    (sdk / "sdk-pkg.json").write_text('{"data": {"platformVersion": "6.0.1", "apiVersion": "21"}}', encoding="utf-8")
    assert install.run(["Cool"]) == 0
    out = capsys.readouterr().out
    name = install._name(index.find(str(m.folder))[0])
    assert t("install.tools_changed", name=name, old="26.0.0.621", new="6.0.1.268") in out  # as doctor names them
    assert t("rules.tools_api_lower") in out and out.index(t("rules.tools_api_lower")) < out.index("Building")


def test_a_build_with_no_result_is_said_plainly(monkeypatch, capsys):
    c = Cmd(monkeypatch, [phone("hm1")])

    def no_result(run, project):
        raise finish.FinishError(project, "the build lock stayed busy")

    monkeypatch.setattr(finish, "build", no_result)
    assert install.run(["Cool"]) == 1 and c.installs == []
    assert "The build failed:\nthe build lock stayed busy" in capsys.readouterr().err


def test_a_folder_step_8_never_made_is_never_built(monkeypatch, capsys):
    """Done, work/migrated gone and no finish record (a run before step 8 existed, then the folder removed): a
    <App>-HarmonyOS folder at the top is the user's own, never built or installed as the app."""
    c = Cmd(monkeypatch, [phone("hm1")])
    lines = c.ms[0].records / records.RECORDS
    lines.write_text("".join(ln + "\n" for ln in lines.read_text(encoding="utf-8").splitlines() if '"finish"' not in ln),
                     encoding="utf-8")
    assert install.run(["Cool"]) == 1 and c.builds == []
    assert "isn't there any more" in capsys.readouterr().err


def test_a_migration_midway_through_step_8_is_never_built(monkeypatch, capsys):
    """Step 8 renamed the project to the top and was stopped before its finish record: project_dir names the top
    folder then (the run picks it up), but the migration isn't finished, so install never builds it."""
    c = Cmd(monkeypatch, [phone("hm1")])
    m = c.ms[0]
    lines = m.records / records.RECORDS
    lines.write_text("".join(ln + "\n" for ln in lines.read_text(encoding="utf-8").splitlines() if '"finish"' not in ln),
                     encoding="utf-8")
    records.append(m, "finishing", sync=True, ending="done")
    records.append(m, "final-build", ok=True, after="done", errors=0, snapshot=endings.project_snapshot(finish.target(m)))
    assert finish.project_dir(m) == finish.target(m)
    assert install.run(["Cool"]) == 1 and c.builds == []
    assert "isn't finished" in capsys.readouterr().err



def _stopped(name):
    """A migration stopped mid-run (interrupted after its run-start), its project in work/migrated."""
    m = migration(name, {"bundle": "com.x", "signing": {"key": K, "profile": P}})
    records.append(m, "run-start", sync=True)
    shutil.copytree(TEMPLATE, m.work / "migrated")
    return m


def test_a_stopped_migration_installs_with_a_note(monkeypatch, capsys):
    """A stopped migration installs from work/migrated after a note; a failing build sends the user back to it."""
    c = Cmd(monkeypatch, [phone("hm1")], names=())
    m = _stopped("Cool_20261024-170000")
    migration("Cool_20261024-180000", {"bundle": "com.x", "signing": {"key": K, "profile": P}})  # not started
    assert install.run(["Cool"]) == 0
    out = capsys.readouterr().out
    assert "was stopped before it finished" in out and out.index("stopped before") < out.index("Building")
    assert c.builds == [m.data / install.BUILD] and c.installs == [("hm1", P, P, "com.x")]
    monkeypatch.setattr(finish, "build", lambda run, project: hvigor.Result(False, errors=["entry: an error"],
                                                                           api=["entry: a newer function"]))
    assert install.run(["Cool"]) == 1
    err = capsys.readouterr().err
    assert "entry: an error" in err and "entry: a newer function" in err
    assert "harmonify migrate Cool_20261024-170000" in err and "Fix it in" not in err and "version check" not in err


def test_a_stopped_migration_midway_through_step_8_installs_the_top_folder(monkeypatch, capsys):
    """Step 8 renamed work/migrated to the top and the run stopped before its finish record: project_dir names the
    top folder (its snapshot is the last final build's), and install builds that, with the note."""
    c = Cmd(monkeypatch, [phone("hm1")], names=())
    m = _stopped("Cool_20261024-170000")
    os.rename(m.work / "migrated", finish.target(m))
    snap = endings.project_snapshot(finish.target(m))
    records.append(m, "final-build", ok=True, after="done", errors=0, snapshot=snap)
    records.append(m, "finishing", sync=True, ending="done")
    assert install.run(["Cool"]) == 0 and len(c.builds) == len(c.installs) == 1
    assert "was stopped before it finished" in capsys.readouterr().out


@pytest.mark.symlinks
def test_a_stopped_migration_that_cant_be_built_safely_is_refused(tmp_path, monkeypatch, capsys):
    """A run holding its lock (from any settings folder), and the AI's link in place of work/migrated, which the
    copy would follow wherever it leads: never built."""
    c = Cmd(monkeypatch, [phone("hm1")], names=())
    m = _stopped("Cool_20261024-170000")
    holder = hold(m.folder, "run")
    try:
        with pytest.raises(config.ConfigError) as e:
            install.run(["Cool"])
        assert e.value.key == "lock.migration_running"
    finally:
        end(holder)
    shutil.rmtree(m.work / "migrated")
    shutil.copytree(TEMPLATE, tmp_path / "elsewhere")
    os.symlink(tmp_path / "elsewhere", m.work / "migrated")
    assert install.run(["Cool"]) == 1 and c.builds == []
    assert "is a link" in capsys.readouterr().err
    # a link made after that check, before the run lock: the copy checks again under the lock
    with pytest.raises(install.Refused, match="is a link"), install.built(m, m.name, m.work / "migrated", True):
        pass
    assert c.builds == []
    os.unlink(m.work / "migrated")  # the AI removed it: the next step is the migration, which makes it again
    assert install.run(["Cool"]) == 1 and c.builds == []
    assert "harmonify migrate Cool_20261024-170000" in capsys.readouterr().err


def test_the_picker_lists_stopped_migrations_marked(monkeypatch):
    """No name: finished and stopped migrations, each with its state in a column; one whose run never started holds
    only the template and isn't offered."""
    Cmd(monkeypatch, [phone("hm1")])
    _stopped("Cool_20261024-170000")
    migration("Cool_20261024-180000", {"bundle": "com.x", "signing": {"key": K, "profile": P}})  # not started
    monkeypatch.setattr(terminal, "is_interactive", lambda: True)
    menus = []
    monkeypatch.setattr(terminal, "menu", lambda title, options, **k: menus.append(sorted(options)))
    assert install.run([]) == 130
    assert menus == [["Cool_20261024-150000   ✓ finished", "Cool_20261024-170000   ‖ stopped"]]


@pytest.mark.symlinks
def test_a_link_leading_outside_the_project_is_never_written_through(tmp_path, monkeypatch, capsys):
    """A link leading outside the project isn't copied, so the build never writes through it; one inside stays."""
    m, top = _project(monkeypatch)
    outside = tmp_path / "outside"
    outside.mkdir()
    os.symlink(outside, top / "entry/shared")
    os.symlink(os.path.join(os.pardir, "outside"), top / "relative-out")

    def build(run, project):
        for d in ("entry/shared", "relative-out"):
            (project / d).mkdir(exist_ok=True)
            (project / d / "written.txt").write_text("x", encoding="utf-8")
        assert os.path.islink(project / "entry/link.ets") is links_followable()
        return hvigor.Result(False, errors=["stop"])

    monkeypatch.setattr(finish, "build", build)
    with install.built(m, m.name, top):
        pass
    assert list(outside.iterdir()) == []
    assert f"Left out {top / 'entry/shared'}: it is a link to a place outside the project." in capsys.readouterr().out


def _writes_through(monkeypatch, m, top, link):
    """Builds the copy with a build writing a file through `link`: whether it reached the project's entry/src."""
    def build(run, project):
        (project / link).mkdir(exist_ok=True)
        (project / link / "written.txt").write_text("x", encoding="utf-8")
        return hvigor.Result(False, errors=["stop"])

    monkeypatch.setattr(finish, "build", build)
    with install.built(m, m.name, top):
        pass
    return (top / "entry/src/written.txt").exists()


@pytest.mark.symlinks
@pytest.mark.posix  # POSIX follows `..` after each link; Windows reads a link's `..` as text (the rooted test below)
def test_a_chain_of_links_leading_back_into_the_project_is_never_written_through(monkeypatch, capsys):
    """`up -> .` is kept, and `y` climbs through it: read as text it never climbs, resolved in the project it lands in
    entry/src, but in the copy it leads to the user's project. Judged where it leads in the copy: left out, named."""
    m, top = _project(monkeypatch)
    n = len(top.parts) + 3
    os.symlink(".", top / "up")
    os.symlink(os.path.join(*["up"] * n, *[os.pardir] * n, *(top / "entry/src").parts[1:]), top / "y")
    assert os.path.realpath(top / "y") == str(top / "entry/src")
    assert not _writes_through(monkeypatch, m, top, "y")
    out = capsys.readouterr().out
    assert f"Left out {top / 'y'}: it is a link to a place outside the project." in out and f"{top / 'up'}:" not in out


@pytest.mark.symlinks
def test_a_rooted_target_without_a_drive_is_never_written_through(monkeypatch, capsys):
    """Windows: a link to a rooted path with no drive, not absolute to Python 3.13's isabs, is never written through."""
    m, top = _project(monkeypatch)
    os.symlink(top / "entry/src", top / "rooted")
    fake = ModuleType("os")
    fake.__dict__.update(os.__dict__)
    fake.path = ModuleType("path")  # type: ignore[attr-defined]
    fake.path.__dict__.update(os.path.__dict__)
    fake.path.isabs = lambda p: bool(ntpath.splitdrive(os.fspath(p))[0])
    monkeypatch.setattr(install, "os", fake)
    assert not _writes_through(monkeypatch, m, top, "rooted")
    assert f"Left out {top / 'rooted'}: it is a link to a place outside the project." in capsys.readouterr().out


def test_a_link_inside_a_project_on_a_network_share_is_kept(monkeypatch):
    r"""On a Windows network share copytree's folders carry \\?\UNC\ and so do the links' real paths: shown as
    \\server\share, a link within the project is judged inside it and copied as a link, not left out (faked: ntpath
    and canned real paths on any machine)."""
    share, long = "\\\\srv\\share\\App", "\\\\?\\UNC\\srv\\share\\App"
    path = SimpleNamespace(**{n: getattr(ntpath, n) for n in ("isabs", "normpath", "join", "relpath", "dirname")},
                           islink=lambda p: p.endswith("link"), isjunction=lambda p: False, isfile=lambda p: False,
                           realpath=lambda p: long + "\\src" if p.endswith("link") else share)
    monkeypatch.setattr(install, "os", SimpleNamespace(path=path, sep="\\", pardir="..", readlink=lambda p: "..\\src"))
    monkeypatch.setattr(install, "_long", lambda p: long)
    assert install._ignore("Cool", share)(long + "\\entry", ["link"]) == []  # type: ignore[arg-type]


@pytest.mark.symlinks
def test_a_link_climbing_out_and_back_in_is_never_written_through(monkeypatch, capsys):
    """A link climbing out and back into the project, which in the copy leads to the project, is left out and named."""
    m, top = _project(monkeypatch)
    os.symlink(os.path.join(*[os.pardir] * (len(top.parts) + 3), *(top / "entry/src").parts[1:]), top / "entry/back")
    if os.name != "nt":  # Windows follows no link that climbs past the drive's top (WinError 4392): nobody can use it
        assert os.path.realpath(top / "entry/back") == str(top / "entry/src")

    def build(run, project):
        (project / "entry/back").mkdir(exist_ok=True)
        (project / "entry/back/written.txt").write_text("x", encoding="utf-8")
        return hvigor.Result(False, errors=["stop"])

    monkeypatch.setattr(finish, "build", build)
    with install.built(m, m.name, top):
        pass
    assert not (top / "entry/src/written.txt").exists()
    assert f"Left out {top / 'entry/back'}: it is a link to a place outside the project." in capsys.readouterr().out


@pytest.mark.windows
@pytest.mark.symlinks
def test_a_link_in_the_copy_windows_cant_follow_is_left_out(tmp_path, capsys):
    """The copy's second check leaves out a link Windows can't follow (WinError 4392), never a traceback."""
    project, dest = tmp_path / "project", tmp_path / "copy"
    dest.mkdir()
    os.symlink(os.path.join(*[os.pardir] * (len(dest.parts) + 3), *dest.parts[1:]), dest / "past", True)
    install._prune(project, dest)
    assert not os.path.lexists(dest / "past")
    assert f"Left out {project / 'past'}: it is a link to a place outside the project." in capsys.readouterr().out
