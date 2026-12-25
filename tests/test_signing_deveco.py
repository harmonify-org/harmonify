"""Signing files made through Huawei's DevEco CLI. `STAND_IN` plays the tool as 1.3.12 behaves: a starter running the
program as its child, the browser sign-in with its callback on this computer, `signature generate` writing its files
and the signing config the way json5's stringify does, and its refusals in its own words. Throwaway keys only."""

import contextlib
import json
import os
import select
import shutil
import signal
import socket
import subprocess
import sys
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

if os.name != "nt":
    import fcntl

from harmonify import config, doctor, signing, signing_deveco, terminal
from harmonify.cli import signing_flow
from harmonify.messages import t
from harmonify.signing_deveco import Refused
from harmonify.system import host, network, secret_store
from harmonify.toolchain import deveco_cli

from conftest import UDID
from test_signing_material import tools_material

STAND_IN = r'''
import json, os, re, shutil, socket, subprocess, sys
from pathlib import Path

bank, args = Path(BANK), sys.argv[1:]
home = Path(os.environ["USERPROFILE" if os.name == "nt" else "HOME"])
token = Path(os.environ["DEVECO_CLI_DATA_DIR"]) / "token.enc"
say = json.loads((bank / "say.json").read_text())


def refuse(text):
    print(text)
    print("New cli version 1.3.13-alpha available, run `devecocli update` to update")
    sys.exit(1)


assert not [k for k in os.environ if "API_KEY" in k], "the customer's keys reached the tool"
(bank / "proxy").write_text(os.environ.get("HTTPS_PROXY", ""))
if args[:1] != ["--worker"]:  # the real one's starter: the program itself runs as its child
    if say.get("starter_ends"):  # its program learns it from the pipe's end
        ended, held = os.pipe()
        subprocess.Popen([sys.executable, __file__, "--worker", *args], pass_fds=[ended],
                         env=os.environ | {"STARTER_ENDED": str(ended)})
        sys.exit(0)
    sys.exit(subprocess.run([sys.executable, __file__, "--worker", *args]).returncode)
args = args[1:]
if os.environ.get("STARTER_ENDED"):
    os.read(int(os.environ["STARTER_ENDED"]), 1)
if args[:2] == ["auth", "login"]:
    print("Starting login process...")
    if say.get("login"):
        refuse(say["login"])
    if os.name != "nt":
        import fcntl
        alive = open(bank / "alive", "w")
        fcntl.flock(alive, fcntl.LOCK_EX)  # held while this program lives
    with socket.socket() as server:
        server.bind(("127.0.0.1", 0))
        server.listen()
        url = f"https://cn.devecostudio.huawei.com/console/DevEcoIDE/apply?port={server.getsockname()[1]}&appid=1009&code=c0de"
        port, word = os.environ["HARMONIFY_SIGN_IN_LINK"].split(":")
        with socket.create_connection(("127.0.0.1", int(port))) as harmonify:
            harmonify.sendall(f"{word}\n{url}\n".encode())
        server.accept()[0].close()  # the browser's callback
    token.parent.mkdir(parents=True, exist_ok=True)
    token.write_text("signed in")
    print("Login successful. Logged in as Stand In.")
elif args[:2] == ["signature", "generate"]:
    if not token.is_file():
        refuse("Failed to automatically generate signatures.Run devecocli auth login to sign in.")
    # each kind of tools folder under its own name only (1.3.12's ToolProvider, after the account's checks)
    studio, clt = (os.environ.get(f"DEVECO_CLI_{kind}_PATH") for kind in ("STUDIO", "CLT"))
    if not (Path(studio, "tools/hvigor").is_dir() if studio else clt and Path(clt, "version.txt").is_file()):
        refuse("Auto-sign failed: unable to initialize toolchain")
    if say.get("generate"):
        refuse(say["generate"])
    bundle = re.search(r'"bundleName":\s*"([^"]+)"', Path("AppScope/app.json5").read_text())[1]
    assert Path("build-profile.json5").is_file()
    made = home / ".ohos/config"
    made.mkdir(parents=True, exist_ok=True)
    shutil.copytree(bank / "material", made / "material", dirs_exist_ok=True)
    names = {}
    for kind, source in (("p12", "keys.p12"), ("cer", "app.cer"), ("p7b", f"{bundle}.p7b")):
        names[kind] = made / f"default_project_w6nPy3Xu0=.{kind}"
        shutil.copyfile(bank / source, names[kind])
    if say.get("outside"):
        names["p12"] = Path(say["outside"])
    quoted = {k: "'" + str(v).replace("\\", "\\\\") + "'" for k, v in names.items()}
    sealed = "'" + say["sealed"] + "'"
    Path("build-profile.json5").write_text(f"""{{
  app: {{
    products: [
      {{
        name: 'default',
        signingConfig: 'default',
      }},
    ],
    signingConfigs: [
      {{
        name: 'default',
        type: 'HarmonyOS',
        material: {{
          certpath: {quoted["cer"]},
          keyAlias: 'App',
          keyPassword: {sealed},
          profile: {quoted["p7b"]},
          signAlg: 'SHA256withECDSA',
          storeFile: {quoted["p12"]},
          storePassword: {sealed},
        }},
      }},
    ],
  }},
}}
""")
    print("Signature generation completed successfully.")
else:
    sys.exit(f"the stand-in knows no {args}")
'''


