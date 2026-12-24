"""Sign and install a HarmonyOS app (HAP) on a phone: the one installer the relay and harmonify's own final install
share. It knows no queue and no pause: each caller maps the `Outcome`'s `why` to its own reaction."""

from __future__ import annotations

import contextlib
import errno
import hashlib
import math
import os
import shutil
import stat
import subprocess
import threading
from collections.abc import Callable
from pathlib import Path
from typing import NamedTuple

from harmonify import config, signing
from harmonify.agent.hmfy import guards
from harmonify.agent.hmfy.locks import lock
from harmonify.agent.hmfy.settings import hdc_cmd, sh
from harmonify.devices import matching, phone_state
from harmonify.messages import Key, t
from harmonify.migration import installs
from harmonify.signing import Choice, Signer, Trouble, hap_bundle, hap_dir, sign
from harmonify.system import files
from harmonify.toolchain.baseline import Baseline

MARKERS = ("[fail]", "install failed", "installation failed", "failed to install", "not_trusted")
# not a trusted app source (profile, device ID or certificate); bad pkcs7; the phone's UDID not in the profile (the
# check before the install couldn't tell: a device ID harmonify couldn't read, or no check)
NOT_LISTED = "9568423"
SIGNING_CODES = ("9568322", "9568257", NOT_LISTED)
STORAGE = ("9568288", "insufficient disk memory")  # bm's "install failed due to insufficient disk memory"
# the phone refuses what the project's own files say, whatever the phone's state (Huawei's bm tool guide): a permission
# the profile lacks; a module.json5 or app.json5 it can't take; data proxies; the device types, system capabilities
# and process isolation; the modules; native libraries for another processor
PROJECT_CODES = ("9568289", "9568259", "9568340", "9568341", "9568342", "9568344", "9568345", "9568315", "9568316",
                 "9568304", "9568413", "9568287", "9568305", "9568333", "9568334", "9568317", "9568347", "9568348", "9568407",
                 "9568409")
UNREADABLE = "the built .hap can't be read (not a valid app package): build again"
SIGN_FAILED = "signing failed (harmonify's signing setup, not the app): "
NO_ROOM = "the app is too big for the folder harmonify signs it in, which is full"
# a plain zip's 4 GiB, less room for the signature: hap-sign-tool and zipalign refuse zip64
MAX_HAP = MAX_APK = (4 << 30) - (64 << 20)
INSTALL_COPIES = 2  # of the HAP, at once: the private unsigned one and the signed one
AS_UPDATE_COPIES = 4  # the build and its lower version kept, beside one install's two


# a fresh install that couldn't uninstall first; {command}: the hmfy command the agent ran
NOT_CLEARED = ("The app's data was NOT cleared: harmonify uninstalls first only a copy it can prove it installed, so it "
               "installed over the one on the phone and kept its data, which may be the phone owner's. This was no "
               "first start: close rows that need one with "
               'hmfy verdict <id> "blocked: tool: {command}: the app\'s data could not be cleared"')


class Outcome(NamedTuple):
    """`why` is "not_ours", "storage", "missing" (the phone didn't answer), "signing", "project" (what the project's
    files say, for the AI to change) or "other". `replaced` and
    `removed` are set on a failure too when the uninstall happened before it: the app is gone though the install
    failed."""

    ok: bool
    text: str
    why: str = ""
    trouble: Trouble | None = None
    replaced: bool = False  # installed over (or in place of) an app harmonify didn't install
    removed: bool = False  # uninstalled for the replace (its data deleted)
    new: bool = False  # it went in where the app wasn't (none there, or uninstalled first): its permissions reset
    sha256: str = ""  # of the private unsigned copy that was checked, signed and installed


def install_refusal(printed: str) -> str | None:
    """hdc can exit 0 on a failed install: judge from what it prints."""
    if not any(m in printed.lower() for m in MARKERS):
        return None
    return (printed.rpartition("msg:")[2].strip() or printed.strip())[:300]


def size_text(n: int, down: bool = False) -> str:
    """"2 GB", "2.3 GB" or "900 MB", rounded up, or `down` for a limit: a file over a limit never reads as it."""
    r = math.floor if down else math.ceil
    return f"{r(n * 10 / (1 << 30)) / 10:g} GB" if n >= 1 << 30 else f"{r(n / (1 << 20))} MB"


