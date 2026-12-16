"""The one list of environment names a program harmonify starts may inherit: picked per OS from
harmonify's own environment. Everything else the user has (API keys, base URLs, provider switches, a variable a later
AI tool version adds) is left out by construction, not by a deny list a new name would slip past."""

from __future__ import annotations

import json
import os
import sys
import sysconfig
from pathlib import Path

# proxies uppercase only: a lowercase https_proxy makes ohpm send its CONNECT to the proxy itself. The two
# server ports: the agent's tool must talk to the same hdc and adb servers harmonify started
BOTH = ("PATH", "LANG", "LC_ALL", "LC_CTYPE", "LC_MESSAGES", "TZ", "HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY",
        "ALL_PROXY", "SSL_CERT_FILE", "NODE_EXTRA_CA_CERTS", "OHOS_HDC_SERVER_PORT", "ANDROID_ADB_SERVER_PORT")
# TMPDIR: harmonify sets its own per round; kept so a tool's temp files never land in a shared /tmp the user moved
LINUX = ("HOME", "USER", "LOGNAME", "SHELL", "TERM", "TMPDIR", "XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS")
WINDOWS = ("SYSTEMROOT", "WINDIR", "SYSTEMDRIVE", "USERPROFILE", "HOMEDRIVE", "HOMEPATH", "APPDATA", "LOCALAPPDATA",
           "PROGRAMDATA", "PROGRAMFILES", "PROGRAMFILES(X86)", "COMMONPROGRAMFILES", "USERNAME", "USERDOMAIN",
           "COMPUTERNAME", "COMSPEC", "PATHEXT", "OS", "PROCESSOR_ARCHITECTURE", "NUMBER_OF_PROCESSORS", "TEMP", "TMP")


# Windows: harmonify's root (config.windows_root, in the ProgramData known folder) is built from the asking process's
# SYSTEMDRIVE, so the agent's tool takes harmonify's own value from the round's values file (pinned), never the AI
# tool's shell: the agent can't move the root, its lock files and tool folder. Linux and macOS: every harmonify folder
# the tool uses (settings, locks, tool folder) hangs off HARMONIFY_CONFIG_DIR, which the values file pins already
PINNED = ("SYSTEMDRIVE",)

TEMP = ""  # Windows: %ProgramData%\Harmonify\tmp, set by cli._temp_folder; "" keeps the user's


def names() -> tuple[str, ...]:
    return BOTH + (WINDOWS if sys.platform == "win32" else LINUX)


def allowed() -> dict[str, str]:
    """The allowed names that are set in harmonify's environment, with their values (Windows' os.environ holds its
    names uppercase). TEMP and TMP become harmonify's own temp folder when it has one (TEMP above)."""
    keep = names()
    return {k: v for k, v in os.environ.items() if k in keep} | ({"TEMP": TEMP, "TMP": TEMP} if TEMP else {})


def run_marker() -> dict[str, str]:
    """macOS: the open run's marker (harmonify.system.macrun) for a command list built from allowed(), whose programs
    are the run's: harmonify's own run (macrun.current), else the one this process got from its unit (the agent's
    tool). Never in allowed() itself: the adb and hdc servers start from it, outside every run. {} elsewhere."""
    if sys.platform != "darwin":
        return {}
    from harmonify.system import macrun

    run = macrun.current() or os.environ.get(macrun.MARKER, "")
    return {macrun.MARKER: run} if run else {}


# the agent's tools: harmonify's own commands (pyproject's [project.scripts]), one per round kind, each with its round's
# private values file (agent_file)
TOOLS = {"migrate": "hmfy", "build-fix": "harmonify-build"}


def agent_file(data: Path, kind: str) -> Path:
    """The round's private values under the trusted Migration.data, outside its working folder."""
    return data / "agent" / f"{TOOLS[kind]}.json"


def pinned() -> dict[str, str]:
    """harmonify's own values of the PINNED names this OS passes on, for the round's values file ("" for one it lacks:
    the tool then has none either)."""
    return {k: os.environ.get(k, "") for k in PINNED if k in names()}


def tools_dir() -> Path:
    """The folder holding harmonify's own commands as its install made them: the installer's bin folder (only
    harmonify's commands), else the scripts folder of the Python running harmonify (a developer's environment)."""
    from harmonify import update

    program = update.program()
    return program / "bin" if program is not None else Path(sysconfig.get_path("scripts"))


def agent_env(base: dict[str, str], data: Path, kind: str) -> dict[str, str]:
    """`base` (a round's environment, or its commands' table) with what the agent's tool needs: harmonify's commands
    first on PATH, so `hmfy` and `harmonify-build` run by name in every shell (programs, never scripts: no
    PowerShell execution policy applies), and the round's values file. Windows: Git Bash leaves arguments as written
    (`/sdcard`, not C:/Program Files/Git/sdcard) and Python reads and writes UTF-8 whatever the code page."""
    out = base | {"PATH": os.pathsep.join(p for p in (str(tools_dir()), base.get("PATH", "")) if p),
                  "HARMONIFY_AGENT": str(agent_file(data, kind))}
    if sys.platform == "win32":
        out |= {"MSYS_NO_PATHCONV": "1", "MSYS2_ARG_CONV_EXCL": "*", "PYTHONUTF8": "1"}
    return out


def agent_tool() -> None:
    """The agent's tool's first act: its own environment narrowed to the allowed names and harmonify's HARMONIFY_*
    ones, with the round's values file (HARMONIFY_AGENT: its HARMONIFY_* and PINNED values) over them, so an API key
    the AI tool holds never reaches a program the tool starts and the agent can't change a value harmonify set."""
    values = {}
    if path := os.environ.get("HARMONIFY_AGENT"):
        try:
            data = json.loads(Path(path).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = None
        if not isinstance(data, dict):
            sys.exit(f"{Path(sys.argv[0]).stem}: harmonify's values for this round can't be read ({path}); "
                     "start the migration again")
        values = {k: v for k, v in data.items() if (k.startswith("HARMONIFY_") or k in PINNED) and isinstance(v, str)}
    keep = allowed() | {k: v for k, v in os.environ.items() if k.startswith("HARMONIFY_")} | values
    keep = {k: v for k, v in keep.items() if v or k not in PINNED}  # "": harmonify had none
    os.environ.clear()
    os.environ.update(keep)