@pytest.fixture
def tool(tmp_path, monkeypatch, request):
    """The stand-in as the program harmonify runs, and its bank. Signing in and being refused need neither Java nor
    the HarmonyOS tools, so folders stand in for them and these tests run on every system; `signing_tool` is the
    one that makes files."""
    bank = tmp_path / "bank"
    bank.mkdir()
    say = {}

    def set_(**more):
        say.update(more)
        (bank / "say.json").write_text(json.dumps(say))

    set_()
    if "signing_chain" not in request.fixturenames:
        sdk, jdk = tmp_path / "sdk", tmp_path / "jdk"
        (sdk / "sdk/default").mkdir(parents=True)
        (sdk / "version.txt").write_text("# Version: 6.1.1.280\n")  # Command Line Tools have one
        (jdk / "bin").mkdir(parents=True)
        (config.config_dir() / "config.json").write_text(json.dumps({"harmonyos_tools_dir": str(sdk),
                                                                     "java_home": str(jdk)}))
    (tmp_path / "stand_in.py").write_text(f"BANK = {str(bank)!r}\n" + STAND_IN)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "a customer's key")  # the stand-in refuses to start with one
    return type("Tool", (), {"program": [sys.executable, str(tmp_path / "stand_in.py")], "say": staticmethod(set_),
                             "bank": bank})


@pytest.fixture
def signing_tool(tool, signing_chain):
    """`tool` with what `signature generate` hands out in its bank: the throwaway chain's key store and certificate,
    the password sealed the tool's way, and a profile for each bundle name a test asks for (real Java, real
    hap-sign-tool)."""
    shutil.copyfile(signing_chain.keystore, tool.bank / "keys.p12")
    shutil.copyfile(signing_chain.cert, tool.bank / "app.cer")
    tool.say(sealed=tools_material(tool.bank, bytes(range(0x78, 0x88)), signing_chain.pwd))

    def profile_for(bundle):
        made = signing_chain.make_profile(f"auto-{bundle}", signing_chain.cert, udids=(UDID,), bundle=bundle)
        shutil.copyfile(made, tool.bank / f"{bundle}.p7b")

    tool.profile_for = staticmethod(profile_for)
    return tool


def _ended(process):
    """Waits for the tool's starter to end and leaves it as harmonify meets it: ended, not yet waited for (where the
    system can wait that way; on Windows a job ends the tool, whatever was waited for)."""
    if hasattr(os, "waitid"):
        os.waitid(os.P_PID, process.pid, os.WEXITED | os.WNOWAIT)
    else:
        process.wait(60)


def _browser(url):
    """The customer signs in on the page: the browser calls the tool back on this computer."""
    socket.create_connection(("127.0.0.1", int(parse_qs(urlsplit(url).query)["port"][0])), 60).close()


def _sign_in(tool, home):
    """Signs in as a customer does: waits for the tool to ask for the browser, then answers its callback."""
    opened = []
    with signing_deveco.SignIn(tool.program, home, opened.append) as s:
        assert select.select([s], [], [], 60)[0]  # the tool asked for the browser
        assert s.poll() is None
        _browser(opened[0])
        _ended(s.process)
        assert s.poll() is True
    return opened


