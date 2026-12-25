"""The HarmonyOS command-line tools: found where they are, checked, and imported from Huawei's zip the user gives into
`<tools_dir>/harmonyos/<version>/` (toolchain.install: the zip is only read)."""

from __future__ import annotations

import contextlib
import json
import os
import re
import shlex
import shutil
import stat
import subprocess
import sys
import zipfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, NamedTuple

from harmonify import config, messages
from harmonify.agent.hmfy import guards
from harmonify.messages import t
from harmonify.system import host
from harmonify.toolchain import paths, unpack

# Huawei's two Download Centers, the message params of every text that sends the user to download: accounts and regions
# can be offered different versions on each, so both are always named
DOWNLOAD_SITES = {"url": "https://developer.huawei.com/consumer/en/download/command-line-tools-for-hmos",
                  "url_cn": "https://developer.huawei.com/consumer/cn/download/command-line-tools-for-hmos"}


class Known(NamedTuple):
    sha256: str
    beta: bool = False  # the Download Center titles it a Beta: never "the latest"


# file name -> the SHA-256 Huawei's Download Center publishes for it and whether it is a Release or a Beta.
# Kept by hand: a maintainer adds each new Download Center build (every computer's zip) with its published checksum
# and Release or Beta title. A zip whose checksum isn't here is asked about with no
# default. The checksums decide what is known; the names give the versions `latest()` compares
KNOWN: dict[str, Known] = {
    "commandline-tools-windows-x64-26.0.0.865.zip": Known("fedd06dccfd6134e93ca7727b6d202fcf47c3bc9c3a26a61ae7f2ccb97cf159a"),
    "commandline-tools-windows-x64-26.0.0.621.zip": Known("f3f42e5609d88951f0510b50d93632283eae7fa033790d63c4114e1fccb5002e", beta=True),
    "commandline-tools-windows-x64-26.0.0.461.zip": Known("c6b45075efedc25b7b66a3fde089cd6de7f68e9d6c79bb206096a3d6c5b6bf3c", beta=True),
    "commandline-tools-windows-x64-6.1.1.440.zip": Known("4ec5ef16cfe8ea14055b5c54b0f1bb1c123763ead6079864d29bd0aa31e64284"),
    "commandline-tools-windows-x64-6.1.1.280.zip": Known("829554008df4f0b48a080f920175d562a4ebc4823e914b92ef45387dc7e7d628"),
    "commandline-tools-windows-x64-6.1.1.268.zip": Known("40cc0d9d677406f6f8f2704107dcff89e36ed271ead357db5cef62501473f37e", beta=True),
    "commandline-tools-windows-x64-6.1.0.860.zip": Known("cca970092c52f440e5f4a6e888fd501ebd3c4b16545b17a0cf070276232fed4c"),
    "commandline-tools-windows-x64-6.0.2.670.zip": Known("86ef322ea8305d5edfb486c7c4706ae26152e82b5bad055d4c1e851bad5b2e14"),
    "commandline-tools-windows-x64-6.0.1.268.zip": Known("545b9985ca6e1d6fd97e554b2a102fcd69fa7b5aa817f2d75190298faa3ff921"),
    "commandline-tools-windows-x64-6.0.1.251.zip": Known("fced75a65e23d0fdbb76123a854f83232c361971b027f69befdafd243c2dec32"),
    "commandline-tools-windows-x64-6.0.0.878.zip": Known("2f08bc0e2fffb73bd878202fd95ccc4e749eb95eb0c2231bf2e5c4d5d32563b9"),
    "commandline-tools-windows-x64-5.1.1.850.zip": Known("221a9c3aed515886596aa70eb79038752aca1bf8e100efa5c86ca0dd1ec4e767"),
    "commandline-tools-windows-x64-5.1.0.849.zip": Known("69cbbe63583eb542407eaccac29b12cb752295a21385ade5b0e4c45f076eb984"),
    "commandline-tools-windows-x64-5.0.13.240.zip": Known("d3e71c51f6d5a015debdd0bfce47c747523579acb05d2f8726e8f8daa38895e7"),
    "commandline-tools-windows-x64-5.0.11.110.zip": Known("68b9152a11532338128bc838897aed6a8f5e3655a213db3060530f81275c6ecc"),
    "commandline-tools-windows-x64-5.0.9.310.zip": Known("a0cf6ca22be25766d9129da556f5abb92610af1bf85b8d7443456f39c69115fe"),
    "commandline-tools-windows-x64-5.0.7.210.zip": Known("1e32cef70c1e7aa92a17eced8bc8f94810f9fd651df98831e5b2a9a133f64f7f"),
    "commandline-tools-windows-x64-5.0.5.310.zip": Known("8885b272caeb29daac11a368c115e3fa21499de1f920941df9274d3e5b4e1a57"),
    "commandline-tools-windows-x64-5.0.3.906.zip": Known("f11129b0f4832a00c376ec8657919258552dad46d50657b15a12ae4c8980dd61"),
    "commandline-tools-linux-x64-26.0.0.865.zip": Known("e5fda7d37eef11263588203d724d1b72380273d3c07535bb7d361a1d0e95cf34"),
    "commandline-tools-linux-x64-26.0.0.621.zip": Known("0cea7ad6cc1af98ac701b9c61b7c9aae2d0f2104749a80ae84c1f6ca0fc17555", beta=True),
    "commandline-tools-linux-x64-26.0.0.461.zip": Known("b046da0a1a06fe13b3d82d198738abc54788d79c6c9d07c36617ec7fc31a3b3b", beta=True),
    "commandline-tools-linux-x64-6.1.1.440.zip": Known("9906fcd97888cbf736335d7c865748de87dcb268a5468aa0058d0827085ff786"),
    "commandline-tools-linux-x64-6.1.1.280.zip": Known("b9caf7b73c541b90e6c8f3c7c3de7f2bea9b35e41e80cd3525f2f759ebf16cf4"),
    "commandline-tools-linux-x64-6.1.1.268.zip": Known("73178103d433d60f4a061420047416018023836852fad4bde2d37e0f02e3d782", beta=True),
    "commandline-tools-linux-x64-6.1.0.860.zip": Known("6285758db07053ba262048b108bdd044fda5ee24ed131e2c2d5d304e9cfba937"),
    "commandline-tools-linux-x64-6.0.2.670.zip": Known("fed05c5a416427537217098a39988ef42e1c215a0153611729b76649b2c3e4ef"),
    "commandline-tools-linux-x64-6.0.1.268.zip": Known("b2cb85f4ddd074d12d371e506072226776a709e80ab02d0b7c56f94a3daa6f0b"),
    "commandline-tools-linux-x64-6.0.1.251.zip": Known("e971348eabe959b41b1d07fae037b3cc53ab2c0a8306f0895357dd45f98ad421"),
    "commandline-tools-linux-x64-6.0.0.878.zip": Known("e7259a012b0329267af6ac1c6885f3fcd4063c77c84c21999a9bbb5f2ee66e53"),
    "commandline-tools-linux-x64-5.1.1.850.zip": Known("9dbf163df55f07c46475928dd0a2f367688128cac79b9bee39b10c4762d6ff31"),
    "commandline-tools-linux-x64-5.1.0.849.zip": Known("5812c51b01e4fcd027714209a74a19aa5e075c5097d106350b1676dffc1cc89a"),
    "commandline-tools-linux-x64-5.0.13.240.zip": Known("2b6eb7feb3a3f77352645da6c935a6585777953a422782f07e6c1de6c85f5653"),
    "commandline-tools-linux-x64-5.0.11.110.zip": Known("da7f0ae1e39390f9560fd207d703ba070c63fa4352c289dc5026e9130a0f79db"),
    "commandline-tools-linux-x64-5.0.9.310.zip": Known("4925430533cb115df72e083f1e83a89fa2bb31f029bc3a72d2d14b83cf9edd6b"),
    "commandline-tools-linux-x64-5.0.7.210.zip": Known("14a7673c693fe89b078b6f69de8f712513c34f5de31f33fb0e7bdf3a33e7e86a"),
    "commandline-tools-linux-x64-5.0.5.310.zip": Known("f5b4240807c24457294b6469c6d39c1c00b5d9e06c391852d633a5da7ff28c6d"),
    "commandline-tools-linux-x64-5.0.3.906.zip": Known("c6fe61299e1b05e4023e643a319ee74c3eb369af7edecd5c3f1795b16f9db6af"),
    "commandline-tools-linux-arm64-26.0.0.865.zip": Known("1a37d1f867ca47da49df947850d2f0fdaf696bc5b0c277e35249577159a47aed"),
    "commandline-tools-mac-x64-26.0.0.865.zip": Known("120a5a5ae6503ab218966fc8ad6e4423200c97ef42e7fa08f2e2ce22f5f2ce37"),
    "commandline-tools-mac-x64-26.0.0.621.zip": Known("639c735ac6c2d94dec1c1cecc5ee650e04ee03a716065630f1bcc046f34c5041", beta=True),
    "commandline-tools-mac-x64-6.1.1.440.zip": Known("1ee9b4d5bb9d53d011e3b0c1b306c2ed10658ddd6b0fbf3db8e2cc8c63c722e8"),
    "commandline-tools-mac-x64-6.1.0.860.zip": Known("2ff6fe2493e03277d84266ea54d0ee15eb1bac7337ff6f4e5e7f3a12d2bf62b8"),
    "commandline-tools-mac-x64-6.0.2.670.zip": Known("011c88b2262e45d7885564d1298527c4285ac441e0c5658264dc9c70b928d57a"),
    "commandline-tools-mac-arm64-26.0.0.865.zip": Known("6fd8293cccd2c9b430e019fc7388d4bdd1569c2afae303acc3f0972f640e3383"),
    "commandline-tools-mac-arm64-26.0.0.621.zip": Known("c5e71750eda7de50e906a22547d7844e7f60aaabed45cb5fa9a75944bc5cdb23", beta=True),
    "commandline-tools-mac-arm64-6.1.1.440.zip": Known("8d1d5525c03a2ff8180944ee7daa8c5e2f8fe608c3c72779b414a528125ac576"),
    "commandline-tools-mac-arm64-6.1.0.860.zip": Known("72cd62961da151f175d2bf499547663011307116e39521fd855faef1a0cfbc13"),
    "commandline-tools-mac-arm64-6.0.2.670.zip": Known("aeede62aa10c04d682847b2c8688d57e738145b7f2422e15d9afb59d033adee2"),
    "commandline-tools-harmonyos-arm64-26.0.0.201.zip": Known("60929c00ae486cc038ea48145497ad34dbd4ac6a25c3f2fa895ce74afb4607f5", beta=True),
}
TIMEOUT = 10
# macOS: DevEco Studio's app bundle keeps the tools in Contents (its SDK in Contents/sdk/default, as Huawei's FAQ
# https://developer.huawei.com/consumer/en/doc/harmonyos-faqs/faqs-compiling-and-building-99 shows)
MAC_DEVECO = Path("/Applications/DevEco-Studio.app/Contents")
SMALL = 64 * 1024  # the most harmonify reads of version.txt or sdk-pkg.json from a zip
NAME = re.compile(r"commandline-tools-(?P<os>[a-z]+)-(?P<cpu>[a-z0-9]+)-(?P<v>\d+(?:\.\d+)+)(?: \(\d+\))?\.zip",
                  re.I)


