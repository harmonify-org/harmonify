"""harmonify's program folder as the installer made it, the release's manifest, and the Windows helper's record
(`helper.json`): harmonify update writes it before starting the helper, the helper writes its result, and the next
start reads it once."""

from __future__ import annotations

import base64
import contextlib
import hashlib
import importlib.metadata
import json
import os
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

from harmonify import channel, config
from harmonify.messages import t
from harmonify.system import files, host

MAIN_HOST = "https://get.harmonify.example"  # the manifest's one source, as in the scripts (release.py sets all three)
HELPER = "helper.json"
NEVER_RAN = 600  # seconds: the helper waits at most 10 minutes for harmonify to exit, then runs
PLATFORM = {"win32": "win_amd64", "darwin": "macos_arm64"}.get(sys.platform, "linux_x86_64")
SCRIPT = "install.ps1" if sys.platform == "win32" else "install.sh"


def program() -> Path | None:
    """The program folder this harmonify runs from: the first folder above sys.prefix with a marker of kind
    program. None for a harmonify not installed by the installer (a developer install)."""
    return next((d for d in Path(sys.prefix).absolute().parents if files.marked(d) == "program"), None)


def _read_source(p: Path) -> dict[str, object] | None:
    """source.json as the installer wrote it, or None when it can't be read or names no https files host."""
    try:
        data = json.loads((p / "source.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not (isinstance(data, dict) and isinstance(data.get("files"), str) and data["files"].startswith("https://")):
        return None
    return data


def source(p: Path) -> dict[str, str]:
    """The files host the install used (source.json, written by the installer from its own constant). The manifest
    never comes from there: MAIN_HOST."""
    data = _read_source(p)
    if data is None:
        raise config.ConfigError.keyed("update.failed", reason=f"{p / 'source.json'} can't be read",
                                       version=channel.label(installed()),
                                       line=repair_line())
    return {"files": str(data["files"])}


def bundle(p: Path) -> bool:
    """Installed from an unpacked release zip: its saved installer names no reachable host, so it never runs again."""
    data = _read_source(p)
    return data is not None and data.get("bundle") is True


def installed() -> str:
    return importlib.metadata.version("harmonify")


def repair_line() -> str:
    """How to repair harmonify keeping settings, signing files and migrations: get the latest zip for a bundle
    install, else the install line with the files host it used (the placeholder when that can't be read)."""
    p = program()
    data = _read_source(p) if p is not None else None
    if data is not None and data.get("bundle") is True:
        return t("install.repair_bundle")
    files_host = str(data["files"]) if data is not None else MAIN_HOST
    return f"irm {files_host}/install.ps1 | iex" if sys.platform == "win32" else f"curl -fsSL {files_host}/install.sh | sh"


LIMIT = 1 << 20  # the manifest and the installer script are a few KB


def fetch(url: str) -> bytes:
    """An HTTPS body of at most 1 MB, through harmonify's own HTTPS (the proxy and the company certificate)."""
    from harmonify.system import network

    if not url.startswith("https://"):
        raise OSError(f"not an https address: {url}")
    try:
        with network.urlopen(url, timeout=30) as r:
            if not r.geturl().startswith("https://"):  # a redirect away from https
                raise OSError(f"redirected to {r.geturl()}")
            return r.read(LIMIT)
    except OSError as e:  # URLError and HTTPError are OSErrors; the address goes with the reason
        raise OSError(f"{getattr(e, 'reason', None) or e} ({url})") from None


def manifest(main: str) -> dict[str, object]:
    data = json.loads(fetch(f"{main}/manifest.json"))
    if not (isinstance(data, dict) and isinstance(data.get("version"), str) and isinstance(data.get("files"), list)):
        raise ValueError("the manifest has no version or files")
    return data


def script(data: dict[str, object], files_host: str) -> bytes:
    """This platform's installer script from `files_host`, checked against the manifest."""
    entry = next((f for f in data["files"] if isinstance(f, dict) and f.get("platform") == PLATFORM
                  and f.get("role") == "installer" and f.get("files") == files_host), None)
    if entry is None:
        raise ValueError(f"the manifest names no installer for {files_host}")
    body = fetch(f"{files_host}/files/{entry['name']}")
    if len(body) != entry["size"] or hashlib.sha256(body).hexdigest() != entry["sha256"]:
        raise ValueError(t("install.damaged"))
    return body


def proxy() -> tuple[str, tuple[str, str] | None] | None:
    """The proxy harmonify uses as host:port, and its login (a saved one only for the proxy it belongs to); None
    without a proxy, or with a script harmonify can't hand on."""
    from harmonify.system import network

    p = network.proxy()
    if not isinstance(p, network.Proxy):
        return None
    return p.hostport(), ((p.user, p.password) if p.user else None)


def script_env() -> dict[str, str]:
    """The Linux installer's environment: this one with harmonify's proxy (HTTPS_PROXY, the login percent-encoded,
    as curl and wget read it; never an argument) and, with a company certificate, the roots plus it for curl."""
    from harmonify.system import network, trust

    env = network.child_env(dict(os.environ), certificates=False)
    if trust.company().is_file():
        env["CURL_CA_BUNDLE"] = str(trust.bundle())
    return env


def helper_command(script_path: Path, pids: list[int], p: Path, net: tuple[str, tuple[str, str] | None] | None,
                   uninstall: bool = False) -> tuple[list[str], dict[str, str]]:
    """The launcher that starts the helper (update, or uninstall's program removal) through WMI, outside harmonify's
    job object, and its environment. The helper's command line carries the proxy's host:port only; a login goes in
    the environment block of the same create call."""
    line = [host.powershell(), "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
            "-WindowStyle", "Hidden", "-File", str(script_path), *(["-Uninstall"] if uninstall else []),
            "-WaitPid", ",".join(map(str, pids)), "-Program", str(p)]
    env = dict(os.environ)
    if net is not None:
        line += ["-Proxy", net[0]]
        if net[1] is not None:
            env["HARMONIFY_PROXY_USER"], env["HARMONIFY_PROXY_PASSWORD"] = net[1]
    launcher = f"""$ErrorActionPreference = 'Stop'
$vars = [string[]]@(Get-ChildItem env: | ForEach-Object {{ "$($_.Name)=$($_.Value)" }})
$startup = New-CimInstance -ClassName Win32_ProcessStartup -ClientOnly -Property @{{ EnvironmentVariables = $vars }}
$r = Invoke-CimMethod -ClassName Win32_Process -MethodName Create -Arguments @{{
    CommandLine = {host.ps_literal(subprocess.list2cmdline(line))}; ProcessStartupInformation = $startup }}
exit $r.ReturnValue
"""
    argv = [host.powershell(), "-NoProfile", "-NonInteractive", "-EncodedCommand",
            base64.b64encode(launcher.encode("utf-16-le")).decode()]
    return argv, env


def our_pids() -> list[int]:
    """This process and the harmonify processes above it (uv's harmonify.exe launcher, the environment's Python), so
    the helper waits for the outermost one too."""
    import psutil

    pids = [os.getpid(), os.getppid()]
    with contextlib.suppress(psutil.Error):
        for parent in psutil.Process().parents():
            if parent.name().lower() not in ("harmonify.exe", "harmonify", "python.exe", "pythonw.exe", "python"):
                break
            pids.append(parent.pid)
    return list(dict.fromkeys(pids))


def write_helper(p: Path, what: str) -> None:
    record = {"what": what, "state": "pending", "started": datetime.now().astimezone().isoformat(timespec="seconds")}
    files.atomic_write(p / HELPER, json.dumps(record).encode("utf-8"), mode=0o600, prefix=".helper-")


def start_helper(argv: list[str], env: dict[str, str]) -> None:  # pragma: no cover - Windows only; the VM check runs it
    r = subprocess.run(argv, env=env, stdin=subprocess.DEVNULL, capture_output=True, timeout=60)
    if r.returncode:
        raise OSError(f"the helper couldn't be started (WMI {r.returncode})")


def report_helper() -> None:
    """At harmonify's start: the Windows helper's result, or a helper that never ran, said once."""
    p = program()
    if p is None or not (p / HELPER).exists():  # one stat on every start
        return
    try:
        record = json.loads((p / HELPER).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        record = None
    record = record if isinstance(record, dict) else {}
    line = repair_line()
    state = record.get("state")
    if state == "running":  # the helper is at work (a slow download); it writes its result itself
        return
    if state == "pending":
        try:
            age = time.time() - datetime.fromisoformat(str(record.get("started"))).timestamp()
        except ValueError:
            age = NEVER_RAN
        if age < NEVER_RAN:
            return
        text = t("uninstall.not_finished") if record.get("what") == "uninstall" else t("update.never_ran", line=line)
    elif record.get("what") == "uninstall":  # failed: a busy file stopped the delete, the marker still in place
        text = t("uninstall.not_finished")
    elif state == "done":
        text = t("update.result_ok", version=channel.label(str(record.get("version", ""))))
    else:
        failed = str(record.get("text") or "?")
        text = failed if record.get("sac") else t("update.failed", reason=failed.splitlines()[0].rstrip("."),
                                                  version=channel.label(installed()), line=line)
    print(text, file=sys.stderr)
    for name in (HELPER, ".update-install.ps1"):  # the helper's script copy goes with its result
        with contextlib.suppress(OSError):
            (p / name).unlink()
