"""Android's tools: the computer's own Android SDK, used where it has a part and never changed, and harmonify's own
(`<tools_dir>/android-sdk`, Google's layout, one folder per package with its `.complete`). harmonify reads Google's
index of packages and downloads each one itself through toolchain.install (no sdkmanager, no Java). Nothing is
downloaded before the user accepted the package's licence in harmonify: `install` refuses with
LicenceNeeded, and the caller asks. Acceptance is kept in config.json's `android_licences` (not a setting), per
licence id with a hash of its text, so a changed text is asked again. No `licenses/` files are written."""

from __future__ import annotations

import contextlib
import hashlib
import io
import os
import re
import sys
import xml.etree.ElementTree as ET
from xml.sax.saxutils import quoteattr
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import TextIO

from harmonify import config, messages, toolchain
from harmonify.messages import Key, t
from harmonify.system import host

INDEXES = ("https://dl.google.com/android/repository/repository2-3.xml",
           "https://dl.google.com/android/repository/sys-img/google_apis/sys-img2-3.xml")
INDEX_MAX = 8 << 20  # bytes; about 0.4 MB when measured
PACKAGE_ADB = "platform-tools"
# the emulator's processor: Apple silicon runs arm64 images only (no x86 emulation); x64 computers x86_64
ABI = "arm64-v8a" if sys.platform == "darwin" else "x86_64"
IMAGE = f"system-images;android-36;google_apis;{ABI}"
PACKAGES_EMULATOR = ("emulator", IMAGE)
# what an SDK must hold to run the emulator: it refuses a root without platform-tools ("Broken AVD system path")
EMULATOR_SDK = (*PACKAGES_EMULATOR, PACKAGE_ADB)
LABELS = {PACKAGE_ADB: "android.part.adb", "emulator": "android.part.emulator", IMAGE: "android.part.image"}


@dataclass(frozen=True)
class Archive:
    url: str
    size: int
    sha1: str


@dataclass(frozen=True)
class Licence:
    id: str
    text: str

    def sha256(self) -> str:
        """Of the text with its whitespace collapsed: a reflowed text is the same licence."""
        return hashlib.sha256(" ".join(self.text.split()).encode()).hexdigest()


@dataclass(frozen=True)
class Remote:
    """One package in Google's index (its newest stable revision): `archives` by host OS (linux, windows, macosx;
    "any" for one archive every OS uses, as the system images have)."""
    path: str
    revision: str
    licence: Licence
    archives: dict[str, Archive]
    local: str = ""  # the package.xml written beside a platform's files (`local_xml`); "" for other packages


class LicenceNeeded(Exception):
    """A package's licence isn't accepted: nothing was downloaded."""

    def __init__(self, lics: list[Licence]):
        super().__init__(", ".join(lic.id for lic in lics))
        self.lics = lics


def own_sdk() -> Path:
    return toolchain.tools_dir() / toolchain.ANDROID_SDK


def android_home() -> Path:
    """The home of harmonify's adb and emulator: the adb key and the AVD in its `.android`."""
    return toolchain.tools_dir() / toolchain.ANDROID_HOME


def made_home() -> Path:
    """android_home(), its `.android` made (private) first: adb aborts when it can't create $HOME/.android, and makes
    no parent for it."""
    own = toolchain.tools_dir() == config.default_tools_dir()  # harmonify's own folder (Windows makes one private)
    if own:
        config.config_dir()  # the default tool folder's parent: private first
    config.private_dir(toolchain.tools_dir(), "tools", own=own)  # marked when made here: uninstall deletes it
    for folder in (android_home(), android_home() / ".android"):  # harmonify's own, wherever the tool folder is
        config.private_dir(folder, own=True)
    return android_home()


def user_sdk() -> Path | None:
    """The computer's own Android SDK: android_sdk_dir, ANDROID_HOME, ANDROID_SDK_ROOT, the usual folders."""
    if (found := config.android_sdk_dir()) is not None:
        return found
    if sys.platform == "win32" and (local := os.environ.get("LOCALAPPDATA")):
        p = Path(local) / "Android" / "Sdk"
        return p if p.is_dir() else None
    if sys.platform == "darwin":  # Android Studio's default
        p = Path.home() / "Library/Android/sdk"
        return p if p.is_dir() else None
    return None