def test_signing_files_are_made_saved_and_ready_to_sign(signing_tool, signing_chain):
    tool = signing_tool
    tool.profile_for("com.example.harmonify")
    tool.profile_for("com.acme.shop")
    with signing_deveco.home() as home:
        opened = _sign_in(tool, home)
        with pytest.raises(Refused) as left_out:  # made for a phone the profile doesn't list: never the default
            signing_deveco.make(tool.program, home, None, "F" * 64)
        assert left_out.value.reason == "no_phone" and signing.state() is None
        key, profile = signing_deveco.make(tool.program, home, None, UDID)
        again = signing_deveco.make(tool.program, home, "com.acme.shop")  # the bundle name a migration recorded
        assert (home / ".ohos/config").is_dir()  # the tool wrote in the home harmonify gave it
    # the page harmonify opens itself, as the tool asked for it
    assert len(opened) == 1 and opened[0].startswith("https://cn.devecostudio.huawei.com/console/DevEcoIDE/apply?")
    assert not home.exists() and not (Path.home() / ".ohos").exists()  # the sign-in and the tool's copies are gone
    # the key's name as the tool wrote it, with its capital ("debugKey"); Java lists it in lower case ("debugkey")
    assert (key.auto, key.alias, profile.bundle, profile.udids) == (True, "App", "com.example.harmonify", {UDID})
    assert again[1].bundle == "com.acme.shop"
    ready = signing.ready({})  # the defaults, their passwords from the password store and hap-sign-tool's own check
    assert ready.trouble is None and ready.choice == signing.Choice(again[0].kid, again[1].pid, "com.acme.shop")
    assert ready.signer.key_pwd == ready.signer.keystore_pwd == signing_chain.pwd


REAL_NAME = "Users without real-name verification are not supported.Complete real-name verification in AppGallery Connect."


@pytest.mark.parametrize("said, reason", [
    (REAL_NAME, "identity"),  # seen for real, 1.3.12, a mainland China account without it
    *(pytest.param(*row, marks=pytest.mark.posix) for row in (  # the same words on every system
        ("Non-China accounts are not supported.", "region"),  # seen for real, 1.3.0-stable, an account elsewhere
        ("This feature is only available for accounts registered in Chinese mainland.", "region"),
        ("Failed to automatically generate signatures.Run devecocli auth login to sign in.", "signed_out"),
        ("User session expired or token invalid. Please login again.", "signed_out"),
        ("Unable to create the profile file due to missing devices.Connect a device through IP or USB, or manually add a "
         "device in AppGallery Connect first.", "no_phone"),
        ("Failed to obtain user team information.Check the network connection, HTTP proxy, and other configurations.",
         "network"),
        ("request failed, code: 205389872", "certificates"),
        ("request failed, code: 205389859", "phones"),
        ("request failed, code: 205389938", "profiles"),
        ("Something nobody has seen yet", "other"),
    )),
])
def test_a_refusal_keeps_the_tools_reason_and_saves_nothing(tool, said, reason):
    tool.say(generate=said)
    with signing_deveco.home() as home:
        _sign_in(tool, home)
        with pytest.raises(Refused) as e:
            signing_deveco.make(tool.program, home, None)
    assert (e.value.reason, e.value.said) == (reason, said)  # never the update notice printed after it
    assert signing.state() is None and not (signing.signing_dir() / "keys").exists()


def test_deveco_studios_tools_reach_the_tool_under_the_name_it_takes_them_by(tool, tmp_path):
    """Handed over as Command Line Tools, DevEco Studio's folder is refused once the account passed."""
    (tmp_path / "sdk/version.txt").unlink()  # DevEco Studio has none
    (tmp_path / "sdk/tools/hvigor").mkdir(parents=True)
    tool.say(generate=REAL_NAME)
    with signing_deveco.home() as home:
        _sign_in(tool, home)
        with pytest.raises(Refused) as e:
            signing_deveco.make(tool.program, home, None)
    assert e.value.reason == "identity"  # the tool got as far as its next refusal


def test_files_outside_the_tools_home_are_never_taken(signing_tool, tmp_path):
    """Whatever the tool's signing config names, harmonify reads only inside the home it gave the tool."""
    tool = signing_tool
    tool.profile_for("com.example.harmonify")
    (tmp_path / "mine").mkdir()
    shutil.copyfile(tool.bank / "keys.p12", tmp_path / "mine/keys.p12")
    shutil.copytree(tool.bank / "material", tmp_path / "mine/material")
    tool.say(outside=str(tmp_path / "mine/keys.p12"))
    with signing_deveco.home() as home:
        _sign_in(tool, home)
        with pytest.raises(Refused):
            signing_deveco.make(tool.program, home, None)
    assert signing.state() is None and sorted(p.name for p in (tmp_path / "mine").iterdir()) == ["keys.p12", "material"]