@dataclass(frozen=True)
class Tools:
    root: Path
    kind: Literal["clt", "deveco"]
    version: str  # the tools' own (6.1.1.280), else the SDK's platform version; "" when unreadable


class Problem(NamedTuple):
    key: str
    params: dict[str, object]

    def text(self) -> str:
        return t(self.key, **self.params)


def _numbers(version: str) -> tuple[int, ...]:
    return tuple(int(n) for n in re.findall(r"\d{1,9}", version))  # bounded: int() refuses a huge run


def _api(raw: bytes | str) -> int | None:
    """The API level a `sdk-pkg.json` names (`data.apiVersion`: "21" or 21, 1 to 9999 with no leading zero); None for
    anything else, never raising."""
    try:
        v = json.loads(raw)["data"]["apiVersion"]
    except (ValueError, LookupError, TypeError, RecursionError):
        return None
    if isinstance(v, int) and not isinstance(v, bool):
        v = str(v)
    return int(v) if isinstance(v, str) and re.fullmatch(r"[1-9][0-9]{0,3}", v) else None  # never 0 or "021"


def sdk_api(root: Path) -> int | None:
    """The API level of the tools' SDK in `root`; None when its package file or the value is missing or unreadable."""
    try:
        return _api((root / "sdk/default/sdk-pkg.json").read_bytes())
    except OSError:
        return None