def user_has_emulator() -> bool:
    """The computer's own SDK has the emulator, exactly the fixed image and platform-tools: the emulator runs from it."""
    user = user_sdk()
    return user is not None and all(has(user, p) for p in EMULATOR_SDK)


def folder(sdk: Path, path: str) -> Path:
    return sdk.joinpath(*path.split(";"))


def has(sdk: Path, path: str) -> bool:
    """`sdk` holds the package: in harmonify's own SDK only once complete; in the user's, a folder with its
    package.xml or source.properties."""
    p = folder(sdk, path)
    try:
        own = sdk == own_sdk()
    except config.ConfigError:  # the tool folder breaks a rule: it can't be harmonify's
        own = False
    if own:
        return toolchain.complete(p) and not _unreadable(path, p)
    return (p / "package.xml").is_file() or (p / "source.properties").is_file()


def _unreadable(path: str, home: Path) -> bool:
    """A platform with a minor level (android-36.1, 37.0) installed before harmonify wrote its package.xml: AGP can't
    find it from source.properties alone, so it is installed again."""
    return _needs_xml(path) and not (home / "package.xml").is_file()


def _needs_xml(path: str) -> bool:
    """A platform with a minor level: usable only with the package.xml harmonify writes for it."""
    return path.startswith("platforms;") and "." in path


def revision(sdk: Path, path: str) -> str:
    """The package's Pkg.Revision from its source.properties, "unknown" when unreadable."""
    try:
        lines = (folder(sdk, path) / "source.properties").read_text(errors="replace", encoding="utf-8").splitlines()
    except OSError:
        return "unknown"
    return next((x.partition("=")[2].strip() for x in lines if x.startswith("Pkg.Revision=")), "unknown")


def _host_os() -> str:
    return {"win32": "windows", "darwin": "macosx"}.get(sys.platform, "linux")


def _arch() -> str:
    return "aarch64" if host.native_cpu() in ("arm64", "aarch64") else "x64"  # under Rosetta too, as doctor reads it


def _tag(el: ET.Element) -> str:
    return el.tag.rpartition("}")[2]


def _numbers(revision: str) -> tuple[int, ...]:
    return tuple(int(n) for n in revision.split(".") if n.isdigit())


ARCHIVE_NAME = re.compile(r"[A-Za-z0-9_-][A-Za-z0-9._-]*(/[A-Za-z0-9_-][A-Za-z0-9._-]*)*")


def _url(base: str, raw: str) -> str:
    """An archive's address inside the index file's own folder: a plain relative name only. An absolute or non-https
    address, or one climbing out (`..`), is refused: the index alone can't send a download
    elsewhere."""
    if not ARCHIVE_NAME.fullmatch(raw):
        raise ValueError(f"archive address refused: {raw!r}")
    return base + raw


def parse(data: bytes, url: str) -> dict[str, Remote | str]:
    """One index file: each package's newest stable revision, the archives for this computer's processor, and its
    licence text from the same file; a package with an odd stable entry gets why instead (only it is refused, when
    harmonify needs it). xml.etree fetches no external entity. ValueError when the file can't be read at all."""
    try:
        root = ET.fromstring(data)
    except ET.ParseError as e:
        raise ValueError(f"not an index: {e}") from None
    base = url.rsplit("/", 1)[0] + "/"
    ns = dict(prefix for _, prefix in ET.iterparse(io.BytesIO(data), events=("start-ns",)))  # for xsi:type's prefix
    texts = {el.get("id", ""): el.text or "" for el in root if _tag(el) == "license"}
    stable = {el.get("id") for el in root if _tag(el) == "channel" and (el.text or "").strip() == "stable"}
    found: dict[str, Remote | str] = {}
    for p in root:
        if _tag(p) != "remotePackage" or not (path := p.get("path")):
            continue
        channel = p.find("channelRef")
        if channel is not None and channel.get("ref") not in stable:
            continue
        try:
            remote = _package(p, path, base, texts, ns)
        except (ValueError, TypeError) as e:
            found[path] = str(e)
            continue
        old = found.get(path)
        if old is None or isinstance(old, Remote) and _numbers(remote.revision) > _numbers(old.revision):
            found[path] = remote
    return found