OPENERS = {"linux": ["xdg-open", "{url}"], "macos": ["open", "{url}"], "windows": ["cmd", "/c", "start", '""', "{cmd}"],
           "another call": ["cmd", "/c", "echo", "{url}"]}
ASKS = """import { spawn } from "child_process";
const [command, ...args] = JSON.parse(process.argv[2]);
const opener = spawn(command, args, { stdio: "ignore", shell: false, windowsHide: true });
opener.on("error", (e) => { console.log("Failed to open browser " + e.code); process.exit(1); });
opener.on("close", (code) => process.exit(code));
"""


@pytest.mark.parametrize("system", OPENERS)
def test_the_tools_request_for_the_browser_comes_to_harmonify_on_every_system(system, tmp_path, tool):
    """The script harmonify loads into the tool hands each system's browser request to harmonify; the opener never runs."""
    node = host.which("node")
    if node is None or subprocess.run([str(node), signing_deveco.deveco_cli.PATIENT, "-e", ""], capture_output=True,
                                      timeout=60).returncode:
        pytest.skip("needs a Node.js that knows the option harmonify starts the tool with (22.1 or newer)")
    url = "https://cn.devecostudio.huawei.com/console/DevEcoIDE/apply?port=1&appid=1009&code=c0de"
    asks = [part.format(url=url, cmd=url.replace("&", "^&")) for part in OPENERS[system]]
    (tmp_path / "asks.mjs").write_text(ASKS, encoding="utf-8")
    opened = []
    with signing_deveco.home() as home:
        with signing_deveco.SignIn([str(node), str(tmp_path / "asks.mjs"), json.dumps(asks)], home, opened.append) as s:
            if system == "another call":  # anything else the tool starts runs as it is: no page is opened for it
                _ended(s.process)
                with contextlib.suppress(Refused):  # there is no cmd outside Windows
                    s.poll()
                assert opened == []
                return
            assert select.select([s], [], [], 60)[0]
            _ended(s.process)
            assert s.poll() is True and opened == [url]
    if system == "linux":  # harmonify gone: the tool hears that its opener failed, as with no browser
        gone = subprocess.run([str(node), "--require", str(signing_deveco.OPENER), str(tmp_path / "asks.mjs"),
                               json.dumps(asks)], env=os.environ | {signing_deveco.LINK: "1:word"}, timeout=60)
        assert gone.returncode == 1


def test_only_the_tool_can_have_a_page_opened(tool, monkeypatch):
    """Only the tool, with this sign-in's word, can have a page opened, and its address is opened whole."""
    monkeypatch.setattr(signing_deveco, "READ", 16)
    with signing_deveco.home() as home:
        whole = _sign_in(tool, home)
    assert len(whole) == 1 and whole[0].endswith("&appid=1009&code=c0de")
    tool.say(login="Login failed")
    opened = []
    with signing_deveco.home() as home, signing_deveco.SignIn(tool.program, home, opened.append) as s:
        server = socket.socket(fileno=s.fileno())  # looked at, then let go: it stays the sign-in's
        port = server.getsockname()[1]
        server.detach()
        with socket.create_connection(("127.0.0.1", port), 60) as other:
            other.sendall(b"a-guess\nhttps://elsewhere.example/sign-in\n")
        _ended(s.process)
        with pytest.raises(Refused):
            s.poll()
    assert opened == []


def test_a_sign_in_the_tool_refuses_says_why(tool):
    for said, reason in (("Login failed: this service is not available in your region", "region"),
                         ("Error: Login failed", "signed_out"),  # seen for real: nobody signed in for ten minutes
                         # seen for real on Windows: the tool colours its lines, and its notice after them
                         ("\x1b[31mA refusal nobody has seen yet\x1b[39m\n\x1b[33mNew cli version 9 available\x1b[39m",
                          "other")):
        tool.say(login=said)
        with signing_deveco.home() as home, signing_deveco.SignIn(tool.program, home, lambda url: None) as s:
            _ended(s.process)
            with pytest.raises(Refused) as e:
                s.poll()
        assert e.value.reason == reason and "\x1b" not in e.value.said and not e.value.said.startswith("New cli")