def at_minimum(root: Path) -> bool:
    """The tools in `root` know only the app's lowest API: no API guard patch (nothing newer exists in their SDK)."""
    return sdk_api(root) == guards.MIN_API


def latest() -> tuple[int, ...]:
    """The newest Release version on `KNOWN` for this computer (Betas never count); () when there is none."""
    return max((_numbers(m["v"]) for name, k in KNOWN.items()
                if not k.beta and (m := NAME.fullmatch(name)) and f"{m['os']}-{m['cpu']}".lower() == _this()),
               default=())


def newer(version: str, than: str) -> bool:
    """HarmonyOS tools `version` are newer than `than`, compared at `than`'s own precision: a 3-part platform version
    (26.0.0) equal to the first parts of `version` (26.0.0.865) isn't older; an unreadable `than` ("") never is."""
    n = _numbers(than)
    return bool(n) and n < _numbers(version)[:len(n)]


def older_than_latest(version: str) -> bool:
    """A newer release than `version` is on `KNOWN` (`newer`: so no warning about a newer build of a 3-part platform
    version's x.y.z); an unreadable version ("") never warns."""
    return newer(".".join(map(str, latest())), version)


def warning(version: str, api: int | None, lang: str | None = None) -> str:
    """The note for tools older than the latest release (never blocking), with the extra line for tools at the app's
    lowest API; "" when there is nothing to say. In `lang` when given, else the user's language."""
    if not older_than_latest(version):
        return ""

    def say(key: str, **params: object) -> str:
        return messages.render(lang, key, **params) if lang else t(key, **params)

    text = say("tools.older", latest=".".join(map(str, latest())), version=version, **DOWNLOAD_SITES)
    return f"{text} {say('tools.at_minimum', api=guards.MIN_API)}" if api == guards.MIN_API else text