def copy_refused(e: OSError, folder: Path) -> str:
    """Why a HAP's copy failed, for the agent: never "build again" for a full folder or a HAP over the limit, the same
    build fails again."""
    if e.errno == errno.EFBIG:
        return f"the built .hap is too big for harmonify to install: {e.strerror}"
    return f"{NO_ROOM} ({folder})" if e.errno in files.NO_SPACE else f"{UNREADABLE} ({e})"


def copy_regular(src: Path, dst: Path, root: Path | None = None, limit: int = MAX_HAP, copies: int = 1) -> None:
    """Copies a regular file of at most `limit` bytes without following a symlink at `src` (one swapped in after it
    was resolved) or, with `root`, any folder between `root` and `src`. `copies`: how many of this size the caller
    will hold in `dst`'s folder; too little free space for them is ENOSPC before anything is written."""
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)
    # NONBLOCK: a FIFO can't hang; BINARY: Windows copies the bytes as they are
    fd = files.open_beneath(root, src.relative_to(root), flags) if root is not None else os.open(src, flags)
    with os.fdopen(fd, "rb") as f:
        st = os.fstat(f.fileno())
        if not stat.S_ISREG(st.st_mode):
            raise OSError(f"not a regular file: {src.name}")
        if st.st_size > limit:
            raise OSError(errno.EFBIG, f"{src.name} is over {size_text(limit, down=True)}")
        if st.st_size * copies > shutil.disk_usage(dst.parent).free:
            raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC), dst.name)
        # never through a link at `dst` or its folder
        with open(dst, "wb", opener=lambda p, fl: files.open_in(dst.parent, dst.name, fl)) as out:
            shutil.copyfileobj(f, out)


def run_hdc(serial: str, *args: str) -> str:
    """hdc's output for one command on the phone `serial`; a timeout or a missing hdc as a [Fail] line."""
    try:
        r = sh([*hdc_cmd(), "-t", serial, *args], timeout=600)  # per call: the server may change
    except subprocess.TimeoutExpired:
        return f"[Fail]hdc {args[0]} timed out"
    except OSError as e:
        return f"[Fail]hdc couldn't run: {e}"
    return r.stdout + r.stderr


def updated(hdc: Callable[..., str], bundle: str) -> str:
    """The phone's update time of `bundle`; "" when it can't be read."""
    return phone_state.parse_updated("harmonyos", hdc("shell", "bm", "dump", "-n", bundle))


def on_phone(serial: str, bundle: str) -> bool | None:
    """Whether the phone's app list holds `bundle`; None when the list can't be read."""
    lines = [line.strip() for line in run_hdc(serial, "shell", "bm", "dump", "-a").splitlines()]
    return bundle in lines if any(line.startswith("ID: ") for line in lines) else None


def migration_phone(serial: str, kind: str = "harmonyos") -> bool:
    """`serial` is a migration phone confirmed with a question that said: on HarmonyOS, an app with the bundle name
    that harmonify can't prove its own is replaced without asking; on Android, the original app is uninstalled with
    its data before harmonify installs it. One confirmed with older wording is still asked first."""
    try:
        n = config.phone_wordings()[kind].get(serial, 0)
    except config.ConfigError:
        return False
    return n >= config.PHONE_WORDING


def replaced_line(serial: str, bundle: str, removed: bool) -> str:
    """The live screen's notice for a migration phone's replace: its data deleted (`removed`) or kept."""
    kind = Key("device.kind.harmonyos")
    if removed:
        return t("replace.replaced", app=bundle, kind=kind, serial=serial)
    return t("replace.replaced_kept", app=bundle, kind=kind, serial=serial)


def uninstall(hdc: Callable[..., str], bundle: str) -> bool:
    """Uninstalls `bundle`; True when hdc says it worked (its documented "uninstall bundle successfully") or, when its
    output doesn't say (a link dropped mid-reply), the phone's app list no longer holds it."""
    if "uninstall bundle successfully" in hdc("uninstall", bundle).lower():
        return True
    lines = [line.strip() for line in hdc("shell", "bm", "dump", "-a").splitlines()]
    return any(line.startswith("ID: ") for line in lines) and bundle not in lines


