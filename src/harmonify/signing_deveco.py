"""Debug signing files made through Huawei's DevEco CLI: the customer signs in with their Huawei ID in the
browser, and the tool's `signature generate` makes a key store, its certificate and a profile for one bundle name
and the phones plugged in. Huawei's service makes them only for identity-verified accounts in mainland China, Hong
Kong and Macau: the tool refuses the rest itself, and `Refused` keeps its reason.

The tool gets a home of its own inside harmonify's signing folder (`home`), so its sign-in, its keys and the files
it makes never land in the customer's home and no AI command can read them. That home is deleted when the flow ends,
and the sign-in with it. What the tool writes after it made the files is read from its code (1.3.12), not seen in a
real run."""

from __future__ import annotations

import contextlib
import hmac
import os
import re
import secrets
import shutil
import signal
import socket
import subprocess
import threading
import time
from collections.abc import Callable, Iterator, Sequence
from pathlib import Path
from urllib.parse import urlsplit

import psutil

from harmonify import config, signing, signing_material
from harmonify.toolchain import deveco_cli, json5, paths

PRIVACY = "https://legal.cloud.huawei.com/terms/scope/huawei/deveco-cli/privacy-statement.htm"  # signing in accepts it
MAKE_SECONDS = 300  # DevEco Studio's own takes seconds; no key is read meanwhile
NAME = "deveco-cli-debug"  # the saved copies' file name
READ = 8192  # bytes taken at a time from what OPENER sends
LINK = "HARMONIFY_SIGN_IN_LINK"  # where OPENER sends the sign-in address: harmonify's port and this sign-in's word
OPENER = Path(__file__).with_name("signing_deveco_opener.js")
COLOUR = re.compile(r"\x1b\[[0-9;]*m")
NOTICES = ("New cli version", "New docs version")  # printed after any answer, whatever its settings say
# the tool's own words (its English texts and AppGallery Connect's error codes), most telling first
REASONS = (
    ("real-name verification", "identity"),
    ("Non-China accounts", "region"), ("registered in Chinese mainland", "region"),
    ("not available in your region", "region"),
    ("auth login", "signed_out"), ("login again", "signed_out"),
    ("missing devices", "no_phone"), ("Unable to detect devices", "no_phone"),
    ("205389872", "certificates"), ("205389859", "phones"), ("205389938", "profiles"), ("205389904", "not_developer"),
    ("Network connection failed", "network"), ("Check the network connection", "network"),
    ("Login failed", "signed_out"),  # its words for a sign-in nobody finished in its ten minutes (seen for real)
)


class Refused(Exception):
    """DevEco CLI couldn't sign in or make the files. `reason`: one of REASONS' words, else "other"; `said`: the
    tool's own last line (untrusted text: shown through printable)."""

    def __init__(self, output: str, reason: str = ""):
        output = COLOUR.sub("", output)  # the tool colours its lines on Windows, also into a file (seen for real)
        lines = [line.strip() for line in output.splitlines() if line.strip() and not line.startswith(NOTICES)]
        self.said = lines[-1] if lines else ""
        self.reason = reason or next((found for words, found in REASONS if words in output), "other")
        super().__init__(self.said or self.reason)


@contextlib.contextmanager
def _ending() -> Iterator[None]:
    """A closed terminal window or a polite kill would end harmonify at once: the tool left waiting for a sign-in and
    its home, soon with that sign-in, left on disk. Meanwhile the first of them ends the flow as Ctrl+C does, and
    any after it is ignored, so none cuts the clean-up short. Not where the command has its own way (a migration's
    stop), nor outside the main thread."""
    old: dict[int, object] = {}

    def end(*_: object) -> None:
        for sig in old:  # a closed window sends SIGHUP twice (the shell's, then the kernel's): the second does nothing
            signal.signal(sig, lambda *_: None)  # never SIG_IGN, which a program started meanwhile would keep
        raise KeyboardInterrupt

    try:
        if threading.current_thread() is threading.main_thread():
            for name in ("SIGTERM", "SIGHUP"):  # SIGHUP: POSIX only
                if (sig := getattr(signal, name, None)) is not None and signal.getsignal(sig) == signal.SIG_DFL:
                    old[sig] = signal.SIG_DFL  # noted first: a signal between the two lines still finds it restored
                    signal.signal(sig, end)
        yield
    finally:
        for sig, handler in old.items():
            signal.signal(sig, handler)  # type: ignore[arg-type]


@contextlib.contextmanager
def home() -> Iterator[Path]:
    """The tool's home for one flow: private, in the signing folder, deleted at the end, also when the terminal is
    closed meanwhile (_ending, which lasts until the home is gone). After a hard kill: by the sweep of the signing
    folder's leftovers."""
    with _ending(), signing.hap_dir() as folder:
        yield folder


def _with_login(proxy: str) -> str:
    """`proxy` with a user name when it has none. DevEco CLI 1.3.12 fails every request after the sign-in through a
    proxy without a login ("Invalid proxy authorization": it hands its HTTP library an empty user name and
    password, seen for real). A proxy that asks for no login takes a made-up name."""
    parts = urlsplit(proxy)
    return proxy if parts.username or not parts.hostname else proxy.replace("://", "://harmonify@", 1)