def hook_fix(key: str, text: str) -> str:
    """`text` of the problem `key`, with "update harmonify" after a missing guard hook (doctor shows that fix itself)."""
    return t("tools.hook.update") if key == "tools.hook" else text


def _this() -> str:
    """This computer in Huawei's file names: linux-x64, windows-x64, mac-arm64, ..."""
    system = {"win32": "windows", "darwin": "mac"}.get(sys.platform, "linux")
    return f"{system}-{'arm64' if host.native_cpu() in ('aarch64', 'arm64') else 'x64'}"  # Rosetta's Python too


def file_name(version: str) -> str:
    return f"commandline-tools-{_this()}-{version}.zip"


def _version_txt(text: str) -> tuple[str, str]:
    """The version (6.1.1.280) and the computer (linux-x64) `version.txt` names; '' for what it doesn't."""
    v, system = re.search(r"Version:\s*(\d{1,9}(?:\.\d{1,9})+)(?!\d)", text), re.search(r"Command Line Tools\(([\w-]+)\)", text)
    return (v[1] if v else ""), (system[1].lower() if system else "")


def tools(root: Path) -> Tools:
    from harmonify.toolchain import java

    try:
        version, _ = _version_txt((root / "version.txt").read_text(encoding="utf-8", errors="replace"))
    except OSError:  # DevEco Studio has none
        version = ""
    return Tools(root, paths.layout(root), version or java.tools_version(root) or "")


def _npm_usable(root: Path) -> bool:
    """npm is a link that resolves (Linux: an unpacker that drops links leaves it a text file); on Windows npm.cmd
    and the npm package it starts."""
    npm = paths.npm(root)
    if sys.platform == "win32":
        return npm.is_file() and (paths.node_dir(root) / "node_modules/npm/bin/npm-cli.js").is_file()
    return npm.is_symlink() and npm.is_file()