def doomed(choice: Choice | None, serial: str) -> Trouble | None:
    """The signing files' problem for this phone, from the stored facts (no Java, no password): a signing that
    can't install is never tried."""
    if choice is None:
        return None
    key, profile = signing.key_facts(choice.kid), signing.saved_profile(choice.pid)
    if key is None or profile is None:
        return Trouble("files_missing")
    troubles = signing.quick_check(key, profile, matching.udid(serial) or None)
    return Trouble(troubles[0].problem, troubles[0].details | {"serial": serial}) if troubles else None


def install(hap: Path, *, root: Path, signer: Signer, bundle: str, serial: str, lock_path: Path,
            hdc: Callable[..., str] | None = None, stop: threading.Event | None = None, choice: Choice | None = None,
            request: str = "install", lock_wait: float = 600, log: Callable[[str], None] = lambda s: None,
            replace_ok: bool = False, migration: str = "", seen: str | None = None,
            held_to: Baseline = Baseline()) -> Outcome:
    """Signs the unsigned `hap` and installs it on the phone `serial`, under its lock. Everything after the copy reads
    one private copy out of the agent's reach, so a HAP swapped during the lock wait (can be minutes) can't change
    what is checked, signed and installed. An app on the phone is uninstalled only when the installs index proves it
    harmonify's, or on the user's yes (`replace_ok`, valid while the update time still matches `seen`)."""
    hdc = hdc or (lambda *args: run_hdc(serial, *args))
    with contextlib.ExitStack() as stack:
        try:
            d = stack.enter_context(hap_dir())
        except OSError as e:
            if e.errno not in files.NO_SPACE:
                raise
            return Outcome(False, copy_refused(e, signing.signing_dir() / signing.HAPS), "other")
        unsigned = d / "unsigned.hap"
        try:
            copy_regular(hap, unsigned, root, copies=INSTALL_COPIES)
        except OSError as e:
            return Outcome(False, copy_refused(e, d.parent), "other")
        old = hap_bundle(unsigned)
        if old is None:
            return Outcome(False, UNREADABLE, "other")
        if (level := held_to.min_api) is not None and guards.hap_min_api(unsigned) != level:  # the build's level
            return Outcome(False, f"the app's lowest version must stay API {level}: restore "
                                  f"{guards.level_text(level)} in migrated/build-profile.json5, "
                                  "then build again", "project")
        if old != bundle:
            return Outcome(False, f"the app's bundle name must be {bundle} (it comes from the signing profile): "
                                  f"replace {old} with {bundle} everywhere in migrated/ (e.g. AppScope/app.json5, "
                                  "module.json5, utd.json5, shortcut files), then build again", "project")
        try:
            with lock(lock_path, "install", wait=lock_wait, stop=stop):
                out = _install(request, unsigned, d / "signed.hap", signer, bundle, serial, hdc, choice, log,
                               replace_ok, migration, seen)
                with open(unsigned, "rb") as f:  # up to MAX_HAP: never held whole in memory
                    return out._replace(sha256=hashlib.file_digest(f, "sha256").hexdigest())
        except SystemExit as e:  # the lock's BUSY or "stopping"
            return Outcome(False, str(e.code), "other")


def _out_of_room(unsigned: Path, signed: Path) -> bool:
    """The signing tool failed: whether its folder, without what it left, may lack room for the signed HAP, the
    unsigned one plus its signature and code hashes (tens of KB on a small HAP)."""
    signed.unlink(missing_ok=True)
    size = unsigned.stat().st_size
    return shutil.disk_usage(signed.parent).free < size + size // 8 + (1 << 20)