def test_a_proxy_without_a_login_reaches_the_tool_with_a_user_name(tool):
    """DevEco CLI 1.3.12 fails behind a proxy that asks no login unless the address carries a user name, so it gets one."""
    config.set_value("proxy", "http://proxy.example:3128")
    network.forget()
    try:
        tool.say(login="Login failed")
        with signing_deveco.home() as home, signing_deveco.SignIn(tool.program, home, lambda url: None) as s:
            _ended(s.process)
            with pytest.raises(Refused):
                s.poll()
        assert (tool.bank / "proxy").read_text() == "http://harmonify@proxy.example:3128"
    finally:
        network.forget()


def test_making_without_a_sign_in_is_refused_as_signed_out(tool):
    with signing_deveco.home() as home, pytest.raises(Refused) as e:
        signing_deveco.make(tool.program, home, None)
    assert e.value.reason == "signed_out"


@pytest.mark.skipif(os.name == "nt", reason="the lock the stand-in holds is POSIX's; a job ends the tool on Windows")
def test_leaving_the_sign_in_stops_the_tool(tool):
    """Leaving the sign-in stops the tool's program too, also when its starter ended by itself."""
    for starter_ends in (False, *([True] if hasattr(os, "waitid") else [])):  # seen ended, not yet waited for
        tool.say(starter_ends=starter_ends)
        with signing_deveco.home() as home:
            with signing_deveco.SignIn(tool.program, home, lambda url: None) as s:
                assert select.select([s], [], [], 60)[0]  # the program asked for the browser: it holds its lock
                if starter_ends:
                    _ended(s.process)
                    assert s.poll() is True
                    with open(tool.bank / "alive") as alive:
                        fcntl.flock(alive, fcntl.LOCK_EX)  # free only once that program is gone (waits meanwhile)
            assert s.process.poll() is not None
            with open(tool.bank / "alive") as alive:
                fcntl.flock(alive, fcntl.LOCK_EX)


@pytest.mark.skipif(os.name == "nt", reason="POSIX signals; on Windows the tool's job ends with harmonify")
def test_a_closed_terminal_ends_the_tool_and_takes_its_home_along(tool, monkeypatch):
    """A closed terminal during the sign-in ends the tool and deletes its home; the second signal cuts nothing short."""
    stop = signing_deveco._stop
    monkeypatch.setattr(signing_deveco, "_stop", lambda *a: (os.kill(os.getpid(), signal.SIGHUP), stop(*a)))
    with pytest.raises(KeyboardInterrupt):
        with signing_deveco.home() as home, signing_deveco.SignIn(tool.program, home, lambda url: None) as s:
            assert select.select([s], [], [], 60)[0]  # the program asked for the browser: it holds its lock
            os.kill(os.getpid(), signal.SIGHUP)
            s.process.wait(60)  # never reached: the signal ends the flow here
    with open(tool.bank / "alive") as alive:
        fcntl.flock(alive, fcntl.LOCK_EX)  # free only once that program is gone
    assert not home.exists() and signal.getsignal(signal.SIGHUP) == signal.SIG_DFL



@pytest.fixture
def flow(tool, monkeypatch):
    """make_signing_files with the stand-in installed, a phone plugged in, a yes to its question, and a customer who
    signs in as soon as the page opens. What was asked, opened and said."""
    seen = type("Seen", (), {"asked": [], "opened": []})

    def wait(prompt, poll, **k):
        assert select.select([poll.__self__], [], [], 60)[0]
        assert poll() is None
        _browser(k["hints"](0)[1])  # the link the screen shows
        _ended(poll.__self__.process)
        return poll()

    monkeypatch.setattr(deveco_cli, "installed", lambda: tuple(tool.program))
    monkeypatch.setattr(signing_flow, "harmony_phone", lambda wait=False, provider=None: ("HM1", UDID))
    monkeypatch.setattr(terminal, "menu", lambda question, options, **k: seen.asked.append(k) or 0)
    monkeypatch.setattr(terminal, "open_link", lambda url: seen.opened.append(url))
    monkeypatch.setattr(terminal, "wait", wait)
    return seen