def unmark_command(root: Path) -> str:
    """The command that removes macOS's mark from the tools in `root`, the folder quoted for the shell (any name)."""
    return f"xattr -dr com.apple.quarantine {shlex.quote(str(root))}"


def marked(root: Path) -> bool:
    """macOS: node, hdc, or a native addon hvigor loads (oxc-resolver's), still asks on its first run
    (host.quarantined)."""
    addons = paths.hvigor_dir(root).glob("*/node_modules/*/*.darwin-*.node")
    return any(host.quarantined(p) for p in (paths.node(root), paths.hdc(root), *addons))


def check(tl: Tools) -> list[Problem]:
    """What keeps these tools from building: none when they work (the older-than-latest warning never is one)."""
    from harmonify.toolchain import java

    if config.java_unreadable(tl.root):  # Windows: the finder skips it, and migrate offers to unpack harmonify's own
        return [Problem("config.harmonyos_tools_chars", {"path": tl.root})]
    if java.tools_version(tl.root) is None:
        return [Problem("config.no_tools_here", {"path": tl.root})]
    out = []
    api = sdk_api(tl.root)
    if api is not None and api < guards.MIN_API:
        out.append(Problem("tools.old", {"version": tl.version, "min": guards.MIN_API}))
    if not paths.hdc(tl.root).is_file():
        try:
            system = _version_txt((tl.root / "version.txt").read_text(encoding="utf-8", errors="replace"))[1]
        except OSError:
            system = ""
        out.append(Problem("huawei.other_os", {"zip": tl.root, "zip_os": system or "?", "file": file_name(tl.version)}))
    # macOS: an Intel Mac's tools (DevEco Studio's) on a Mac without Rosetta
    intel = [p for p in (paths.hdc(tl.root), paths.node(tl.root)) if host.intel_only(p)]
    out += [Problem("intel_only.macos", {"tool": p}) for p in intel]
    if marked(tl.root):  # node isn't run: it'd wait
        # a folder name shown escaped (printable) wouldn't be the folder in the command: only the zip then
        out.append(Problem("tools.quarantined.macos", {"path": tl.root, "command": unmark_command(tl.root)})
                   if messages.printable(str(tl.root)) == str(tl.root) else Problem("tools.quarantined.macos.zip", {}))
    else:
        try:
            r = subprocess.run([str(paths.node(tl.root)), "--version"], stdin=subprocess.DEVNULL, capture_output=True,
                               encoding="utf-8", errors="replace", timeout=TIMEOUT)
            why = "" if r.returncode == 0 else ((r.stderr.strip().splitlines() or [f"exit {r.returncode}"])[0])
        except (OSError, subprocess.TimeoutExpired) as e:
            why = type(e).__name__
        if why and paths.node(tl.root) not in intel:
            out.append(Problem("tools.node", {"detail": why}))
    if not _npm_usable(tl.root):
        out.append(Problem("tools.npm.windows" if sys.platform == "win32" else "tools.npm", {}))
    # an unreadable API (a future layout) counts as above the minimum: a missing hook then says "update harmonify"
    if (api is None or api > guards.MIN_API) and not guards.hook_found(tl.root):
        out.append(Problem("tools.hook", {}))
    return out


def _imports() -> list[Path]:
    from harmonify import toolchain

    try:
        root = toolchain.tools_dir() / toolchain.HARMONYOS
    except config.ConfigError:  # doctor says why
        return []
    found = [p for p in root.iterdir() if toolchain.complete(p)] if root.is_dir() else []
    return sorted(found, key=lambda p: _numbers(p.name), reverse=True)