def _package(p: ET.Element, path: str, base: str, texts: dict[str, str], ns: dict[str, str]) -> Remote:
    lic = p.find("uses-license")
    rev = p.find("revision")
    if lic is None or rev is None or lic.get("ref") not in texts:
        raise ValueError(f"{path}: no licence or revision")
    if not re.fullmatch(r"[A-Za-z0-9_-]+", ref := lic.get("ref", "")):  # it names a file and is printed
        raise ValueError(f"{path}: licence name refused")
    archives = {}
    for a in p.iterfind("archives/archive"):
        if (arch := a.findtext("host-arch")) and arch != _arch():
            continue
        done = a.find("complete")
        checksum = done.find("checksum") if done is not None else None
        if done is None or checksum is None or checksum.get("type", "sha1") != "sha1":
            raise ValueError(f"{path}: an archive without its SHA-1")
        archives[a.findtext("host-os") or "any"] = Archive(_url(base, done.findtext("url", "").strip()),
                                                           int(done.findtext("size", "")),
                                                           (checksum.text or "").strip().lower())
    if not (local := local_xml(p, path, ref, ns)) and _needs_xml(path):
        raise ValueError(f"{path}: no package type to write its package.xml with")
    return Remote(path, ".".join((x.text or "").strip() for x in rev), Licence(ref, texts[ref]), archives, local)


XSI = "http://www.w3.org/2001/XMLSchema-instance"
COMMON = "http://schemas.android.com/repository/android/common/02"  # the root sdkmanager writes package.xml with


def local_xml(p: ET.Element, path: str, ref: str, ns: dict[str, str]) -> str:
    """A platform's package.xml as sdkmanager writes it, from its index entry: its zip brings only source.properties,
    and AGP can't read a minor level from that (`ApiLevel=37.0`: "Failed to find target with hash string
    'android-37.0'" with the platform there). "" when the entry's type can't be named."""
    details, rev = p.find("type-details"), p.find("revision")
    prefix, _, kind = (details.get(f"{{{XSI}}}type", "") if details is not None else "").partition(":")
    # shortcut: platforms only, the one kind proven to need it; the others' source.properties is read fine
    if not path.startswith("platforms;") or details is None or rev is None or not kind or prefix not in ns:
        return ""
    inner = "".join(ET.tostring(child, encoding="unicode") for child in details)
    name = p.find("display-name")
    return ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            f'<ns2:repository xmlns:ns2="{COMMON}" xmlns:t={quoteattr(ns[prefix])} xmlns:xsi="{XSI}">'
            f'<license id={quoteattr(ref)} type="text"/><localPackage path={quoteattr(path)} obsolete="false">'
            f'<type-details xsi:type="t:{kind}">{inner}</type-details>{ET.tostring(rev, encoding="unicode")}'
            + (ET.tostring(name, encoding="unicode") if name is not None else "")
            + f'<uses-license ref={quoteattr(ref)}/></localPackage></ns2:repository>')


_index: dict[str, Remote | str] = {}


def index() -> dict[str, Remote | str]:
    """Google's packages by path, from both index files (read once per process), through the download child: the
    environment's proxy, a login in its address, https only."""
    if not _index:
        found: dict[str, Remote | str] = {}
        for url in INDEXES:
            data = toolchain.get(url, url, INDEX_MAX, timeout=60)
            try:
                found |= parse(data, url)
            except (ValueError, TypeError) as e:
                raise config.ConfigError.keyed("download.failed", what=url, why=str(e)) from None
        _index.update(found)
    return _index


def offered(packages: Sequence[str]) -> list[str] | None:
    """The parts of `packages` harmonify's own SDK lacks, or None when Google's index doesn't offer one of them
    (NotOffered): the Android build then falls back to the source code before it downloads anything, so nothing is
    asked for it. The index itself failing raises."""
    todo = missing(packages)
    try:
        for p in todo:
            _remote(p)
    except NotOffered:
        return None
    return todo


class NotOffered(config.ConfigError):
    """Google's index has no entry for a package on this computer (key android.not_offered), or one harmonify can't
    use (android.entry_refused): no download failed, so no network advice; `why` is the technical detail."""