def test_the_flow_asks_first_and_keeps_one_profile_for_all_apps(signing_tool, flow, capsys, monkeypatch):
    tool = signing_tool
    tool.profile_for("com.acme.shop")
    config.set_value("profile_mode", "per_app")
    assert signing_flow.make_signing_files() is None  # said, and nothing asked, opened or switched
    assert t("signing.auto.per_app") in capsys.readouterr().out and not flow.asked and signing.mode() == "per_app"
    config.set_value("profile_mode", "shared")
    # `harmonify config signing_files`, "Make them for me": the profile came with the key, so nothing more is asked
    asked = flow.asked
    monkeypatch.setattr(terminal, "menu", lambda title, options, **k: asked.append(k) or 0)
    monkeypatch.setattr(signing_flow, "pick_mode", lambda: pytest.fail("asked for the profile mode"))
    monkeypatch.setattr(signing_flow, "give_profile", lambda *a, **k: pytest.fail("asked for a profile file"))
    tool.profile_for("com.example.harmonify")
    signing_flow.config_flow()
    assert signing.ready({}).choice.bundle == "com.example.harmonify"
    assert signing_flow._own_keys() == []  # made again when needed, never offered as a key store of the customer's
    key, profile = signing_flow.make_signing_files("com.acme.shop")  # the bundle name a migration recorded
    assert any(signing_deveco.PRIVACY in line for q in flow.asked for line in q.get("warn", ()))  # said before anything opens
    assert len(flow.opened) == 2 and flow.opened[1].startswith("https://cn.devecostudio.huawei.com/")
    assert t("signing.saved", bundle="com.acme.shop") in capsys.readouterr().out
    assert signing.ready({}).choice.as_run()["signing"] == {"key": key.kid, "profile": profile.pid, "auto": True}
    with pytest.raises(config.ConfigError) as e:  # not known to work with files made this way: stays off
        config.set_value("profile_mode", "per_app")
    assert e.value.key == "config.profile_mode.auto"
    again = signing_flow.make_signing_files()  # a new phone, later: the apps migrated so far keep their bundle name
    assert again is not None and again[1].bundle == "com.acme.shop"
    assert len(flow.opened) == 3  # one sign-in each: none is kept between them
    # the password store fails as the files are saved: said, and the files in use stay the ones signed with
    before = signing.state()
    monkeypatch.setattr(secret_store, "put", lambda name, value: (_ for _ in ()).throw(secret_store.SecretStoreError("locked")))
    # (the same files again: saving them is where the store is asked)
    assert signing_flow.make_signing_files() is None and signing.state() == before
    assert t("secrets.fail", store=doctor._store()) in capsys.readouterr().out


def test_the_flow_says_a_refusal_in_plain_words_and_a_no_starts_nothing(tool, flow, monkeypatch, capsys):
    tool.say(generate=REAL_NAME)
    assert signing_flow.make_signing_files() is None
    assert t("signing.auto.refused.identity") in capsys.readouterr().out and signing.state() is None
    # the tool's own words for a refusal harmonify doesn't know: on the screen, and never on stderr, which a
    # migration's screen writes into its log (they may name the account). A phone the caller already has (install
    # --device, a pause's) is the one used: no listing of the confirmed phones, which may leave it out
    tool.say(generate="request failed for team 4600-EXAMPLE")
    monkeypatch.setattr(signing_flow, "harmony_phone", lambda wait=False, provider=None: pytest.fail("looked for another phone"))
    assert signing_flow.make_signing_files(phone=("HM9", UDID)) is None
    said = capsys.readouterr()
    assert "4600-EXAMPLE" in said.out and "4600-EXAMPLE" not in said.err
    monkeypatch.setattr(terminal, "menu", lambda question, options, **k: 1)
    monkeypatch.setattr(signing_deveco, "SignIn", lambda *a: pytest.fail("the sign-in started without a yes"))
    assert signing_flow.make_signing_files() is None
    # no usable password store: said before anything is asked, downloaded or made in the account
    monkeypatch.setattr(terminal, "menu", lambda *a, **k: pytest.fail("asked though the files couldn't be kept"))
    monkeypatch.setattr(deveco_cli, "install", lambda: pytest.fail("downloaded though nothing could be made"))
    monkeypatch.setattr(secret_store, "available", lambda: "locked")
    assert signing_flow.make_signing_files() is None and t("secrets.fail", store=doctor._store()) in capsys.readouterr().out
    # no HarmonyOS tools yet (seen for real: a 150 MB download, then an endless wait for a phone): said the same way
    monkeypatch.setattr(secret_store, "available", lambda: None)
    monkeypatch.setattr(deveco_cli, "installed", lambda: None)
    monkeypatch.setattr(config, "harmonyos_tools_dir", lambda: (_ for _ in ()).throw(config.ConfigError("no tools here")))
    assert signing_flow.make_signing_files() is None and "no tools here" in capsys.readouterr().out