def _deveco() -> list[Path]:
    """DevEco Studio's install folders from the uninstall entries, and its default folder (Windows)."""
    import winreg  # type: ignore[import-not-found]

    out = []
    for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
        try:
            with winreg.OpenKey(hive, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall") as top:
                for i in range(winreg.QueryInfoKey(top)[0]):
                    try:  # one entry that can't be read skips only itself
                        with winreg.OpenKey(top, winreg.EnumKey(top, i)) as k:
                            if str(winreg.QueryValueEx(k, "DisplayName")[0]).startswith("DevEco Studio"):
                                out.append(Path(winreg.QueryValueEx(k, "InstallLocation")[0]))
                    except OSError:
                        continue
        except OSError:
            continue
    return [*out, Path(r"C:\Program Files\Huawei\DevEco Studio")]


def _elsewhere() -> list[Path]:
    """Tools the user unpacked or installed: hvigorw on PATH, the usual home folders, DevEco Studio on Windows and
    macOS."""
    out = []
    if (hv := host.which("hvigorw")) and (root := paths.tools_of_hvigorw(Path(hv))) is not None:
        out.append(root)
    out += [Path.home() / "hmos-command-line-tools", Path.home() / "command-line-tools"]
    return out + (_deveco() if sys.platform == "win32" else [MAC_DEVECO] if sys.platform == "darwin" else [])


def find() -> list[Tools]:
    """Every HarmonyOS tools folder on this computer: `harmonyos_tools_dir` when set first, then the rest newest
    first (harmonify's imports, the user's own)."""
    roots: list[Path] = []
    if v := config.value("harmonyos_tools_dir"):
        roots.append(config._absolute(v, f"harmonyos_tools_dir in {config.config_file()}"))
    # os.path.isdir: also False for a folder this account may not read (another account's DevEco Studio)
    rest = [tools(p) for p in dict.fromkeys(Path(os.path.normpath(p)) for p in [*_imports(), *_elsewhere()])
            if p not in roots and os.path.isdir(p / "sdk/default")]
    return [tools(p) for p in roots] + sorted(rest, key=lambda tl: _numbers(tl.version), reverse=True)


def passed_over() -> tuple[str, Path] | None:
    """When the saved `harmonyos_tools_dir` fails its check and another folder works, the one harmonify uses
    (config._tools_found): the line saying why the saved one isn't used, and the folder in use; else None."""
    try:
        found = find()
    except config.ConfigError:  # a saved value harmonify refuses: doctor names it, config shows it as saved
        return None
    if not config.value("harmonyos_tools_dir") or not found or not (problems := check(found[0])):
        return None
    if (used := config._tools_found()) in (None, found[0].root):  # none works: the saved one stays in use
        return None
    saved, why = found[0].root, problems[0]
    if why.key == "tools.quarantined.macos":  # its command to type isn't shown here: the zip's way out instead
        why = Problem("tools.quarantined.macos.zip", {})
    named = saved in why.params.values()  # its text names the folder already
    return t("tools.passed_over.named" if named else "tools.passed_over", path=saved, why=why.text()), used


def _zip_bad(zip_: Path) -> config.ConfigError:
    return config.ConfigError.keyed("huawei.zip_bad", zip=zip_.name, **DOWNLOAD_SITES)


def _links(folder: Path) -> int:
    n = 0
    for entry in os.scandir(folder):
        if entry.is_symlink():
            n += 1
        elif entry.is_dir(follow_symlinks=False):
            n += _links(Path(entry.path))
    return n


def _head(z: zipfile.ZipFile, info: zipfile.ZipInfo) -> bytes:
    """A small member's bytes, decompressed at most SMALL + 1 at a time (ValueError when longer)."""
    with z.open(info) as f:
        data = f.read(SMALL + 1)
    if len(data) > SMALL:
        raise ValueError("too large")
    return data


def refused(zip_: Path) -> tuple[str, list[zipfile.ZipInfo]]:
    """The zip's version and members, read from its directory and `version.txt` without unpacking; ConfigError.keyed
    for a zip that can't be read, whose SDK is older than the app's lowest API or that is for another computer. A
    missing or garbled API level isn't a reason to refuse (a future layout)."""
    try:
        with zipfile.ZipFile(zip_) as z:
            infos = z.infolist()
            # the tools' top folder, as unpack keeps it: never macOS's __MACOSX/, which a Mac's zip can list first
            top = next((p for i in infos if (p := i.filename.split("/")[0]) != unpack.MAC_METADATA), "")
            small = [z.getinfo(f"{top}/{n}") for n in ("version.txt", "sdk/default/sdk-pkg.json")]
            # a member's declared size is the zip's own word: bzip2 and lzma decompress a whole member in one call, so
            # only stored or deflated ones are read, and never more than SMALL bytes come out; an encrypted or patched
            # member (flag bits 0, 5, 6) is one zipfile can't open
            if any(i.file_size > SMALL or i.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)
                   or i.flag_bits & 0x61 for i in small):
                raise ValueError("unexpected member")
            raw, pkg = (_head(z, i) for i in small)
            api = _api(pkg)
            text = raw.decode("utf-8", "replace")
            version, system = _version_txt(text)
            if not version and "Version:" in text:  # a version line that names no version a person would read
                raise ValueError("unreadable version")
            version = version or str(json.loads(pkg)["data"]["platformVersion"])
            # it names the tools' folder: one short name starting with a digit, never a path or a huge number
            if not re.fullmatch(r"\d[0-9A-Za-z_.()+-]{0,39}", version):
                raise ValueError("unexpected version")
    except Exception:  # noqa: BLE001 - an untrusted file: whatever reading it raises is a bad zip, never a traceback
        raise _zip_bad(zip_) from None
    if api is not None and api < guards.MIN_API:
        raise config.ConfigError.keyed("huawei.old", zip=zip_.name, version=version, min=guards.MIN_API,
                                       **DOWNLOAD_SITES)
    hdc = {i.filename.rsplit("/", 1)[-1] for i in infos if "/openharmony/toolchains/hdc" in i.filename}
    if system != _this() or ("hdc.exe" if sys.platform == "win32" else "hdc") not in hdc:
        raise config.ConfigError.keyed("huawei.other_os", zip=zip_.name, zip_os=system or "?",
                                       file=file_name(version))
    return version, infos