def _remote(path: str) -> tuple[Remote, Archive]:
    remote = index().get(path)
    if isinstance(remote, str):  # its entry is odd: only this package is refused
        raise NotOffered.keyed("android.entry_refused", what=parts_text([path]), why=remote, path=path)
    archive = remote and (remote.archives.get(_host_os()) or remote.archives.get("any"))
    if remote is None or archive is None:
        raise NotOffered.keyed("android.not_offered", what=parts_text([path]), why=f"no {path} for {_host_os()}",
                                path=path)
    return remote, archive


def _accepted() -> dict[str, object]:
    found = config._load(config.config_file()).get("android_licences")
    return found if isinstance(found, dict) else {}


def accepted(lic: Licence) -> bool:
    entry = _accepted().get(lic.id)
    return isinstance(entry, dict) and entry.get("sha256") == lic.sha256()


def accept(lic: Licence) -> None:
    """Records the user's "yes" to exactly this text (config.update: under config.lock, atomically)."""
    def change(data: dict[str, object]) -> None:
        kept = data.get("android_licences")
        kept = dict(kept) if isinstance(kept, dict) else {}
        kept[lic.id] = {"sha256": lic.sha256(), "at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}
        data["android_licences"] = kept

    config.update(change)


def licences(packages: Iterable[str]) -> list[Licence]:
    """The licences of `packages` not accepted with exactly their text, each once."""
    found: dict[str, Licence] = {}
    for path in packages:
        lic = _remote(path)[0].licence
        if lic.id not in found and not accepted(lic):
            found[lic.id] = lic
    return list(found.values())


def ask_licences(lics: Sequence[Licence], ask_one: Callable[[Licence], bool]) -> bool:
    """Asks each licence (`ask_one` shows it the caller's way) and records each "yes"; False at the first "no"."""
    for lic in lics:
        if not ask_one(lic):
            return False
        accept(lic)
    return True


def _label(path: str) -> tuple[str, tuple[tuple[str, object], ...]]:
    """A package's text key and its placeholders."""
    if path in LABELS:
        return LABELS[path], ()
    kind, _, rest = path.partition(";")
    if kind == "platforms":
        return "android.part.platform", (("n", rest.removeprefix("android-")),)
    keys = {"build-tools": "android.part.build_tools", "ndk": "android.part.ndk", "cmake": "android.part.cmake"}
    if kind not in keys:
        raise ValueError(f"no text for the Android package {path}")
    return keys[kind], (("v", rest),)


def _what(packages: Sequence[str], kind: str | None = None) -> Key:
    """What the parts are for, in the texts: the device `kind` they are for when given (adb alone is the emulator's
    when its SDK lacks it)."""
    if kind == "emulator" or any(p in PACKAGES_EMULATOR for p in packages):
        return Key("android.what.emulator")
    return Key("android.what.phone" if list(packages) == [PACKAGE_ADB] else "android.what.build")


def parts_text(packages: Sequence[str], lang: str | None = None) -> str:
    lang = lang or messages.language()
    joiner = "、" if lang == "zh" else ", "
    return joiner.join(messages.render(lang, key, **dict(params)) for key, params in map(_label, packages))


def missing(packages: Iterable[str]) -> list[str]:
    """Those of `packages` harmonify's own SDK doesn't hold yet."""
    return [p for p in packages if not has(own_sdk(), p)]


def install(packages: Sequence[str], *, ask: Callable[[str], bool], run: dict[str, object] | None = None,
            out: TextIO | None = None, kind: str | None = None) -> None:
    """Downloads and unpacks into harmonify's own SDK those of `packages` it doesn't hold, one at a time; the caller
    holds the shared lock. Every licence must be accepted first: LicenceNeeded before anything is downloaded (this
    never asks one). One size question for the set (`ask` gets its text; with auto_download on a line says so
    instead): toolchain.Declined. `run`: the migration's run settings, whose `tools` gain each package.
    `out`: where the download's own lines go instead of stdout (never the question). `kind`: the device they are for."""
    todo = missing(packages)
    if not todo:
        return
    remotes = [_remote(p) for p in todo]
    if lics := licences(todo):
        raise LicenceNeeded(lics)
    what, shown = _what(todo, kind), ask_size(todo, ask=ask, kind=kind)
    print(t("android.downloading", what=what, size=shown), file=out, flush=True)  # also after a yes: it starts now
    with contextlib.redirect_stdout(out) if out is not None else contextlib.nullcontext():
        for remote, archive in remotes:
            label, params = _label(remote.path)
            tool = toolchain.Tool(toolchain.ANDROID_SDK, remote.path.replace(";", "/"), label, params, archive.url,
                                  archive.size, ("sha1", archive.sha1), "zip", 2 * archive.size)
            final = toolchain.install(tool, ask=lambda q: True, asked=True,
                                      verify=lambda home, r=remote: _write_local(home, r),
                                      broken=lambda home, r=remote: _unreadable(r.path, home))
            if run is not None:
                run["tools"] = [*(run.get("tools") or []), str(final)]  # type: ignore[misc]


def _write_local(home: Path, remote: Remote) -> None:
    """Before the package is marked complete: its package.xml, unless its zip brought one."""
    if remote.local and not (home / "package.xml").exists():
        (home / "package.xml").write_text(remote.local, encoding="utf-8")


def ask_size(packages: Sequence[str], *, ask: Callable[[str], bool], kind: str | None = None) -> str:
    """The one size question for the parts of `packages` harmonify's own SDK lacks (with auto_download on, none):
    toolchain.Declined on a "no"; the free space is checked first. Returns the size as shown. migrate asks it for the
    Android build's parts early, and the build then downloads them without asking again."""
    todo = offered(packages) or []
    if not todo:
        return toolchain.size(0)
    root, total = toolchain.tools_dir(), sum(_remote(p)[1].size for p in todo)
    toolchain._room(parts_text(todo), root, 3 * total + toolchain.SPARE)  # each archive and about twice it unpacked
    shown = toolchain.size(total, up=True)
    if config.get("auto_download")[0] != "on" and not ask(t("android.need", what=_what(todo, kind), parts=parts_text(todo))
                                                          + " " + t("android.ask", size=shown, folder=root)):
        raise toolchain.Declined
    return shown


def build_sdk(packages: Iterable[str]) -> tuple[Path, list[str]]:
    """The SDK the Android build uses: the computer's own when it holds every one of `packages`, else
    harmonify's own; and the packages harmonify's own still needs (none for the user's)."""
    packages = list(packages)
    user = user_sdk()
    if user is not None and user.is_dir() and all(has(user, p) for p in packages):
        return user, []
    return own_sdk(), missing(packages)


def device_parts(kind: str) -> list[str]:
    """What harmonify's own SDK must get for the device `kind` ("phone" | "emulator"): adb when the computer has
    none; the emulator and its image when neither SDK has them as a set, then adb as well, whatever adb serves: the
    emulator refuses an SDK root without platform-tools ("Broken AVD system path")."""
    from harmonify.agent.hmfy import settings  # not at import: settings reaches this module through servers

    parts = [PACKAGE_ADB] if settings.adb_missing() else []
    if kind == "emulator" and not user_has_emulator():
        parts += [p for p in EMULATOR_SDK if p not in parts]
    return missing(parts)


def prepare(kind: str, *, ask: Callable[[str], bool], ask_licence: Callable[[Licence], bool],
            also: Sequence[str] = (), out: TextIO | None = None) -> str | None:
    """For migrate, setup and a pause's emulator offer: asks the licences of the device's parts and of `also`
    (the Android build's missing parts), then downloads the device's parts (the build's are downloaded by its own
    step). A refusal is decided per licence id: one a device part needs raises
    ConfigError.keyed("android.licence_declined"); one only `also` needs is returned (the build falls back to the
    source code), the device's parts still installed. A "no" to the size question: toolchain.Declined. `out`: as
    install's."""
    device = device_parts(kind)
    build = [p for p in offered(also) or () if p not in device]
    if not device and not build:
        return None
    lics = licences([*device, *build])
    ids = {_remote(p)[0].licence.id for p in device}
    if not ask_licences([lic for lic in lics if lic.id in ids], ask_licence):
        raise config.ConfigError.keyed("android.licence_declined")
    refused = next((lic.id for lic in lics if lic.id not in ids and not ask_licences([lic], ask_licence)), None)
    install(device, ask=ask, out=out, kind=kind)
    return refused