def _env(home: Path) -> dict[str, str]:
    """The tool's environment: the names any program harmonify starts may inherit (never the customer's API keys),
    its home and data folder in `home`, harmonify's HarmonyOS tools and Java, the proxy and harmonify's
    certificates, no usage reports and no update of itself, and more time to connect (deveco_cli.PATIENT). It asks
    for Command Line Tools 26 and was seen to work with 6.1.1.280, so that check is off. It takes each kind of tools
    folder under its own name and refuses the other's ("unable to initialize toolchain"); DevEco Studio's on
    macOS with or without the app's Contents, and it makes the key with DevEco Studio's own Java, not JAVA_HOME's."""
    from harmonify.system import env as system_env, network

    jdk, tools = config.java_home(), config.harmonyos_tools_dir()
    kind = "STUDIO" if paths.layout(tools) == "deveco" else "CLT"
    env = network.child_env(system_env.allowed())
    env |= {name: _with_login(env[name]) for name in ("HTTPS_PROXY", "HTTP_PROXY") if env.get(name)}
    return env | {
        "HOME": str(home), "USERPROFILE": str(home), "APPDATA": str(home / "AppData/Roaming"),
        "LOCALAPPDATA": str(home / "AppData/Local"), "DEVECO_CLI_DATA_DIR": str(home / "data"),
        "DEVECO_CLI_DISABLE_TELEMETRY": "1", "DEVECO_CLI_DISABLE_UPDATE": "1", "DEVECO_CLI_SKIP_VERSION_CHECK": "1",
        f"DEVECO_CLI_{kind}_PATH": str(tools), "JAVA_HOME": str(jdk),
        "PATH": os.pathsep.join([str(paths.java(jdk).parent), os.environ.get("PATH", os.defpath)]),
        "NODE_OPTIONS": deveco_cli.PATIENT,
    }


def _start(argv: list[str], cwd: Path, env: dict[str, str], **io: object) -> tuple[subprocess.Popen, int | None]:
    """The tool, started so that all of it can be stopped: its starter runs the real program as a child of its own.
    Windows: in a job (returned). Elsewhere: in a process group of its own, so the terminal's Ctrl+C reaches
    harmonify alone, which stops it."""
    if os.name == "nt":
        from harmonify.system import jobs, win32

        job = win32.job()
        try:
            return jobs._popen(job, argv, cwd=cwd, env=env, stdin=subprocess.DEVNULL, **io), job
        except BaseException:
            win32.close(job)
            raise
    return subprocess.Popen(argv, cwd=cwd, env=env, stdin=subprocess.DEVNULL, start_new_session=True,
                            **io), None  # type: ignore[call-overload]


def _stop(process: subprocess.Popen, job: int | None) -> None:
    """Ends the starter and the program it started: nothing of the tool runs once this returns."""
    if job is not None:
        from harmonify.system import jobs

        jobs._end(job)
    elif process.returncode is None:  # not waited for yet, so its number is still its group's: never another's
        # nobody left to signal but the ended starter: no such group on Linux, "not permitted" on macOS
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(process.pid, signal.SIGKILL)
    process.wait()


def _ended(process: subprocess.Popen, job: int | None) -> int | None:
    """The starter's exit code once it ended, None while it runs. Linux and macOS: seen without waiting for it, so
    its group still has its number and whatever it left running is ended first (_stop)."""
    if job is None and process.returncode is None:
        try:
            ended = psutil.Process(process.pid).status() == psutil.STATUS_ZOMBIE
        except psutil.Error:  # not to be seen: nothing is signalled by a number that may not be its own
            return process.poll()
        if not ended:
            return None
        _stop(process, None)
    return process.poll()