def import_zip(zip_: Path, *, ask: Callable[[str], bool]) -> Tools:
    """Unpacks Huawei's zip `zip_` (only read) into `<tools_dir>/harmonyos/<version>/`; checked inside its `.setup-*`
    folder before it is used. A zip harmonify doesn't know from Huawei asks `ask` (no default: the caller's).
    Raises toolchain.Declined, or ConfigError.keyed with the huawei texts or toolchain.install's."""
    from harmonify import toolchain

    version, infos = refused(zip_)
    known = {k.sha256 for k in KNOWN.values()}
    if toolchain._digest(zip_, "sha256") not in known and not ask(t("huawei.unknown", zip=zip_.name)):
        raise toolchain.Declined
    links = sum(1 for i in infos if stat.S_ISLNK(i.external_attr >> 16))

    def verify(home: Path) -> None:
        if sys.platform != "win32" and _links(home) != links:  # every link member restored as a link
            raise _zip_bad(zip_)
        if problems := check(tools(home)):
            raise config.ConfigError.keyed(problems[0].key, **problems[0].params)

    tool = toolchain.Tool(kind=toolchain.HARMONYOS, version=version, label="tool.harmonyos", params=(("version", version),),
                          url=DOWNLOAD_SITES["url"], size=zip_.stat().st_size, checksum=None, archive="zip",
                          unpacked=sum(i.file_size for i in infos))
    try:
        # an earlier import of this version that broke since is unpacked again (under the version lock)
        home = toolchain.install(tool, ask=ask, local=zip_, verify=verify, broken=lambda f: bool(check(tools(f))))
    except config.ConfigError as e:
        if e.key in ("download.failed", "download.unsafe"):  # found while unpacking; the user's zip is never deleted
            raise _zip_bad(zip_) from None
        raise
    return tools(home)


MARKER = ".harmonify-warm"
WARM_LOCK = ".warm.lock"
WARM_WAIT = 1800  # seconds another harmonify's warm-up is waited for
TEMPLATE = Path(__file__).resolve().parents[1] / "templates/harmonyos-app"  # every migration starts from it
PROBE = "https://ohpm.openharmony.cn"  # the registry the warm-up's libraries come from


class WarmFailed(Exception):
    """The warm-up's build failed; `key` is huawei.warm_offline, or huawei.warm_refused, huawei.warm_failed or
    huawei.warm_failed_deveco (with `detail`)."""

    def __init__(self, key: str, detail: str = ""):
        super().__init__(key)
        self.key, self.detail = key, detail