def _install(request: str, unsigned: Path, signed: Path, signer: Signer, bundle: str, serial: str,
             hdc: Callable[..., str], choice: Choice | None, log: Callable[[str], None],
             replace_ok: bool = False, migration: str = "", seen: str | None = None) -> Outcome:
    if (trouble := doomed(choice, serial)) is not None:
        return Outcome(False, SIGN_FAILED + trouble.problem.replace("_", " "), "signing", trouble)
    listing = hdc("shell", "bm", "dump", "-a")
    lines = [line.strip() for line in listing.splitlines()]
    if not any(line.startswith("ID: ") for line in lines):  # fail closed: no list, no install
        return Outcome(False, "couldn't read the phone's app list: " + listing[:200], "missing")
    present = bundle in lines
    now = updated(hdc, bundle) if present else ""
    ours = present and installs.ours("harmonyos", serial, bundle, now)
    proven = present and installs.proven("harmonyos", serial, bundle, now)  # the only ground to uninstall without a yes
    # a yes for exactly this app, or a migration phone's standing one; also for one only `ours` (not proven), which a
    # downgrade can't install over
    yes = present and not proven and (replace_ok and (seen is None or seen == now) or migration_phone(serial))
    # uninstalled on that yes (hdc said so, or the install it blocked went through): a replace even of an app only
    # `ours`, told even when the install fails
    removed = tried = False
    if present and not ours and not yes:
        return Outcome(False, f"an app {bundle} that harmonify didn't install is on the phone; the user must remove "
                              f"it or allow replacing it (the agent can't fix this)", "not_ours")
    cleared = not present  # a fresh request's first start: no data, or harmonify's own copy uninstalled first
    if request == "fresh" and proven:
        cleared = uninstall(hdc, bundle)
    ok, text = sign(signer, unsigned, signed)
    if not ok:
        if _out_of_room(unsigned, signed):  # the tool's words for it differ by system and language: they go along
            return Outcome(False, f"{NO_ROOM} ({signed.parent.parent}); the signing tool said: {text}", "other")
        return Outcome(False, SIGN_FAILED + text, "signing")
    printed = hdc("install", "-r", str(signed))
    refusal = install_refusal(printed)
    downgrade = refusal is not None and ("9568263" in printed or "version downgrade" in printed.lower())
    if downgrade and present and not (proven or yes):  # a newer build harmonify can't prove its own: only the user may remove it
        return Outcome(False, f"the phone has a newer {bundle} that harmonify can't prove it installed; the user must "
                              f"remove it or allow replacing it (the agent can't fix this)", "not_ours")
    if downgrade:
        cleared = uninstall(hdc, bundle) or cleared
        removed, tried = cleared and yes, yes
        printed = hdc("install", "-r", str(signed))
        refusal = install_refusal(printed)
    clash = refusal is not None and ("9568332" in printed or "sign info inconsistent" in printed.lower())
    if clash and yes:  # the allowed replace (a yes or a migration phone): its data goes with it
        removed, tried = uninstall(hdc, bundle) or removed, True
        printed = hdc("install", "-r", str(signed))
        refusal = install_refusal(printed)
        clash = refusal is not None and ("9568332" in printed or "sign info inconsistent" in printed.lower())
    if clash:
        return Outcome(False, SIGN_FAILED + str(refusal), "signing", replaced=removed, removed=removed)
    if refusal is not None and any(code in printed for code in SIGNING_CODES):
        trouble = (Trouble("phone_not_in_profile", {"udid": matching.udid(serial), "serial": serial})
                   if NOT_LISTED in printed else Trouble("install_refused", {"why": refusal}))
        return Outcome(False, refusal, "signing", trouble, removed, removed)
    if refusal is not None:
        why = "storage" if any(s in printed.lower() for s in STORAGE) else \
            "project" if any(code in printed for code in PROJECT_CODES) else "other"
        return Outcome(False, refusal, why, replaced=removed, removed=removed)
    if "install bundle successfully" not in printed.lower():  # never record or claim what hdc didn't say
        return Outcome(False, "the phone gave no clear install result: " + printed.strip()[:300], "other",
                       replaced=removed, removed=removed)
    removed = removed or tried  # the install it refused went through: the app was gone
    installs.remember("harmonyos", serial, bundle, migration, updated(hdc, bundle))
    if choice is not None:  # these files work: the pair they replaced can go
        try:
            signing.confirmed(choice.kid, choice.pid)
        except (OSError, SystemExit) as e:  # never fails an install that worked; tried again at the next one
            log(f"couldn't record the working signing files: {e}")
    cleared_text = NOT_CLEARED.format(command="fresh") if request == "fresh" and not (cleared or removed) else ""
    return Outcome(True, cleared_text,
                   replaced=yes and (not ours or removed), removed=removed, new=cleared or removed)