class SignIn:
    """DevEco CLI's browser sign-in, under way in `home` (the tool gives it ten minutes). The tool's request for the
    browser comes to harmonify, which opens the page itself through `opened`: a browser the tool started would have
    the tool's home, not the customer's, and on Windows would end with it. OPENER, loaded into the tool, sends the
    address to a port on this computer with a word only this sign-in knows, so no other program can have a page
    opened."""

    def __init__(self, program: Sequence[str], home: Path, opened: Callable[[str], object]):
        self.opened, self._log, self._word = opened, home / "sign-in.log", secrets.token_urlsafe(16)
        self._server = socket.socket()
        self._server.bind(("127.0.0.1", 0))
        self._server.listen(1)
        self._server.setblocking(False)
        # NODE_OPTIONS takes a quoted path, a backslash before each quote and backslash in it
        script = OPENER.as_posix().replace("\\", "\\\\").replace('"', '\\"')
        env = _env(home)
        env |= {LINK: f"{self._server.getsockname()[1]}:{self._word}",
                "NODE_OPTIONS": f'{env["NODE_OPTIONS"]} --require "{script}"'}
        try:
            with open(self._log, "wb") as out:
                self.process, self._job = _start([*program, "auth", "login", "--no-prompt"], home, env, stdout=out,
                                                 stderr=subprocess.STDOUT)
        except BaseException:
            self._server.close()
            raise

    def fileno(self) -> int:
        """Readable once the tool asked for the browser."""
        return self._server.fileno()

    def _asked(self) -> str:
        """The address the tool asked the browser for since the last look; "" for none, or one not from the tool."""
        try:
            sender, _ = self._server.accept()
        except OSError:  # nobody yet
            return ""
        said, until = b"", time.monotonic() + 1  # a program without the word holds the screen for a second at most
        with sender:
            while said.count(b"\n") < 2:  # the word's line, then the address's: never half an address
                if (left := until - time.monotonic()) <= 0 or len(said) >= 8192:
                    return ""
                sender.settimeout(left)
                try:
                    part = sender.recv(READ)
                except OSError:
                    return ""
                if not part:
                    return ""
                said += part
        word, _, url = said.decode(errors="replace").partition("\n")
        url = url.strip()
        return url if hmac.compare_digest(word.encode(), self._word.encode()) and url.startswith("https://") else ""

    def poll(self) -> bool | None:
        """None while the tool waits for the browser (an address it asked for is opened); True once signed in.
        Raises Refused with the tool's reason."""
        if url := self._asked():
            self.opened(url)
        if (code := _ended(self.process, self._job)) is None:
            return None
        if code == 0:
            return True
        raise Refused(self._log.read_text(encoding="utf-8", errors="replace"))

    def __enter__(self) -> SignIn:
        return self

    def __exit__(self, *exc: object) -> None:
        _stop(self.process, self._job)
        self._server.close()


def _run(argv: list[str], cwd: Path, env: dict[str, str], timeout: float) -> tuple[int, str]:
    """The tool run to its end: its exit code and what it printed. Whatever ends the wait (its limit, Ctrl+C), the
    tool is stopped first."""
    process, job = _start(argv, cwd, env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, encoding="utf-8",
                          errors="replace")
    with process:  # its pipe closed on every path
        try:
            output, _ = process.communicate(timeout=timeout)
            return process.returncode, output
        except subprocess.TimeoutExpired:
            return 124, "Network connection failed: DevEco CLI gave no answer in time"
        finally:
            _stop(process, job)


def make(program: Sequence[str], home: Path, bundle: str | None, udid: str = "") -> tuple[signing.Key, signing.Profile]:
    """New signing files for `bundle` (the app template's own name when None) and the phones plugged in, made by the
    tool signed in in `home`, then saved in harmonify's signing folder with their passwords and made the defaults.
    Raises Refused (the tool's reason; "no_phone" too when the profile leaves out `udid`, the phone they were made
    for), signing.SigningSetupError (files that don't pass harmonify's checks) or secret_store.SecretStoreError; the
    defaults stay as they were then."""
    from harmonify.migration import scaffold
    from harmonify.toolchain import huawei

    project = home / "project"
    if project.exists():
        shutil.rmtree(project)
    shutil.copytree(huawei.TEMPLATE, project)
    app = project / "AppScope/app.json5"
    app.write_text(scaffold.set_bundle(app.read_text(encoding="utf-8"), bundle or scaffold.TEMPLATE_NAME),
                   encoding="utf-8")
    code, output = _run([*program, "signature", "generate"], project, _env(home), MAKE_SECONDS)
    if code:
        raise Refused(output)
    material = json5.signing_material((project / "build-profile.json5").read_text(encoding="utf-8")) or {}
    try:
        store, cert, profile = (Path(material[k]) for k in ("storeFile", "certpath", "profile"))
        if not all(p.resolve().is_relative_to(home.resolve()) for p in (store, cert, profile)):
            raise ValueError("files outside the tool's home")
        store_pwd, key_pwd = (signing_material.decrypt(store.parent, material[k])
                              for k in ("storePassword", "keyPassword"))
        alias = material["keyAlias"]
        # copies under names a customer can read (the tool's are `default_project_<hash>=.p12`): config, doctor and
        # an export show them. Copies, not moves: a scanner may still hold a file the tool just wrote (Windows)
        named = [path.with_name(NAME + path.suffix) for path in (store, cert, profile)]
        for path, to in zip((store, cert, profile), named):
            shutil.copyfile(path, to)
        store, cert, profile = named
    except (KeyError, ValueError, OSError) as e:  # not what 1.3.12 writes: said as the tool's failure, never guessed at
        raise Refused(f"DevEco CLI's signing config couldn't be read ({type(e).__name__})") from None
    key = signing.save_key(store, alias, cert, key_pwd, store_pwd, auto=True)
    saved = signing.save_profile(profile, key)
    if udid and udid not in saved.udids:  # never the default: the files in use, which may list other phones, stay
        raise Refused("The profile DevEco CLI made doesn't list this phone", "no_phone")
    signing.set_defaults(key.kid, saved.pid)
    return key, saved