def warmed(tl: Tools, backend: object) -> bool:
    """The build home `backend`'s builds use names these tools in its marker: a finished warm-up with them."""
    from harmonify.toolchain import hvigor

    try:
        mark = json.loads((hvigor.home() / MARKER).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return isinstance(mark, dict) and mark.get("root") == str(tl.root) and mark.get("version") == tl.version


def warm(tl: Tools, backend: object) -> None:
    """Builds harmonify's packaged template once in the build home `backend`'s builds use (hvigor installs pnpm with
    the tools' npm there, ohpm fills its cache), then writes the marker; WarmFailed when the build fails. The marker
    is written only after a passing build, so a warm-up killed midway runs again."""
    import tempfile

    from harmonify.agent.hmfy import locks
    from harmonify.system import env as system_env
    from harmonify.system import files, network
    from harmonify.toolchain import hvigor

    h = hvigor.make_home(hvigor.home())
    # two migrates can start at once: one warm-up at a time, and the second skips once the first has warmed. Its own
    # lock, not the build lock (build() takes that one on its own descriptor, which would deadlock here)
    try:
        held = locks.lock(h / WARM_LOCK, "warming the HarmonyOS build tools", wait=WARM_WAIT)
        held.__enter__()
    except SystemExit as e:  # BUSY: another harmonify is still warming up
        if isinstance(e, config.ConfigError):
            raise
        holder = (h / WARM_LOCK).read_text(encoding="utf-8", errors="replace").strip()
        raise config.ConfigError.keyed("lock.busy", holder=holder) from None
    with contextlib.ExitStack() as stack:
        stack.push(held.__exit__)
        if warmed(tl, backend):
            return
        for name in os.listdir(h):  # a killed warm-up's copy (no other warm-up runs: the lock is ours)
            if name.startswith(".warmup-"):
                with contextlib.suppress(OSError):  # a file still open on Windows: left for the next warm-up
                    files.remove_tree(h, name)
        work = Path(tempfile.mkdtemp(prefix=".warmup-", dir=h))
        try:
            if os.name == "nt":  # mkdtemp's folder takes nothing from the build home, so not the build box's entry
                from harmonify.system import win32

                win32.inherit(work)
            app = work / "app"
            shutil.copytree(TEMPLATE, app, ignore=shutil.ignore_patterns("build"))
            # harmonify's certificates; in the build box with npm too: a fresh build home installs pnpm
            r = hvigor.build(app, tools=tl.root, base=network.child_env(system_env.allowed()), hosts=hvigor.WARM_HOSTS,
                             build_hosts=hvigor.WARM_HOSTS)
        finally:
            with contextlib.suppress(OSError):
                files.remove_tree(h, work.name)
        if not r.ok:
            # hvigor takes pnpm as installed once its link exists: a half-installed one must not fail every next try.
            # Under the build lock (a fresh descriptor: build() has let go of its own), so no other build loses pnpm
            with contextlib.suppress(OSError, SystemExit), locks.lock(hvigor.build_lock(), "build", wait=WARM_WAIT):
                files.remove_tree(h, ".hvigor/wrapper")
            if r.named:  # harmonify's own sandbox stopped it: other tools would be stopped the same way
                raise WarmFailed("huawei.warm_refused", "; ".join(r.named.splitlines()))
            if not network.reachable(PROBE):
                raise WarmFailed("huawei.warm_offline")
            errors = r.errors[1:] if r.errors[:1] == [hvigor.OHPM_FAILED] else r.errors or r.api
            lines = [line.strip() for line in errors]
            # DevEco Studio's tools came with the IDE, never from a zip: no zip to download "again"
            key = "huawei.warm_failed_deveco" if tl.kind == "deveco" else "huawei.warm_failed"
            raise WarmFailed(key, " ".join(line for line in lines if line)[:300])
        files.atomic_write(h / MARKER, json.dumps({"root": str(tl.root), "version": tl.version}).encode(),
                           mode=0o600, prefix=".harmonify-warm-")
